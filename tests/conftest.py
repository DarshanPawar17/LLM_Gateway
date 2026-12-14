from pathlib import Path
from typing import Callable

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def make_groq_response(
    content: str = "Hello from mock Groq!",
    model: str = "openai/gpt-oss-120b",
    prompt_tokens: int = 10,
    completion_tokens: int = 20,
) -> dict:
    return {
        "id": "chatcmpl-mock123",
        "object": "chat.completion",
        "created": 1700000000,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


@pytest.fixture
def make_test_client(tmp_path: Path):
    created_clients: list[tuple[TestClient, httpx.AsyncClient]] = []

    def _factory(handler: Callable[[httpx.Request], httpx.Response], **setting_overrides):
        db_path = tmp_path / "test_gateway.db"
        cfg = Settings(
            groq_api_key="gsk_test_secret_upstream_key",
            admin_api_key="admin_test_secret",
            database_url=f"sqlite:///{db_path.as_posix()}",
            max_retries=1,
            upstream_timeout_seconds=2.0,
            **setting_overrides,
        )
        transport = httpx.MockTransport(handler)
        async_client = httpx.AsyncClient(transport=transport)
        app = create_app(settings=cfg, http_client=async_client)
        tc = TestClient(app)
        tc.__enter__()
        created_clients.append((tc, async_client))
        return tc

    yield _factory

    for tc, _ac in created_clients:
        tc.__exit__(None, None, None)
