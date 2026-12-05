import ipaddress
import json
import socket

import httpx
import pytest
from test_workflows import grounded_reply, model_setup, upload

from kb.config import Settings
from kb.external_sync import read_feishu
from kb.models import Source, Version
from kb.parsing import WebpageUnavailable, public_address


def test_source_page_filters_and_loads_versions_only_in_details(client):
    with client.kb_app.state.factory.begin() as session:
        for index in range(23):
            source_id = f"source-{index:02}"
            source = Source(id=source_id, title=f"手册_{index:02}", category_id="test-category",
                            active=index != 0, nas_missing=index == 1)
            session.add(source)
            version = Version(id=f"version-{index:02}", source_id=source_id, number=1, checksum=str(index),
                              status="processing" if index == 2 else "ready", path="test.txt")
            session.add(version)
            source.current_version_id = version.id if index != 2 else None
    first = client.get("/api/sources/page", params={"page_size": 10}).json()
    second = client.get("/api/sources/page", params={"page_size": 10, "page": 2}).json()
    assert first["counts"] == {"all": 23, "ready": 20, "processing": 1, "attention": 1, "offline": 1}
    assert len(first["items"]) == len(second["items"]) == 10
    assert not {item["id"] for item in first["items"]} & {item["id"] for item in second["items"]}
    assert "versions" not in first["items"][0]
    assert client.get("/api/sources/page", params={"q": "%"}).json()["total"] == 0
    assert client.get("/api/sources/page", params={"q": "手册_01", "state": "attention"}).json()["total"] == 1
    detail = client.get("/api/sources/source-01/details").json()
    assert detail["versions"][0]["id"] == "version-01"


def test_mixed_pdf_reports_ocr_unreadable_and_blank_pages(client, monkeypatch):
    class Page:
        def __init__(self, text, kind="image"):
            self.text, self.kind = text, kind

        def extract_text(self):
            return self.text

        def get_contents(self):
            return None if self.kind == "blank" else b"content"

    class Reader:
        outline = []
        pages = [Page("原生检查要求"), Page(""), Page("", "blank"), Page("")]

    monkeypatch.setattr("kb.parsing.PdfReader", lambda path: Reader())

    def recognize(_path, pages):
        assert pages == [2, 4]
        return {2: "扫描页压差上限 25 帕"}, ""

    monkeypatch.setattr("kb.parsing.recognize_pdf_pages", recognize)
    response = client.post("/api/sources/upload", files={"file": ("mixed.pdf", b"test")}, data={"category_id": "test-category"})
    assert response.status_code == 201, response.text
    assert client.kb_app.state.workflow.run_one()
    source_id = response.json()["source_id"]
    source = client.get(f"/api/sources/{source_id}/content").json()
    assert [row["status"] for row in source["version"]["parse_report"]["pdf_pages"]] == ["native", "ocr", "blank", "unreadable"]
    assert [chunk["location"] for chunk in source["chunks"]] == ["第 1 页", "第 2 页"]
    recalled = client.post("/api/search", json={"query": "压差上限", "mode": "keyword"}).json()["evidence"]
    assert recalled[0]["location"] == "第 2 页"


def test_wiki_compilation_manifest_broken_links_and_activity(client):
    source = upload(client, "手册.txt", "滤网维护：定期检查。")
    model_id = model_setup(client, "wiki")
    client.kb_app.state.gateway.transport = httpx.MockTransport(lambda request: httpx.Response(
        200, json={"choices": [{"message": {"content": "定期检查滤网。[1]"}}]},
    ))
    created = client.post("/api/wiki", json={"title": "滤网维护", "category_id": "test-category",
                                             "source_ids": [source["source_id"]], "tags": [" 过滤 ", "过滤"]}).json()
    ident = created["wiki_id"]
    assert client.kb_app.state.workflow.run_one()
    compiled = client.get(f"/api/wiki/{ident}/compilations").json()[0]["manifest"]
    assert compiled["model_ids"] == [model_id] and len(compiled["rules_sha256"]) == 64
    assert compiled["inputs"][0]["version_id"] == source["version_id"]
    detail = client.get(f"/api/wiki/{ident}").json()
    assert detail["tags"] == ["过滤"]
    assert client.put(f"/api/wiki/{ident}/activity?favorite=true&opened=true").is_success
    assert client.get("/api/wiki/activity").json()[0]["favorite"]
    updated = client.patch(f"/api/wiki/{ident}", json={"content": "参见 [[不存在的笔记]]。", "revision": detail["revision"]})
    assert updated.is_success, updated.text
    assert client.get(f"/api/wiki/{ident}/links").json()["links"] == [{"target": "不存在的笔记", "reason": "missing"}]
    manifest = json.loads((client.kb_app.state.storage.root / "wiki/compilation-manifest.json").read_text())
    assert manifest["pages"][0]["last_compilation"]["inputs"][0]["version_id"] == source["version_id"]


def test_graph_exposes_replaced_source_versions_on_request(client):
    original = upload(client, "摘要.txt", "冷却风机第一版")
    updated = upload(client, "摘要.txt", "冷却风机新版", source_id=original["source_id"])
    assert not any(edge["kind"] == "version_replacement" for edge in client.get("/api/knowledge/graph").json()["edges"])
    graph = client.get("/api/knowledge/graph?include_versions=true").json()
    edge = next(edge for edge in graph["edges"] if edge["kind"] == "version_replacement")
    assert edge["from"] == original["version_id"] and edge["to"] == updated["version_id"]
    assert edge["relation_status"] == "historical" and len(edge["evidence_refs"]) == 2
    assert len({edge["id"] for edge in graph["edges"]}) == len(graph["edges"])


