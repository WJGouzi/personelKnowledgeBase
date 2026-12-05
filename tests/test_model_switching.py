import json

import httpx
import pytest
from sqlalchemy import select
from test_workflows import model_setup, upload

from kb.gateway import Gateway, ProviderError
from kb.models import ModelExecution, Route, Setting


def add_model(client, name, capability="chat", fallback=False):
    connection = client.post(
        "/api/connections",
        json={
            "name": name,
            "base_url": f"https://{name}.test/v1",
            "api_key": f"{name}-key",
            "allow_fallback": fallback,
        },
    ).json()
    response = client.post(
        "/api/models",
        json={"connection_id": connection["id"], "name": name, "capabilities": [capability]},
    )
    assert response.status_code == 201, response.text
    return response.json(), connection


def reply(text="定期检查滤网。[1]"):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


def test_model_switch_during_retrieval_only_affects_next_question(client, monkeypatch):
    upload(client, "手册.txt", "定期检查滤网。")
    first_id = model_setup(client, "chat")
    second, _ = add_model(client, "second")
    captured_revision = client.get("/api/routes").json()[0]["configuration_revision"]
    search = client.kb_app.state.retriever.search
    switched = False
    calls = []

    def switch(**kwargs):
        nonlocal switched
        result = search(**kwargs)
        if not switched:
            assert (
                client.put("/api/routes/chat", json={"model_id": second["id"]}).status_code == 200
            )
            switched = True
        return result

    monkeypatch.setattr(client.kb_app.state.retriever, "search", switch)
    client.kb_app.state.gateway.transport = httpx.MockTransport(
        lambda request: calls.append(json.loads(request.content)["model"]) or reply()
    )
    first = client.post("/api/ask", json={"query": "滤网", "mode": "keyword"}).json()
    second_answer = client.post("/api/ask", json={"query": "滤网", "mode": "keyword"}).json()
    assert first["model_id"] == first_id
    assert first["configuration_revision"] == captured_revision
    assert second_answer["model_id"] == second["id"]
    assert second_answer["configuration_revision"] > captured_revision
    assert calls == ["test-model", "second"]
    history = client.get("/api/answers").json()
    assert history[-1]["model_name"] == "test-model"
    audit = client.get("/api/calls").json()
    assert audit[-1]["configuration_revision"] == captured_revision
    assert audit[-1]["model_name"] == "test-model"


def test_key_rotation_preserves_in_flight_key_and_next_request_uses_new_key(client):
    model_setup(client, "chat")
    connection = client.get("/api/connections").json()[0]
    gateway = client.kb_app.state.gateway
    execution = gateway.capture()
    client.patch(f"/api/connections/{connection['id']}", json={"api_key": "rotated-key"})
    keys = []
    gateway.transport = httpx.MockTransport(
        lambda request: keys.append(request.headers["authorization"]) or reply()
    )
    gateway.complete("chat", [{"role": "user", "content": "test"}], execution=execution)
    gateway.complete("chat", [{"role": "user", "content": "test"}])
    assert keys == ["Bearer mock-api-key", "Bearer rotated-key"]
    assert "mock-api-key" not in json.dumps(execution)
    assert "rotated-key" not in client.get("/api/calls").text


def test_embedding_batches_keep_model_and_key_after_configuration_changes(client):
    first_id = model_setup(client, "embedding", "embedding")
    connection = client.get("/api/connections").json()[0]
    second, _ = add_model(client, "second-embedding", capability="embedding")
    calls = []

    def respond(request):
        payload = json.loads(request.content)
        calls.append((payload["model"], request.headers["authorization"]))
        if len(calls) == 1:
            client.patch(f"/api/connections/{connection['id']}", json={"api_key": "rotated-key"})
            # Simulate an out-of-band database change; the public API blocks this switch.
            with client.kb_app.state.factory.begin() as session:
                session.get(Route, "embedding").model_id = second["id"]
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": i, "embedding": [1.0, 0.0]} for i, _ in enumerate(payload["input"])
                ]
            },
        )

    client.kb_app.state.gateway.transport = httpx.MockTransport(respond)
    source = upload(client, "长文档.txt", "滤网维护需要定期检查。" * 4000)
    assert len(calls) >= 2
    assert set(calls) == {("test-model", "Bearer mock-api-key")}
    assert client.get("/api/sources").json()[0]["status"] == "ready"
    with client.kb_app.state.factory() as session:
        execution = session.scalar(select(ModelExecution))
        assert execution.configuration["configs"]["embedding"][0]["id"] == first_id
        assert "mock-api-key" not in json.dumps(execution.configuration)
    assert "secret" not in client.get("/api/jobs").text
    assert source["job_id"] == client.get("/api/jobs").json()[0]["id"]


