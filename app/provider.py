import asyncio
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import Settings

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


@dataclass(frozen=True)
class ProviderResult:
    body: dict[str, Any]
    served_model: str
    fallback_used: bool
    tokens_in: int
    tokens_out: int


class GatewayUpstreamError(Exception):
    """Sanitized upstream error raised when provider calls fail."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class GroqProviderClient:
    """Async Groq proxy with strict timeouts, transient retries, and model fallback."""

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.http_client = http_client

    async def _post_chat(self, model: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.settings.groq_api_key:
            raise GatewayUpstreamError(
                status_code=503,
                code="provider_unconfigured",
                message="Upstream provider key is not configured on the gateway.",
            )

        url = f"{self.settings.groq_base_url.rstrip('/')}/chat/completions"
        upstream_payload = {**payload, "model": model, "stream": False}
        headers = {
            "Authorization": f"Bearer {self.settings.groq_api_key}",
            "Content-Type": "application/json",
        }
        try:
            response = await self.http_client.post(
                url,
                json=upstream_payload,
                headers=headers,
                timeout=self.settings.upstream_timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise _RetryableError("Upstream provider timed out.") from exc
        except httpx.RequestError as exc:
            raise _RetryableError("Network error reaching upstream provider.") from exc

        if response.status_code in RETRYABLE_STATUS_CODES:
            raise _RetryableError(f"Upstream provider returned transient HTTP {response.status_code}.")

        if response.status_code >= 400:
            raise GatewayUpstreamError(
                status_code=400 if response.status_code < 500 else 502,
                code="upstream_rejected",
                message=_sanitize_upstream_error(response),
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise GatewayUpstreamError(
                status_code=502,
                code="invalid_upstream_response",
                message="Upstream provider returned non-JSON response.",
            ) from exc

        if not isinstance(data, dict) or "choices" not in data:
            raise GatewayUpstreamError(
                status_code=502,
                code="invalid_upstream_response",
                message="Upstream provider response missing choices.",
            )
        return data

    async def chat_completion(self, requested_model: str, payload: dict[str, Any]) -> ProviderResult:
        """Execute chat completion with retry + secondary-model fallback policy."""
        attempts = 1 + max(0, self.settings.max_retries)
        last_retryable: Exception | None = None

        for attempt in range(attempts):
            try:
                data = await self._post_chat(requested_model, payload)
                return _to_result(data, served_model=requested_model, fallback_used=False)
            except _RetryableError as exc:
                last_retryable = exc
                if attempt + 1 < attempts:
                    await asyncio.sleep(0.25 * (2**attempt))

        fallback_model = self.settings.fallback_model
        if fallback_model and fallback_model != requested_model:
            try:
                data = await self._post_chat(fallback_model, payload)
                return _to_result(data, served_model=fallback_model, fallback_used=True)
            except _RetryableError as exc:
                last_retryable = exc

        raise GatewayUpstreamError(
            status_code=503,
            code="upstream_unavailable",
            message=f"Primary and fallback models failed: {last_retryable}",
        )


class _RetryableError(Exception):
    pass


def _to_result(data: dict[str, Any], *, served_model: str, fallback_used: bool) -> ProviderResult:
    usage = data.get("usage") or {}
    tokens_in = int(usage.get("prompt_tokens") or 0)
    tokens_out = int(usage.get("completion_tokens") or 0)
    return ProviderResult(
        body=data,
        served_model=served_model,
        fallback_used=fallback_used,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
    )


def _sanitize_upstream_error(response: httpx.Response) -> str:
    try:
        err_json = response.json()
        msg = err_json.get("error", {}).get("message")
        if isinstance(msg, str) and msg.strip():
            return f"Upstream error ({response.status_code}): {msg[:300]}"
    except ValueError:
        pass
    return f"Upstream provider rejected request with HTTP {response.status_code}."
