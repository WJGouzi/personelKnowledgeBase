import io
import json
from html.parser import HTMLParser
from pathlib import PurePosixPath
from zipfile import ZipFile

from test_workflows import upload

from kb.database import bump_revision
from kb.models import Wiki


def test_research_keywords_preserve_scopes_and_review_manual_findings(client, monkeypatch):
    source = upload(client, "巡检甲.txt", "北区滤网每周巡检一次，并记录外观。")
    upload(client, "巡检乙.txt", "南区滤网每月巡检一次，并核对护罩。")

    def forbidden(*args, **kwargs):
        raise AssertionError("这一研究流程应完全在本地检索")

    gateway = client.kb_app.state.gateway
    for action in ("embed", "rerank", "complete"):
        monkeypatch.setattr(gateway, action, forbidden)
    body = {"title": "巡检规则核对", "category_id": "test-category", "source_ids": [source["source_id"]],
            "questions": ["滤网", "每周巡检", "unique_nonexistent_topic_903"]}
    created = client.post("/api/research", json=body)
    assert created.status_code == 201, created.text
    project = created.json()
    path = f"/api/research/{project['id']}"
    run = client.post(f"{path}/runs", json={"revision": project["revision"]})
    assert run.status_code == 201, run.text
    row = run.json()
    assert [step["citations"] for step in row["steps"]] == [[1], [1], []]
    assert len(row["evidence"]) == 1 and row["evidence"][0]["version_id"] == source["version_id"]
    assert row["evidence"][0]["status"] == "current"
    report_path = f"{path}/runs/{row['id']}"
    assert client.put(f"{report_path}/findings", json={
        "revision": row["revision"], "findings": [{"text": "检查周期", "citations": [2]}],
    }).status_code == 400
    finding = {"text": "甲手册要求北区滤网每周检查。", "citations": [1]}
    saved = client.put(f"{report_path}/findings", json={"revision": row["revision"], "findings": [finding]}).json()
    assert saved["findings"] == [{**finding, "current": True}]
    assert client.put(f"{report_path}/findings", json={"revision": row["revision"], "findings": []}).status_code == 409
    updated = client.put(path, json={**body, "questions": ["滤网"], "revision": project["revision"]}).json()
    upload(client, "巡检甲.txt", "北区滤网每两周巡检一次，并记录外观。", source["source_id"])
    historical = client.get(report_path).json()
    assert len(historical["plan"]["questions"]) == 3 and "每周" in historical["evidence"][0]["text"]
    assert historical["evidence"][0]["status"] == "historical" and not historical["findings"][0]["current"]
    assert client.post(f"{path}/runs", json={"revision": project["revision"]}).status_code == 409
    latest = client.post(f"{path}/runs", json={"revision": updated["revision"]}).json()
    assert len(latest["steps"]) == 1 and "每两周" in latest["evidence"][0]["text"]
    assert len(client.get(f"{path}/runs").json()) == 2
    assert client.delete(f"/api/sources/{source['source_id']}").status_code == 200
    old = client.get(report_path).json()
    assert old["evidence"][0]["status"] == "missing" and "text" not in old["evidence"][0]
    assert not old["findings"][0]["current"]
    assert client.post(f"{path}/runs", json={"revision": updated["revision"]}).status_code == 409


def test_research_refuses_to_save_evidence_across_corpus_change(client, monkeypatch):
    upload(client, "测试资料.txt", "滤网需要巡检。")
    project = client.post("/api/research", json={"title": "研究", "questions": ["滤网"]}).json()
    app = client.kb_app
    original = app.state.retriever.search

    def search(*args, **kwargs):
        result = original(*args, **kwargs)
        with app.state.factory.begin() as session:
            bump_revision(session)
        return result

    monkeypatch.setattr(app.state.retriever, "search", search)
    path = f"/api/research/{project['id']}/runs"
    assert client.post(path, json={"revision": project["revision"]}).status_code == 409
    assert client.get(path).json() == []


class Markup(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.tags = []
        self.links = []
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.links.extend(value for key, value in attrs if key in {"href", "src"})


def test_offline_archive_has_only_local_links_and_the_cited_version(client):
    original = upload(client, "手册.txt", "滤网每周巡检。")
    evidence = client.post("/api/search", json={"query": "滤网", "mode": "keyword"}).json()["evidence"]
    with client.kb_app.state.factory.begin() as session:
        reader = Wiki(title="起点", content=(
            "# 巡检\n\n[[相关笔记|阅读下一篇]]，查看原文[1]。\n\n"
            "[[没有归档]]\n\n<script>alert(1)</script>\n\n"
            "![设备图](https://example.com/track.png) [说明](https://example.com)\n\n"
            "\x60[1]\x60"
        ), status="published", category_id="test-category", evidence=evidence)
        related = Wiki(title="相关笔记", content="关联原文[1]。", status="compiled",
                       category_id="test-category", evidence=evidence)
        hidden = Wiki(title="没有归档", content="archive-excluded-body", status="draft", category_id="test-category")
        session.add_all([reader, related, hidden])
        session.flush()
        note_ids = [reader.id, related.id]
    upload(client, "手册.txt", "滤网每两周巡检。", original["source_id"])
    # New versions mark existing source-based notes stale; the selection uses their latest revisions.
    catalog = client.get("/api/wiki/offline/catalog", params={"category_id": "test-category"}).json()
    assert catalog["total"] == 3
    selected = [{"id": item["id"], "revision": item["revision"]} for item in catalog["items"] if item["id"] in note_ids]
    response = client.post("/api/wiki/offline/export", json={"notes": selected})
    assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
    with ZipFile(io.BytesIO(response.content)) as archive:
        names = set(archive.namelist())
        manifest = json.loads(archive.read("manifest.json"))
        assert len(manifest["notes"]) == 2 and len(manifest["sources"]) == 1
        assert manifest["sources"][0]["version_id"] == original["version_id"]
        assert manifest["sources"][0]["chunk_count"] == 1
        assert all(not PurePosixPath(name).is_absolute() and ".." not in PurePosixPath(name).parts for name in names)
        title = next(note for note in manifest["notes"] if note["title"] == "起点")
        assert title["references"][0]["status"] == "historical"
        page = archive.read(title["path"]).decode()
        assert "阅读下一篇" in page and "归档中无此页" in page and "archive-excluded-body" not in page
        assert "<code>[1]</code>" in page and "<h1>巡检</h1>" in page
        parsed = Markup(page)
        assert "script" not in parsed.tags and "img" not in parsed.tags
        assert len(parsed.links) == 4 and all("://" not in href for href in parsed.links)
        excerpt = archive.read(manifest["sources"][0]["path"]).decode()
        assert "滤网每周巡检。" in excerpt and "滤网每两周巡检。" not in excerpt
        assert "历史引用" in excerpt
    with client.kb_app.state.factory.begin() as session:
        session.get(Wiki, note_ids[0]).revision += 1
    assert client.post("/api/wiki/offline/export", json={"notes": selected}).status_code == 409
    assert client.post("/api/wiki/offline/export", json={"notes": [selected[0], selected[0]]}).status_code == 422
