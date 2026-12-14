import json

import httpx

from tests.conftest import make_groq_response


def test_retries_then_falls_back_to_secondary_model(make_test_client):
    seen_models: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        model = body["model"]
        seen_models.append(model)
        if model == "openai/gpt-oss-120b":
            return httpx.Response(503, json={"error": {"message": "overloaded"}})
        return httpx.Response(
            200,
            json=make_groq_response(
                content="fallback response",
                model=model,
                prompt_tokens=100,
                completion_tokens=200,
            ),
        )

    client = make_test_client(handler)
    created = client.post(
        "/admin/keys",
        headers={"X-Admin-Key": "admin_test_secret"},
        json={"name": "fallback-test", "budget_usd": 1.0},
    ).json()

    resp = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {created['api_key']}"},
        json={"model": "openai/gpt-oss-120b", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert resp.status_code == 200
    # 2 attempts on primary (1 initial + 1 retry) then 1 attempt on fallback
    assert seen_models == [
        "openai/gpt-oss-120b",
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
    ]
    assert resp.headers["X-Gateway-Model-Used"] == "openai/gpt-oss-20b"
    assert resp.headers["X-Gateway-Fallback-Used"] == "true"

    # Billed at openai/gpt-oss-20b pricing: (100*0.17 + 200*0.36) / 1e6 = 0.000089
    assert float(resp.headers["X-Gateway-Cost-Usd"]) == 0.000089


def test_timeout_triggers_fallback(make_test_client):
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if body["model"] == "openai/gpt-oss-120b":
            raise httpx.ReadTimeout("simulated timeout", request=req)
        return httpx.Response(200, json=make_groq_response(model="openai/gpt-oss-20b"))

    client = make_test_client(handler)
    created = client.post(
        "/admin/keys",
        headers={"X-Admin-Key": "admin_test_secret"},
        json={"name": "timeout-test", "budget_usd": 1.0},
    ).json()

    resp = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {created['api_key']}"},
        json={"messages": [{"role": "user", "content": "hello"}]},
    )
    assert resp.status_code == 200
    assert resp.headers["X-Gateway-Fallback-Used"] == "true"


def test_non_retryable_400_fails_fast_without_retry_or_fallback(make_test_client):
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"error": {"message": "invalid prompt"}})

    client = make_test_client(handler)
    created = client.post(
        "/admin/keys",
        headers={"X-Admin-Key": "admin_test_secret"},
        json={"name": "fast-fail", "budget_usd": 1.0},
    ).json()

    resp = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {created['api_key']}"},
        json={"messages": [{"role": "user", "content": "hello"}]},
    )
    assert resp.status_code == 400
    assert calls == 1
