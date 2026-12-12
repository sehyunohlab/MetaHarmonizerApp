"""
Auth dependencies shared across routers.

``current_user`` resolves the Bearer access token to a ``User``. ``require_role``
builds a dependency that additionally enforces a minimum role. When
``AUTH_MODE=none`` (local dev / CI without auth) a synthetic admin user is
returned so protected routes stay reachable.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AuthError, ForbiddenError
from app.core.security import API_TOKEN_PREFIX, decode_token, hash_api_token
from app.core.settings import settings
from app.db.models import User
from app.db.session import get_db
from app.repositories import api_tokens as api_tokens_repo
from app.repositories import sessions as sessions_repo
from app.repositories import studies as studies_repo
from app.repositories import users as users_repo

# Role hierarchy: higher number = more privilege.
ROLE_RANK = {"curator": 1, "admin": 2}

# Stable identity for the AUTH_MODE=none admin.
_DEV_ADMIN_EMAIL = "dev@localhost"


async def _ensure_dev_admin(db: AsyncSession) -> User:
    """Return the real, persisted admin used when AUTH_MODE=none.

    A purely synthetic in-memory user (id=0) can authenticate, but anything it
    owns -- e.g. ``studies.owner_id`` -- is a foreign key into ``users.id`` and
    would fail with a FK violation on insert. So fetch-or-create a genuine row
    the first time and reuse it after. It has no password (login is disabled).
    """
    user = await users_repo.get_by_email(db, _DEV_ADMIN_EMAIL)
    if user is None:
        try:
            user = await users_repo.create_user(
                db,
                email=_DEV_ADMIN_EMAIL,
                password_hash=None,
                name="Dev (auth disabled)",
                role="admin",
                approved=True,
            )
            await users_repo.set_email_verified(db, user)
            await db.commit()
        except IntegrityError:
            # A concurrent first request already created it -- reuse that row.
            await db.rollback()
            user = await users_repo.get_by_email(db, _DEV_ADMIN_EMAIL)
    return user


# Routes allowed for read-only personal API tokens even though they use POST
# (WebSocket ticket minting is a read-only progress-stream handshake).
_READ_TOKEN_POST_ALLOWLIST = frozenset({"/api/v1/ws/ticket"})


async def _user_from_api_token(request: Request, db: AsyncSession, token: str) -> User:
    """Resolve a personal API token (Bearer ``mh_...``) to its owner."""
    record = await api_tokens_repo.get_active_by_hash(db, hash_api_token(token))
    if record is None:
        raise AuthError("Invalid or revoked API token.")
    user = await users_repo.get_by_id(db, record.user_id)
    if not user or not user.is_active:
        raise AuthError("Account not found or disabled.")
    if (
        record.scope == "read"
        and request.method not in ("GET", "HEAD", "OPTIONS")
        and request.url.path not in _READ_TOKEN_POST_ALLOWLIST
    ):
        raise ForbiddenError("This API token is read-only.")
    request.state.user_id = user.id
    request.state.token_scope = record.scope  # "read" | "write"
    return user


async def api_token_owner_id(token: str) -> int | None:
    """Owner id of an active personal API token, else ``None``.

    Wired into the rate limiter in app/main.py so API-token callers are
    budgeted per user rather than per IP.
    """
    from app.db.session import SessionLocal

    async with SessionLocal() as db:
        record = await api_tokens_repo.get_active_by_hash(db, hash_api_token(token))
    return record.user_id if record is not None else None


async def current_user(request: Request, db: AsyncSession = Depends(get_db)) -> User:
    """Resolve the authenticated user from a Bearer credential.

    Accepts either a short-lived access JWT or a personal API token
    (``mh_...``). When ``AUTH_MODE=none`` a synthetic admin is returned.
    """
    if settings.auth_mode == "none":
        user = await _ensure_dev_admin(db)
        request.state.user_id = user.id
        request.state.token_scope = "write"
        return user

    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        raise AuthError("Missing bearer token.")
    token = auth[7:]

    if token.startswith(API_TOKEN_PREFIX):
        return await _user_from_api_token(request, db, token)

    try:
        payload = decode_token(token)
    except jwt.PyJWTError:
        raise AuthError("Invalid or expired token.")
    if payload.get("type") != "access":
        raise AuthError("Wrong token type.")

    user = await users_repo.get_by_id(db, int(payload["sub"]))
    if not user or not user.is_active:
        raise AuthError("Account not found or disabled.")
    if getattr(user, "is_anonymous", False) and settings.anonymous_session_ttl_hours > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(
            hours=settings.anonymous_session_ttl_hours
        )
        created = user.created_at
        if created is not None and created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        if created is not None and created < cutoff:
            raise AuthError("Guest session expired. Start a new guest session or sign in.")
    request.state.user_id = user.id
    request.state.is_anonymous = bool(getattr(user, "is_anonymous", False))
    request.state.session_id = payload.get("sid")
    # Interactive sessions have full write scope.
    request.state.token_scope = "write"
    return user


def require_role(minimum: str):
    """Return a dependency that requires at least ``minimum`` role."""
    threshold = ROLE_RANK[minimum]

    async def _checker(user: User = Depends(current_user)) -> User:
        if minimum == "admin" and getattr(user, "is_anonymous", False):
            raise ForbiddenError("Anonymous sessions cannot access admin routes.")
        if ROLE_RANK.get(user.role, 0) < threshold:
            raise ForbiddenError(f"Requires '{minimum}' role or higher.")
        return user

    return _checker


async def require_registered_user(user: User = Depends(current_user)) -> User:
    """Reject ephemeral anonymous guest sessions on account-only features."""
    if getattr(user, "is_anonymous", False):
        raise ForbiddenError(
            "Sign in with a registered account to use this feature."
        )
    return user


async def require_live_session(
    request: Request,
    user: User = Depends(require_registered_user),
    db: AsyncSession = Depends(get_db),
) -> User:
    """For minting lasting credentials: the access token's sign-in session must
    still be live, so one that outlives a password reset or force sign-out (or
    an API token) can't mint a new credential."""
    if settings.auth_mode == "none":
        return user
    sid = getattr(request.state, "session_id", None)
    if not sid or await sessions_repo.get_active_by_jti(db, sid) is None:
        raise AuthError("This needs a live sign-in session. Sign in again.")
    return user


