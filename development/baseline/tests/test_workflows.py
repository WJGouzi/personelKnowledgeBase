import io

import httpx

from kb.models import Source


def upload(client, name, text, source_id=None):
    data = {"source_id": source_id} if source_id else {}
    response = client.post(
        "/api/sources/upload",
        files={"file": (name, io.BytesIO(text.encode()), "text/plain")},
        data=data,
    )
    assert response.status_code == 201, response.text
    assert client.kb_app.state.workflow.run_one()
    return response.json()


def model_setup(client, purpose, capability="chat", protocol="openai"):
    platform = client.post(
        "/api/connections",
        json={
            "name": "test",
            "protocol": protocol,
            "base_url": "https://provider.test/v1",
            "api_key": "mock-api-key",
            "allow_fallback": False,
        },
    )
    assert platform.status_code == 201
    assert "secret" not in platform.json()
    model = client.post(
        "/api/models",
        json={
            "connection_id": platform.json()["id"],
            "name": "test-model",
            "capabilities": [capability],
        },
    )
    assert model.status_code == 201
    route = client.put(f"/api/routes/{purpose}", json={"model_id": model.json()["id"]})
    assert route.status_code == 200, route.text
    return model.json()["id"]


def test_api_requires_local_auth(client):
    assert client.get("/api/sources", headers={"X-KB-Token": ""}).status_code == 401


def test_two_related_documents_are_retrieved_after_new_upload(client):
    first = upload(client, "手册.txt", "设备滤网维护：普通环境定期检查滤网，视情况更换。")
    answer = client.post("/api/ask", json={"query": "设备滤网维护要求", "mode": "keyword"})
    assert answer.status_code == 200, answer.text
    assert {item["source_id"] for item in answer.json()["evidence"]} == {first["source_id"]}
    second = upload(
        client, "补充说明.txt", "设备滤网维护：高粉尘环境增加滤网检查频率，视情况清洁。"
    )
    answer = client.post("/api/ask", json={"query": "设备滤网维护要求", "mode": "keyword"})
    assert {item["source_id"] for item in answer.json()["evidence"]} == {
        first["source_id"],
        second["source_id"],
    }
    assert "未生成模型答案" in answer.json()["content"]
    old_answers = client.get("/api/answers").json()
    assert old_answers[-1]["updated_sources"]


def test_deactivation_excludes_source_immediately(client):
    first = upload(client, "手册.txt", "滤网维护需要定期检查。")
    response = client.patch(
        f"/api/sources/{first['source_id']}/state",
        json={
            "active": False,
            "reason": "旧版本",
        },
    )
    assert response.status_code == 200
    results = client.post("/api/search", json={"query": "滤网", "mode": "keyword"}).json()
    assert results["evidence"] == []
    history = client.post(
        "/api/search",
        json={
            "query": "滤网",
            "mode": "keyword",
            "historical": True,
        },
    ).json()
    assert history["evidence"][0]["historical"]


def test_new_version_does_not_publish_before_processing(client):
    first = upload(client, "手册.txt", "旧版滤网维护要求。")
    response = client.post(
        "/api/sources/upload",
        files={
            "file": ("手册.txt", b"new maintenance requirements", "text/plain"),
        },
        data={"source_id": first["source_id"]},
    )
    assert response.status_code == 201
    sources = client.get("/api/sources").json()
    assert sources[0]["current_version_id"] == first["version_id"]
    client.kb_app.state.workflow.run_one()
    assert (
        client.get("/api/sources").json()[0]["current_version_id"] == response.json()["version_id"]
    )


def test_cited_answer_with_mock_api(client):
    upload(client, "手册.txt", "滤网维护：定期检查，按情况更换。")
    model_setup(client, "chat")
    client.kb_app.state.gateway.transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "应定期检查，按情况更换。[1]"}}],
            },
        )
    )
    response = client.post("/api/ask", json={"query": "滤网维护", "mode": "keyword"})
    assert response.status_code == 200, response.text
    assert "[1]" in response.json()["content"]
    feedback = client.post(
        "/api/feedback",
        json={
            "answer_id": response.json()["id"],
            "kind": "incorrect",
            "comment": "需要核查条件",
        },
    )
    assert feedback.status_code == 201
    assert feedback.json()["status"] == "pending"


