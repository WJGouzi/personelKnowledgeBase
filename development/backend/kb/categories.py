"""Classification is a processing boundary, not just a display filter."""

from pathlib import PurePosixPath

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from kb.database import bump_revision, invalidate_wiki, model_configuration_state, transaction
from kb.models import Category, SectionCard, Setting, Source, Wiki

UNCLASSIFIED = "unclassified"
UNCLASSIFIED_NAME = "未分类"


class CategoryBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    color: str = Field(default="#3c8568", pattern=r"^#[0-9a-fA-F]{6}$")
    enabled: bool = True
    rules: str = Field(default="", max_length=10000)
    directories: list[str] = Field(default_factory=list, max_length=20)
    revision: int | None = None


class CategoryMove(BaseModel):
    category_id: str
    source_ids: list[str] = Field(min_length=1, max_length=100)


def can_upload_to_category(category):
    return category.enabled and not (
        category.id == UNCLASSIFIED and category.name == UNCLASSIFIED_NAME
    )


def require_category(session, category_id, upload=False):
    row = session.get(Category, category_id) if category_id else None
    if not row:
        raise ValueError("请选择有效分类")
    if upload and not can_upload_to_category(row):
        raise ValueError("上传必须选择启用的分类，不能使用未分类")
    return row


def source_scope(session, source):
    return describe_source_scope(source, session.get(Category, source.category_id))


def describe_source_scope(source, category):
    return {
        "category_id": source.category_id,
        "category_name": category.name if category else "未分类",
        "scope_revision": source.scope_revision,
        "category_revision": category.rule_revision if category else 1,
    }


def rules_for(session, category_id):
    category = session.get(Category, category_id) if category_id else None
    return (
        f"\n知识分类：{category.name}。仅处理这个分类的资料。\n"
        f"分类整理重点（不覆盖原文验证和引用规则）：\n{category.rules}\n"
        if category else "\n本次为明确发起的跨分类汇总，保留各来源的分类。\n"
    )


def matching_category(session, relative):
    path = PurePosixPath(relative)
    matches = [
        category.id
        for category in session.scalars(select(Category).where(Category.enabled.is_(True)))
        if can_upload_to_category(category)
        and any(path.is_relative_to(PurePosixPath(d)) for d in [
            *category.directories, f"raw/files/{category.id}", f"raw/webpages/{category.id}"
        ])
    ]
    if len(matches) > 1:
        raise ValueError("NAS目录分类绑定有歧义")
    return matches[0] if matches else None


