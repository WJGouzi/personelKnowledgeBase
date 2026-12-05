import re
from difflib import SequenceMatcher

from fastapi import HTTPException
from sqlalchemy import or_, select

from kb.database import EvidenceSnapshot
from kb.models import Chunk


def history_evidence(answer, context):
    """Keep citation numbers stable, even when unused retrieval hits are skipped."""
    numbered = list(enumerate(answer.evidence, 1))
    if context and context.details.get("answer_state") in {"verified", "local_sensitive"}:
        cited = {int(number) for number in re.findall(r"\[(\d+)\]", answer.content)}
        return [(number, item) for number, item in numbered if number in cited]
    return numbered


def citation_change(snapshot, item):
    source = snapshot.sources.get(item["source_id"])
    current = snapshot.versions.get(source.current_version_id) if source else None
    if not source or not source.available or not current or current.status != "ready":
        reason = "unavailable"
    elif current.id != item["version_id"]:
        reason = "new_version"
    elif item.get("category_id", source.category_id) != source.category_id:
        reason = "category_changed"
    elif not snapshot.verify([item]):
        reason = "needs_review"
    else:
        return None
    return {
        "reason": reason, "source_id": item["source_id"], "title": source.title if source else item["title"],
        "old_version_id": item["version_id"], "old_version": item["version"],
        "current_version_id": current.id if current and current.status == "ready" else None,
        "current_version": current.number if current and current.status == "ready" else None,
    }


def answer_history_status(snapshot, numbered):
    changes = {}
    for number, item in numbered:
        change = citation_change(snapshot, item)
        if change:
            key = (change["source_id"], change["old_version_id"], change["reason"])
            group = changes.setdefault(key, {**change, "citations": []})
            group["citations"].append(number)
    return {
        "updated_sources": bool(changes), "evidence_valid": bool(numbered) and not changes,
        "source_changes": list(changes.values()),
    }


def compare_citation(session, item):
    snapshot = EvidenceSnapshot(session, [[item]], include_current=True)
    change = citation_change(snapshot, item)
    if not change or change["reason"] != "new_version":
        raise HTTPException(409, "该引用当前没有可比较的新版本，请刷新问答历史")
    old = snapshot.chunks.get(item["chunk_id"])
    if old is None:
        raise HTTPException(404, "旧版原文片段已不可用")
    candidates = session.scalars(
        select(Chunk).where(
            Chunk.source_id == old.source_id, Chunk.version_id == change["current_version_id"],
            or_(Chunk.location == old.location, Chunk.position.between(old.position - 3, old.position + 3)),
        ).order_by(Chunk.position).limit(40)
    )

    def text_similarity(chunk):
        return SequenceMatcher(None, old.text[:1600], chunk.text[:1600], autojunk=False).ratio()

    scored = sorted(((text_similarity(chunk), chunk) for chunk in candidates),
                    key=lambda match: match[0], reverse=True)
    aligned = None
    if scored and scored[0][0] >= 0.65 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.08):
        aligned = scored[0][1]

    def excerpt(chunk):
        return {"chunk_id": chunk.id, "location": chunk.location, "text": chunk.text[:1800]}

    return {**change, "old": excerpt(old), "current": excerpt(aligned) if aligned else None}
