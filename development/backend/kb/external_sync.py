import hashlib
import io
import re
from datetime import timedelta, timezone
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from kb.categories import require_category
from kb.database import bump_revision, transaction
from kb.models import ExternalSource, ExternalSyncEvent, Job, Source, Version, now
from kb.parsing import WebpageUnavailable, fetch_webpage, webpage_text

FEISHU_API = "https://open.feishu.cn"
SYNC_JOB = "external_sync"
SCHEDULED = "定时同步"
MANUAL = "手动同步"
FEISHU_PATH = re.compile(r"^/(wiki|docx)/([A-Za-z0-9]+)/*$")


class ExternalCreate(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    category_id: str
    interval_minutes: int = Field(default=60, ge=15, le=10080)
    enabled: bool = False


class ExternalUpdate(BaseModel):
    enabled: bool
    interval_minutes: int = Field(ge=15, le=10080)


def identify_url(url):
    parsed = urlsplit(url.strip())
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
        or parsed.password is not None or parsed.port not in {None, 80, 443}):
        raise ValueError("请选择无内嵌凭据的标准 HTTP 或 HTTPS 文档链接")
    host = parsed.hostname.lower()
    if host == "feishu.cn" or host.endswith(".feishu.cn"):
        if parsed.scheme != "https" or not FEISHU_PATH.fullmatch(parsed.path):
            raise ValueError("飞书同步支持 HTTPS 的 Wiki 和 Docx 文档链接")
        return f"https://{host}{parsed.path.rstrip('/')}", "feishu"
    return urlunsplit((parsed.scheme, parsed.netloc.lower(), parsed.path or "/", parsed.query, "")), "web"


def read_feishu(url, settings):
    if not settings.feishu_app_id or not settings.feishu_app_secret.get_secret_value():
        raise ValueError("尚未设置飞书应用凭据，请在本机环境填写 KB_FEISHU_APP_ID 与 KB_FEISHU_APP_SECRET")
    match = FEISHU_PATH.fullmatch(urlsplit(url).path)
    if not match:
        raise ValueError("飞书文档链接无效")
    kind, token = match.groups()
    with httpx.Client(base_url=FEISHU_API, timeout=15, follow_redirects=False) as client:
        def json_result(response):
            if response.status_code == 404:
                raise WebpageUnavailable("飞书确认文档不存在")
            if response.status_code != 200:
                raise ValueError(f"飞书接口返回 HTTP {response.status_code}，请检查应用权限")
            data = response.json()
            if data.get("code") != 0:
                raise ValueError(f"飞书 API 失败（错误码 {data.get('code', 'unknown')}），请核对应用权限与文档状态")
            return data

        auth = json_result(client.post("/open-apis/auth/v3/tenant_access_token/internal", json={
            "app_id": settings.feishu_app_id, "app_secret": settings.feishu_app_secret.get_secret_value(),
        }))
        access = {"Authorization": f"Bearer {auth['tenant_access_token']}"}
        if kind == "wiki":
            node = json_result(client.get("/open-apis/wiki/v2/spaces/get_node", headers=access,
                                          params={"token": token}))["data"]["node"]
            token = node.get("obj_token", "")
            if node.get("obj_type") != "docx" or not re.fullmatch(r"[A-Za-z0-9]+", token):
                raise ValueError("飞书 Wiki 节点不是可同步的 Docx 文档")
        content = json_result(client.get(f"/open-apis/docx/v1/documents/{token}/raw_content", headers=access))
        return content["data"]["content"].encode(), "feishu.txt", token, url


def fetch_external(url, provider, settings):
    if provider == "feishu":
        return read_feishu(url, settings)
    payload, filename, resolved = fetch_webpage(url)
    return payload, filename, resolved, resolved


def active_job(session, external_id):
    return session.scalar(select(Job).where(
        Job.kind == SYNC_JOB, Job.target_id == external_id, Job.status.in_(["queued", "running"]),
    ).order_by(Job.created_at, Job.id).limit(1))


def stop_scheduled(session, external_id):
    session.execute(update(Job).where(Job.kind == SYNC_JOB, Job.target_id == external_id, Job.status == "queued",
                                      Job.stage == SCHEDULED).values(status="cancelled", stage="定时同步已暂停"))


