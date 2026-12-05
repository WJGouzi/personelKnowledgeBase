from fastapi import HTTPException, Query
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import aliased

from kb.experience import processing_status
from kb.models import Category, Job, Setting, Source, Version


def source_detail(session, source, record):
    versions = list(session.scalars(select(Version).where(Version.source_id == source.id)
                                    .order_by(Version.number.desc(), Version.id)))
    current = next((version for version in versions if version.id == source.current_version_id), None)
    processing = processing_status(session, source, current)
    return {"versions": [record(version) for version in versions], "processing": processing,
            "chunks": processing.get("sections", {}).get("total_chunks", 0)}


def catalog_query():
    latest, current, scanned = aliased(Version), aliased(Version), aliased(Version)
    latest_id = select(scanned.id).where(scanned.source_id == Source.id).order_by(
        scanned.number.desc(), scanned.id.desc(),
    ).correlate(Source).limit(1).scalar_subquery()
    state = case(
        (Source.active.is_(False), "offline"),
        (or_(Source.nas_missing.is_(True), Source.remote_missing.is_(True), latest.status == "failed"), "attention"),
        (or_(latest.status.in_(["queued", "processing", "running"]),
             select(Job.id).where(Job.target_id == current.id,
                                  Job.kind.in_(["embedding", "source_wiki"]),
                                  Job.status.in_(["queued", "running"])).exists()), "processing"),
        (or_(current.id.is_(None),
             select(Setting.name).where(
                 or_(Setting.name == ("embedding_error:" + current.id),
                     Setting.name == ("source_wiki_error:" + Source.id)),
                 Setting.value["version_id"].as_string() == current.id,
             ).exists()), "attention"),
        else_="ready",
    )
    return select(
        Source.id, Source.title, Source.kind, Source.current_version_id, Source.active,
        Source.nas_missing, Source.remote_missing, Source.category_id, Source.created_at, Source.reason,
        Source.scope_revision, Category.name.label("category_name"),
        Category.rule_revision.label("category_revision"),
        func.coalesce(current.status, latest.status, "empty").label("status"),
        func.coalesce(latest.created_at, Source.created_at).label("updated_at"),
        latest.status.label("latest_status"), state.label("catalog_state"),
        select(scanned.id).where(scanned.source_id == Source.id, scanned.status == "ready")
        .correlate(Source).exists().label("has_history"),
    ).select_from(Source).outerjoin(latest, latest.id == latest_id).outerjoin(
        current, current.id == Source.current_version_id,
    ).outerjoin(Category, Category.id == Source.category_id)


def install_source_catalog(app, factory, record):
    @app.get("/api/source-catalog")
    def source_catalog():
        catalog = catalog_query().subquery()
        with factory() as session:
            return [dict(item) for item in session.execute(select(catalog).order_by(
                catalog.c.updated_at.desc(), catalog.c.id.desc(),
            )).mappings()]

    @app.get("/api/sources/page")
    def source_page(q: str = Query("", max_length=255), category_id: str | None = None,
                    state: str = "all", page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)):
        catalog = catalog_query().subquery()
        filters = []
        if q.strip():
            filters.append(func.lower(catalog.c.title).contains(q.strip().lower(), autoescape=True))
        if category_id:
            filters.append(catalog.c.category_id == category_id)
        states = {"ready", "processing", "attention", "offline"}
        if state != "all" and state not in states:
            raise ValueError("请选择有效资料状态")
        with factory() as session:
            counts = dict(session.execute(
                select(catalog.c.catalog_state, func.count()).where(*filters).group_by(catalog.c.catalog_state)
            ).all())
            counts = {name: counts.get(name, 0) for name in sorted(states)}
            counts["all"] = sum(counts.values())
            if state != "all":
                filters.append(catalog.c.catalog_state == state)
            total = counts[state]
            page = min(page, max(1, (total + page_size - 1) // page_size))
            rows = session.execute(select(catalog).where(*filters).order_by(
                catalog.c.updated_at.desc(), catalog.c.id.desc(),
            ).offset((page - 1) * page_size).limit(page_size)).mappings()
            return {"items": [dict(item) for item in rows], "counts": counts,
                    "total": total, "page": page, "page_size": page_size}

    @app.get("/api/sources/{source_id}/details")
    def source_details(source_id: str):
        with factory() as session:
            source = session.get(Source, source_id)
            if not source:
                raise HTTPException(404, "来源不存在")
            return source_detail(session, source, record)
