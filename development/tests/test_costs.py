from datetime import datetime, timezone
from decimal import Decimal

import httpx
from test_workflows import grounded_reply, model_setup, upload

from kb.costs import CostSettings, Rate, calculate_cost, filter_usage, ledger, normalize_usage
from kb.models import ModelCall, ModelCallContext


def test_usage_buckets_follow_provider_conventions_without_double_counting():
    openai = filter_usage({
        "prompt_tokens": 1000, "prompt_tokens_details": {"cached_tokens": 400}, "completion_tokens": 100,
        "total_tokens": 1100,
    })
    anthropic = filter_usage({
        "input_tokens": 500, "cache_read_input_tokens": 400, "cache_creation_input_tokens": 100, "output_tokens": 100,
    })
    first = normalize_usage(openai, "/chat/completions")
    second = normalize_usage(anthropic, "/messages")
    assert first == {"input": 600, "cache_read": 400, "cache_write": 0, "output": 100, "unclassified": 0}
    assert second == {"input": 500, "cache_read": 400, "cache_write": 100, "output": 100}
    rate = Rate(input=2, cache_read="0.1", cache_write=3, output=8)
    assert Decimal(calculate_cost(rate, first)["amount"]) == Decimal("0.00204")
    assert Decimal(calculate_cost(rate, second)["amount"]) == Decimal("0.00214")
    assert calculate_cost(Rate(input=2, output=8), first)["missing"] == ["cache_read"]
    assert calculate_cost(Rate(per_request="0.002"), {})["missing"] == []
    assert calculate_cost(Rate(), first)["amount"] is None


def test_prices_are_snapshotted_and_cost_is_attributed_to_the_answer(client):
    upload(client, "巡检.txt", "滤网应定期检查。")
    model = model_setup(client, "chat")
    draft = {"revision": 0, "rates": {model: {"currency": "CNY", "input": "2", "cache_read": ".1", "output": "8"}},
             "daily_limit": ".004", "monthly_limit": "10"}
    saved = client.put("/api/costs/settings", json=draft)
    assert saved.status_code == 200, saved.text
    assert client.put("/api/costs/settings", json=draft).status_code == 409

    def reply(request):
        response = grounded_reply(request)
        return httpx.Response(200, json={
            **response.json(),
            "usage": {"prompt_tokens": 1000, "prompt_cache_hit_tokens": 400, "completion_tokens": 100},
        })

    client.kb_app.state.gateway.transport = httpx.MockTransport(reply)
    response = client.post("/api/ask", json={"query": "滤网", "mode": "keyword"})
    result = response.json()
    assert response.status_code == 200 and result["answer_state"] == "verified", result
    measured = result["model_usage"]
    assert measured["calls"] == 2 and measured["unpriced"] == 0
    assert measured["tokens"]["cache_read"] == 800
    assert Decimal(measured["amounts"]["CNY"]) == Decimal("0.00408")
    assert client.get(f"/api/answers/{result['id']}").json()["model_usage"] == measured
    assert client.put("/api/costs/settings", json={**draft, "revision": 1, "rates": {}}).status_code == 200
    stats = client.get("/api/costs").json()
    assert stats["today"]["amounts"] == measured["amounts"]
    assert stats["budgets"][0]["status"] == "reached" and stats["budgets"][1]["status"] == "normal"
    assert len(stats["recent"]) == 2


def test_preview_is_local_and_uses_confirmed_plan_then_records_online_usage(client):
    document = upload(client, "巡检.txt", "滤网应定期检查。")
    model = model_setup(client, "chat")
    draft = {"rates": {model: {"input": "3", "output": "5"}}}
    assert client.put("/api/costs/settings", json=draft).status_code == 200
    case = client.post("/api/evaluation/cases", json={
        "query": "滤网", "category_id": "test-category", "source_ids": [document["source_id"]],
        "targets": [{"source_id": document["source_id"]}], "expected_facts": ["定期检查"],
    }).json()
    calls = []

    def reply(request):
        calls.append(request.url.path)
        return grounded_reply(request)

    client.kb_app.state.gateway.transport = httpx.MockTransport(reply)
    body = {"allow_online": True, "case_ids": [case["id"]]}
    preview = client.post("/api/evaluation/preview", json=body).json()
    assert not calls and preview["chat_ready"]
    assert preview["scopes"] == [{"question": "滤网", "category": "测试分类", "sources": ["巡检.txt"]}]
    assert preview["estimate"]["tokens"]["input"] > 0 and Decimal(preview["estimate"]["amounts"]["CNY"]) > 0
    assert client.put("/api/costs/settings", json={**draft, "revision": 1}).status_code == 200
    assert client.post("/api/evaluation/runs", json={**body, "preview_fingerprint": preview["fingerprint"]}).status_code == 409
    assert not calls
    updated = client.post("/api/evaluation/preview", json=body).json()
    result = client.post("/api/evaluation/runs", json={**body, "preview_fingerprint": updated["fingerprint"]}).json()
    assert result["total"] == 1 and result["passed"] == 1
    assert result["model_usage"]["calls"] == 2 and result["model_usage"]["unreported"] == 2


def test_ledger_uses_shanghai_midnight_and_separates_currencies(client):
    factory = client.kb_app.state.factory
    with factory.begin() as session:
        for day, hour, currency in ((1, 15, "CNY"), (1, 16, "USD")):
            call = ModelCall(model_id="sample", endpoint="/embeddings", status_code=200, latency_ms=1,
                             created_at=datetime(2026, 11, day, hour, tzinfo=timezone.utc))
            session.add(call)
            session.flush()
            session.add(ModelCallContext(call_id=call.id, details={
                "cost": {"currency": currency, "amount": "1.50", "missing": []},
            }))
    report = ledger(factory, CostSettings(), datetime(2026, 11, 1, 16, 30, tzinfo=timezone.utc))
    assert report["today"]["amounts"] == {"USD": "1.50"}
    assert report["month"]["amounts"] == {"CNY": "1.50", "USD": "1.50"}
