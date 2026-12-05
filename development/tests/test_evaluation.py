from sqlalchemy import inspect, select, text

from kb.database import make_database
from kb.evaluation import run_case
from kb.models import Chunk, Source


def upload_text(client, name, body):
    uploaded = client.post("/api/sources/upload", files={"file": (name, body)},
                           data={"category_id": "test-category"})
    assert uploaded.status_code == 201, uploaded.text
    assert client.kb_app.state.workflow.run_one()
    return uploaded.json()


def test_explicit_source_scope_survives_history_and_excludes_other_sources(client):
    first = upload_text(client, "North.txt", "Synthetic valve procedure alpha")
    second = upload_text(client, "South.txt", "Synthetic valve procedure beta")
    body = {"query": "Synthetic valve procedure", "mode": "keyword", "source_ids": [first["source_id"]]}
    found = client.post("/api/search", json=body).json()
    assert {item["source_id"] for item in found["evidence"]} == {first["source_id"]}
    answer = client.post("/api/ask", json=body).json()
    assert client.get(f"/api/answers/{answer['id']}").json()["selected_sources"] == [
        {"id": first["source_id"], "title": "North.txt"},
    ]
    assert {item["source_id"] for item in answer["evidence"]} == {first["source_id"]}
    client.patch(f"/api/sources/{first['source_id']}/state", json={"active": False, "reason": "test"})
    assert client.post("/api/search", json=body).json()["evidence"] == []
    body["source_ids"] = [second["source_id"]]
    assert client.post("/api/search", json=body).json()["evidence"]


def test_local_evaluation_replays_saved_definitions_and_records_versions(client, monkeypatch):
    uploaded = upload_text(client, "equipment.txt", "Volcanic filter inspection manual")
    gateway = client.kb_app.state.gateway

    def unexpected_service(*args, **kwargs):
        raise AssertionError("Local evaluation must not use a model provider")

    monkeypatch.setattr(gateway, "embed", unexpected_service)
    monkeypatch.setattr(gateway, "complete", unexpected_service)
    monkeypatch.setattr(gateway, "rerank", unexpected_service)
    case = {"query": "Volcanic filter inspection", "category_id": "test-category", "targets": [
        {"source_id": uploaded["source_id"], "version_id": uploaded["version_id"]},
    ]}
    created = client.post("/api/evaluation/cases", json=case)
    assert created.status_code == 201, created.text
    case_id = created.json()["id"]
    created = client.post("/api/evaluation/cases", json={"query": "nonexistent_word_4791", "expectation": "empty"})
    assert created.status_code == 201, created.text

    baseline = client.post("/api/evaluation/runs", json={"limit": 4})
    assert baseline.status_code == 201, baseline.text
    old = baseline.json()
    assert old["total"] == old["passed"] == 2
    hit = next(item for item in old["results"] if item["case_id"] == case_id)
    assert hit["match_rank"] == 1 and hit["evidence"][0]["version_id"] == uploaded["version_id"]
    assert "text" not in hit["evidence"][0]
    assert client.get("/api/answers").json() == []

    assert client.put(f"/api/evaluation/cases/{case_id}", json={**case, "query": "breaks the test"}).status_code == 200
    replay = client.post("/api/evaluation/runs", json={"replay_id": old["id"], "limit": 1}).json()
    assert replay["case_fingerprint"] == old["case_fingerprint"] and replay["cases"] == old["cases"]
    assert replay["limit"] == 4 and replay["passed"] == old["passed"]
    listed = client.get("/api/evaluation/runs").json()
    assert len(listed) == 2 and "results" not in listed[0]


