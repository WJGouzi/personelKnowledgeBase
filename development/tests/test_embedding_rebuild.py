import json

import httpx
import pytest
from sqlalchemy import select
from test_workflows import model_setup, upload

from kb.embedding_rebuild import rebuild, rebuild_plan
from kb.gateway import ProviderError
from kb.models import Chunk, Model, Route, Setting


def test_offline_embedding_rebuild_publishes_only_after_readback(client):
    saved = upload(client, "巡检.txt", "设备滤网应定期巡检，并核对巡检记录。\n" * 900)
    previous_model = model_setup(client, "embedding", capability="embedding")
    app = client.kb_app
    factory, workflow, gateway = app.state.factory, app.state.workflow, app.state.gateway
    with factory.begin() as session:
        connection_id = session.get(Model, previous_model).connection_id
        original = gateway.fingerprint(gateway.capture(session)["configs"]["embedding"][0])
        chunks = list(session.scalars(select(Chunk).where(Chunk.source_id == saved["source_id"])))
        session.add(Setting(name="embedding_binding", value={"space": original, "dimensions": 2}))
        for chunk in chunks:
            chunk.embedding_space = original
        old_ids = [chunk.id for chunk in chunks]
        assert len(old_ids) > 10
        workflow.index.index(original, chunks, [[0.1, 0.9] for _ in chunks])
    added = client.post("/api/models", json={
        "connection_id": connection_id, "name": "new-embedding", "capabilities": ["embedding"],
    })
    assert added.status_code == 201, added.text
    new_model = added.json()["id"]
    calls = []

    def provider(request):
        body = json.loads(request.content)
        calls.append(body["model"])
        if len(calls) == 2:
            return httpx.Response(429, json={})
        return httpx.Response(200, json={"data": [
            {"index": i, "embedding": [0.2, 0.8]} for i, _ in enumerate(body["input"])
        ]})

    gateway.transport = httpx.MockTransport(provider)
    plan, execution, inputs = rebuild_plan(factory, gateway, new_model)
    assert not calls and plan["chunks"] == len(old_ids) and plan["previous_model_id"] == previous_model
    with pytest.raises(ProviderError):
        rebuild(factory, gateway, workflow.index, plan, execution, inputs)
    with factory() as session:
        assert session.get(Route, "embedding").model_id == previous_model
        assert all(chunk.embedding_space == original for chunk in session.scalars(select(Chunk)))

    result = rebuild(factory, gateway, workflow.index, plan, execution, inputs)
    switched = result["space"]
    assert switched != original and workflow.index.vectors(original, old_ids)
    with factory() as session:
        assert session.get(Route, "embedding").model_id == new_model
        assert session.get(Setting, "embedding_binding").value["space"] == switched
        assert all(chunk.embedding_space == switched for chunk in session.scalars(select(Chunk)))
    response = client.post("/api/search", json={"query": "滤网巡检", "mode": "vector"})
    assert response.json()["evidence"][0]["source_id"] == saved["source_id"], response.text
    assert client.delete(f"/api/sources/{saved['source_id']}").json()["pending"] is False
    assert all(not workflow.index.vectors(space, old_ids) for space in workflow.index.spaces())
