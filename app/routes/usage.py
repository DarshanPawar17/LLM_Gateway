from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import UsageLog, VirtualKey
from app.routes.chat import get_db
from app.schemas import UsageLogEntry, UsageResponse
from app.security import (
    admin_key_header,
    bearer_auth_header,
    extract_bearer_token,
    hash_virtual_key,
    require_admin_key,
)

router = APIRouter(tags=["usage"])


@router.get("/usage", response_model=UsageResponse)
def get_usage(
    request: Request,
    key: str | None = Query(default=None, description="Virtual key ID, raw key, or prefix (requires X-Admin-Key)"),
    authorization: str | None = Depends(bearer_auth_header),
    x_admin_key: str | None = Depends(admin_key_header),
    db: Session = Depends(get_db),
):
    """Answer 'how much has key X spent?' via admin key lookup or caller's own Bearer key."""
    settings = request.app.state.settings
    target_key: VirtualKey | None = None

    if key is not None:
        require_admin_key(settings, x_admin_key)
        if not key.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"error": {"code": "missing_key_param", "message": "Provide ?key=<key_id|raw_key|prefix>."}},
            )
        target_key = _find_key_for_admin(db, key.strip())
    elif authorization is not None:
        raw_key = extract_bearer_token(authorization)
        target_key = db.execute(
            select(VirtualKey).where(VirtualKey.key_hash == hash_virtual_key(raw_key))
        ).scalar_one_or_none()
    elif x_admin_key is not None:
        require_admin_key(settings, x_admin_key)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": {"code": "missing_key_param", "message": "Provide ?key=<key_id|raw_key|prefix>."}},
        )
    else:
        extract_bearer_token(None)

    if target_key is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "key_not_found", "message": "Virtual key not found."}},
        )

    totals = db.execute(
        select(
            func.count(UsageLog.id),
            func.coalesce(func.sum(UsageLog.tokens_in), 0),
            func.coalesce(func.sum(UsageLog.tokens_out), 0),
        ).where(UsageLog.key_id == target_key.id)
    ).one()

    recent_rows = (
        db.execute(
            select(UsageLog)
            .where(UsageLog.key_id == target_key.id)
            .order_by(UsageLog.created_at.desc())
            .limit(20)
        )
        .scalars()
        .all()
    )

    remaining = max(
        Decimal("0"),
        Decimal(target_key.budget_usd) - Decimal(target_key.spent_usd) - Decimal(target_key.reserved_usd),
    )

    return UsageResponse(
        key_id=target_key.id,
        name=target_key.name,
        key_prefix=target_key.key_prefix,
        budget_usd=float(target_key.budget_usd),
        spent_usd=float(target_key.spent_usd),
        reserved_usd=float(target_key.reserved_usd),
        remaining_usd=float(remaining),
        total_requests=int(totals[0] or 0),
        total_tokens_in=int(totals[1] or 0),
        total_tokens_out=int(totals[2] or 0),
        recent_requests=[
            UsageLogEntry(
                request_id=row.request_id,
                requested_model=row.requested_model,
                served_model=row.served_model,
                provider=row.provider,
                fallback_used=row.fallback_used,
                tokens_in=row.tokens_in,
                tokens_out=row.tokens_out,
                cost_usd=float(row.cost_usd),
                status_code=row.status_code,
                latency_ms=row.latency_ms,
                created_at=row.created_at,
            )
            for row in recent_rows
        ],
    )


def _find_key_for_admin(db: Session, identifier: str) -> VirtualKey | None:
    by_id = db.execute(select(VirtualKey).where(VirtualKey.id == identifier)).scalar_one_or_none()
    if by_id is not None:
        return by_id
    by_hash = db.execute(
        select(VirtualKey).where(VirtualKey.key_hash == hash_virtual_key(identifier))
    ).scalar_one_or_none()
    if by_hash is not None:
        return by_hash
    return db.execute(select(VirtualKey).where(VirtualKey.key_prefix == identifier)).scalar_one_or_none()
