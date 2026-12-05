"""User-oriented setup, processing status, and source-to-topic relationships."""

from datetime import datetime, timezone
from itertools import combinations
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import func, select

from kb.categories import require_category, source_scope
from kb.database import (
    EvidenceSnapshot,
    bump_model_configuration,
    model_configuration_state,
    transaction,
    verify_evidence,
)
from kb.gateway import Gateway, normalize_api_key, validate_endpoint
from kb.models import (
    Category,
    Chunk,
    Connection,
    Job,
    Model,
    ModelExecution,
    Review,
    Route,
    SectionCard,
    Setting,
    Source,
    Version,
    Wiki,
)
from kb.retrieval import tokenize
from kb.schemas import PresetSetup, ProcessingRequest, RelationDecision, SimpleSetup
from kb.sections import PIPELINE_VERSION, active_cards, evidenced_topic_terms
from kb.wiki_links import resolve_links

PRESETS = [
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "chat_model": "deepseek-flash",
        "embedding_model": "",
        "note": "问答、Wiki、比较共用文本模型；向量化需另选平台。",
        "docs": "https://api-docs.deepseek.com/zh-cn/",
    },
    {
        "id": "bailian",
        "name": "阿里云百炼 · 通义千问",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "chat_model": "qwen-plus",
        "embedding_model": "text-embedding-v4",
        "note": "同一 API Key 配置问答、Wiki 和向量化；地域或工作空间地址可修改。",
        "docs": "https://help.aliyun.com/zh/model-studio/",
    },
    {
        "id": "siliconflow",
        "name": "硅基流动",
        "base_url": "https://api.siliconflow.cn/v1",
        "chat_model": "Qwen/Qwen3-32B",
        "embedding_model": "BAAI/bge-m3",
        "note": "同一平台提供文本与向量模型；可按账户可用模型修改。",
        "docs": "https://docs.siliconflow.cn/",
    },
]


def enqueue(session, kind, target, force=False):
    pending = session.scalar(
        select(Job).where(
            Job.kind == kind,
            Job.target_id == target,
            Job.status.in_(["queued", "running"]),
        )
    )
    if pending:
        return None
    if not force:
        state = session.get(Setting, "model_configuration_revision")
        current = state.value["number"] if state else 0
        failed = session.scalar(
            select(Job)
            .join(ModelExecution)
            .where(
                Job.kind == kind,
                Job.target_id == target,
                Job.status.in_(["failed", "cancelled"]),
                ModelExecution.revision == current,
            )
        )
        if failed:
            return None
    job = Job(kind=kind, target_id=target)
    session.add(job)
    return job


def schedule_missing(session, source_ids=None, force=False):
    """Schedule only missing work; never reparse ready sources or overwrite human pages."""
    model_configuration_state(session)
    binding = session.get(Setting, "embedding_binding")
    counts = 0
    for source in session.scalars(select(Source).where(Source.available)):
        if source_ids is not None and source.id not in source_ids:
            continue
        version = (
            session.get(Version, source.current_version_id) if source.current_version_id else None
        )
        if not version or version.status != "ready":
            continue
        chunks = list(session.scalars(select(Chunk).where(Chunk.version_id == version.id)))
        if (
            session.get(Route, "embedding")
            and chunks
            and any(
                not c.embedding_space or (binding and c.embedding_space != binding.value["space"])
                for c in chunks
            )
        ):
            counts += enqueue(session, "embedding", version.id, force) is not None
        summary = session.get(Setting, f"source_wiki:{source.id}")
        error = session.get(Setting, f"source_wiki_error:{source.id}")
        if session.get(Route, "wiki") and (
            not summary
            or summary.value.get("version_id") != version.id
            or summary.value.get("pipeline_version") != PIPELINE_VERSION
            or set(summary.value.get("chunk_ids", [])) != {c.id for c in chunks}
            or (error and error.value.get("version_id") == version.id)
        ):
            counts += enqueue(session, "source_wiki", version.id, force) is not None
    if session.get(Route, "wiki"):
        for page in session.scalars(select(Wiki).where(Wiki.status.in_(["draft", "stale"]))):
            policy = session.get(Setting, f"wiki_policy:{page.id}")
            if (
                policy
                and policy.value.get("automatic")
                and not page.manually_edited
                and (
                    source_ids is None
                    or set(source_ids).intersection(policy.value.get("source_ids", []))
                )
            ):
                counts += enqueue(session, "wiki", page.id, force) is not None
    return counts


