from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=32000)


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "model": "openai/gpt-oss-120b",
                "messages": [{"role": "user", "content": "Say hello in 5 words."}],
                "max_tokens": 256,
                "stream": False,
            }
        }
    )

    model: str | None = None
    messages: list[ChatMessage] = Field(min_length=1, max_length=50)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=512, ge=1, le=4096)
    stream: bool = False


class CreateKeyRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "name": "demo-client",
                "budget_usd": 0.05,
            }
        }
    )

    name: str = Field(min_length=1, max_length=120)
    budget_usd: Decimal = Field(gt=Decimal("0"), le=Decimal("1000"))


class CreateKeyResponse(BaseModel):
    id: str
    name: str
    key_prefix: str
    api_key: str
    budget_usd: float
    created_at: datetime


class KeySummary(BaseModel):
    id: str
    name: str
    key_prefix: str
    budget_usd: float
    spent_usd: float
    reserved_usd: float
    remaining_usd: float
    is_active: bool
    created_at: datetime


class UsageLogEntry(BaseModel):
    request_id: str
    requested_model: str
    served_model: str
    provider: str
    fallback_used: bool
    tokens_in: int
    tokens_out: int
    cost_usd: float
    status_code: int
    latency_ms: int
    created_at: datetime


class UsageResponse(BaseModel):
    key_id: str
    name: str
    key_prefix: str
    budget_usd: float
    spent_usd: float
    reserved_usd: float
    remaining_usd: float
    total_requests: int
    total_tokens_in: int
    total_tokens_out: int
    recent_requests: list[UsageLogEntry]
