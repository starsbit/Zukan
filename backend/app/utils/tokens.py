from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from jose import JWTError, jwt

from backend.app.config import settings
from backend.app.services.owner_auth import auth_fingerprint

ALGORITHM = "HS256"


def _create_typed_token(user_id: uuid.UUID, session_id: uuid.UUID, typ: str) -> str:
    return jwt.encode(
        {
            "sub": str(user_id),
            "sid": str(session_id),
            "auth": auth_fingerprint(),
            "typ": typ,
            "exp": datetime.now(UTC)
            + timedelta(minutes=settings.access_token_expire_minutes),
        },
        settings.secret_key,
        algorithm=ALGORITHM,
    )


def _decode_typed_claims(
    token: str, allowed_types: tuple[str | None, ...]
) -> dict | None:
    try:
        claims = jwt.decode(token, settings.secret_key, algorithms=[ALGORITHM])
        if claims.get("typ") not in allowed_types:
            return None
        uuid.UUID(claims["sub"])
        uuid.UUID(claims["sid"])
        if claims.get("auth") != auth_fingerprint():
            return None
        return claims
    except (JWTError, KeyError, ValueError, TypeError):
        return None


def create_access_token(user_id: uuid.UUID, session_id: uuid.UUID) -> str:
    return _create_typed_token(user_id, session_id, "access")


def create_media_token(user_id: uuid.UUID, session_id: uuid.UUID) -> str:
    return _create_typed_token(user_id, session_id, "media")


def create_events_token(user_id: uuid.UUID, session_id: uuid.UUID) -> str:
    return _create_typed_token(user_id, session_id, "events")


def decode_access_claims(token: str) -> dict | None:
    return _decode_typed_claims(token, (None, "access"))


def decode_media_claims(token: str) -> dict | None:
    return _decode_typed_claims(token, ("media",))


def decode_events_claims(token: str) -> dict | None:
    return _decode_typed_claims(token, ("events",))


def decode_access_token(token: str) -> uuid.UUID | None:
    claims = decode_access_claims(token)
    return uuid.UUID(claims["sub"]) if claims else None
