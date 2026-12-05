import hashlib
import io
import json
import re
import secrets
import shutil
import subprocess
from contextlib import asynccontextmanager

import httpx
from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from sqlalchemy import func, select
from starlette.middleware.trustedhost import TrustedHostMiddleware

from kb.config import Settings
from kb.database import (
    bump_model_configuration,
    bump_revision,
    invalidate_wiki,
    make_database,
    model_configuration_state,
    revision,
    transaction,
    verify_evidence,
)
from kb.gateway import PARAMETERS, ConfigurationError, Gateway, ProviderError, validate_endpoint
from kb.models import (
    Answer,
    AnswerContext,
    Chunk,
    Connection,
    Feedback,
    Job,
    Model,
    ModelCall,
    ModelCallContext,
    ModelExecution,
    Review,
    Route,
    Setting,
    Source,
    Version,
    Wiki,
    identifier,
)
from kb.nas import NASManager
from kb.parsing import fetch_webpage
from kb.retrieval import Retriever, VectorIndex
from kb.schemas import (
    AskRequest,
    ConnectionCreate,
    ConnectionUpdate,
    FeedbackCreate,
    ModelCreate,
    NASRegistration,
    ReviewDecision,
    RouteUpdate,
    ScanConfirmation,
    SearchRequest,
    SourceState,
    URLRegistration,
    WikiCreate,
    WikiUpdate,
)
from kb.storage import NASStorage
from kb.wiki_files import WikiFiles
from kb.workflow import SYSTEM_RULES, Workflow, evidence_text, validate_citations


def record(row, exclude=()):
    return {
        column.name: getattr(row, column.name)
        for column in row.__table__.columns
        if column.name not in exclude
    }