def test_invalid_citation_not_published(client):
    upload(client, "手册.txt", "滤网维护：定期检查。")
    model_setup(client, "chat")
    client.kb_app.state.gateway.transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "没有引用的回答"}}],
            },
        )
    )
    response = client.post("/api/ask", json={"query": "滤网", "mode": "keyword"})
    assert response.status_code == 400
    assert client.get("/api/answers").json() == []


def test_wiki_draft_manual_edit_and_stale_dependency(client):
    source = upload(client, "手册.txt", "滤网维护：定期检查。")
    model_setup(client, "wiki")
    client.kb_app.state.gateway.transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "滤网需要定期检查。[1]"}}],
            },
        )
    )
    response = client.post("/api/wiki", json={"title": "滤网维护"})
    assert response.status_code == 201
    client.kb_app.state.workflow.run_one()
    wiki = client.get("/api/wiki").json()[0]
    assert wiki["status"] == "draft"
    response = client.patch(
        f"/api/wiki/{wiki['id']}",
        json={
            "content": wiki["content"],
            "revision": wiki["revision"],
            "publish": True,
        },
    )
    assert response.status_code == 200, response.text
    client.patch(
        f"/api/sources/{source['source_id']}/state",
        json={
            "active": False,
            "reason": "人工下线",
        },
    )
    assert client.get("/api/wiki").json()[0]["status"] == "stale"


def test_embedding_space_cannot_be_switched_after_indexing(client):
    model_setup(client, "embedding", "embedding")
    client.kb_app.state.gateway.transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "data": [{"index": 0, "embedding": [1.0, 0.0, 0.0]}],
            },
        )
    )
    upload(client, "手册.txt", "滤网维护：定期检查。")
    platform = client.get("/api/connections").json()[0]
    model = client.post(
        "/api/models",
        json={
            "connection_id": platform["id"],
            "name": "different-embedding",
            "capabilities": ["embedding"],
        },
    ).json()
    response = client.put("/api/routes/embedding", json={"model_id": model["id"]})
    assert response.status_code == 409
    search = client.post("/api/search", json={"query": "滤网", "mode": "vector"})
    assert search.status_code == 200, search.text
    assert len(search.json()["evidence"]) == 1


def test_model_capability_mismatch_rejected(client):
    platform = client.post(
        "/api/connections",
        json={
            "name": "test",
            "protocol": "anthropic",
            "base_url": "https://provider.test/v1",
            "api_key": "mock-key",
        },
    ).json()
    response = client.post(
        "/api/models",
        json={
            "connection_id": platform["id"],
            "name": "chat-model",
            "capabilities": ["embedding"],
        },
    )
    assert response.status_code == 400


def test_fallback_requires_explicit_platform_authorization(client):
    first_model = model_setup(client, "chat")
    platform = client.post(
        "/api/connections",
        json={
            "name": "backup",
            "protocol": "openai",
            "base_url": "https://backup.test/v1",
            "api_key": "mock-key",
        },
    ).json()
    backup = client.post(
        "/api/models",
        json={
            "connection_id": platform["id"],
            "name": "backup-model",
            "capabilities": ["chat"],
        },
    ).json()
    response = client.put(
        "/api/routes/chat",
        json={
            "model_id": first_model,
            "fallback_ids": [backup["id"]],
        },
    )
    assert response.status_code == 400


