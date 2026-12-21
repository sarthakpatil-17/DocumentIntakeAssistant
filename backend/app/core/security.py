from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from typing import Any
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
import jwt

from app.core.config import Settings, get_settings


_password_hasher = PasswordHasher()
MIN_JWT_SECRET_LENGTH = 32


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    if not plain_password:
        raise ValueError("Password cannot be empty.")
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    if not plain_password or not password_hash:
        return False
    try:
        return _password_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    """Check whether stored Argon2id parameters should be upgraded."""
    return _password_hasher.check_needs_rehash(password_hash)


def _require_jwt_secret(settings: Settings) -> str:
    secret = settings.jwt_secret_key
    if not secret or len(secret) < MIN_JWT_SECRET_LENGTH:
        raise RuntimeError(
            f"JWT_SECRET_KEY must be configured with at least {MIN_JWT_SECRET_LENGTH} characters."
        )
    return secret


def create_access_token(
    user_id: UUID,
    settings: Settings | None = None,
    expires_delta: timedelta | None = None,
) -> tuple[str, int]:
    """Create a short-lived signed JWT access token and return (token, expires_in_seconds)."""
    cfg = settings or get_settings()
    secret = _require_jwt_secret(cfg)
    now = datetime.now(timezone.utc)
    delta = expires_delta or timedelta(minutes=cfg.access_token_expire_minutes)
    exp = now + delta
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "type": "access",
        "jti": str(uuid4()),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    token = jwt.encode(payload, secret, algorithm=cfg.jwt_algorithm)
    return token, max(int(delta.total_seconds()), 1)


def decode_access_token(token: str, settings: Settings | None = None) -> dict[str, Any]:
    """Verify and decode a JWT access token. Raises jwt.InvalidTokenError on failure."""
    cfg = settings or get_settings()
    secret = _require_jwt_secret(cfg)
    payload = jwt.decode(
        token,
        secret,
        algorithms=[cfg.jwt_algorithm],
        options={"require": ["sub", "exp", "iat", "type", "jti"]},
    )
    if payload.get("type") != "access":
        raise jwt.InvalidTokenError("Token is not an access token.")
    return payload


def generate_refresh_token() -> str:
    """Generate a high-entropy opaque refresh token."""
    return secrets.token_urlsafe(48)


def hash_refresh_token(raw_token: str) -> str:
    """Return SHA-256 hex digest of an opaque refresh token for database storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
