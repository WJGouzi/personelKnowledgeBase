from sqlalchemy import select
from test_workflows import upload

from kb.models import Chunk, SectionCard, Setting


def test_candidate_relation_can_be_confirmed_rejected_and_traced(client):
    owner = upload(client, "操作规程.txt", "设备滤网定期检查。")
    target = upload(client, "维护记录.txt", "滤网检查记录与维护情况。")
    with client.kb_app.state.factory.begin() as session:
        left = session.scalar(select(Chunk).where(Chunk.source_id == owner["source_id"]))
        right = session.scalar(select(Chunk).where(Chunk.source_id == target["source_id"]))
        card = SectionCard(
            source_id=owner["source_id"], version_id=owner["version_id"], position=0,
            label="规程", boundary="heading", title="滤网检查", topics=["滤网"],
            content="定期检查。[1]", covered_ids=[left.id],
            evidence=[{"chunk_id": left.id, "source_id": owner["source_id"],
                       "version_id": owner["version_id"], "title": "操作规程.txt",
                       "version": 1, "location": left.location, "text": left.text}],
        )
        session.add(card)
        session.flush()
        session.add(Setting(name=f"section_relations:{owner['version_id']}", value={
            "relations": [{"card_id": card.id, "source_id": target["source_id"],
                           "version_id": target["version_id"], "score": 0.82,
                           "method": "semantic", "target_chunk_ids": [right.id]}]
        }))
        card_id = card.id
    result = client.get("/api/knowledge/relations").json()
    assert result["total"] == 1
    relation = result["items"][0]
    assert relation["review_status"] == "pending"
    assert relation["source_evidence"][0]["chunk_id"] == left.id
    assert relation["target_evidence"][0]["chunk_id"] == right.id

    payload = {"card_id": card_id, "source_id": target["source_id"],
               "card_version_id": owner["version_id"],
               "source_version_id": target["version_id"],
               "status": "accepted", "decision": "两侧原文均描述滤网检查"}
    accepted = client.patch("/api/knowledge/relations", json=payload)
    assert accepted.status_code == 200, accepted.text
    edge = next(edge for edge in client.get("/api/knowledge/graph").json()["edges"]
                if edge.get("card_id") == card_id and edge["to"] == target["source_id"])
    assert edge["review_status"] == "accepted"
    assert "人工确认" in edge["title"]

    payload.update(status="rejected", decision="重新核对后发现不属于同一条件")
    rejected = client.patch("/api/knowledge/relations", json=payload)
    assert rejected.status_code == 200, rejected.text
    assert not any(edge.get("card_id") == card_id and edge["to"] == target["source_id"]
                   for edge in client.get("/api/knowledge/graph").json()["edges"])
    assert client.get("/api/knowledge/relations").json()["items"][0]["review_status"] == "rejected"

    assert client.delete(f"/api/sources/{target['source_id']}").status_code == 200
    assert client.get("/api/knowledge/relations").json()["total"] == 0
    with client.kb_app.state.factory() as session:
        assert session.get(Setting, f"relation_review:{card_id}:{target['source_id']}") is None


def test_review_requires_matching_target_passage_and_filters_before_pagination(client):
    owner = upload(client, "操作规程.txt", "滤网 压差 超限时应停机。")
    legacy = upload(client, "旧规范.txt", "旧版设备规范。")
    target = upload(client, "维护记录.txt", "排水泵例行检查。")
    factory = client.kb_app.state.factory
    with factory.begin() as session:
        left = session.scalar(select(Chunk).where(Chunk.source_id == owner["source_id"]))
        unrelated = session.scalar(select(Chunk).where(Chunk.source_id == target["source_id"]))
        matching = Chunk(
            source_id=target["source_id"], version_id=target["version_id"],
            position=1, text="记录 滤网 压差 和测量时间。", location="第 2 段",
        )
        session.add(matching)
        session.flush()
        cards = []
        for source, chunk, covered in (
            (owner, left, [left.id]), (target, unrelated, [unrelated.id, matching.id]),
        ):
            card = SectionCard(
                source_id=source["source_id"], version_id=source["version_id"], position=0,
                label="维护", boundary="heading", title="滤网 压差", topics=["滤网", "压差"],
                content="维护记录。[1]", covered_ids=covered,
                evidence=[{"chunk_id": chunk.id, "source_id": chunk.source_id,
                           "version_id": chunk.version_id, "title": "原文",
                           "version": 1, "location": chunk.location, "text": chunk.text}],
            )
            session.add(card)
            cards.append(card)
        session.flush()
        card_id = cards[0].id
        matching_id = matching.id
        key = f"section_relations:{owner['version_id']}"
        session.add(Setting(name=key, value={"relations": [
            {"card_id": card_id, "source_id": source["source_id"],
             "version_id": source["version_id"], "score": score, "method": method, **details}
            for source, score, method, details in (
                (legacy, 0.99, "lexical", {}),
                (legacy, 0.98, "semantic", {"target_chunk_ids": [matching_id]}),
                (target, 0.9, "lexical", {"target_chunk_ids": [unrelated.id]}),
                (target, 0.8, "lexical", {"target_chunk_ids": [unrelated.id, matching_id]}),
            )
        ]}))

    result = client.get("/api/knowledge/relations?limit=1").json()
    assert result["total"] == 1
    assert [item["chunk_id"] for item in result["items"][0]["target_evidence"]] == [matching_id]
    graph = client.get("/api/knowledge/graph").json()
    candidates = [edge for edge in graph["edges"] if edge["kind"] == "section_candidate"]
    assert [(edge["from"], edge["to"], edge["target_chunk_ids"]) for edge in candidates] == [
        (card_id, target["source_id"], [matching_id]),
    ]
    accepted = client.patch("/api/knowledge/relations", json={
        "card_id": card_id,
        "source_id": target["source_id"],
        "card_version_id": owner["version_id"],
        "source_version_id": target["version_id"],
        "status": "accepted", "decision": "两侧原文均涉及滤网压差",
    })
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["score"] == 0.8
    blocked = client.patch("/api/knowledge/relations", json={
        "card_id": card_id, "source_id": legacy["source_id"],
        "card_version_id": owner["version_id"], "source_version_id": legacy["version_id"],
        "status": "accepted", "decision": "旧候选没有原文定位",
    })
    assert blocked.status_code == 409

    workflow = client.kb_app.state.workflow
    workflow.associate_sections(owner["source_id"], owner["version_id"], {"configured": set()})
    with factory() as session:
        generated = session.get(Setting, key).value["relations"]
        assert [row["target_chunk_ids"] for row in generated] == [[matching_id]]
