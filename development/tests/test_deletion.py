from pathlib import Path

from sqlalchemy import select

from kb.models import Chunk, SectionCard, Source, Version
from test_workflows import upload


def test_delete_source_removes_derived_knowledge_and_managed_files(client):
    first = upload(client, "临时验证.md", "# 滤网维护\n定期检查滤网。")
    second = upload(client, "其他资料.md", "# 其他主题\n这是保留的资料。")
    source_id = first["source_id"]
    generated_source_page = client.kb_app.state.storage.root / f"wiki/sources/{source_id}.md"
    assert generated_source_page.exists()
    with client.kb_app.state.factory() as session:
        chunk = session.scalar(select(Chunk).where(Chunk.source_id == source_id))
        vector_id = chunk.id
        version = session.get(Version, first["version_id"])
        archive = Path(version.path)
    space = "a" * 64
    client.kb_app.state.workflow.index.index(space, [chunk], [[1.0, 0.0]])
    with client.kb_app.state.factory.begin() as session:
        session.get(Chunk, vector_id).embedding_space = space

    answer = client.post("/api/ask", json={"query": "滤网维护", "mode": "keyword"})
    assert answer.status_code == 200
    wiki = client.post("/api/wiki", json={
        "title": "人工维护笔记", "content": "需要定期检查。[1]", "generate": False,
        "source_ids": [source_id], "category_id": "test-category",
    })
    assert wiki.status_code == 201
    assert archive.exists()

    deleted = client.delete(f"/api/sources/{source_id}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["removed_answers"] == 1
    assert deleted.json()["cleanup_errors"] == []
    assert not archive.exists()
    assert not generated_source_page.exists()
    assert not client.kb_app.state.workflow.index.vectors(space, [vector_id])
    assert client.get(f"/api/sources/{source_id}/content").status_code == 404
    assert client.get("/api/answers").json() == []
    assert {row["id"] for row in client.get("/api/sources").json()} == {second["source_id"]}
    assert client.post("/api/search", json={"query": "滤网维护", "mode": "keyword"}).json()["evidence"] == []
    assert client.post("/api/search", json={"query": "滤网维护", "mode": "keyword", "historical": True}).json()["evidence"] == []
    graph = client.get("/api/knowledge/graph").json()
    assert all(node["id"] != source_id for node in graph["nodes"])
    assert all(edge["from"] != source_id and edge["to"] != source_id for edge in graph["edges"])
    retained = client.get(f"/api/wiki/{wiki.json()['wiki_id']}").json()
    assert retained["status"] == "stale"
    assert retained["evidence"] == []
    with client.kb_app.state.factory() as session:
        assert session.get(Source, source_id) is None
        assert not list(session.scalars(select(Version).where(Version.source_id == source_id)))
        assert not list(session.scalars(select(Chunk).where(Chunk.source_id == source_id)))
        assert not list(session.scalars(select(SectionCard).where(SectionCard.source_id == source_id)))


def test_delete_source_rejects_running_work(client):
    source = upload(client, "任务中的资料.txt", "需要保留")
    from kb.models import Job
    with client.kb_app.state.factory.begin() as session:
        session.add(Job(kind="source_wiki", target_id=source["version_id"], status="running"))
    result = client.delete(f"/api/sources/{source['source_id']}")
    assert result.status_code == 409
    assert client.get(f"/api/sources/{source['source_id']}/content").status_code == 200


def test_failed_vector_cleanup_is_persisted_and_retryable(client, monkeypatch):
    source = upload(client, "待清理向量.txt", "滤网维护需要检查。")
    source_id = source["source_id"]
    with client.kb_app.state.factory() as session:
        chunk = session.scalar(select(Chunk).where(Chunk.source_id == source_id))
        vector_id = chunk.id
    space = "b" * 64
    index = client.kb_app.state.workflow.index
    index.index(space, [chunk], [[1.0, 0.0]])
    with client.kb_app.state.factory.begin() as session:
        session.get(Chunk, vector_id).embedding_space = space
    original_delete = index.delete
    monkeypatch.setattr(index, "delete", lambda *_: (_ for _ in ()).throw(RuntimeError("temporarily unavailable")))
    removed = client.delete(f"/api/sources/{source_id}")
    assert removed.status_code == 200, removed.text
    assert removed.json()["pending"] is True
    assert removed.json()["cleanup_errors"] == ["向量清理失败：RuntimeError"]
    assert client.get(f"/api/sources/{source_id}/content").status_code == 404
    assert index.vectors(space, [vector_id])
    pending = client.get("/api/cleanup").json()
    assert pending[0]["source_id"] == source_id
    assert pending[0]["attempts"] == 1
    monkeypatch.setattr(index, "delete", original_delete)
    retry = client.post("/api/cleanup/retry")
    assert retry.status_code == 200, retry.text
    assert retry.json()[0]["pending"] is False
    assert client.get("/api/cleanup").json() == []
    assert not index.vectors(space, [vector_id])


def test_failed_wiki_file_cleanup_retries_after_nas_recovers(client, monkeypatch):
    source = upload(client, "需同步页面.txt", "检查滤网。")
    source_id = source["source_id"]
    wiki_files = client.kb_app.state.wiki_files
    original_sync = wiki_files.sync
    monkeypatch.setattr(wiki_files, "sync", lambda: (_ for _ in ()).throw(OSError("NAS temporarily offline")))
    removed = client.delete(f"/api/sources/{source_id}")
    assert removed.status_code == 200, removed.text
    assert removed.json()["pending"] is True
    assert any("Wiki 文件同步失败" in error for error in removed.json()["cleanup_errors"])
    assert client.get("/api/cleanup").json()[0]["source_id"] == source_id
    monkeypatch.setattr(wiki_files, "sync", original_sync)
    retried = client.post("/api/cleanup/retry")
    assert retried.status_code == 200, retried.text
    assert retried.json()[0]["pending"] is False
    assert client.get("/api/cleanup").json() == []
    assert not (client.kb_app.state.storage.root / f"wiki/sources/{source_id}.md").exists()


def test_delete_registered_raw_file_preserves_user_file_and_prevents_auto_reimport(client):
    root = client.kb_app.state.storage.root
    raw = root / "raw" / "manual.md"
    raw.parent.mkdir()
    raw.write_text("# 临时手写资料\n需要核查。", encoding="utf-8")
    registered = client.post("/api/sources/register", json={
        "path": "raw/manual.md", "category_id": "test-category",
    })
    assert registered.status_code == 201, registered.text
    assert client.kb_app.state.workflow.run_one()
    source_id = registered.json()["source_id"]
    assert client.delete(f"/api/sources/{source_id}").status_code == 200
    assert raw.read_text(encoding="utf-8").startswith("# 临时手写资料")
    client.post("/api/nas/initialize")
    scan = client.post("/api/nas/scan")
    assert scan.status_code == 200
    assert next(entry for entry in scan.json()["entries"] if entry["path"] == "raw/manual.md")["status"] == "ignored"
    assert client.get("/api/sources").json() == []


def test_missing_raw_file_cleans_all_derived_knowledge_after_three_scans(client):
    root = client.kb_app.state.storage.root
    raw = root / "raw" / "disappearing.md"
    raw.parent.mkdir()
    raw.write_text("# 临时流程\n删除后不可再搜索到。", encoding="utf-8")
    registered = client.post("/api/sources/register", json={
        "path": "raw/disappearing.md", "category_id": "test-category",
    })
    assert registered.status_code == 201, registered.text
    assert client.kb_app.state.workflow.run_one()
    source_id = registered.json()["source_id"]
    assert client.post("/api/search", json={"query": "删除后不可再搜索到", "mode": "keyword"}).json()["evidence"]
    client.post("/api/nas/initialize")
    raw.unlink()
    for _ in (1, 2):
        result = client.post("/api/nas/scan")
        assert result.status_code == 200, result.text
        assert client.get(f"/api/sources/{source_id}/content").status_code == 200
    result = client.post("/api/nas/scan")
    assert result.status_code == 200, result.text
    print("SCAN3", result.json(), client.kb_app.state.nas_manager.state())
    assert client.get(f"/api/sources/{source_id}/content").status_code == 404
    assert client.post("/api/search", json={"query": "删除后不可再搜索到", "mode": "keyword"}).json()["evidence"] == []
    assert client.post("/api/search", json={"query": "删除后不可再搜索到", "mode": "keyword", "historical": True}).json()["evidence"] == []
    assert not (root / ".knowledgebase" / source_id).exists()
    assert not any(item["path"] == "raw/disappearing.md" for item in client.get("/api/nas/scan").json()["entries"])
