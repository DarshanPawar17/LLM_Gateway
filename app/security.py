import hashlib
import hmac
import secrets

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings

bearer_scheme = HTTPBearer(auto_error=False, description="Gateway virtual key (vk_live_...)")
admin_key_scheme = APIKeyHeader(name="X-Admin-Key", auto_error=False, description="Admin secret key")


def hash_virtual_key(raw_key: str) -> str:
    """Return SHA-256 hex digest of a high-entropy virtual API key."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_virtual_key() -> tuple[str, str, str]:
    """Generate (raw_key, key_prefix, key_hash) for a new virtual key."""
    raw_key = f"vk_live_{secrets.token_urlsafe(24)}"
    key_prefix = raw_key[:16]
    return raw_key, key_prefix, hash_virtual_key(raw_key)


def extract_bearer_token(authorization: str | None) -> str:
    """Parse Authorization: Bearer <token> header strictly."""
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error": {"code": "missing_api_key", "message": "Authorization header required."}},
        )
    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error": {"code": "invalid_auth_header", "message": "Use Authorization: Bearer <virtual_key>."}},
        )
    return parts[1].strip()


def require_admin_key(settings: Settings, x_admin_key: str | None) -> None:
    """Verify the X-Admin-Key header using constant-time comparison."""
    if not settings.admin_api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": {"code": "admin_unconfigured", "message": "Admin key is not configured on server."}},
        )
    if not x_admin_key or not hmac.compare_digest(x_admin_key, settings.admin_api_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error": {"code": "invalid_admin_key", "message": "Invalid or missing X-Admin-Key header."}},
        )


def bearer_auth_header(
    request: Request,
    _credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> str | None:
    return request.headers.get("Authorization")


def admin_key_header(x_admin_key: str | None = Depends(admin_key_scheme)) -> str | None:
    return x_admin_key
