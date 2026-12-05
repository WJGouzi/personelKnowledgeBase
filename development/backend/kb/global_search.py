from typing import Literal

from fastapi import Query
from sqlalchemy import String, case, cast, func, or_, select

from kb.models import Answer, Category, Chunk, Source, Version, Wiki

SearchKind = Literal["all", "files", "chunks", "notes", "answers"]


def snippet(text, term, width=178):
    start = text.casefold().find(term.casefold())
    offset = max(0, start - 42)
    return ("…" if offset else "") + text[offset:offset + width] + ("…" if len(text) > offset + width else "")


def install_global_search(app, factory):
    @app.get("/api/global-search")
    def global_search(q: str = Query(min_length=1, max_length=120), kind: SearchKind = "all"):
        term = q.strip()
        if not term:
            return {}
        result = {}
        limit = 8 if kind == "all" else 30
        with factory() as session:
            if kind in ("all", "files"):
                rows = session.execute(
                    select(Source.id, Source.title, Source.current_version_id, Category.name, Source.available)
                    .outerjoin(Category, Category.id == Source.category_id)
                    .where(Source.title.icontains(term, autoescape=True))
                    .order_by(func.lower(Source.title) != term.lower(), func.lower(Source.title), Source.id)
                    .limit(limit)
                )
                result["files"] = [
                    {"id": source, "title": title, "version_id": version, "detail": category or "未分类",
                     "unavailable": not available}
                    for source, title, version, category, available in rows
                ]
            if kind in ("all", "chunks"):
                rows = session.execute(
                    select(Chunk.id, Chunk.source_id, Chunk.version_id, Source.title, Chunk.location, Chunk.text)
                    .join(Source, Source.id == Chunk.source_id)
                    .join(Version, Version.id == Chunk.version_id)
                    .where(Source.available, Source.current_version_id == Chunk.version_id,
                           Version.status == "ready", Chunk.text.icontains(term, autoescape=True))
                    .order_by(func.lower(Source.title), Source.id, Chunk.position, Chunk.id)
                    .limit(limit)
                )
                result["chunks"] = [
                    {"id": chunk, "source_id": source, "version_id": version, "title": title, "detail": location,
                     "snippet": snippet(text, term)}
                    for chunk, source, version, title, location, text in rows
                ]
            if kind in ("all", "notes"):
                title_match = Wiki.title.icontains(term, autoescape=True)
                rows = session.execute(
                    select(Wiki.id, Wiki.title, Wiki.content, Wiki.tags, Category.name)
                    .outerjoin(Category, Category.id == Wiki.category_id)
                    .where(Wiki.status != "archived", or_(title_match, Wiki.content.icontains(term, autoescape=True),
                                                         cast(Wiki.tags, String).icontains(term, autoescape=True)))
                    .order_by(case((title_match, 0), else_=1), Wiki.updated_at.desc(), Wiki.id)
                    .limit(limit)
                )
                result["notes"] = [
                    {"id": note, "title": title, "detail": category or "未分类",
                     "snippet": snippet(text, term) if term.casefold() in text.casefold() else "、".join(tags[:6])}
                    for note, title, text, tags, category in rows
                ]
            if kind in ("all", "answers"):
                rows = session.execute(
                    select(Answer.id, Answer.question, Answer.created_at)
                    .where(Answer.question.icontains(term, autoescape=True))
                    .order_by(Answer.created_at.desc(), Answer.id)
                    .limit(limit)
                )
                result["answers"] = [
                    {"id": answer, "title": question, "created_at": created} for answer, question, created in rows
                ]
        return result
