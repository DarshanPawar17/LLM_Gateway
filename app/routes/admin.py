from decimal import Decimal

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import VirtualKey
from app.routes.chat import get_db
from app.schemas import CreateKeyRequest, CreateKeyResponse, KeySummary
from app.security import admin_key_header, generate_virtual_key, require_admin_key

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/keys", response_model=CreateKeyResponse, status_code=status.HTTP_201_CREATED)
def create_virtual_key(
    payload: CreateKeyRequest,
    request: Request,
    x_admin_key: str | None = Depends(admin_key_header),
    db: Session = Depends(get_db),
):
    """Create a new virtual key with a USD budget cap. Raw key is returned once."""
    require_admin_key(request.app.state.settings, x_admin_key)

    raw_key, key_prefix, key_hash = generate_virtual_key()
    record = VirtualKey(
        name=payload.name.strip(),
        key_prefix=key_prefix,
        key_hash=key_hash,
        budget_usd=payload.budget_usd,
    )
    db.add(record)
    db.commit()
    db.refresh(record)

    return CreateKeyResponse(
        id=record.id,
        name=record.name,
        key_prefix=record.key_prefix,
        api_key=raw_key,
        budget_usd=float(record.budget_usd),
        created_at=record.created_at,
    )


@router.get("/keys", response_model=list[KeySummary])
def list_virtual_keys(
    request: Request,
    x_admin_key: str | None = Depends(admin_key_header),
    db: Session = Depends(get_db),
):
    """List virtual keys and remaining budgets (never returns hashes or raw keys)."""
    require_admin_key(request.app.state.settings, x_admin_key)
    rows = db.execute(select(VirtualKey).order_by(VirtualKey.created_at.desc())).scalars().all()
    summaries: list[KeySummary] = []
    for row in rows:
        remaining = max(
            Decimal("0"),
            Decimal(row.budget_usd) - Decimal(row.spent_usd) - Decimal(row.reserved_usd),
        )
        summaries.append(
            KeySummary(
                id=row.id,
                name=row.name,
                key_prefix=row.key_prefix,
                budget_usd=float(row.budget_usd),
                spent_usd=float(row.spent_usd),
                reserved_usd=float(row.reserved_usd),
                remaining_usd=float(remaining),
                is_active=row.is_active,
                created_at=row.created_at,
            )
        )
    return summaries