def test_external_sync_reuses_source_preserves_history_and_respects_pause(client, monkeypatch):
    content = [b"<article>Alpha filter inspection current value is 32.</article>"]

    def fetch(url, provider, settings):
        if content[0] is None:
            raise WebpageUnavailable("远端明确撤回")
        return content[0], "page.html", "remote-stable", url

    monkeypatch.setattr("kb.external_sync.fetch_external", fetch)
    response = client.post("/api/external-sources", json={
        "url": "https://example.test/manual#intro", "category_id": "test-category", "enabled": True,
    })
    assert response.status_code == 201, response.text
    external = response.json()["id"]
    assert client.post("/api/external-sources", json={"url": "https://example.test/manual", "category_id": "test-category"}).status_code == 409
    worker = client.kb_app.state.workflow
    worker.external_sync.schedule()
    assert client.patch(f"/api/external-sources/{external}", json={"enabled": False, "interval_minutes": 60}).is_success
    assert not worker.run_one()

    def sync():
        a = client.post(f"/api/external-sources/{external}/sync")
        b = client.post(f"/api/external-sources/{external}/sync")
        assert a.status_code == 202 and b.json()["id"] == a.json()["id"]
        assert worker.run_one()

    sync()
    assert worker.run_one()
    source = client.get("/api/external-sources").json()["items"][0]["source_id"]
    sync()
    assert not worker.run_one()
    content[0] = b"<article>Alpha filter inspection revised value is 51.</article>"
    sync()
    assert worker.run_one()
    version = client.get(f"/api/sources/{source}/content").json()["version"]["id"]
    content[0] = None
    sync()
    assert client.get("/api/source-catalog").json()[0]["remote_missing"]
    assert client.get(f"/api/versions/{version}/file").status_code == 200
    assert not client.post("/api/search", json={"query": "Alpha filter", "mode": "keyword"}).json()["evidence"]
    content[0] = b"<article>Alpha filter inspection revised value is 51.</article>"
    sync()
    assert client.get("/api/source-catalog").json()[0]["current_version_id"] == version
    assert not client.get("/api/source-catalog").json()[0]["remote_missing"]
    outcomes = [event["status"] for event in client.get(f"/api/external-sources/{external}/events").json()]
    assert outcomes == ["unchanged", "missing", "updated", "unchanged", "added"]


def test_feishu_wiki_follows_authorized_docx_node_and_fetches_plain_text(monkeypatch):
    paths = []

    def handle(request):
        paths.append(request.url.path)
        assert request.url.host == "open.feishu.cn"
        if request.url.path.endswith("/internal"):
            assert request.method == "POST" and json.loads(request.content)["app_secret"] == "test-secret"
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "test-token"})
        assert request.headers["authorization"] == "Bearer test-token"
        if request.url.path.endswith("/get_node"):
            assert request.url.params["token"] == "wikiMock"
            return httpx.Response(200, json={"code": 0, "data": {"node": {"obj_token": "DocMock", "obj_type": "docx"}}})
        return httpx.Response(200, json={"code": 0, "data": {"content": "模拟飞书正文"}})

    original = httpx.Client
    monkeypatch.setattr("kb.external_sync.httpx.Client", lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs))
    body, filename, remote_id, _ = read_feishu("https://team.feishu.cn/wiki/wikiMock",
        Settings(_env_file=None, feishu_app_id="test-app", feishu_app_secret="test-secret"))
    assert body.decode() == "模拟飞书正文" and filename == "feishu.txt" and remote_id == "DocMock"
    assert paths[-1] == "/open-apis/docx/v1/documents/DocMock/raw_content"


def test_online_evaluation_checks_answer_citations_and_facts_without_saving_chat(client):
    source = upload(client, "巡检.txt", "北区风机每十四天巡检一次。")
    model_setup(client, "chat")
    client.kb_app.state.gateway.transport = httpx.MockTransport(
        lambda request: grounded_reply(request, answer="北区风机每十四天巡检一次。[1]"),
    )
    case = client.post("/api/evaluation/cases", json={"query": "北区风机巡检周期", "category_id": "test-category",
        "targets": [{"source_id": source["source_id"], "version_id": source["version_id"]}],
        "expected_facts": ["十四天"],
    }).json()
    assert client.post("/api/evaluation/runs", json={"allow_online": True}).status_code == 400
    response = client.post("/api/evaluation/runs", json={"allow_online": True, "case_ids": [case["id"]]})
    assert response.status_code == 201, response.text
    report = response.json()
    assert report["mode"] == "online" and report["passed"] == 1
    assert report["results"][0]["facts"] == [{"text": "十四天", "matched": True}]
    assert report["results"][0]["cited_ranks"] == [1]
    assert client.get("/api/answers").json() == []
    assert client.post("/api/evaluation/runs", json={"replay_id": report["id"]}).status_code == 400


@pytest.mark.parametrize("local_dns,public_dns,expected", [
    ("198.18.0.7", "93.184.215.14", "93.184.215.14"),
    ("198.18.0.7", "192.168.20.4", None),
    ("127.0.0.1", "93.184.215.14", None),
])
def test_web_dns_fallback_pins_only_verified_public_addresses(monkeypatch, local_dns, public_dns, expected):
    monkeypatch.setattr("kb.parsing.socket.getaddrinfo", lambda *args, **kw: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (local_dns, 443)),
    ])
    queries = []

    def resolve(host):
        queries.append(host)
        return [ipaddress.ip_address(public_dns)]

    monkeypatch.setattr("kb.parsing.public_dns_addresses", resolve)
    if expected:
        assert public_address("example.com", 443) == expected
    else:
        with pytest.raises(ValueError, match="保留地址"):
            public_address("example.com", 443)
    assert queries == (["example.com"] if local_dns.startswith("198.18.") else [])