def install_categories(app, factory, wiki_files):
    with transaction(factory) as session:
        if not session.get(Category, UNCLASSIFIED):
            session.add(Category(id=UNCLASSIFIED, name=UNCLASSIFIED_NAME, enabled=False))

    def schedule_sources(session, category_id):
        for source in session.scalars(select(Source).where(Source.category_id == category_id)):
            invalidate_wiki(session, source.id)
            for name in (f"source_wiki:{source.id}",):
                row = session.get(Setting, name)
                if row:
                    session.delete(row)
        from kb.experience import schedule_missing
        return schedule_missing(
            session,
            list(session.scalars(select(Source.id).where(Source.category_id == category_id))),
            force=True,
        )

    @app.get("/api/categories")
    def categories():
        with factory() as session:
            state = session.get(Setting, "wiki_sync")
            return [
                {
                    **{c.name: getattr(row, c.name) for c in row.__table__.columns},
                    "sources": session.scalar(select(func.count()).select_from(Source).where(Source.category_id == row.id)),
                    "cards": session.scalar(select(func.count()).select_from(SectionCard).join(Source).where(Source.category_id == row.id, Source.current_version_id == SectionCard.version_id)),
                    "wiki": session.scalar(select(func.count()).select_from(Wiki).where(Wiki.category_id == row.id, Wiki.status != "archived")),
                    "sync_error": state.value.get("error", "") if state else "尚未同步",
                }
                for row in session.scalars(select(Category).order_by(Category.name))
            ]

    def update(session, row, body):
        name = body.name.strip()
        if not name or (name in {"全部分类"}):
            raise ValueError("分类名称为空或使用了系统保留名称")
        if name == UNCLASSIFIED_NAME and row.id != UNCLASSIFIED:
            raise ValueError("分类名称为空或使用了系统保留名称")
        if session.scalar(select(Category).where(Category.name == name, Category.id != row.id)):
            raise ValueError("分类名称已存在")
        paths = []
        for value in body.directories:
            path = PurePosixPath(value.strip().rstrip("/"))
            if not path.parts or path.parts[0] != "raw" or ".." in path.parts or path.is_absolute() or len(path.parts) < 2:
                raise ValueError("分类目录必须是 raw 内的相对目录，不能绑定整个 raw")
            normalized = str(path)
            if any(path.is_relative_to(PurePosixPath(p)) or PurePosixPath(p).is_relative_to(path) for p in paths):
                raise ValueError("分类目录绑定不能重叠")
            for other in session.scalars(select(Category).where(Category.id != row.id)):
                if any(path.is_relative_to(PurePosixPath(p)) or PurePosixPath(p).is_relative_to(path) for p in other.directories):
                    raise ValueError("此目录与其他分类绑定重叠")
            paths.append(normalized)
        row.name, row.description, row.color = name, body.description, body.color
        row.enabled, row.directories = body.enabled, paths
        row.rules = body.rules

    @app.post("/api/categories", status_code=201)
    def create(body: CategoryBody):
        with transaction(factory) as session:
            model_configuration_state(session)
            row = Category()
            update(session, row, body)
            session.add(row)
            session.flush()
            result = {"category_id": row.id}
        wiki_files.safe_sync()
        return result

    @app.put("/api/categories/{category_id}")
    def edit(category_id: str, body: CategoryBody):
        with transaction(factory) as session:
            model_configuration_state(session)
            row = require_category(session, category_id)
            if body.revision != row.revision:
                raise HTTPException(409, "分类已修改，请刷新后保存")
            changed = body.rules != row.rules
            update(session, row, body)
            row.revision += 1
            if changed:
                row.rule_revision += 1
            scheduled = schedule_sources(session, category_id) if changed else 0
            bump_revision(session)
        wiki_files.safe_sync()
        return {"scheduled": scheduled}

    @app.delete("/api/categories/{category_id}")
    def remove(category_id: str):
        with transaction(factory) as session:
            model_configuration_state(session)
            row = require_category(session, category_id)
            if category_id == UNCLASSIFIED:
                raise ValueError("系统未分类不能删除")
            if session.scalar(select(Source.id).where(Source.category_id == category_id).limit(1)) or session.scalar(select(Wiki.id).where(Wiki.category_id == category_id).limit(1)):
                raise HTTPException(409, "分类仍有资料或Wiki依赖，请先迁移，不能删除原件")
            session.delete(row)
        wiki_files.safe_sync()
        return {"deleted": True}

    @app.post("/api/categories/move")
    def move(body: CategoryMove):
        with transaction(factory) as session:
            model_configuration_state(session)
            require_category(session, body.category_id, upload=True)
            selected = list(session.scalars(select(Source).where(Source.id.in_(body.source_ids)).with_for_update()))
            if {s.id for s in selected} != set(body.source_ids):
                raise HTTPException(404, "部分资料不存在")
            moved = 0
            for source in selected:
                if source.category_id == body.category_id:
                    continue
                old_scope = source_scope(session, source)
                # Stamp legacy cards before moving, so they cannot serve stale category rules.
                for card in session.scalars(select(SectionCard).where(SectionCard.source_id == source.id)):
                    card.evidence = [{**old_scope, **e} for e in card.evidence]
                invalidate_wiki(session, source.id)
                for page in session.scalars(select(Wiki)):
                    policy = session.get(Setting, f"wiki_policy:{page.id}")
                    if policy and source.id in policy.value.get("source_ids", []):
                        policy.value = {
                            **policy.value,
                            "source_ids": [sid for sid in policy.value["source_ids"] if sid != source.id],
                            "card_ids": [cid for cid in policy.value.get("card_ids", []) if (card := session.get(SectionCard, cid)) and card.source_id != source.id],
                        }
                        if not page.manually_edited:
                            page.status = "stale" if policy.value["source_ids"] else "archived"
                source.category_id, source.scope_revision = body.category_id, source.scope_revision + 1
                for name in (f"source_wiki:{source.id}", f"source_wiki_progress:{source.current_version_id}", f"section_relations:{source.current_version_id}"):
                    row = session.get(Setting, name)
                    if row:
                        session.delete(row)
                moved += 1
            session.flush()
            from kb.experience import schedule_missing
            scheduled = schedule_missing(session, body.source_ids, force=True)
            bump_revision(session)
        wiki_files.safe_sync()
        return {"moved": moved, "scheduled": scheduled, "message": "分类已迁移，原件和向量未移动；受影响知识重新核验"}
