import hashlib

from fastapi import HTTPException
from sqlalchemy import select

from kb.database import EvidenceSnapshot, transaction
from kb.models import Version, Wiki, WikiActivity, WikiCompilation, now
from kb.wiki_links import inspect_links


def normalize_tags(tags):
    normalized = {}
    for tag in tags:
        value = tag.strip()
        if len(value) > 40:
            raise ValueError("单个笔记标签最多 40 个字符")
        if value:
            normalized.setdefault(value.casefold(), value)
    return list(normalized.values())


def note_quality(session, pages):
    links, broken = inspect_links(pages)
    active = [page for page in pages if page.status != "archived"]
    evidence = EvidenceSnapshot(session, [page.evidence for page in active])
    issues = {}
    for page_id, target, reason in broken:
        issues.setdefault(page_id, {"links": [], "invalid_evidence": []})["links"].append({"target": target, "reason": reason})
    for page in active:
        invalid = [item["chunk_id"] for item in page.evidence if not evidence.verify([item], page.category_id)]
        if invalid:
            issues.setdefault(page.id, {"links": [], "invalid_evidence": []})["invalid_evidence"] = invalid
    return links, issues


def compilation_record(session, wiki, job_id, execution, rules, evidence, content, result, model_ids, cards=()):
    inputs = []
    for source_id, version_id in dict.fromkeys((item["source_id"], item["version_id"]) for item in evidence):
        version = session.get(Version, version_id)
        inputs.append({"source_id": source_id, "version_id": version_id, "version": version.number,
                       "sha256": version.checksum})
    session.add(WikiCompilation(wiki_id=wiki.id, job_id=job_id, manifest={
        "result": result, "wiki_revision": wiki.revision, "inputs": inputs, "card_ids": list(cards),
        "rules_sha256": hashlib.sha256(rules.encode()).hexdigest(),
        "content_sha256": hashlib.sha256(content.encode()).hexdigest(),
        "configuration_revision": execution["revision"],
        "model_ids": list(dict.fromkeys(model_id for model_id in model_ids if model_id)),
        "evidence_count": len(evidence),
    }))


def export_manifest(session, pages):
    links, issues = note_quality(session, pages)
    outgoing = {}
    for owner, target in links:
        outgoing.setdefault(owner, []).append(target)
    latest = {}
    for row in session.scalars(select(WikiCompilation).order_by(WikiCompilation.created_at.desc(), WikiCompilation.id)):
        if row.wiki_id not in latest:
            latest[row.wiki_id] = {"id": row.id, "created_at": row.created_at.isoformat(), **row.manifest}
    return {"schema_version": 1, "pages": [
        {"id": page.id, "title": page.title, "category_id": page.category_id, "tags": page.tags,
         "revision": page.revision, "status": page.status, "path": f"wiki/topics/{page.id}.md",
         "sources": sorted({(item["source_id"], item["version_id"]) for item in page.evidence}),
         "outgoing": outgoing.get(page.id, []), "diagnostics": issues.get(page.id, {}),
         "last_compilation": latest.get(page.id)}
        for page in sorted(pages, key=lambda row: row.id) if page.status != "archived"
    ]}


def install_wiki_tools(app, factory, record):
    @app.get("/api/wiki/activity")
    def activity_list():
        with factory() as session:
            return [record(row) for row in session.scalars(select(WikiActivity).join(Wiki)
                                                           .where(Wiki.status != "archived"))]

    @app.put("/api/wiki/{wiki_id}/activity")
    def update_activity(wiki_id: str, favorite: bool | None = None, opened: bool = False):
        with transaction(factory) as session:
            page = session.scalar(select(Wiki).where(Wiki.id == wiki_id).with_for_update())
            if not page or page.status == "archived":
                raise HTTPException(404, "主题不存在")
            row = session.get(WikiActivity, wiki_id)
            if not row:
                row = WikiActivity(wiki_id=wiki_id, favorite=False)
                session.add(row)
            if favorite is not None:
                row.favorite = favorite
            if opened:
                row.last_opened = now()
            session.flush()
            return record(row)

    @app.get("/api/wiki/{wiki_id}/compilations")
    def compilations(wiki_id: str):
        with factory() as session:
            if not session.get(Wiki, wiki_id):
                raise HTTPException(404, "主题不存在")
            return [record(row) for row in session.scalars(
                select(WikiCompilation).where(WikiCompilation.wiki_id == wiki_id)
                .order_by(WikiCompilation.created_at.desc(), WikiCompilation.id.desc()).limit(50)
            )]
