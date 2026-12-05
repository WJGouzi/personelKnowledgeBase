from kb.models import Setting
from kb.wiki_files import CONTENT_BEGIN, CONTENT_END, digest


def test_nas_wiki_body_edit_requires_review_and_imports_as_draft(client):
    created = client.post("/api/wiki", json={
        "title": "检修笔记", "content": "原始正文。", "generate": False,
        "category_id": "test-category",
    })
    assert created.status_code == 201, created.text
    wiki_id = created.json()["wiki_id"]
    path = client.kb_app.state.storage.root / f"wiki/topics/{wiki_id}.md"
    original = path.read_text(encoding="utf-8")
    assert CONTENT_BEGIN in original and CONTENT_END in original
    path.write_text(original.replace("原始正文。", "NAS 中修改后的正文。"), encoding="utf-8")
    pending = client.post("/api/wiki/file-imports/scan")
    assert pending.status_code == 200, pending.text
    item = next(row for row in pending.json() if row["wiki_id"] == wiki_id)
    assert item["status"] == "pending"
    assert item["content"] == "NAS 中修改后的正文。"
    assert client.get(f"/api/wiki/{wiki_id}").json()["content"] == "原始正文。"
    applied = client.post(f"/api/wiki/file-imports/{wiki_id}/decide", json={
        "sha256": item["disk_sha256"], "revision": item["revision"], "status": "accepted",
    })
    assert applied.status_code == 200, applied.text
    wiki = client.get(f"/api/wiki/{wiki_id}").json()
    assert wiki["content"] == "NAS 中修改后的正文。"
    assert wiki["status"] == "draft"
    assert wiki["manually_edited"] is True
    assert wiki["revision"] == 2
    assert wiki["history"][-1]["nas_import"]["content"] == wiki["content"]
    assert "修订：2" in path.read_text(encoding="utf-8")
    assert client.get("/api/wiki/file-imports").json() == []


def test_wiki_file_import_rejects_metadata_edits_and_changed_files(client):
    created = client.post("/api/wiki", json={
        "title": "巡检笔记", "content": "检查设备。", "generate": False,
        "category_id": "test-category",
    })
    wiki_id = created.json()["wiki_id"]
    path = client.kb_app.state.storage.root / f"wiki/topics/{wiki_id}.md"
    path.write_text(path.read_text(encoding="utf-8").replace("修订：1", "修订：999"), encoding="utf-8")
    item = next(row for row in client.post("/api/wiki/file-imports/scan").json() if row["wiki_id"] == wiki_id)
    assert item["status"] == "blocked"
    assert client.post(f"/api/wiki/file-imports/{wiki_id}/decide", json={
        "sha256": item["disk_sha256"], "revision": item["revision"], "status": "accepted",
    }).status_code == 409
    assert client.get(f"/api/wiki/{wiki_id}").json()["content"] == "检查设备。"


def test_wiki_file_import_requires_unchanged_disk_hash_and_can_be_ignored(client):
    created = client.post("/api/wiki", json={
        "title": "维护草稿", "content": "旧内容。", "generate": False,
        "category_id": "test-category",
    })
    wiki_id = created.json()["wiki_id"]
    path = client.kb_app.state.storage.root / f"wiki/topics/{wiki_id}.md"
    path.write_text(path.read_text(encoding="utf-8").replace("旧内容。", "第一次修改。"), encoding="utf-8")
    first = next(row for row in client.post("/api/wiki/file-imports/scan").json() if row["wiki_id"] == wiki_id)
    path.write_text(path.read_text(encoding="utf-8").replace("第一次修改。", "第二次修改。"), encoding="utf-8")
    stale = client.post(f"/api/wiki/file-imports/{wiki_id}/decide", json={
        "sha256": first["disk_sha256"], "revision": first["revision"], "status": "accepted",
    })
    assert stale.status_code == 409
    second = next(row for row in client.post("/api/wiki/file-imports/scan").json() if row["wiki_id"] == wiki_id)
    assert second["disk_sha256"] != first["disk_sha256"]
    ignored = client.post(f"/api/wiki/file-imports/{wiki_id}/decide", json={
        "sha256": second["disk_sha256"], "revision": second["revision"], "status": "rejected",
    })
    assert ignored.status_code == 200
    assert next(row for row in client.post("/api/wiki/file-imports/scan").json()
                if row["wiki_id"] == wiki_id)["status"] == "rejected"
    assert client.get(f"/api/wiki/{wiki_id}").json()["content"] == "旧内容。"


def test_nas_wiki_review_drops_a_legacy_item_when_both_bodies_match(client):
    wiki_id = client.post("/api/wiki", json={
        "title": "已同步笔记", "content": "相同正文。", "generate": False,
        "category_id": "test-category",
    }).json()["wiki_id"]
    relative = f"wiki/topics/{wiki_id}.md"
    path = client.kb_app.state.storage.root / relative
    original = path.read_text(encoding="utf-8")
    key = f"wiki_file_import:{wiki_id}"
    with client.kb_app.state.factory.begin() as session:
        session.add(Setting(name=key, value={
            "wiki_id": wiki_id, "path": relative, "disk_sha256": digest(original),
            "status": "pending", "revision": 1, "content": "相同正文。",
        }))
    assert client.get("/api/wiki/file-imports").json() == []
    assert client.post(f"/api/wiki/file-imports/{wiki_id}/decide", json={
        "sha256": digest(original), "revision": 1, "status": "accepted",
    }).status_code == 409
    assert client.post("/api/wiki/file-imports/scan").json() == []
    with client.kb_app.state.factory() as session:
        assert session.get(Setting, key) is None
    assert path.read_text(encoding="utf-8") == original
