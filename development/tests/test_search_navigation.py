import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
from test_workflows import grounded_reply, model_setup, upload

from kb.models import Chunk, Version, Wiki


def test_followup_uses_current_source_in_same_conversation_and_scope(client):
    first = upload(client, "Europa manual.txt", "Inspect the Europa pump every 14 days.")
    upload(client, "Titan manual.txt", "Inspect the Titan pump every 50 days.")
    model_setup(client, "chat")
    generation = []

    def reply(request):
        messages = json.loads(request.content)["messages"]
        if "独立的逐条证据核验员" not in messages[0]["content"]:
            generation.append(messages[-1]["content"])
        value = 28 if "28 days" in messages[-1]["content"] else 14
        return grounded_reply(request, answer=f"Inspect the Europa pump every {value} days.[1]")

    client.kb_app.state.gateway.transport = httpx.MockTransport(reply)
    scope = {"conversation_id": str(uuid4()), "category_id": "test-category",
             "source_ids": [first["source_id"]], "mode": "keyword"}
    response = client.post("/api/ask", json={**scope, "query": "Europa pump inspection"})
    previous = response.json()
    assert response.status_code == 200 and previous["answer_state"] == "verified", previous
    current = upload(client, "Europa manual.txt", "Inspect the Europa pump every 28 days.", first["source_id"])
    followup = {**scope, "query": "How often?", "follow_up_to": previous["id"]}
    assert client.post("/api/ask", json={**followup, "conversation_id": str(uuid4())}).status_code == 404
    assert client.post("/api/ask", json={**followup, "source_ids": []}).status_code == 400
    independent = client.post("/api/ask", json={**scope, "query": "How often?"}).json()
    assert independent["answer_state"] == "no_evidence"
    response = client.post("/api/ask", json=followup)
    answer = response.json()
    assert response.status_code == 200 and answer["answer_state"] == "verified", answer
    assert answer["follow_up_to"] == previous["id"] and answer["question"] == "How often?"
    assert answer["evidence"][0]["version_id"] == current["version_id"] and "28 days" in answer["content"]
    assert "Europa pump inspection" in generation[-1] and "14 days" not in generation[-1]
    assert client.get(f"/api/answers/{answer['id']}").json()["follow_up_to"] == previous["id"]

    count = len(generation)
    sensitive = client.post("/api/ask", json={**followup, "query": "password?"}).json()
    assert sensitive["answer_state"] == "no_evidence" and "follow_up_to" not in sensitive
    assert len(generation) == count


def test_global_search_groups_find_distinct_types_without_models(client, monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("Global search must remain local.")

    first = upload(client, "Europa pressure.txt", "Europa pressure setpoint: 70%.")
    missing = upload(client, "Europa archive.txt", "Europa pressure archived setting.")
    assert client.patch(f"/api/sources/{missing['source_id']}/state",
                        json={"active": False, "reason": "test"}).status_code == 200
    with client.kb_app.state.factory.begin() as session:
        session.add_all([Wiki(title="Engineering notes", content="Europa pressure reference", tags=["Hydraulics"]),
                         Wiki(title="Europa archived note", status="archived")])
    question = client.post("/api/ask", json={"query": "Europa pressure", "mode": "keyword"}).json()
    gateway = client.kb_app.state.gateway
    for method in ("embed", "complete", "rerank"):
        monkeypatch.setattr(gateway, method, unexpected)
    response = client.get("/api/global-search", params={"q": "Europa"})
    result = response.json()
    assert response.status_code == 200 and set(result) == {"files", "chunks", "notes", "answers"}, result
    assert next(item for item in result["files"] if item["id"] == missing["source_id"])["unavailable"]
    assert [item["source_id"] for item in result["chunks"]] == [first["source_id"]]
    assert [item["title"] for item in result["notes"]] == ["Engineering notes"]
    assert result["answers"][0]["id"] == question["id"]
    literal = client.get("/api/global-search", params={"q": "%", "kind": "chunks"}).json()
    assert list(literal) == ["chunks"] and literal["chunks"][0]["source_id"] == first["source_id"]
    by_tag = client.get("/api/global-search", params={"q": "hydraulics", "kind": "notes"}).json()
    assert by_tag["notes"][0]["title"] == "Engineering notes"
    assert client.get("/api/global-search", params={"q": "Europa"}, headers={"X-KB-Token": ""}).status_code == 401


def test_pdf_locator_validates_version_and_passes_fragment_via_stdin(client, monkeypatch):
    source = upload(client, "sample.txt", "Sample text held in the original.")
    with client.kb_app.state.factory.begin() as session:
        version = session.get(Version, source["version_id"])
        version.path = "sample.pdf"
        chunk = session.query(Chunk).filter_by(version_id=version.id).one()
        chunk.location = "章标题 | 第 2 页"
        chunk_id = chunk.id
    monkeypatch.setattr("kb.pdf_preview.sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr("kb.pdf_preview.shutil.which", lambda name: name)
    sample = {"page": 2, "locator": "native", "markers": [{"x": .1, "y": .2, "width": .3, "height": .1}]}

    received = []

    def run(command, *, input, **kwargs):
        received.append(input.decode())
        assert command[-2:] == ["2", "native"] and all("Sample text" not in arg for arg in command)
        return SimpleNamespace(stdout=json.dumps(sample).encode())

    monkeypatch.setattr("kb.pdf_preview.subprocess.run", run)
    url = f"/api/versions/{source['version_id']}/pdf-citations/{chunk_id}"
    assert client.post(url, json={"quote": "held in the original"}).json() == sample
    assert client.post(url, json={"quote": "unrelated text"}).json() == sample
    assert received == ["held in the original", "Sample text held in the original."]
    assert client.post(url.replace(source["version_id"], str(uuid4())), json={}).status_code == 404