def test_precise_evaluation_requires_the_selected_pages_and_fragments(client):
    source = upload_text(client, "valves.txt", "Titanium valve inspection")
    target = {key: source[key] for key in ("source_id", "version_id")}
    with client.kb_app.state.factory.begin() as session:
        first = session.scalar(select(Chunk).where(Chunk.version_id == source["version_id"]))
        first.location = "第 1 页"
        second = Chunk(**target, position=first.position + 1, location="第 2 页", text="Steel valve inspection")
        session.add(second)
        session.flush()
        second_id = second.id

    path = f"/api/evaluation/targets/{source['source_id']}/{source['version_id']}"
    choices = client.get(path, params={"q": "STEEL"}).json()
    assert choices == {"items": [{"chunk_id": second_id, "location": "第 2 页", "text": "Steel valve inspection"}],
                       "has_more": False}
    assert client.get(path.replace(source["source_id"], "wrong-source")).status_code == 404
    body = {"category_id": "test-category", "source_ids": [source["source_id"]]}
    first_page = {**target, "location": "第 1 页"}
    second_fragment = {**target, "location": "第 2 页", "chunk_id": second_id}
    accepted = client.post("/api/evaluation/cases", json={
        **body, "query": "valve inspection", "targets": [first_page, second_fragment],
    })
    assert accepted.status_code == 201, accepted.text
    wrong_page = client.post("/api/evaluation/cases", json={
        **body, "query": "Titanium", "targets": [second_fragment],
    })
    assert wrong_page.status_code == 201, wrong_page.text
    mismatched = client.post("/api/evaluation/cases", json={
        **body, "query": "Titanium", "targets": [{**first_page, "chunk_id": second_id}],
    })
    assert mismatched.status_code == 400
    report = client.post("/api/evaluation/runs", json={}).json()
    results = {row["case_id"]: row for row in report["results"]}
    passing = results[accepted.json()["id"]]
    assert passing["status"] == "passed" and all(item["rank"] for item in passing["matches"])
    failing = results[wrong_page.json()["id"]]
    assert failing["status"] == "failed" and failing["matches"][0]["rank"] is None
    assert failing["evidence"][0]["location"] == "第 1 页"
    result = {"evidence": passing["evidence"], "content": "Valve inspection.[1]", "answer_state": "verified"}
    assert run_case(None, accepted.json(), 8, ask=lambda _: result)["status"] == "failed"
    result["content"] += " Valve inspection.[2]"
    assert run_case(None, accepted.json(), 8, ask=lambda _: result)["status"] == "passed"


def test_empty_search_reports_scoped_ingestion_status_without_broadening(client):
    ready = upload_text(client, "ready.txt", "Titanium valve inspection")
    pending = client.post("/api/sources/upload", files={"file": ("new.txt", "Titanium valve inspection")},
                          data={"category_id": "test-category"}).json()
    other = client.post("/api/sources/upload", files={"file": ("other.txt", "Titanium valve inspection")},
                        data={"category_id": "test-category"}).json()
    scope = {"query": "Titanium", "source_ids": [pending["source_id"]], "mode": "keyword"}
    result = client.post("/api/ask", json=scope).json()
    assert result["answer_state"] == "no_evidence" and not result["evidence"]
    assert result["diagnosis"]["searchable_sources"] == 0
    assert result["diagnosis"]["issues"] == [{"id": pending["source_id"], "title": "new.txt", "state": "processing"}]
    assert other["source_id"] != result["diagnosis"]["issues"][0]["id"]
    broad = client.post("/api/search", json={**scope, "source_ids": []}).json()
    assert {item["source_id"] for item in broad["evidence"]} == {ready["source_id"]}


def test_evaluation_rejects_wrong_version_or_changed_corpus(client, monkeypatch):
    one = upload_text(client, "one.txt", "Alpha filter check")
    two = upload_text(client, "two.txt", "Beta valve check")
    body = {"query": "Alpha filter", "targets": [{"source_id": one["source_id"], "version_id": two["version_id"]}]}
    assert client.post("/api/evaluation/cases", json=body).status_code == 400
    body["targets"][0]["version_id"] = one["version_id"]
    assert client.post("/api/evaluation/cases", json=body).status_code == 201

    retriever = client.kb_app.state.retriever
    original = retriever.search

    def mutate_corpus(*args, **kwargs):
        result = original(*args, **kwargs)
        client.patch(f"/api/sources/{one['source_id']}/state", json={"active": False, "reason": "test"})
        return result

    monkeypatch.setattr(retriever, "search", mutate_corpus)
    response = client.post("/api/evaluation/runs", json={})
    assert response.status_code == 409 and client.get("/api/evaluation/runs").json() == []


def test_existing_database_adds_nas_state_and_evaluation_tables(tmp_path):
    url = f"sqlite:///{tmp_path / 'legacy.db'}"
    engine, make_session = make_database(url)
    with make_session.begin() as session:
        session.add(Source(id="existing", title="Legacy source"))
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE sources DROP COLUMN nas_missing"))
        connection.execute(text("DROP TABLE evaluation_cases"))
        connection.execute(text("DROP TABLE evaluation_runs"))
    engine.dispose()

    engine, make_session = make_database(url)
    with make_session() as session:
        source = session.get(Source, "existing")
        assert source.available and not source.nas_missing
    assert {"evaluation_cases", "evaluation_runs"}.issubset(inspect(engine).get_table_names())
    engine.dispose()
