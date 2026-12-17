import time
import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.budget import reserve_budget, settle_budget_and_log
from app.pricing import calculate_cost_usd, estimate_max_cost_usd, is_supported_model, supported_models
from app.provider import GatewayUpstreamError, GroqProviderClient
from app.schemas import ChatCompletionRequest
from app.security import bearer_auth_header, extract_bearer_token, hash_virtual_key

router = APIRouter(tags=["chat"])


def get_db(request: Request):
    session_factory = request.app.state.session_factory
    with session_factory() as session:
        yield session


@router.post("/v1/chat/completions")
async def chat_completions(
    payload: ChatCompletionRequest,
    request: Request,
    response: Response,
    authorization: str | None = Depends(bearer_auth_header),
    db: Session = Depends(get_db),
):
    if payload.stream:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": {
                    "code": "streaming_not_supported",
                    "message": "Non-streaming mode only so token accounting and fallback remain atomic.",
                }
            },
        )

    settings = request.app.state.settings
    requested_model = payload.model or settings.default_model
    if not is_supported_model(requested_model):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": {
                    "code": "unsupported_model",
                    "message": f"Unsupported model '{requested_model}'. Supported: {supported_models()}",
                }
            },
        )

    raw_key = extract_bearer_token(authorization)
    key_hash = hash_virtual_key(raw_key)

    effective_max_tokens = min(payload.max_tokens or 512, settings.max_tokens_cap)
    messages_dict = [m.model_dump() for m in payload.messages]
    estimated_cost = estimate_max_cost_usd(requested_model, messages_dict, effective_max_tokens)

    reservation = reserve_budget(db, key_hash, estimated_cost)
    request_id = f"req_{uuid.uuid4().hex[:16]}"
    started = time.perf_counter()

    upstream_body: dict = {
        "messages": messages_dict,
        "max_tokens": effective_max_tokens,
    }
    if payload.temperature is not None:
        upstream_body["temperature"] = payload.temperature

    provider: GroqProviderClient = request.app.state.provider
    try:
        result = await provider.chat_completion(requested_model, upstream_body)
    except GatewayUpstreamError as exc:
        latency_ms = int((time.perf_counter() - started) * 1000)
        settle_budget_and_log(
            db,
            reservation=reservation,
            request_id=request_id,
            requested_model=requested_model,
            served_model=requested_model,
            provider="groq",
            fallback_used=False,
            tokens_in=0,
            tokens_out=0,
            actual_cost_usd=Decimal("0"),
            status_code=exc.status_code,
            latency_ms=latency_ms,
        )
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": {"code": exc.code, "message": exc.message}},
        ) from exc
    except Exception as exc:
        latency_ms = int((time.perf_counter() - started) * 1000)
        settle_budget_and_log(
            db,
            reservation=reservation,
            request_id=request_id,
            requested_model=requested_model,
            served_model=requested_model,
            provider="groq",
            fallback_used=False,
            tokens_in=0,
            tokens_out=0,
            actual_cost_usd=Decimal("0"),
            status_code=500,
            latency_ms=latency_ms,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"error": {"code": "internal_error", "message": "Unexpected gateway error."}},
        ) from exc

    latency_ms = int((time.perf_counter() - started) * 1000)
    actual_cost = calculate_cost_usd(result.served_model, result.tokens_in, result.tokens_out)
    remaining_usd = settle_budget_and_log(
        db,
        reservation=reservation,
        request_id=request_id,
        requested_model=requested_model,
        served_model=result.served_model,
        provider="groq",
        fallback_used=result.fallback_used,
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
        actual_cost_usd=actual_cost,
        status_code=200,
        latency_ms=latency_ms,
    )

    response.headers["X-Gateway-Request-Id"] = request_id
    response.headers["X-Gateway-Model-Used"] = result.served_model
    response.headers["X-Gateway-Fallback-Used"] = str(result.fallback_used).lower()
    response.headers["X-Gateway-Cost-Usd"] = f"{actual_cost:.8f}"
    response.headers["X-Gateway-Remaining-Usd"] = f"{remaining_usd:.8f}"

    return result.body
