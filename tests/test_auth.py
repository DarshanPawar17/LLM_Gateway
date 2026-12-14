import httpx

from tests.conftest import make_groq_response


def test_admin_create_and_list_keys_hides_secrets(make_test_client):
    client = make_test_client(lambda req: httpx.Response(200, json=make_groq_response()))

    # Missing admin key fails
    resp = client.post("/admin/keys", json={"name": "team-a", "budget_usd": 1.0})
    assert resp.status_code == 401

    # Valid admin key succeeds and returns raw key once
    resp = client.post(
        "/admin/keys",
        headers={"X-Admin-Key": "admin_test_secret"},
        json={"name": "team-a", "budget_usd": 1.5},
    )
    assert resp.status_code == 201
    created = resp.json()
    assert created["api_key"].startswith("vk_live_")
    assert created["budget_usd"] == 1.5

    # Listing keys never returns api_key or key_hash
    list_resp = client.get("/admin/keys", headers={"X-Admin-Key": "admin_test_secret"})
    assert list_resp.status_code == 200
    items = list_resp.json()
    assert len(items) == 1
    assert "api_key" not in items[0]
    assert "key_hash" not in items[0]
    assert items[0]["key_prefix"] == created["key_prefix"]


def test_chat_rejects_missing_invalid_or_raw_provider_key(make_test_client):
    upstream_called = False

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal upstream_called
        upstream_called = True
        return httpx.Response(200, json=make_groq_response())

    client = make_test_client(handler)

    # Missing auth
    r1 = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r1.status_code == 401

    # Bogus virtual key
    r2 = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer vk_live_not_real"},
        json={"messages": [{"role": "user", "content": "hi"}]},
    )
    assert r2.status_code == 401

    # Passing real upstream key must never authenticate
    r3 = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer gsk_test_secret_upstream_key"},
        json={"messages": [{"role": "user", "content": "hi"}]},
    )
    assert r3.status_code == 401
    assert upstream_called is False


def test_rejects_streaming_and_unsupported_models(make_test_client):
    client = make_test_client(lambda req: httpx.Response(200, json=make_groq_response()))
    key_resp = client.post(
        "/admin/keys",
        headers={"X-Admin-Key": "admin_test_secret"},
        json={"name": "k1", "budget_usd": 1.0},
    ).json()
    headers = {"Authorization": f"Bearer {key_resp['api_key']}"}

    r_stream = client.post(
        "/v1/chat/completions",
        headers=headers,
        json={"messages": [{"role": "user", "content": "hi"}], "stream": True},
    )
    assert r_stream.status_code == 400
    assert r_stream.json()["error"]["code"] == "streaming_not_supported"

    r_model = client.post(
        "/v1/chat/completions",
        headers=headers,
        json={"model": "gpt-99-unknown", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r_model.status_code == 400
    assert r_model.json()["error"]["code"] == "unsupported_model"