def processing_receipt(session, source_ids=None):
    """Explicit repair includes failed downstream work, without duplicating pending tasks."""
    existing_ids = set(session.scalars(select(Job.id).where(Job.status.in_(["queued", "running"]))))
    scheduled = schedule_missing(session, source_ids, force=True)
    active = {
        s.id: s
        for s in session.scalars(select(Source).where(Source.available))
        if s.current_version_id and session.get(Version, s.current_version_id).status == "ready"
    }
    selected = set(source_ids) if source_ids is not None else set(active)
    blocked, latest = [], {}

    def scope(job):
        if job.kind in {"embedding", "source_wiki"}:
            version = session.get(Version, job.target_id)
            source = active.get(version.source_id) if version else None
            if (
                source
                and source.id in selected
                and source.current_version_id == version.id
                and version.status == "ready"
            ):
                return source.title, [source.id]
        elif job.kind == "wiki":
            page = session.get(Wiki, job.target_id)
            if page and page.status != "archived":
                policy = session.get(Setting, f"wiki_policy:{page.id}")
                ids = set(policy.value.get("source_ids", [])) if policy else set()
                ids.update(e["source_id"] for e in page.evidence)
                if (not ids and source_ids is None) or (
                    ids and ids.issubset(active) and ids.intersection(selected)
                ):
                    return page.title, sorted(ids)
        elif job.kind == "compare":
            review = session.get(Review, job.target_id)
            if (
                review
                and review.status == "pending"
                and set(review.source_ids).issubset(active)
                and set(review.source_ids).intersection(selected)
            ):
                return " / ".join(active[sid].title for sid in review.source_ids), review.source_ids
        return None

    for job in session.scalars(select(Job).order_by(Job.created_at.desc(), Job.id.desc())):
        latest.setdefault((job.kind, job.target_id), job)
    for job in list(latest.values()):
        target = scope(job)
        if not target or job.status not in {"failed", "cancelled"}:
            continue
        purpose = (
            "compare"
            if job.kind == "compare"
            else "embedding"
            if job.kind == "embedding"
            else "wiki"
        )
        route = session.get(Route, purpose)
        model = session.get(Model, route.model_id) if route else None
        connection = session.get(Connection, model.connection_id) if model else None
        if not model or not connection or not connection.enabled or not connection.secret:
            label = {"wiki": "知识整理", "embedding": "向量", "compare": "资料比较"}[purpose]
            blocked.append(
                {"title": target[0], "reason": f"{label}模型未启用，请在模型设置保存并启用"}
            )
            continue
        replacement = enqueue(session, job.kind, job.target_id, force=True)
        if replacement:
            scheduled += 1
    session.flush()
    tasks = []
    for job in session.scalars(
        select(Job).where(Job.status.in_(["queued", "running"])).order_by(Job.created_at)
    ):
        target = scope(job)
        if target:
            tasks.append(
                {
                    "id": job.id,
                    "kind": job.kind,
                    "title": target[0],
                    "source_ids": target[1],
                    "status": job.status,
                    "stage": job.stage,
                    "error": job.error,
                }
            )
    existing = max(0, len(tasks) - scheduled)
    tasks.sort(key=lambda task: task["id"] in existing_ids)
    if scheduled:
        message = f"已新增 {scheduled} 个补齐任务"
        if existing:
            message += f"；另有 {existing} 个任务已排队或正在执行，不重复创建"
    elif tasks:
        message = f"已有 {len(tasks)} 个任务排队或执行中，本次无需重复创建；进度见下方"
    elif blocked:
        message = "没有新增任务：部分步骤因模型未启用而无法补齐"
    else:
        message = "当前有效资料没有可补齐的缺失或失败步骤，未重复处理原文"
    return {
        "scheduled": scheduled,
        "existing": existing,
        "tasks": tasks,
        "blocked": blocked,
        "message": message,
    }


def processing_status(session, source, version):
    if not version:
        return {"embedding": "waiting", "wiki": "waiting", "vector_chunks": 0, "errors": []}
    vector_count = session.scalar(
        select(func.count())
        .select_from(Chunk)
        .where(
            Chunk.version_id == version.id,
            Chunk.embedding_space.is_not(None),
        )
    )
    count = session.scalar(
        select(func.count()).select_from(Chunk).where(Chunk.version_id == version.id)
    )
    chunk_ids = set(session.scalars(select(Chunk.id).where(Chunk.version_id == version.id)))
    summary = session.get(Setting, f"source_wiki:{source.id}")
    summary_error = session.get(Setting, f"source_wiki_error:{source.id}")
    vector_error = session.get(Setting, f"embedding_error:{version.id}")
    statuses = {
        "embedding": "done"
        if count and vector_count == count
        else ("missing" if session.get(Route, "embedding") else "unconfigured"),
        "wiki": "done"
        if summary
        and summary.value.get("version_id") == version.id
        and summary.value.get("pipeline_version") == PIPELINE_VERSION
        and set(summary.value.get("chunk_ids", [])) == chunk_ids
        else ("missing" if session.get(Route, "wiki") else "unconfigured"),
    }
    errors = []
    for purpose, row in (("wiki", summary_error), ("embedding", vector_error)):
        if row and row.value.get("version_id") == version.id:
            statuses[purpose] = "failed"
            errors.append({"purpose": purpose, "message": row.value["error"]})
    for job in session.scalars(
        select(Job).where(
            Job.target_id == version.id,
            Job.status.in_(["queued", "running"]),
            Job.kind.in_(["ingest", "embedding", "source_wiki"]),
        )
    ):
        for purpose in (
            ["embedding", "wiki"]
            if job.kind == "ingest"
            else ["wiki" if job.kind == "source_wiki" else "embedding"]
        ):
            statuses[purpose] = job.status
    cards = list(session.scalars(select(SectionCard).where(SectionCard.version_id == version.id)))
    covered = {chunk_id for card in cards for chunk_id in card.covered_ids} & chunk_ids
    return {
        **statuses,
        "vector_chunks": vector_count,
        "errors": errors,
        "sections": {
            "total_chunks": count,
            "processed_chunks": len(covered),
            "cards": len(cards),
            "structured_cards": sum(c.boundary == "heading" for c in cards),
            "reused_cards": sum(c.reused for c in cards),
            "complete": statuses["wiki"] == "done",
            "note": "覆盖是处理范围，不是事实提取准确率。无可靠目录时按有界分段整理。",
        },
    }


