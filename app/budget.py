from dataclasses import dataclass
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import begin_write_tx, fetch_virtual_key_for_update
from app.models import UsageLog, VirtualKey


@dataclass(frozen=True)
class Reservation:
    key_id: str
    key_prefix: str
    reserved_usd: Decimal


def reserve_budget(db: Session, key_hash: str, estimated_max_cost: Decimal) -> Reservation:
    """Atomically verify key auth and reserve budget before calling the LLM provider."""
    begin_write_tx(db)
    key = fetch_virtual_key_for_update(db, key_hash)
    if key is None:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error": {"code": "invalid_api_key", "message": "Invalid virtual API key."}},
        )
    if not key.is_active:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"error": {"code": "key_disabled", "message": "Virtual API key is disabled."}},
        )

    available = Decimal(key.budget_usd) - Decimal(key.spent_usd) - Decimal(key.reserved_usd)
    if available <= Decimal("0"):
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={
                "error": {
                    "code": "budget_exceeded",
                    "message": "Virtual key budget exhausted. Request blocked.",
                    "budget_usd": float(key.budget_usd),
                    "spent_usd": float(key.spent_usd),
                }
            },
        )

    reserve_amount = min(available, max(estimated_max_cost, Decimal("0.00000001")))
    key.reserved_usd = Decimal(key.reserved_usd) + reserve_amount
    db.commit()
    return Reservation(key_id=key.id, key_prefix=key.key_prefix, reserved_usd=reserve_amount)


def settle_budget_and_log(
    db: Session,
    *,
    reservation: Reservation,
    request_id: str,
    requested_model: str,
    served_model: str,
    provider: str,
    fallback_used: bool,
    tokens_in: int,
    tokens_out: int,
    actual_cost_usd: Decimal,
    status_code: int,
    latency_ms: int,
) -> Decimal:
    """Release reserved amount, record actual spend, and persist usage log synchronously."""
    begin_write_tx(db)
    stmt = select(VirtualKey).where(VirtualKey.id == reservation.key_id)
    if db.bind and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    key = db.execute(stmt).scalar_one()

    new_reserved = Decimal(key.reserved_usd) - reservation.reserved_usd
    key.reserved_usd = max(Decimal("0"), new_reserved)
    key.spent_usd = Decimal(key.spent_usd) + actual_cost_usd

    log_entry = UsageLog(
        key_id=key.id,
        request_id=request_id,
        requested_model=requested_model,
        served_model=served_model,
        provider=provider,
        fallback_used=fallback_used,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=actual_cost_usd,
        status_code=status_code,
        latency_ms=latency_ms,
    )
    db.add(log_entry)
    db.commit()

    remaining = Decimal(key.budget_usd) - Decimal(key.spent_usd) - Decimal(key.reserved_usd)
    return max(Decimal("0"), remaining)