def ensure_study_visible(
    study: dict | None, user: User, *, detail: str = "Study not found"
) -> dict:
    """Per-owner isolation guard for a fetched study row.

    Every upload is one curator's private study (two curators never share one,
    even for the same file). Return the study only when the caller may see it —
    they own it, it is unowned (local/dev studies carry a NULL owner, only
    visible to registered users), or they are an admin. Anonymous guest
    sessions are strictly isolated to studies they own. Otherwise raise 404
    (never 403) so another owner's study — and the sequential mapping ids
    behind it — cannot be probed for existence.
    """
    owner = (study or {}).get("owner_id")
    if getattr(user, "is_anonymous", False):
        if study is not None and owner is not None and owner == user.id:
            return study
        raise HTTPException(status_code=404, detail=detail)
    if study is not None and (
        owner is None or owner == user.id or getattr(user, "role", None) == "admin"
    ):
        return study
    raise HTTPException(status_code=404, detail=detail)


async def owned_study(
    study_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Path dependency: fetch ``study_id`` and enforce per-owner visibility.

    Use on study-scoped reads so a curator only ever sees their own studies.
    Returns the study dict (so the handler needn't re-query).
    """
    return ensure_study_visible(await studies_repo.get_study(db, study_id), user)


def actor_label(user: User) -> str:
    """Human-readable label for audit rows (the user's name, else email)."""
    return getattr(user, "name", None) or getattr(user, "email", None) or "user"


def require_scope(scope: str):
    """Return a dependency requiring a token scope (``read`` < ``write``).

    Interactive (JWT) sessions always have ``write``; API tokens carry the
    scope chosen at creation time.
    """

    async def _checker(request: Request, user: User = Depends(current_user)) -> User:
        granted = getattr(request.state, "token_scope", "write")
        if scope == "write" and granted != "write":
            raise ForbiddenError("This API token is read-only.")
        return user

    return _checker
