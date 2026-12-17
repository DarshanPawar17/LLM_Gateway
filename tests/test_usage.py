import httpx

from tests.conftest import make_groq_response


def test_usage_endpoint_for_caller_and_admin(make_test_client):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=make_groq_response(prompt_tokens=500, completion_tokens=500))

    client = make_test_client(handler)
    k1 = client.post(
        "/admin/keys",
        headers={"X-Admin-Key": "admin_test_secret"},
        json={"name": "service-alpha", "budget_usd": 2.0},
    ).json()

    chat_resp = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {k1['api_key']}"},
        json={"model": "openai/gpt-oss-120b", "messages": [{"role": "user", "content": "ping"}]},
    )
    assert chat_resp.status_code == 200

    # Caller checks own spend
    self_usage = client.get("/usage", headers={"Authorization": f"Bearer {k1['api_key']}"})
    assert self_usage.status_code == 200
    data = self_usage.json()
    assert data["total_requests"] == 1
    assert data["total_tokens_in"] == 500
    assert data["total_tokens_out"] == 500
    assert abs(data["spent_usd"] - 0.00052) < 1e-9

    # Admin checks spend by key_id, raw key, or prefix
    for identifier in (k1["id"], k1["api_key"], k1["key_prefix"]):
        admin_usage = client.get(
            f"/usage?key={identifier}",
            headers={"X-Admin-Key": "admin_test_secret"},
        )
        assert admin_usage.status_code == 200
        assert admin_usage.json()["key_id"] == k1["id"]

    # Wrong admin key cannot query another key
    bad_admin = client.get(
        f"/usage?key={k1['id']}",
        headers={"X-Admin-Key": "wrong_secret"},
    )
    assert bad_admin.status_code == 401

    # Bearer key alone cannot query ?key= without X-Admin-Key
    no_admin_query = client.get(
        f"/usage?key={k1['id']}",
        headers={"Authorization": f"Bearer {k1['api_key']}"},
    )
    assert no_admin_query.status_code == 401

    # Both headers authorized (like in Swagger UI) without ?key= still works for caller
    both_hdrs = client.get(
        "/usage",
        headers={"Authorization": f"Bearer {k1['api_key']}", "X-Admin-Key": "admin_test_secret"},
    )
    assert both_hdrs.status_code == 200
    assert both_hdrs.json()["key_id"] == k1["id"]

    # Health check
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