def test_queued_job_uses_latest_configuration_when_claimed(client):
    upload(client, "手册.txt", "定期检查滤网。")
    model_setup(client, "wiki")
    queued = client.post("/api/wiki", json={"title": "滤网"}).json()
    second, _ = add_model(client, "second")
    client.put("/api/routes/wiki", json={"model_id": second["id"]})
    seen = []
    client.kb_app.state.gateway.transport = httpx.MockTransport(
        lambda request: seen.append(json.loads(request.content)["model"]) or reply()
    )
    client.kb_app.state.workflow.run_one()
    assert seen == ["second"]
    job = next(job for job in client.get("/api/jobs").json() if job["id"] == queued["job_id"])
    assert (
        job["configuration_revision"]
        == client.get("/api/routes").json()[0]["configuration_revision"]
    )


def test_recovered_execution_keeps_persisted_configuration(client):
    upload(client, "手册.txt", "定期检查滤网。")
    model_setup(client, "wiki")
    queued = client.post("/api/wiki", json={"title": "滤网"}).json()
    gateway = client.kb_app.state.gateway
    configuration = gateway.capture()
    with client.kb_app.state.factory.begin() as session:
        session.add(
            ModelExecution(
                job_id=queued["job_id"],
                revision=configuration["revision"],
                configuration=configuration,
            )
        )
    second, _ = add_model(client, "second")
    client.put("/api/routes/wiki", json={"model_id": second["id"]})
    restarted = Gateway(gateway.factory, gateway.cipher)
    client.kb_app.state.workflow.gateway = restarted
    seen = []
    restarted.transport = httpx.MockTransport(
        lambda request: seen.append(json.loads(request.content)["model"]) or reply()
    )
    client.kb_app.state.workflow.run_one()
    assert seen == ["test-model"]
    job = next(job for job in client.get("/api/jobs").json() if job["id"] == queued["job_id"])
    assert job["configuration_revision"] == configuration["revision"]


def test_retry_replaces_old_execution_with_latest_configuration(client):
    upload(client, "手册.txt", "定期检查滤网。")
    model_setup(client, "wiki")
    queued = client.post("/api/wiki", json={"title": "滤网"}).json()
    gateway = client.kb_app.state.gateway
    gateway.transport = httpx.MockTransport(lambda request: httpx.Response(500))
    client.kb_app.state.workflow.run_one()
    failed = next(job for job in client.get("/api/jobs").json() if job["id"] == queued["job_id"])
    assert failed["status"] == "failed"
    second, _ = add_model(client, "second")
    client.put("/api/routes/wiki", json={"model_id": second["id"]})
    client.post(f"/api/jobs/{queued['job_id']}/retry")
    seen = []
    gateway.transport = httpx.MockTransport(
        lambda request: seen.append(json.loads(request.content)["model"]) or reply()
    )
    client.kb_app.state.workflow.run_one()
    retried = next(job for job in client.get("/api/jobs").json() if job["id"] == queued["job_id"])
    assert retried["status"] == "done"
    assert retried["execution_id"] != failed["execution_id"]
    assert retried["configuration_revision"] > failed["configuration_revision"]
    assert seen == ["second"]


@pytest.mark.parametrize("revoke", [False, True])
def test_fallback_list_is_frozen_but_revocation_stops_future_sends(client, revoke):
    primary_id = model_setup(client, "chat")
    old_backup, old_connection = add_model(client, "oldbackup", fallback=True)
    new_backup, _ = add_model(client, "newbackup", fallback=True)
    client.put(
        "/api/routes/chat", json={"model_id": primary_id, "fallback_ids": [old_backup["id"]]}
    )
    calls = []

    def respond(request):
        model = json.loads(request.content)["model"]
        calls.append(model)
        if model == "test-model":
            client.put(
                "/api/routes/chat",
                json={"model_id": primary_id, "fallback_ids": [new_backup["id"]]},
            )
            if revoke:
                client.patch(
                    f"/api/connections/{old_connection['id']}", json={"allow_fallback": False}
                )
            return httpx.Response(500)
        return reply()

    gateway = client.kb_app.state.gateway
    gateway.transport = httpx.MockTransport(respond)
    if revoke:
        with pytest.raises(ProviderError):
            gateway.complete("chat", [{"role": "user", "content": "test"}])
        assert calls == ["test-model"]
    else:
        _, actual = gateway.complete("chat", [{"role": "user", "content": "test"}])
        assert actual == old_backup["id"]
        assert calls == ["test-model", "oldbackup"]


def test_disabled_connection_stops_not_yet_sent_snapshot_call(client):
    model_setup(client, "chat")
    gateway = client.kb_app.state.gateway
    execution = gateway.capture()
    connection = client.get("/api/connections").json()[0]
    client.patch(f"/api/connections/{connection['id']}", json={"enabled": False})
    gateway.transport = httpx.MockTransport(
        lambda request: pytest.fail("Disabled connection called")
    )
    with pytest.raises(ProviderError):
        gateway.complete("chat", [{"role": "user", "content": "test"}], execution=execution)
    assert (
        client.put(
            "/api/routes/chat", json={"model_id": execution["configs"]["chat"][0]["id"]}
        ).status_code
        == 400
    )