def install_experience(app, factory, gateway, workflow):
    @app.get("/api/setup")
    def setup():
        with transaction(factory) as session:
            state = model_configuration_state(session)
            routes = {r.purpose: r.model_id for r in session.scalars(select(Route))}
            policy = session.get(Setting, "pipeline_settings")
            return {
                "presets": PRESETS,
                "routes": routes,
                "configuration_revision": state.value["number"],
                "automatic": not policy or bool(policy.value.get("enabled")),
            }

    def activate(body, *, quick=False):
        with transaction(factory) as session:
            state = model_configuration_state(session)
            if (
                body.expected_revision is not None
                and body.expected_revision != state.value["number"]
            ):
                raise HTTPException(409, "模型配置已变化，请刷新后重新保存")
            has_routes = session.scalar(select(Route.purpose).limit(1)) is not None
            first_setup = quick and not has_routes
            choices = {}
            if body.chat_model_id:
                choices["chat"] = body.chat_model_id
                if not quick or first_setup:
                    choices.update(dict.fromkeys(("wiki", "compare"), body.chat_model_id))
            if body.embedding_model_id:
                choices["embedding"] = body.embedding_model_id
            if not choices and (quick or not has_routes):
                raise ValueError("至少选择一个文本或向量模型")
            policy = session.get(Setting, "pipeline_settings")
            for purpose, model_id in choices.items():
                model = session.get(Model, model_id)
                connection = session.get(Connection, model.connection_id) if model else None
                required = "embedding" if purpose == "embedding" else "chat"
                if (
                    not model
                    or required not in model.capabilities
                    or not connection
                    or not connection.enabled
                    or not connection.secret
                ):
                    raise ValueError("模型能力不匹配或平台未启用")
                if purpose == "embedding":
                    binding = session.get(Setting, "embedding_binding")
                    if (
                        binding
                        and Gateway.fingerprint(gateway._config(model, connection))
                        != binding.value["space"]
                    ):
                        raise HTTPException(409, "已有向量索引，不能直接更换向量空间")
                    current = session.get(Route, purpose)
                    if (not current or current.model_id != model_id) and session.scalar(
                        select(Job).where(
                            Job.kind.in_(["ingest", "embedding"]), Job.status == "running"
                        )
                    ):
                        raise HTTPException(409, "向量或入库任务正在运行，请完成后保存")
                route = session.get(Route, purpose)
                if route:
                    route.model_id = model_id
                    if not quick:
                        route.fallback_ids = []
                else:
                    session.add(Route(purpose=purpose, model_id=model_id))
            if not quick or first_setup:
                value = {"enabled": not quick and body.automatic}
                if policy:
                    policy.value = value
                else:
                    session.add(Setting(name="pipeline_settings", value=value))
            revision = bump_model_configuration(session)
            session.flush()
            scheduled = schedule_missing(session) if not quick and body.automatic else 0
            return {"configuration_revision": revision, "scheduled": scheduled}

    @app.post("/api/setup/simple")
    def simple(body: SimpleSetup):
        return activate(body)

    @app.post("/api/setup/preset", status_code=201)
    def preset(body: PresetSetup):
        template = next((p for p in PRESETS if p["id"] == body.provider), None)
        if not template:
            raise ValueError("未知预设平台")
        name = body.name.strip() if body.name is not None else template["name"]
        if not name:
            raise ValueError("连接名称不能为空")
        url = validate_endpoint(body.base_url or template["base_url"])
        with transaction(factory) as session:
            state = model_configuration_state(session)
            if (
                body.expected_revision is not None
                and body.expected_revision != state.value["number"]
            ):
                raise HTTPException(409, "模型配置已变化，请刷新后重新保存")
            connection = Connection(
                name=name,
                protocol="openai",
                base_url=url,
                secret=gateway.cipher.encrypt(normalize_api_key(body.api_key).encode()).decode(),
            )
            session.add(connection)
            session.flush()
            ids = {}
            for capability, model_name in (
                (
                    "chat",
                    body.chat_model if body.chat_model is not None else template["chat_model"],
                ),
                (
                    "embedding",
                    body.embedding_model
                    if body.embedding_model is not None
                    else template["embedding_model"],
                ),
            ):
                if model_name and (not body.quick or capability == "chat"):
                    model = Model(
                        connection_id=connection.id,
                        name=model_name,
                        capabilities=[capability],
                    )
                    session.add(model)
                    session.flush()
                    ids[capability] = model.id
            staged_revision = bump_model_configuration(session)
        try:
            if body.verify:
                if "chat" in ids:
                    gateway.complete(
                        "chat", [{"role": "user", "content": "只回复：连接成功"}], ids["chat"]
                    )
                if "embedding" in ids:
                    gateway.embed(
                        ["连接测试"],
                        execution=gateway.capture(overrides={"embedding": ids["embedding"]}),
                    )
            result = activate(
                SimpleSetup(
                    chat_model_id=ids.get("chat"),
                    embedding_model_id=ids.get("embedding"),
                    automatic=body.automatic,
                    expected_revision=staged_revision,
                ),
                quick=body.quick,
            )
            return {**result, "connection_id": connection.id, "verified": body.verify}
        except Exception:
            # Failed validation must not replace working routes or leave misleading preset models.
            with transaction(factory) as session:
                model_configuration_state(session)
                referenced = any(
                    r.model_id in ids.values() or set(r.fallback_ids).intersection(ids.values())
                    for r in session.scalars(select(Route))
                )
                if not referenced:
                    for model_id in ids.values():
                        session.delete(session.get(Model, model_id))
                    session.delete(session.get(Connection, connection.id))
                    bump_model_configuration(session)
            raise

    @app.post("/api/processing")
    def process(body: ProcessingRequest):
        with transaction(factory) as session:
            ids = body.source_ids or None
            if body.category_id is not None:
                require_category(session, body.category_id)
                allowed = set(session.scalars(select(Source.id).where(Source.category_id == body.category_id)))
                if body.source_ids and not set(body.source_ids).issubset(allowed):
                    raise ValueError("所选资料不属于当前分类")
                ids = body.source_ids or list(allowed)
            for source_id in body.source_ids:
                if not session.get(Source, source_id):
                    raise HTTPException(404, "资料不存在")
            if not any(session.get(Route, purpose) for purpose in ("embedding", "wiki", "compare")):
                raise ValueError("请在模型设置中选择模型并保存；无需逐项配置任务路由")
            return processing_receipt(session, ids)

    @app.get("/api/processing/status")
    def repair_status(task_ids: str):
        ids = list(dict.fromkeys(task_ids.split(",")))
        if len(ids) > 100:
            raise HTTPException(400, "最多查询100个任务")
        with factory() as session:
            result = []
            for job in session.scalars(select(Job).where(Job.id.in_(ids)).order_by(Job.created_at)):
                title, source_ids = job.kind, []
                if job.kind in {"embedding", "source_wiki"}:
                    version = session.get(Version, job.target_id)
                    source = session.get(Source, version.source_id) if version else None
                    if source:
                        title, source_ids = source.title, [source.id]
                elif job.kind == "wiki":
                    page = session.get(Wiki, job.target_id)
                    title = page.title if page else "主题不存在"
                elif job.kind == "compare":
                    review = session.get(Review, job.target_id)
                    if review:
                        source_ids = review.source_ids
                        title = " / ".join(
                            s.title for sid in source_ids if (s := session.get(Source, sid))
                        )
                result.append(
                    {
                        "id": job.id,
                        "kind": job.kind,
                        "title": title,
                        "source_ids": source_ids,
                        "status": job.status,
                        "stage": job.stage,
                        "error": job.error,
                    }
                )
            return result

    @app.get("/api/sources/{source_id}/cards")
    def source_cards(
        source_id: str, version_id: str | None = None, offset: int = 0, limit: int = 20
    ):
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("分页参数不合法")
        with factory() as session:
            source = session.get(Source, source_id)
            if not source:
                raise HTTPException(404, "资料不存在")
            version_id = version_id or source.current_version_id
            version = session.get(Version, version_id) if version_id else None
            if not version or version.source_id != source_id:
                raise HTTPException(404, "来源版本不存在")
            cards = list(
                session.scalars(
                    select(SectionCard)
                    .where(SectionCard.version_id == version_id)
                    .order_by(SectionCard.position)
                )
            )
            return {
                **source_scope(session, source),
                "total": len(cards),
                "offset": offset,
                "limit": limit,
                "historical": not source.available or source.current_version_id != version_id,
                "coverage": processing_status(session, source, version).get("sections"),
                "cards": [
                    {
                        key: getattr(c, key)
                        for key in (
                            "id",
                            "title",
                            "topics",
                            "label",
                            "boundary",
                            "content",
                            "evidence",
                            "covered_ids",
                            "reused",
                        )
                    }
                    for c in cards[offset : offset + limit]
                ],
            }

    @app.get("/api/wiki/{wiki_id}/cards")
    def topic_cards(wiki_id: str, offset: int = 0, limit: int = 20):
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("分页参数不合法")
        with factory() as session:
            wiki = session.get(Wiki, wiki_id)
            if not wiki:
                raise HTTPException(404, "主题不存在")
            policy = session.get(Setting, f"wiki_policy:{wiki_id}")
            ids = set(policy.value.get("card_ids", [])) if policy else set()
            cards = [c for c in active_cards(session, category_id=wiki.category_id) if c.id in ids and verify_evidence(session, c.evidence, wiki.category_id)]
            return {
                "total": len(cards),
                "cards": [
                    {
                        "id": c.id,
                        "title": c.title,
                        "source_id": c.source_id,
                        "version_id": c.version_id,
                        "label": c.label,
                        "content": c.content,
                        "evidence": c.evidence,
                        "topics": c.topics,
                        "boundary": c.boundary,
                        "covered_ids": c.covered_ids,
                    }
                    for c in cards[offset : offset + limit]
                ],
            }

    @app.get("/api/knowledge/graph")
    def graph(category_id: str | None = None, include_rejected: bool = False, include_versions: bool = False):
        with factory() as session:
            if category_id is not None:
                require_category(session, category_id)
            source_query = select(Source, Version.checksum).join(
                Version, (Source.current_version_id == Version.id) & (Version.source_id == Source.id)
            ).where(Source.available, Version.status == "ready")
            if category_id is not None:
                source_query = source_query.where(Source.category_id == category_id)
            source_rows = session.execute(source_query).all()
            sources = {source.id: source for source, _ in source_rows}
            checksums = {source.id: checksum for source, checksum in source_rows}
            # 批量预加载分类，避免 N+1
            category_ids = {s.category_id for s in sources.values() if s.category_id}
            categories = {
                c.id: c
                for c in session.scalars(select(Category).where(Category.id.in_(category_ids)))
            } if category_ids else {}

            def scope_of(source):
                cat = categories.get(source.category_id)
                return {
                    "category_id": source.category_id,
                    "category_name": cat.name if cat else "未分类",
                    "scope_revision": source.scope_revision,
                    "category_revision": cat.rule_revision if cat else 1,
                }

            nodes = [{"id": s.id, "kind": "source", "title": s.title, **scope_of(s)} for s in sources.values()]
            edges = []

            wikis_query = select(Wiki).where(Wiki.status != "archived")
            if category_id is not None:
                wikis_query = wikis_query.where(Wiki.category_id == category_id)
            all_wikis = list(session.scalars(wikis_query))
            all_cards = active_cards(session, source_ids=list(sources))
            reviews = list(session.scalars(select(Review).where(Review.status != "rejected")))
            evidence_snapshot = EvidenceSnapshot(
                session, [item.evidence for item in [*all_cards, *all_wikis, *reviews]]
            )
            cards = {c.id: c for c in all_cards if evidence_snapshot.verify(c.evidence)}
            for card in cards.values():
                nodes.append(
                    {
                        "id": card.id,
                        **scope_of(sources[card.source_id]),
                        "kind": "section",
                        "title": card.title,
                        "source_id": card.source_id,
                        "version_id": card.version_id,
                        "position": card.position,
                        "boundary": card.boundary,
                        "label": card.label,
                        "topics": card.topics,
                    }
                )
                edges.append(
                    {
                        "from": card.source_id,
                        "to": card.id,
                        "kind": "contains",
                        "title": "原文章节 / 分段",
                    }
                )

            # 批量获取 section_relations Setting（N+1 → 1 次查询）
            version_ids = [s.current_version_id for s in sources.values() if s.current_version_id]
            relation_keys = [f"section_relations:{vid}" for vid in version_ids]
            relation_rows = {}
            if relation_keys:
                for row in session.scalars(select(Setting).where(Setting.name.in_(relation_keys))):
                    relation_rows[row.name] = row.value
            review_keys = {
                f"relation_review:{relation['card_id']}:{relation['source_id']}"
                for value in relation_rows.values()
                for relation in value.get("relations", [])
            }
            decision_rows = {
                row.name: row.value
                for row in session.scalars(select(Setting).where(Setting.name.in_(review_keys)))
            } if review_keys else {}

            candidate_edges = []
            for source in sources.values():
                key = f"section_relations:{source.current_version_id}"
                val = relation_rows.get(key)
                if val:
                    for relation in val.get("relations", []):
                        if (
                            relation["card_id"] in cards
                            and cards[relation["card_id"]].source_id == source.id
                            and relation["source_id"] in sources
                            and relation["source_id"] != source.id
                            and sources[relation["source_id"]].current_version_id
                            == relation.get("version_id")
                            and sources[cards[relation["card_id"]].source_id].category_id
                            == sources[relation["source_id"]].category_id
                        ):
                            decision = decision_rows.get(
                                f"relation_review:{relation['card_id']}:{relation['source_id']}", {}
                            )
                            current = (
                                decision.get("card_version_id") == cards[relation["card_id"]].version_id
                                and decision.get("source_version_id") == relation.get("version_id")
                            )
                            review_status = decision.get("status", "pending") if current else "pending"
                            if review_status == "rejected" and not include_rejected:
                                continue
                            candidate_edges.append(
                                {
                                    "from": relation["card_id"],
                                    "to": relation["source_id"],
                                    "kind": "section_candidate",
                                    "title": "章节关联 / 人工确认" if review_status == "accepted" else
                                    "章节关联 / 已驳回" if review_status == "rejected" else
                                    "章节语义相似 / 待核验" if relation["method"] == "semantic"
                                    else "章节主题相似 / 待核验",
                                    "card_id": relation["card_id"],
                                    "score": relation["score"],
                                    "method": relation["method"],
                                    "target_chunk_ids": relation.get("target_chunk_ids", []),
                                    "card_version_id": cards[relation["card_id"]].version_id,
                                    "source_version_id": relation.get("version_id"),
                                    "review_status": review_status,
                                    "decision": decision.get("decision", "") if current else "",
                                    "reviewed_at": decision.get("reviewed_at") if current else None,
                                }
                            )

            target_evidence = locate_relation_targets(session, [
                (cards[edge["card_id"]], edge["method"], edge["to"],
                 edge["source_version_id"], edge["target_chunk_ids"])
                for edge in candidate_edges
            ])
            # Prefer records with evidence if legacy settings contain the same candidate twice.
            seen_candidates = set()
            for has_evidence in (True, False):
                for edge, evidence in zip(candidate_edges, target_evidence, strict=True):
                    if bool(evidence) != has_evidence:
                        continue
                    if not evidence and not (include_rejected and edge["review_status"] != "pending"):
                        continue
                    pair = (edge["from"], edge["to"])
                    if pair not in seen_candidates:
                        seen_candidates.add(pair)
                        if evidence:
                            edge["target_chunk_ids"] = [item["chunk_id"] for item in evidence]
                            card = cards[edge["card_id"]]
                            edge["evidence_refs"] = [
                                {**{key: item[key] for key in ("source_id", "version_id", "chunk_id")}, "label": label}
                                for label, item in (("章节原文", card.evidence[0]), ("目标原文", evidence[0]))
                            ]
                        edges.append(edge)

            # 批量获取 wiki_policy Setting（N+1 → 1 次查询）
            wiki_ids = [w.id for w in all_wikis]
            policy_keys = [f"wiki_policy:{wid}" for wid in wiki_ids]
            policy_rows = {}
            if policy_keys:
                for row in session.scalars(select(Setting).where(Setting.name.in_(policy_keys))):
                    policy_rows[row.name] = row.value

            # 收集 wiki 相关的分类 id，补充到预加载字典
            wiki_cat_ids = {w.category_id for w in all_wikis if w.category_id}
            missing_cats = wiki_cat_ids - set(categories.keys())
            if missing_cats:
                for c in session.scalars(select(Category).where(Category.id.in_(list(missing_cats)))):
                    categories[c.id] = c

            for wiki in all_wikis:
                policy = policy_rows.get(f"wiki_policy:{wiki.id}")
                card_ids = (
                    [cid for cid in dict.fromkeys(policy.get("card_ids", []))
                     if cid in cards and sources[cards[cid].source_id].category_id == wiki.category_id]
                    if policy
                    else []
                )
                dependencies = (
                    {e["source_id"] for e in wiki.evidence if e["source_id"] in sources}
                    if evidence_snapshot.verify(wiki.evidence, wiki.category_id)
                    else set()
                )
                cat = categories.get(wiki.category_id) if wiki.category_id else None
                nodes.append(
                    {"id": wiki.id, "kind": "wiki", "title": wiki.title, "status": wiki.status,
                     "category_id": wiki.category_id,
                     "category_name": cat.name if cat else "未分类"}
                )
                selected_evidence = {}
                for item in wiki.evidence:
                    selected_evidence.setdefault(item["source_id"], item)
                for sid in sorted(dependencies):
                    item = selected_evidence[sid]
                    edges.append({"from": sid, "to": wiki.id, "kind": "supports", "title": "来源依据",
                                  "evidence_refs": [{"source_id": sid, "version_id": item["version_id"],
                                                     "chunk_id": item["chunk_id"], "label": "引用原文"}]})
                edges.extend(
                    {
                        "from": cid,
                        "to": wiki.id,
                        "kind": "contributes",
                        "title": "章节归入主题 / 自动整理待核验",
                    }
                    for cid in card_ids
                )
            edges.extend(
                {"from": source, "to": target, "kind": "wiki_link", "title": "笔记明确链接"}
                for source, target in resolve_links(all_wikis)
            )

            # review 部分：关联 job 也做批量查询
            review_ids = [r.id for r in reviews if r.kind in {"comparison", "related"}]
            review_jobs = {}
            if review_ids:
                # 取每个 review 最新的 compare job
                from sqlalchemy import desc
                job_rows = session.execute(
                    select(Job)
                    .where(Job.kind == "compare", Job.target_id.in_(review_ids))
                    .order_by(Job.target_id, desc(Job.created_at))
                ).scalars().all()
                seen = set()
                for job in job_rows:
                    if job.target_id not in seen:
                        review_jobs[job.target_id] = job
                        seen.add(job.target_id)

            for review in reviews:
                ids = sorted(set(review.source_ids))
                if len(ids) < 2 or any(sid not in sources for sid in ids):
                    continue
                if len({sources[sid].category_id for sid in ids}) != 1:
                    continue
                if review.evidence and not evidence_snapshot.verify(review.evidence):
                    continue
                job = review_jobs.get(review.id)
                if review.kind == "duplicate":
                    if len(ids) != 2 or not checksums[ids[0]] or checksums[ids[0]] != checksums[ids[1]]:
                        continue
                    title = "内容重复"
                elif review.kind == "comparison" or job:
                    title = (
                        "原文比较 / 处理中"
                        if job and job.status in {"queued", "running"}
                        else "原文比较 / 失败待补齐"
                        if job and job.status in {"failed", "cancelled"}
                        else "比较记录 / 已人工审核"
                        if review.status == "accepted"
                        else "比较建议 / 待人工审核"
                    )
                else:
                    title = "文本关联候选 / 待核验"
                for left, right in combinations(ids, 2):
                    edges.append(
                        {
                            "from": left,
                            "to": right,
                            "kind": review.kind,
                            "title": title,
                            "review_id": review.id,
                            "review_status": review.status,
                            "evidence_refs": [
                                {**{key: item[key] for key in ("source_id", "version_id", "chunk_id")},
                                 "label": item.get("title", "比较原文")}
                                for item in review.evidence[:4] if item["source_id"] in {left, right}
                            ],
                        }
                    )
            if include_versions and sources:
                version_rows = session.scalars(select(Version).where(
                    Version.source_id.in_(sources), Version.status == "ready",
                ).order_by(Version.source_id, Version.number.desc(), Version.id)).all()
                history = {}
                for version in version_rows:
                    recent = history.setdefault(version.source_id, [])
                    if len(recent) < 2:
                        recent.append(version)
                for source_id, recent in history.items():
                    if len(recent) != 2 or recent[0].id != sources[source_id].current_version_id:
                        continue
                    active, previous = recent
                    for version in recent:
                        nodes.append({"id": version.id, "kind": "version", "source_id": source_id,
                                      "version_id": version.id, "title": f"{sources[source_id].title} · v{version.number}",
                                      **scope_of(sources[source_id])})
                    edges.append({"from": source_id, "to": active.id, "kind": "current_version", "title": "当前版本"})
                    edges.append({"from": previous.id, "to": active.id, "kind": "version_replacement", "title": "版本替代",
                                  "evidence_refs": [{"source_id": source_id, "version_id": version.id, "label": f"打开 v{version.number}"}
                                                    for version in (previous, active)]})
            for edge in edges:
                edge["id"] = f"{edge['kind']}:{edge['from']}:{edge['to']}:{edge.get('review_id', '')}"
                edge["relation_type"] = (
                    "confirmed" if edge.get("review_status") == "accepted" else "similarity"
                    if edge["kind"] == "section_candidate" else "reference" if edge["kind"] in {"supports", "wiki_link"}
                    else edge["kind"]
                )
                edge["relation_status"] = (
                    "historical" if edge["kind"] == "version_replacement" else
                    edge.get("review_status") or ("pending" if edge["kind"] in {"contributes", "related"} else "valid")
                )
            return {
                "nodes": nodes,
                "edges": edges,
                "note": "章节关联可在待核查事项中结合两侧原文审核。",
            }

    def locate_relation_targets(session, targets):
        groups = [
            [{"chunk_id": chunk_id, "source_id": source_id, "version_id": version_id}
             for chunk_id in chunk_ids]
            for _, _, source_id, version_id, chunk_ids in targets
        ]
        snapshot = EvidenceSnapshot(session, groups)
        found = []
        for (card, method, _, _, _), group in zip(targets, groups, strict=True):
            evidence = []
            terms = evidenced_topic_terms(card) if group and method == "lexical" else None
            for item in group:
                if not snapshot.verify([item]):
                    continue
                chunk = snapshot.chunks[item["chunk_id"]]
                if not chunk.text.strip() or not chunk.location.strip():
                    continue
                if terms is not None and len(terms & set(tokenize(chunk.text))) < 2:
                    continue
                evidence.append({
                    **item,
                    "version": snapshot.versions[chunk.version_id].number,
                    "title": snapshot.sources[chunk.source_id].title,
                    "location": chunk.location,
                    "text": chunk.text,
                })
            found.append(evidence)
        return found

    @app.get("/api/knowledge/relations")
    def relations(
        category_id: str | None = None, offset: int = 0, limit: int = 50,
        scope: Literal["pending", "history"] | None = None,
    ):
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("分页参数不合法")
        candidates = [edge for edge in graph(category_id, include_rejected=True)["edges"]
                      if edge["kind"] == "section_candidate"]
        candidates.sort(key=lambda edge: (-edge["score"], edge["from"], edge["to"]))
        with factory() as session:
            cards = {card.id: card for card in session.scalars(
                select(SectionCard).where(SectionCard.id.in_({edge["card_id"] for edge in candidates}))
            )} if candidates else {}
            candidates = [edge for edge in candidates if edge["card_id"] in cards]
            target_evidence = locate_relation_targets(session, [
                (cards[edge["card_id"]], edge["method"], edge["to"],
                 edge["source_version_id"], edge["target_chunk_ids"])
                for edge in candidates
            ])
            pending, history = [], []
            for edge, evidence in zip(candidates, target_evidence, strict=True):
                if edge["review_status"] != "pending":
                    history.append((edge, evidence))
                elif evidence:
                    pending.append((edge, evidence))
            history.sort(key=lambda record: record[0].get("reviewed_at") or "", reverse=True)
            visible = pending if scope == "pending" else history if scope == "history" else pending + history
            items = []
            for edge, evidence in visible[offset:offset + limit]:
                card = cards[edge["card_id"]]
                target = session.get(Source, edge["to"])
                if not target:
                    continue
                items.append({
                    **edge,
                    "card_title": card.title,
                    "source_title": target.title,
                    "source_evidence": card.evidence[:3],
                    "target_evidence": evidence,
                })
            return {
                "total": len(visible),
                "pending": len(pending), "reviewed": len(history),
                "offset": offset, "limit": limit, "items": items,
            }

    @app.patch("/api/knowledge/relations")
    def decide_relation(body: RelationDecision):
        with transaction(factory) as session:
            card = session.get(SectionCard, body.card_id)
            source = session.get(Source, body.source_id)
            owner = session.get(Source, card.source_id) if card else None
            if (not card or not source or not owner or not source.available or not owner.available
                    or owner.current_version_id != body.card_version_id
                    or card.version_id != body.card_version_id
                    or source.current_version_id != body.source_version_id
                    or source.category_id != owner.category_id
                    or not verify_evidence(session, card.evidence)):
                raise HTTPException(409, "关联来源或版本已变化，请刷新后审核")
            relations_row = session.get(Setting, f"section_relations:{body.card_version_id}")
            candidates = [item for item in relations_row.value.get("relations", [])
                          if item["card_id"] == body.card_id
                          and item["source_id"] == body.source_id
                          and item.get("version_id") == body.source_version_id] if relations_row else []
            if not candidates or owner.id == source.id:
                raise HTTPException(409, "候选关联已变化，请刷新后审核")
            targets = locate_relation_targets(session, [
                (card, item["method"], source.id, body.source_version_id,
                 item.get("target_chunk_ids", [])) for item in candidates
            ])
            candidate = next((item for item, evidence in zip(candidates, targets, strict=True) if evidence), None)
            if not candidate:
                raise HTTPException(409, "目标资料缺少可定位的原文片段，暂不进入人工审核")
            key = f"relation_review:{body.card_id}:{body.source_id}"
            row = session.get(Setting, key)
            value = {"card_id": body.card_id, "source_id": body.source_id,
                     "card_version_id": body.card_version_id, "source_version_id": body.source_version_id,
                     "status": body.status, "decision": body.decision,
                     "method": candidate["method"], "score": candidate["score"],
                     "reviewed_at": datetime.now(timezone.utc).isoformat()}
            if row:
                row.value = value
            else:
                session.add(Setting(name=key, value=value))
            return value
