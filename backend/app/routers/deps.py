import uuid
from datetime import UTC, datetime
from fastapi import Depends, Request
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.config import settings
from backend.app.database import get_db
from backend.app.errors.error import AppError
from backend.app.models.auth import AuthSession, User
from backend.app.services.auth import AuthService
from backend.app.utils.tokens import (
    decode_access_claims,
    decode_events_claims,
    decode_media_claims,
)

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)
MEDIA_COOKIE_NAME = "zukan_media_token"
EVENTS_COOKIE_NAME = "zukan_events_token"


async def authenticate_session_claims(
    db: AsyncSession, claims: dict | None
) -> User | None:
    if not claims:
        return None
    session = await db.get(AuthSession, uuid.UUID(claims["sid"]))
    if (
        not session
        or session.revoked
        or session.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC)
    ):
        return None
    return await AuthService(db).get_user_by_id(uuid.UUID(claims["sub"]))


async def current_user(
    token: str | None = Depends(oauth2_scheme), db: AsyncSession = Depends(get_db)
) -> User:
    if token:
        user = await authenticate_session_claims(db, decode_access_claims(token))
        if user:
            return user
        if token.startswith("zk_"):
            user = await AuthService(db).get_user_by_api_key(token)
            if user:
                return user
    raise AppError(
        status_code=401, code="not_authenticated", detail="Not authenticated"
    )


admin_user = current_user


async def docs_user(
    request: Request,
    token: str | None = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    return await current_user(token or request.cookies.get("zukan_docs"), db)


async def _authenticate_scoped_cookie_or_bearer(
    *,
    request: Request,
    token: str | None,
    db: AsyncSession,
    cookie_name: str,
    claims_decoder,
) -> User:
    if token:
        return await current_user(token, db)
    scoped_cookie = request.cookies.get(cookie_name)
    if scoped_cookie:
        user = await authenticate_session_claims(db, claims_decoder(scoped_cookie))
        if user:
            return user
        raise AppError(
            status_code=401, code="not_authenticated", detail="Not authenticated"
        )
    if settings.demo_mode:
        user = await db.scalar(select(User))
        if user is not None:
            return user
    raise AppError(
        status_code=401, code="not_authenticated", detail="Not authenticated"
    )


async def get_current_user_for_media_asset(
    request: Request,
    token: str | None = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    return await _authenticate_scoped_cookie_or_bearer(
        request=request,
        token=token,
        db=db,
        cookie_name=MEDIA_COOKIE_NAME,
        claims_decoder=decode_media_claims,
    )


async def authenticate_events_with_db(request: Request, db: AsyncSession) -> User:
    auth_header = request.headers.get("authorization", "")
    token = (
        auth_header[7:].strip()
        if auth_header.lower().startswith("bearer ")
        else None
    )
    return await _authenticate_scoped_cookie_or_bearer(
        request=request,
        token=token,
        db=db,
        cookie_name=EVENTS_COOKIE_NAME,
        claims_decoder=decode_events_claims,
    )