def test_source_deactivated_during_generation_blocks_answer(client):
    source = upload(client, "手册.txt", "滤网维护：定期检查。")
    model_setup(client, "chat")

    def reply(request):
        with client.kb_app.state.factory.begin() as session:
            row = session.get(Source, source["source_id"])
            row.active = False
        return httpx.Response(200, json={"choices": [{"message": {"content": "定期检查。[1]"}}]})

    client.kb_app.state.gateway.transport = httpx.MockTransport(reply)
    response = client.post("/api/ask", json={"query": "滤网", "mode": "keyword"})
    assert response.status_code == 409
    assert client.get("/api/answers").json() == []


def test_new_related_document_marks_existing_wiki_for_review(client):
    upload(client, "手册.txt", "设备滤网维护：普通环境定期检查滤网，按情况更换。")
    model_setup(client, "wiki")
    client.kb_app.state.gateway.transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, json={"choices": [{"message": {"content": "滤网需要定期检查。[1]"}}]}
        )
    )
    client.post("/api/wiki", json={"title": "滤网维护"})
    client.kb_app.state.workflow.run_one()
    wiki = client.get("/api/wiki").json()[0]
    client.patch(
        f"/api/wiki/{wiki['id']}",
        json={"content": wiki["content"], "revision": wiki["revision"], "publish": True},
    )
    upload(client, "补充.txt", "设备滤网维护：高粉尘环境增加滤网检查频率，按情况清洁。")
    assert client.get("/api/wiki").json()[0]["status"] == "stale"


def test_wiki_refresh_produces_suggestion_without_overwriting_manual_content(client):
    upload(client, "手册.txt", "滤网维护：定期检查。")
    model_setup(client, "wiki")
    client.kb_app.state.gateway.transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, json={"choices": [{"message": {"content": "定期检查滤网。[1]"}}]}
        )
    )
    client.post("/api/wiki", json={"title": "滤网维护"})
    client.kb_app.state.workflow.run_one()
    wiki = client.get("/api/wiki").json()[0]
    manual = "人工补充说明：按手册定期检查滤网。[1]"
    client.patch(
        f"/api/wiki/{wiki['id']}",
        json={"content": manual, "revision": wiki["revision"], "publish": False},
    )
    client.post(f"/api/wiki/{wiki['id']}/refresh")
    client.kb_app.state.workflow.run_one()
    updated = client.get("/api/wiki").json()[0]
    assert updated["content"] == manual
    position = next(
        index for index, item in enumerate(updated["history"]) if item["kind"] == "suggestion"
    )
    response = client.post(
        f"/api/wiki/{wiki['id']}/suggestions/{position}/apply",
        json={"revision": updated["revision"]},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "draft"


def test_feedback_resolution_does_not_change_source_or_knowledge(client):
    upload(client, "手册.txt", "滤网维护：定期检查。")
    answer = client.post("/api/ask", json={"query": "滤网", "mode": "keyword"}).json()
    feedback = client.post(
        "/api/feedback",
        json={"answer_id": answer["id"], "kind": "outdated", "comment": "需要核查有效性"},
    ).json()
    client.post(f"/api/feedback/{feedback['id']}/resolve")
    assert client.get("/api/feedback").json()[0]["status"] == "resolved"
    assert client.get("/api/sources").json()[0]["active"]


def test_html_source_is_downloaded_not_executed_in_app_origin(client):
    source = upload(client, "page.html", "<html><body><p>滤网维护：定期检查。</p></body></html>")
    response = client.get(f"/api/versions/{source['version_id']}/file")
    assert response.status_code == 200
    assert response.headers["content-disposition"].startswith("attachment")
    assert "sandbox" in response.headers["content-security-policy"]


def test_no_key_exposed_in_configuration_or_audit(client):
    model_setup(client, "chat")
    client.kb_app.state.gateway.transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "test reply"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            },
        )
    )
    model_id = client.get("/api/models").json()[0]["id"]
    client.post(f"/api/models/{model_id}/test")
    for endpoint in ["/api/connections", "/api/models", "/api/routes", "/api/calls"]:
        response = client.get(endpoint)
        assert response.status_code == 200
        assert "mock-api-key" not in response.text
    assert client.get("/api/calls").json()[0]["usage"]["prompt_tokens"] == 10