def test_stale_route_save_rejected_without_overwriting_new_configuration(client):
    first_id = model_setup(client, "chat")
    second, _ = add_model(client, "second")
    revision = client.get("/api/routes").json()[0]["configuration_revision"]
    changed = client.put(
        "/api/routes/chat", json={"model_id": second["id"], "expected_revision": revision}
    )
    assert changed.status_code == 200
    stale = client.put(
        "/api/routes/chat", json={"model_id": first_id, "expected_revision": revision}
    )
    assert stale.status_code == 409
    route = client.get("/api/routes").json()[0]
    assert route["model_id"] == second["id"]
    assert route["configuration_revision"] == changed.json()["configuration_revision"]


def test_explicit_override_does_not_change_default_route_or_use_default_backups(client):
    primary_id = model_setup(client, "chat")
    override, _ = add_model(client, "override")
    seen = []
    gateway = client.kb_app.state.gateway
    gateway.transport = httpx.MockTransport(
        lambda request: seen.append(json.loads(request.content)["model"]) or reply()
    )
    _, actual = gateway.complete("chat", [{"role": "user", "content": "test"}], override["id"])
    assert actual == override["id"]
    assert seen == ["override"]
    assert client.get("/api/routes").json()[0]["model_id"] == primary_id


def test_snapshots_do_not_share_mutable_decrypted_config(client):
    model_setup(client, "chat")
    gateway = client.kb_app.state.gateway
    execution = gateway.capture()
    first = gateway.snapshot("chat", execution=execution)
    first[0]["name"] = "tampered"
    first[0]["parameters"]["temperature"] = 2
    second = gateway.snapshot("chat", execution=execution)
    assert second[0]["name"] == "test-model"
    assert "temperature" not in second[0]["parameters"]
    assert "key" not in execution["configs"]["chat"][0]


def test_source_summary_keeps_wiki_model_from_ingestion_start(client):
    model_setup(client, "embedding", "embedding")
    first, _ = add_model(client, "firstwiki")
    second, _ = add_model(client, "secondwiki")
    client.put("/api/routes/wiki", json={"model_id": first["id"]})
    assert client.post("/api/nas/initialize").status_code == 200
    seen = []

    def respond(request):
        payload = json.loads(request.content)
        seen.append(payload["model"])
        if request.url.path.endswith("/embeddings"):
            assert (
                client.put("/api/routes/wiki", json={"model_id": second["id"]}).status_code == 200
            )
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": index, "embedding": [1.0, 0.0]}
                        for index, _ in enumerate(payload["input"])
                    ]
                },
            )
        return reply("# 设备维护\n定期检查滤网。[1]")

    client.kb_app.state.gateway.transport = httpx.MockTransport(respond)
    source = upload(client, "手册.txt", "设备维护：定期检查滤网。")
    assert seen == ["test-model", "firstwiki"]
    with client.kb_app.state.factory() as session:
        summary = session.get(Setting, f"source_wiki:{source['source_id']}")
        assert summary.value["model_id"] == first["id"]


def test_answer_records_actual_fallback_model(client):
    upload(client, "手册.txt", "定期检查滤网。")
    primary_id = model_setup(client, "chat")
    backup, _ = add_model(client, "backup", fallback=True)
    client.put("/api/routes/chat", json={"model_id": primary_id, "fallback_ids": [backup["id"]]})
    client.kb_app.state.gateway.transport = httpx.MockTransport(
        lambda request: (
            httpx.Response(503) if json.loads(request.content)["model"] == "test-model" else reply()
        )
    )
    response = client.post("/api/ask", json={"query": "滤网", "mode": "keyword"})
    assert response.status_code == 200, response.text
    assert response.json()["model_id"] == backup["id"]
    assert response.json()["model_name"] == "backup"
    assert client.get("/api/answers").json()[0]["model_name"] == "backup"


def test_reranking_uses_authorized_backup_on_primary_failure(client):
    primary_id = model_setup(client, "rerank", "rerank")
    backup, _ = add_model(client, "backup", capability="rerank", fallback=True)
    client.put("/api/routes/rerank", json={"model_id": primary_id, "fallback_ids": [backup["id"]]})
    gateway = client.kb_app.state.gateway
    gateway.transport = httpx.MockTransport(
        lambda request: (
            httpx.Response(503)
            if json.loads(request.content)["model"] == "test-model"
            else httpx.Response(200, json={"results": [{"index": 1}, {"index": 0}]})
        )
    )
    evidence = [{"text": "first"}, {"text": "second"}]
    assert gateway.rerank("query", evidence) == list(reversed(evidence))
    assert client.get("/api/calls").json()[0]["model_id"] == backup["id"]
