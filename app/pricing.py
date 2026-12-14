from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

QUANT_8 = Decimal("0.00000001")
ONE_MILLION = Decimal("1000000")


@dataclass(frozen=True)
class ModelPrice:
    input_per_1m_usd: Decimal
    output_per_1m_usd: Decimal


# Server-side pricing table (USD per 1M tokens) for active Groq chat models.
MODEL_PRICING: dict[str, ModelPrice] = {
    "openai/gpt-oss-120b": ModelPrice(
        input_per_1m_usd=Decimal("0.33"),
        output_per_1m_usd=Decimal("0.71"),
    ),
    "openai/gpt-oss-20b": ModelPrice(
        input_per_1m_usd=Decimal("0.17"),
        output_per_1m_usd=Decimal("0.36"),
    ),
    "qwen/qwen3.8-27b": ModelPrice(
        input_per_1m_usd=Decimal("0.80"),
        output_per_1m_usd=Decimal("4.00"),
    ),
}


def is_supported_model(model: str) -> bool:
    return model in MODEL_PRICING


def supported_models() -> list[str]:
    return sorted(MODEL_PRICING.keys())


def calculate_cost_usd(model: str, tokens_in: int, tokens_out: int) -> Decimal:
    """Compute exact USD cost from token counts rounded to 8 decimal places."""
    price = MODEL_PRICING[model]
    in_cost = (Decimal(max(0, tokens_in)) * price.input_per_1m_usd) / ONE_MILLION
    out_cost = (Decimal(max(0, tokens_out)) * price.output_per_1m_usd) / ONE_MILLION
    return (in_cost + out_cost).quantize(QUANT_8, rounding=ROUND_HALF_UP)


def estimate_max_cost_usd(model: str, messages: list[dict[str, str]], max_tokens: int) -> Decimal:
    """Conservative pre-flight cost estimate used to reserve budget before calling the provider."""
    total_chars = sum(len(m.get("content", "")) for m in messages)
    # ~3 chars/token + per-message framing overhead gives a safe upper-bound prompt estimate.
    estimated_in_tokens = max(1, (total_chars // 3) + (len(messages) * 6))
    return calculate_cost_usd(model, estimated_in_tokens, max_tokens)