def create_app(settings=None, factory=None, storage=None, index=None, gateway=None):
    settings = settings or Settings()
    settings.runtime_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    engine = None
    if factory is None:
        engine, factory = make_database(settings.database_url)
    storage = storage or NASStorage()
    index = index or VectorIndex(settings.runtime_dir / "vectors")
    gateway = gateway or Gateway(factory, settings.cipher())
    retriever = Retriever(factory, gateway, index)
    workflow = Workflow(factory, storage, gateway, index, retriever)
    wiki_files = WikiFiles(factory, storage)
    workflow.wiki_files = wiki_files
    mount_process = None

    @asynccontextmanager
    async def lifespan(application):
        if settings.start_worker:
            workflow.start()
        yield
        workflow.stop()
        if mount_process and mount_process.poll() is None:
            mount_process.terminate()
            try:
                mount_process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                mount_process.kill()
                mount_process.wait()
        index.close()
        if engine:
            engine.dispose()

    app = FastAPI(title="个人知识库", lifespan=lifespan)
    app.state.factory, app.state.workflow, app.state.storage = factory, workflow, storage
    app.state.gateway, app.state.retriever = gateway, retriever
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.frontend_origin],
        allow_methods=["*"],
        allow_headers=["Content-Type", "X-KB-Token"],
    )

    @app.middleware("http")
    async def local_auth(request: Request, call_next):
        if request.url.path.startswith("/api"):
            supplied = request.headers.get("X-KB-Token", "")
            if not settings.access_token or not secrets.compare_digest(
                supplied, settings.access_token
            ):
                return JSONResponse({"detail": "需要本地访问凭据"}, status_code=401)
        return await call_next(request)

    @app.exception_handler(ValueError)
    async def value_error(request, error):
        return JSONResponse({"detail": str(error)}, status_code=400)

    @app.exception_handler(RuntimeError)
    async def runtime_error(request, error):
        return JSONResponse({"detail": str(error)}, status_code=503)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/overview")
    def overview():
        try:
            nas = storage.check()
        except (RuntimeError, OSError):
            nas = {"root": str(storage.root), "mounted": False}
        with factory() as session:
            model_revision = session.get(Setting, "model_configuration_revision")
            return {
                "nas": nas,
                "revision": revision(session),
                "model_configuration_revision": model_revision.value["number"]
                if model_revision
                else 0,
                "sources": session.scalar(select(func.count()).select_from(Source)),
                "active_sources": session.scalar(
                    select(func.count())
                    .select_from(Source)
                    .join(Version, Source.current_version_id == Version.id)
                    .where(Source.active.is_(True), Version.status == "ready")
                ),
                "chunks": session.scalar(select(func.count()).select_from(Chunk)),
                "pending_reviews": session.scalar(
                    select(func.count()).select_from(Review).where(Review.status == "pending")
                ),
                "jobs": [
                    record(job)
                    for job in session.scalars(select(Job).order_by(Job.created_at.desc()).limit(8))
                ],
                "routes": [record(route) for route in session.scalars(select(Route))],
            }

    @app.get("/api/nas")
    def browse(path: str = ""):
        return {"path": path, "entries": storage.browse(path)}

    @app.get("/api/nas/status")
    def nas_status():
        try:
            status = storage.check()
        except (OSError, RuntimeError) as error:
            status = {"root": str(storage.root), "mounted": False, "error": str(error)}
        state = nas_manager.state()
        with factory() as session:
            wiki_sync = session.get(Setting, "wiki_sync")
        return {
            **status,
            "initialized": state["initialized"],
            "automatic": state["enabled"],
            "last_scan": state.get("last_scan"),
            "scan_error": state.get("error", ""),
            "wiki_error": wiki_sync.value.get("error", "") if wiki_sync else "",
            "directories": [
                {"path": path, "purpose": purpose}
                for path, purpose in (
                    ("raw/files", "上传文件"),
                    ("raw/webpages", "网页快照"),
                    ("wiki/sources", "来源摘要"),
                    ("wiki/topics", "融合主题"),
                    ("wiki/concepts", "概念与术语（预留）"),
                    ("wiki/reviews", "更新与冲突待审"),
                    ("schema", "整理规则"),
                    ("site", "站点派生产物（预留）"),
                    (".knowledgebase", "受保护的源版本快照"),
                )
            ],
        }

    @app.post("/api/nas/check")
    def nas_check():
        return storage.probe()

    @app.post("/api/nas/reconnect", status_code=202)
    def nas_reconnect():
        nonlocal mount_process
        if storage.require_smb:
            with storage.lock:
                if mount_process is None or mount_process.poll() is not None:
                    mount_process = subprocess.Popen(
                        [
                            "osascript",
                            "-e",
                            'mount volume "smb://wangjun@192.168.31.214/wangjun_dataHouse"',
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
        return {"message": "已请求系统连接原共享盘；如弹出认证窗口，请在系统中完成认证"}

    @app.post("/api/nas/initialize")
    def nas_initialize():
        nas_manager.initialize()
        wiki_files.safe_sync()
        return nas_status()

    @app.post("/api/nas/wiki-sync")
    def nas_wiki_sync():
        wiki_files.safe_sync()
        return nas_status()

    @app.patch("/api/nas/automatic")
    def nas_automatic(enabled: bool = Body(..., embed=True)):
        nas_manager.configure(enabled)
        return nas_status()

    @app.post("/api/nas/scan")
    def nas_scan():
        state = nas_manager.scan()
        return {"entries": list(state["entries"].values()), "last_scan": state["last_scan"]}

    @app.get("/api/nas/scan")
    def nas_scan_list():
        state = nas_manager.state()
        return {"entries": list(state["entries"].values()), "last_scan": state.get("last_scan")}

    @app.post("/api/nas/confirm")
    def nas_confirm(selected: ScanConfirmation):
        return nas_manager.confirm(
            [item.model_dump() for item in selected.entries],
            ignore=selected.ignore,
        )

    def save_source(stream, filename, origin, source_id=None, kind="file"):
        with storage.lock, transaction(factory) as session:
            if source_id:
                source = session.scalar(
                    select(Source).where(Source.id == source_id).with_for_update()
                )
                if not source:
                    raise HTTPException(404, "来源不存在")
            else:
                source = Source(id=identifier(), title=filename, origin=origin, kind=kind)
                session.add(source)
                session.flush()
            number = (
                session.scalar(
                    select(func.max(Version.number)).where(Version.source_id == source.id)
                )
                or 0
            )
            version_id = identifier()
            path, checksum, size = storage.save(
                stream, filename, source.id, version_id, settings.max_upload_bytes
            )
            if origin == "upload" or kind == "url":
                category = "webpages" if kind == "url" else "files"
                raw_relative = f"raw/{category}/{source.id}/{version_id}/{filename}"
                raw_path = storage.resolve(raw_relative)
                raw_path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("rb") as saved, raw_path.open("xb") as output:
                    shutil.copyfileobj(saved, output)
                with raw_path.open("rb") as saved:
                    if hashlib.file_digest(saved, "sha256").hexdigest() != checksum:
                        raise OSError("raw 原件读回校验失败")
                managed = session.get(Setting, "nas_managed_paths")
                value = {
                    **(managed.value if managed else {}),
                    raw_relative: {"sha256": checksum, "source_id": source.id},
                }
                if kind == "url":
                    metadata = raw_path.with_name("origin.json")
                    with metadata.open("x", encoding="utf-8") as output:
                        json.dump({"url": origin, "sha256": checksum}, output, ensure_ascii=False)
                    value[str(metadata.relative_to(storage.root.resolve()))] = "metadata"
                if managed:
                    managed.value = value
                else:
                    session.add(Setting(name="nas_managed_paths", value=value))
            version = Version(
                id=version_id,
                source_id=source.id,
                number=number + 1,
                checksum=checksum,
                path=str(path),
            )
            job = Job(kind="ingest", target_id=version_id)
            session.add_all([version, job])
            session.flush()
            return {
                "source_id": source.id,
                "version_id": version.id,
                "job_id": job.id,
                "bytes": size,
                "sha256": checksum,
            }

    nas_manager = NASManager(factory, storage, save_source, settings.max_upload_bytes)
    app.state.nas_manager, app.state.wiki_files = nas_manager, wiki_files
    workflow.nas_manager = nas_manager

    @app.post("/api/sources/upload", status_code=201)
    def upload(file: UploadFile = File(...), source_id: str | None = Form(None)):
        try:
            return save_source(file.file, file.filename or "", "upload", source_id)
        finally:
            file.file.close()

    @app.post("/api/sources/register", status_code=201)
    def register(body: NASRegistration):
        path = storage.resolve(body.path)
        if not path.is_relative_to(storage.root.resolve() / "raw"):
            raise ValueError("仅允许导入 raw 中的原始资料，生成目录不能作为输入")
        if not path.is_file():
            raise ValueError("请选择 NAS 内的文件")
        with path.open("rb") as stream:
            return save_source(stream, path.name, str(path), body.source_id)

    @app.post("/api/sources/url", status_code=201)
    def register_url(body: URLRegistration):
        content, name, resolved_url = fetch_webpage(body.url)
        result = save_source(io.BytesIO(content), name, resolved_url, body.source_id, "url")
        if not body.source_id:
            with transaction(factory) as session:
                session.get(Source, result["source_id"]).title = body.url[:255]
        return result

    @app.get("/api/sources")
    def sources():
        with factory() as session:
            result = []
            for source in session.scalars(select(Source).order_by(Source.created_at.desc())):
                versions = list(
                    session.scalars(
                        select(Version)
                        .where(Version.source_id == source.id)
                        .order_by(Version.number.desc())
                    )
                )
                current = next(
                    (version for version in versions if version.id == source.current_version_id),
                    None,
                )
                result.append(
                    {
                        **record(source),
                        "versions": [record(version) for version in versions],
                        "status": current.status
                        if current
                        else (versions[0].status if versions else "empty"),
                        "chunks": session.scalar(
                            select(func.count())
                            .select_from(Chunk)
                            .where(Chunk.version_id == source.current_version_id)
                        ),
                    }
                )
            return result

    @app.get("/api/sources/{source_id}/content")
    def source_content(source_id: str, version_id: str | None = None):
        with factory() as session:
            source = session.get(Source, source_id)
            if not source:
                raise HTTPException(404, "来源不存在")
            selected = version_id or source.current_version_id
            return {
                "source": record(source),
                "chunks": [
                    record(chunk)
                    for chunk in session.scalars(
                        select(Chunk)
                        .where(Chunk.source_id == source_id, Chunk.version_id == selected)
                        .order_by(Chunk.position)
                    )
                ],
            }

    @app.get("/api/versions/{version_id}/file")
    def source_file(version_id: str):
        with factory() as session:
            version = session.get(Version, version_id)
            if not version:
                raise HTTPException(404, "源版本不存在")
            path = storage.resolve(version.path)
            inline = path.suffix.lower() in {".pdf", ".txt", ".md"}
            return FileResponse(
                path,
                filename=path.name,
                content_disposition_type="inline" if inline else "attachment",
                headers={
                    "X-Content-Type-Options": "nosniff",
                    "Content-Security-Policy": "sandbox; default-src 'none'; frame-ancestors 'none'",
                },
            )

    @app.patch("/api/sources/{source_id}/state")
    def source_state(source_id: str, body: SourceState):
        if not body.active and not body.reason.strip():
            raise ValueError("下线需要填写原因")
        with transaction(factory) as session:
            source = session.get(Source, source_id)
            if not source:
                raise HTTPException(404, "来源不存在")
            source.active, source.reason = body.active, body.reason
            invalidate_wiki(session, source_id)
            bump_revision(session)
            result = record(source)
        wiki_files.safe_sync()
        return result

    @app.post("/api/search")
    def search(body: SearchRequest):
        return retriever.search(**body.model_dump())

    @app.post("/api/ask")
    def ask(body: AskRequest):
        if body.historical:
            raise ValueError("历史模式仅提供检索，避免历史证据被当作当前有效结论")
        execution = gateway.capture(overrides={"chat": body.model_id})
        results = retriever.search(**body.model_dump(exclude={"model_id"}), execution=execution)
        evidence = results["evidence"]
        model_id = None
        if not evidence:
            content = "没有找到足够的有效证据，请调整问题或补充资料。"
        else:
            try:
                gateway.snapshot("chat", body.model_id, execution)
            except ConfigurationError as error:
                content = "尚未配置可用问答模型；以下为真实检索证据，未生成模型答案。"
                results["warnings"].append(str(error))
            else:
                numbering = {item["chunk_id"]: number for number, item in enumerate(evidence, 1)}
                wiki_context = []
                for page in results.get("wiki", []):
                    if all(item["chunk_id"] in numbering for item in page["evidence"]):
                        mapped = {
                            number: numbering[item["chunk_id"]]
                            for number, item in enumerate(page["evidence"], 1)
                        }
                        text = re.sub(
                            r"\[(\d+)\]",
                            lambda match: f"[{mapped.get(int(match.group(1)), 0)}]",
                            page["content"],
                        )
                        wiki_context.append(f"已审核主题：{page['title']}\n{text}")
                content, model_id = gateway.complete(
                    "chat",
                    [
                        {"role": "system", "content": SYSTEM_RULES},
                        {
                            "role": "user",
                            "content": (
                                f"问题：{body.query}\n\n证据：\n{evidence_text(evidence)}"
                                + "\n\nWiki 辅助整理（仍需以上原文核验）：\n"
                                + "\n\n".join(wiki_context)
                            ),
                        },
                    ],
                    body.model_id,
                    execution=execution,
                )
                validate_citations(content, evidence)
        with transaction(factory) as session:
            if evidence and not verify_evidence(session, evidence):
                raise HTTPException(409, "回答期间资料已更新或下线，请重新提问")
            answer = Answer(
                question=body.query,
                content=content,
                evidence=evidence,
                model_id=model_id,
                corpus_revision=revision(session),
            )
            session.add(answer)
            session.flush()
            actual = next(
                (
                    config
                    for config in execution["configs"].get("chat", [])
                    if config["id"] == model_id
                ),
                {},
            )
            details = {
                "configuration_revision": execution["revision"],
                "model_name": actual.get("name"),
                "connection_id": actual.get("connection_id"),
            }
            session.add(AnswerContext(answer_id=answer.id, details=details))
            return {
                **record(answer),
                **details,
                "warnings": results["warnings"],
                "wiki": [
                    {"id": page["id"], "title": page["title"]} for page in results.get("wiki", [])
                ],
            }

    @app.get("/api/answers")
    def answers():
        with factory() as session:
            current = revision(session)
            return [
                {
                    **record(answer),
                    **(context.details if context else {}),
                    "updated_sources": answer.corpus_revision != current,
                    "evidence_valid": verify_evidence(session, answer.evidence),
                }
                for answer, context in session.execute(
                    select(Answer, AnswerContext)
                    .outerjoin(AnswerContext)
                    .order_by(Answer.created_at.desc())
                    .limit(50)
                )
            ]

    @app.post("/api/feedback", status_code=201)
    def feedback(body: FeedbackCreate):
        with transaction(factory) as session:
            if not session.get(Answer, body.answer_id):
                raise HTTPException(404, "回答不存在")
            row = Feedback(**body.model_dump())
            session.add(row)
            session.flush()
            return record(row)

    @app.get("/api/feedback")
    def feedback_list():
        with factory() as session:
            return [
                record(row)
                for row in session.scalars(
                    select(Feedback).order_by(Feedback.created_at.desc()).limit(100)
                )
            ]

    @app.post("/api/feedback/{feedback_id}/resolve")
    def resolve_feedback(feedback_id: str):
        with transaction(factory) as session:
            row = session.get(Feedback, feedback_id)
            if not row:
                raise HTTPException(404, "反馈不存在")
            row.status = "resolved"
            return record(row)

    @app.get("/api/calls")
    def calls():
        with factory() as session:
            return [
                {**record(row), **(context.details if context else {})}
                for row, context in session.execute(
                    select(ModelCall, ModelCallContext)
                    .outerjoin(ModelCallContext)
                    .order_by(ModelCall.created_at.desc())
                    .limit(100)
                )
            ]

    @app.get("/api/jobs")
    def jobs():
        with factory() as session:
            return [
                {
                    **record(row),
                    **(
                        {"configuration_revision": snapshot.revision, "execution_id": snapshot.id}
                        if snapshot
                        else {}
                    ),
                }
                for row, snapshot in session.execute(
                    select(Job, ModelExecution)
                    .outerjoin(ModelExecution)
                    .order_by(Job.created_at.desc())
                    .limit(100)
                )
            ]

    @app.post("/api/jobs/{job_id}/retry")
    def retry(job_id: str):
        with transaction(factory) as session:
            row = session.scalar(select(Job).where(Job.id == job_id).with_for_update())
            if not row:
                raise HTTPException(404, "任务不存在")
            if row.status == "running":
                raise HTTPException(409, "任务正在执行")
            snapshot = session.scalar(select(ModelExecution).where(ModelExecution.job_id == job_id))
            if snapshot:
                session.delete(snapshot)
            row.status, row.error, row.stage = "queued", "", "等待重新处理"
            return record(row)

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str):
        with transaction(factory) as session:
            row = session.get(Job, job_id)
            if not row:
                raise HTTPException(404, "任务不存在")
            if row.status not in {"queued", "failed"}:
                raise HTTPException(409, "仅支持取消尚未运行的任务")
            row.status, row.stage = "cancelled", "已取消，原始文件保留"
            return record(row)

    @app.get("/api/connections")
    def connections():
        with factory() as session:
            return [
                {**record(row, {"secret"}), "key_configured": bool(row.secret)}
                for row in session.scalars(select(Connection))
            ]

    @app.post("/api/connections", status_code=201)
    def connection_create(body: ConnectionCreate):
        with transaction(factory) as session:
            model_configuration_state(session)
            row = Connection(
                **body.model_dump(exclude={"api_key", "base_url"}),
                base_url=validate_endpoint(body.base_url),
                secret=gateway.cipher.encrypt(body.api_key.encode()).decode(),
            )
            session.add(row)
            session.flush()
            return {
                **record(row, {"secret"}),
                "configuration_revision": bump_model_configuration(session),
            }

    @app.patch("/api/connections/{connection_id}")
    def connection_update(connection_id: str, body: ConnectionUpdate):
        with transaction(factory) as session:
            model_configuration_state(session)
            row = session.get(Connection, connection_id)
            if not row:
                raise HTTPException(404, "平台连接不存在")
            if body.api_key is not None:
                if not body.api_key:
                    raise ValueError("密钥不能为空")
                row.secret = gateway.cipher.encrypt(body.api_key.encode()).decode()
            if body.enabled is not None:
                row.enabled = body.enabled
            if body.allow_fallback is not None:
                row.allow_fallback = body.allow_fallback
            return {
                **record(row, {"secret"}),
                "configuration_revision": bump_model_configuration(session),
            }

    @app.get("/api/connections/{connection_id}/remote-models")
    def remote_models(connection_id: str):
        with factory() as session:
            row = session.get(Connection, connection_id)
            if not row:
                raise HTTPException(404, "平台连接不存在")
            key = gateway.cipher.decrypt(row.secret.encode()).decode()
            headers = {"Authorization": f"Bearer {key}"}
            if row.protocol == "anthropic":
                headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
            url = row.base_url + "/models"
        with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
            response = client.get(url, headers=headers)
            if response.status_code != 200:
                raise ProviderError(
                    f"平台不支持拉取模型或请求失败：HTTP {response.status_code}；可手动添加"
                )
            return [item["id"] for item in response.json().get("data", [])]

    @app.get("/api/models")
    def models():
        with factory() as session:
            return [record(row) for row in session.scalars(select(Model))]

    @app.post("/api/models", status_code=201)
    def model_create(body: ModelCreate):
        if any(key not in PARAMETERS for key in body.parameters):
            raise ValueError("包含不支持的模型参数")
        with transaction(factory) as session:
            model_configuration_state(session)
            connection = session.get(Connection, body.connection_id)
            if not connection:
                raise HTTPException(404, "平台连接不存在")
            if connection.protocol == "anthropic" and any(
                capability != "chat" for capability in body.capabilities
            ):
                raise ValueError("Anthropic 原生适配器目前仅支持文本生成")
            row = Model(**body.model_dump())
            session.add(row)
            session.flush()
            return {**record(row), "configuration_revision": bump_model_configuration(session)}

    @app.post("/api/models/{model_id}/test")
    def model_test(model_id: str):
        with factory() as session:
            model = session.get(Model, model_id)
            if not model:
                raise HTTPException(404, "模型不存在")
            capabilities = model.capabilities
        if "chat" in capabilities:
            text, _ = gateway.complete(
                "chat", [{"role": "user", "content": "请回复：连接测试成功"}], model_id
            )
            return {"ok": True, "result": text[:300]}
        config = gateway.snapshot(
            "embedding" if "embedding" in capabilities else "rerank", model_id
        )[0]
        if "embedding" in capabilities:
            result = gateway._post(
                config, "/embeddings", {"model": config["name"], "input": ["测试文本"]}
            )
            vector = result.get("data", [{}])[0].get("embedding", [])
            if not vector:
                raise ProviderError("模型未返回向量")
            return {"ok": True, "dimensions": len(vector)}
        result = gateway._post(
            config,
            "/rerank",
            {
                "model": config["name"],
                "query": "测试",
                "documents": ["测试文本"],
            },
        )
        if not result.get("results"):
            raise ProviderError("模型未返回重排序结果")
        return {"ok": True}

    @app.get("/api/routes")
    def routes():
        with transaction(factory) as session:
            state = model_configuration_state(session)
            return [
                {**record(row), "configuration_revision": state.value["number"]}
                for row in session.scalars(select(Route))
            ]

    @app.put("/api/routes/{purpose}")
    def route_update(purpose: str, body: RouteUpdate):
        required = {
            "chat": "chat",
            "wiki": "chat",
            "compare": "chat",
            "embedding": "embedding",
            "rerank": "rerank",
        }
        if purpose not in required:
            raise ValueError("未知任务用途")
        with transaction(factory) as session:
            state = model_configuration_state(session)
            if (
                body.expected_revision is not None
                and body.expected_revision != state.value["number"]
            ):
                raise HTTPException(409, "模型配置已变化，请刷新后重新保存")
            model = session.get(Model, body.model_id)
            if not model or required[purpose] not in model.capabilities:
                raise ValueError("模型不具备任务所需能力")
            primary_connection = session.get(Connection, model.connection_id)
            if (
                not primary_connection
                or not primary_connection.enabled
                or not primary_connection.secret
            ):
                raise ValueError("目标模型的平台连接已禁用或缺少密钥")
            if (
                len(set(body.fallback_ids)) != len(body.fallback_ids)
                or body.model_id in body.fallback_ids
            ):
                raise ValueError("备用模型不能重复或包含主模型")
            if purpose == "embedding":
                if body.fallback_ids:
                    raise ValueError("Embedding 不允许跨模型自动备用")
                current = session.get(Route, purpose)
                if (
                    current
                    and current.model_id != body.model_id
                    and session.get(Setting, "embedding_binding")
                ):
                    raise HTTPException(409, "已有向量索引；需离线重建验证后才能切换 Embedding")
                if session.scalar(
                    select(Job)
                    .where(Job.kind == "ingest", Job.status.in_(["queued", "running"]))
                    .limit(1)
                ):
                    raise HTTPException(409, "有入库任务未完成，请处理完再配置 Embedding")
            for backup_id in body.fallback_ids:
                backup = session.get(Model, backup_id)
                connection = session.get(Connection, backup.connection_id) if backup else None
                if (
                    not backup
                    or required[purpose] not in backup.capabilities
                    or not connection
                    or not connection.enabled
                    or not connection.allow_fallback
                ):
                    raise ValueError("备用模型能力不匹配或未授权备用数据发送")
            row = session.get(Route, purpose)
            if row:
                row.model_id, row.fallback_ids = body.model_id, body.fallback_ids
            else:
                row = Route(purpose=purpose, **body.model_dump(exclude={"expected_revision"}))
                session.add(row)
            return {**record(row), "configuration_revision": bump_model_configuration(session)}

    @app.get("/api/wiki")
    def wiki_list():
        with factory() as session:
            return [
                record(row)
                for row in session.scalars(select(Wiki).order_by(Wiki.updated_at.desc()))
            ]

    @app.post("/api/wiki", status_code=201)
    def wiki_create(body: WikiCreate):
        with transaction(factory) as session:
            row = Wiki(title=body.title)
            session.add(row)
            session.flush()
            job = Job(kind="wiki", target_id=row.id)
            session.add(job)
            session.flush()
            return {"wiki_id": row.id, "job_id": job.id}

    @app.post("/api/wiki/{wiki_id}/refresh")
    def wiki_refresh(wiki_id: str):
        with transaction(factory) as session:
            if not session.get(Wiki, wiki_id):
                raise HTTPException(404, "Wiki 不存在")
            job = Job(kind="wiki", target_id=wiki_id)
            session.add(job)
            session.flush()
            return record(job)

    @app.patch("/api/wiki/{wiki_id}")
    def wiki_update(wiki_id: str, body: WikiUpdate):
        with transaction(factory) as session:
            wiki = session.scalar(select(Wiki).where(Wiki.id == wiki_id).with_for_update())
            if not wiki:
                raise HTTPException(404, "Wiki 不存在")
            if wiki.revision != body.revision:
                raise HTTPException(409, "页面版本已变化，请刷新后编辑")
            if body.publish:
                if not verify_evidence(session, wiki.evidence):
                    raise ValueError("来源失效或尚无证据，不能发布")
                validate_citations(body.content, wiki.evidence)
            wiki.history = [
                *wiki.history,
                {
                    "content": wiki.content,
                    "evidence": wiki.evidence,
                    "kind": "revision",
                    "revision": wiki.revision,
                },
            ]
            wiki.content, wiki.manually_edited = body.content, True
            wiki.status = "published" if body.publish else "draft"
            wiki.revision += 1
            result = record(wiki)
        wiki_files.safe_sync()
        return result

    @app.post("/api/wiki/{wiki_id}/suggestions/{position}/apply")
    def apply_suggestion(wiki_id: str, position: int, revision: int = Body(..., embed=True)):
        with transaction(factory) as session:
            wiki = session.scalar(select(Wiki).where(Wiki.id == wiki_id).with_for_update())
            if not wiki:
                raise HTTPException(404, "Wiki 不存在")
            if wiki.revision != revision:
                raise HTTPException(409, "页面版本已变化")
            if position < 0 or position >= len(wiki.history):
                raise ValueError("更新建议不存在")
            suggestion = wiki.history[position]
            if suggestion.get("kind") != "suggestion":
                raise ValueError("选择的记录不是更新建议")
            if not verify_evidence(session, suggestion["evidence"]):
                raise HTTPException(409, "建议依赖来源已变化，需要重新生成")
            wiki.history = [
                *wiki.history,
                {
                    "content": wiki.content,
                    "evidence": wiki.evidence,
                    "kind": "revision",
                    "revision": wiki.revision,
                },
            ]
            wiki.content, wiki.evidence = suggestion["content"], suggestion["evidence"]
            wiki.status, wiki.manually_edited = "draft", True
            wiki.revision += 1
            result = record(wiki)
        wiki_files.safe_sync()
        return result

    @app.get("/api/wiki/{wiki_id}/export")
    def wiki_export(wiki_id: str):
        with factory() as session:
            row = session.get(Wiki, wiki_id)
            if not row:
                raise HTTPException(404, "Wiki 不存在")
            text = f"# {row.title}\n\n状态：{row.status}\n\n{row.content}\n\n## 来源\n\n"
            text += evidence_text(row.evidence)
            return PlainTextResponse(
                text, headers={"Content-Disposition": f'attachment; filename="wiki-{wiki_id}.md"'}
            )

    @app.get("/api/reviews")
    def reviews():
        with factory() as session:
            return [
                record(row)
                for row in session.scalars(select(Review).order_by(Review.created_at.desc()))
            ]

    @app.post("/api/compare", status_code=201)
    def compare(source_ids: list[str] = Body(...)):
        if not 2 <= len(set(source_ids)) <= 4:
            raise ValueError("请选择 2 至 4 个不同来源")
        with transaction(factory) as session:
            for source_id in source_ids:
                source = session.get(Source, source_id)
                if not source or not source.active:
                    raise ValueError("比较来源不存在或已经下线")
            review = Review(source_ids=source_ids, kind="comparison", content="等待模型比较")
            session.add(review)
            session.flush()
            job = Job(kind="compare", target_id=review.id)
            session.add(job)
            session.flush()
            return record(job)

    @app.patch("/api/reviews/{review_id}")
    def review_decide(review_id: str, body: ReviewDecision):
        with transaction(factory) as session:
            review = session.get(Review, review_id)
            if not review:
                raise HTTPException(404, "审核记录不存在")
            if (
                body.status == "accepted"
                and review.evidence
                and not verify_evidence(session, review.evidence)
            ):
                raise HTTPException(409, "证据已变化，请重新比较")
            review.status, review.decision = body.status, body.decision
            result = record(review)
        wiki_files.safe_sync()
        return result

    return app
