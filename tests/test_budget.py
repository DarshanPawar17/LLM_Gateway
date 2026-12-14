import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from tests.conftest import make_groq_response


def test_budget_blocks_once_exhausted(make_test_client):
    upstream_calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal upstream_calls
        upstream_calls += 1
        # 1000 input + 1000 output on 120b = (1000*0.33 + 1000*0.71)/1e6 = $0.00104
        return httpx.Response(
            200,
            json=make_groq_response(prompt_tokens=1000, completion_tokens=1000),
        )

    client = make_test_client(handler)
    created = client.post(
        "/admin/keys",
        headers={"X-Admin-Key": "admin_test_secret"},
        json={"name": "tight-budget", "budget_usd": 0.001},
    ).json()
    headers = {"Authorization": f"Bearer {created['api_key']}"}

    # First call uses $0.00104, exhausting the $0.001 budget
    r1 = client.post(
        "/v1/chat/completions",
        headers=headers,
        json={"model": "openai/gpt-oss-120b", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r1.status_code == 200
    assert upstream_calls == 1

    # Second call MUST be blocked cleanly with 402 without hitting upstream
    r2 = client.post(
        "/v1/chat/completions",
        headers=headers,
        json={"model": "openai/gpt-oss-120b", "messages": [{"role": "user", "content": "hi again"}]},
    )
    assert r2.status_code == 402
    assert r2.json()["error"]["code"] == "budget_exceeded"
    assert upstream_calls == 1


def test_upstream_failure_releases_reserved_budget(make_test_client):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": {"message": "down"}})

    client = make_test_client(handler)
    created = client.post(
        "/admin/keys",
        headers={"X-Admin-Key": "admin_test_secret"},
        json={"name": "fail-safe", "budget_usd": 0.05},
    ).json()
    headers = {"Authorization": f"Bearer {created['api_key']}"}

    r = client.post(
        "/v1/chat/completions",
        headers=headers,
        json={"messages": [{"role": "user", "content": "hi"}]},
    )
    assert r.status_code == 503

    usage = client.get("/usage", headers=headers).json()
    assert usage["spent_usd"] == 0.0
    assert usage["reserved_usd"] == 0.0
    assert usage["remaining_usd"] == 0.05


def test_concurrent_requests_on_near_exhausted_key_do_not_double_spend(make_test_client):
    barrier = threading.Barrier(2)

    def handler(req: httpx.Request) -> httpx.Response:
        # Hold upstream open slightly so two requests overlap mid-flight
        time.sleep(0.15)
        return httpx.Response(200, json=make_groq_response(prompt_tokens=100, completion_tokens=100))

    client = make_test_client(handler)
    # Budget is tiny ($0.0001). Max estimated cost with max_tokens=512 on 70b exceeds $0.0001,
    # so the first request reserves all $0.0001 and the second concurrent request must get 402!
    created = client.post(
        "/admin/keys",
        headers={"X-Admin-Key": "admin_test_secret"},
        json={"name": "race-key", "budget_usd": 0.0001},
    ).json()
    headers = {"Authorization": f"Bearer {created['api_key']}"}

    def send_req():
        barrier.wait(timeout=3)
        return client.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": "openai/gpt-oss-120b",
                "max_tokens": 512,
                "messages": [{"role": "user", "content": "race test"}],
            },
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(send_req)
        f2 = pool.submit(send_req)
        statuses = sorted([f1.result().status_code, f2.result().status_code])

    assert statuses == [200, 402]
    usage = client.get("/usage", headers=headers).json()
    assert usage["reserved_usd"] == 0.0