class ExternalSynchronizer:
    def __init__(self, factory, storage, settings, save_source):
        self.factory, self.storage, self.settings, self.save_source = factory, storage, settings, save_source

    def schedule(self):
        with transaction(self.factory) as session:
            rows = session.scalars(select(ExternalSource).where(ExternalSource.enabled.is_(True))
                                   .order_by(ExternalSource.created_at).with_for_update(skip_locked=True))
            for row in rows:
                if row.last_attempt:
                    last_attempt = row.last_attempt if row.last_attempt.tzinfo else row.last_attempt.replace(tzinfo=timezone.utc)
                    if last_attempt + timedelta(minutes=row.interval_minutes) > now():
                        continue
                if not active_job(session, row.id):
                    session.add(Job(kind=SYNC_JOB, target_id=row.id, stage=SCHEDULED))

    def perform(self, external_id, scheduled):
        with transaction(self.factory) as session:
            row = session.get(ExternalSource, external_id)
            if not row or (scheduled and not row.enabled):
                return "已跳过暂停的同步"
            url, provider, revision = row.url, row.provider, row.revision
            row.last_attempt = now()
        try:
            payload, filename, remote_id, resolved = fetch_external(url, provider, self.settings)
            if len(payload) > self.settings.max_upload_bytes:
                raise ValueError("源文档超过上传限制")
            content = payload.decode()
            extracted = webpage_text(content) if filename.endswith(".html") else content
            normalized = " ".join(extracted.split())
            if not normalized:
                raise ValueError("网页或飞书文档未提取到正文，已保留现有版本")
            fingerprint = hashlib.sha256(normalized.encode()).hexdigest()
        except WebpageUnavailable as error:
            return self.record_result(external_id, revision, "missing", str(error))
        except (httpx.HTTPError, KeyError, TimeoutError, OSError) as error:
            message = f"连接或文档响应异常（{type(error).__name__}）"
            self.record_result(external_id, revision, "error", message)
            raise ValueError(message) from error
        except ValueError as error:
            self.record_result(external_id, revision, "error", str(error))
            raise

        try:
            with self.storage.lock, transaction(self.factory) as session:
                row = session.scalar(select(ExternalSource).where(ExternalSource.id == external_id).with_for_update())
                if not row or revision != row.revision:
                    return "同步设置已变化，已跳过旧结果"
                source = session.get(Source, row.source_id) if row.source_id else None
                if not source and not row.source_id:
                    match = list(session.scalars(select(Source).where(Source.kind == "url", Source.origin.in_({url, resolved}),
                                                                     Source.category_id == row.category_id).limit(2)))
                    source = match[0] if len(match) == 1 else None
                if source:
                    row.source_id, row.category_id = source.id, source.category_id
                known = session.get(Version, row.synced_version_id) if row.synced_version_id else None
                if known is None and source:
                    newest = session.scalar(select(Version).where(Version.source_id == source.id).order_by(Version.number.desc()).limit(1))
                    if newest and newest.checksum == hashlib.sha256(payload).hexdigest():
                        known, row.fingerprint = newest, fingerprint
                if known and row.fingerprint == fingerprint and row.remote_id in {"", remote_id}:
                    row.synced_version_id, row.remote_id = known.id, remote_id
                    if source and source.remote_missing and known.status == "ready":
                        source.remote_missing = False
                        bump_revision(session)
                    return self.finish(session, row, "unchanged", "正文一致，沿用原版本", known.id)
                result = self.save_source(io.BytesIO(payload), filename, url, source_id=source.id if source else None,
                                          kind="url", category_id=row.category_id, active_session=session)
                row.source_id, row.synced_version_id = result["source_id"], result["version_id"]
                row.remote_id, row.fingerprint = remote_id, fingerprint
                if not source:
                    session.get(Source, row.source_id).title = url[:255]
                return self.finish(session, row, "updated" if source else "added", "原件已保存，等待解析入库", row.synced_version_id)
        except (ValueError, OSError, RuntimeError) as error:
            self.record_result(external_id, revision, "error", str(error))
            raise

    def record_result(self, external_id, revision, status, detail):
        with self.storage.lock, transaction(self.factory) as session:
            row = session.scalar(select(ExternalSource).where(ExternalSource.id == external_id).with_for_update())
            if not row or row.revision != revision:
                return "同步设置已变化，已跳过旧结果"
            if status == "missing" and row.source_id:
                source = session.scalar(select(Source).where(Source.id == row.source_id).with_for_update())
                if source and not source.remote_missing:
                    source.remote_missing = True
                    bump_revision(session)
            return self.finish(session, row, status, detail, row.synced_version_id)

    @staticmethod
    def finish(session, row, status, detail, version_id):
        row.status = status
        session.add(ExternalSyncEvent(external_id=row.id, version_id=version_id, status=status, detail=detail[:500]))
        return detail


def install_external_sync(app, factory, record, settings):
    @app.get("/api/external-sources")
    def listed():
        with factory() as session:
            rows = session.scalars(select(ExternalSource).order_by(ExternalSource.created_at.desc()))
            return {"feishu_configured": bool(settings.feishu_app_id and settings.feishu_app_secret.get_secret_value()),
                    "items": [record(row, exclude=("fingerprint",)) for row in rows]}

    @app.post("/api/external-sources", status_code=201)
    def create(body: ExternalCreate):
        url, provider = identify_url(body.url)
        try:
            with transaction(factory) as session:
                require_category(session, body.category_id, upload=True)
                row = ExternalSource(**body.model_dump(exclude={"url"}), url=url, provider=provider)
                session.add(row)
                session.flush()
                return record(row, exclude=("fingerprint",))
        except IntegrityError as error:
            raise HTTPException(409, "该地址已有同步配置") from error

    @app.patch("/api/external-sources/{external_id}")
    def configure(external_id: str, body: ExternalUpdate):
        with transaction(factory) as session:
            row = session.scalar(select(ExternalSource).where(ExternalSource.id == external_id).with_for_update())
            if not row:
                raise HTTPException(404, "同步来源不存在")
            row.enabled, row.interval_minutes = body.enabled, body.interval_minutes
            row.revision += 1
            if not row.enabled:
                stop_scheduled(session, row.id)
            return record(row, exclude=("fingerprint",))

    @app.post("/api/external-sources/{external_id}/sync", status_code=202)
    def start(external_id: str):
        with transaction(factory) as session:
            row = session.scalar(select(ExternalSource).where(ExternalSource.id == external_id).with_for_update())
            if not row:
                raise HTTPException(404, "同步来源不存在")
            job = active_job(session, row.id)
            if not job:
                job = Job(kind=SYNC_JOB, target_id=row.id, stage=MANUAL)
                session.add(job)
                session.flush()
            return record(job)

    @app.get("/api/external-sources/{external_id}/events")
    def events(external_id: str):
        with factory() as session:
            if not session.get(ExternalSource, external_id):
                raise HTTPException(404, "同步来源不存在")
            return [record(row) for row in session.scalars(select(ExternalSyncEvent)
                    .where(ExternalSyncEvent.external_id == external_id)
                    .order_by(ExternalSyncEvent.created_at.desc(), ExternalSyncEvent.id.desc()).limit(50))]
