"""
Auth router (Sprint 3) — register, login, refresh, logout, sessions, current user.

Token model
  - Access token: short-lived JWT sent in the ``Authorization: Bearer`` header.
  - Refresh token: long-lived JWT in an httpOnly cookie, bound to a row in the
    ``sessions`` table via its ``jti``. The session row is the source of truth
    for revocation, so logout / "revoke this device" takes effect immediately.

Policy
  - Argon2id password hashing.
  - Open signup: on a local install the first account is ``admin`` (bootstrap);
    anywhere else sign-up is refused until the operator has created an admin.
    Everyone else is a ``curator``. Trusted-domain (ALLOWED_EMAIL_DOMAINS)
    accounts are approved automatically; others need an admin to approve them
    before first sign-in.
  - Account lockout after LOGIN_MAX_FAILURES consecutive failed logins.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import uuid

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.email import (
    send_admin_new_signup_email,
    send_password_reset_email,
    send_verification_email,
)
from app.core.errors import AppError, AuthError, ForbiddenError, ServiceUnavailableError
from app.core.hibp import password_breach_count
from app.core.limits import client_ip, sliding_window_count
from app.core.metrics import AUTH_FAILURES
from app.core.redis import get_redis
from app.core.security import (
    REFRESH_COOKIE,
    create_access_token,
    create_email_verify_token,
    create_password_reset_token,
    create_refresh_token,
    decode_token,
    hash_password,
    new_jti,
    verify_password,
)
from app.core.security import _pw_fingerprint
from app.core.settings import settings
from app.core.storage import delete_keys
from app.db.models import User
from app.db.session import get_db
from app.repositories import api_tokens as api_tokens_repo
from app.repositories import audit as audit_repo
from app.repositories import sessions as sessions_repo
from app.repositories import studies as studies_repo
from app.repositories import users as users_repo
from app.routers.deps import current_user
from app.schemas.auth import (
    ForgotPasswordRequest,
    LoginRequest,
    MessageResponse,
    RegisterRequest,
    ResendVerificationRequest,
    ResetPasswordRequest,
    SessionOut,
    TokenResponse,
    UserOut,
    VerifyEmailRequest,
)

logger = logging.getLogger("app.auth")
router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


# ── Errors ───────────────────────────────────────────────────────────────────
class AccountPendingError(AppError):
    code = "ACCOUNT_PENDING"
    status_code = 403


class EmailTakenError(AppError):
    code = "EMAIL_TAKEN"
    status_code = 409


class EmailNotVerifiedError(AppError):
    code = "EMAIL_NOT_VERIFIED"
    status_code = 403


class InvalidTokenError(AppError):
    code = "INVALID_TOKEN"
    status_code = 400


class AccountLockedError(AppError):
    code = "ACCOUNT_LOCKED"
    status_code = 429


class WeakPasswordError(AppError):
    code = "WEAK_PASSWORD"
    status_code = 422


class NoAdministratorError(AppError):
    code = "NO_ADMINISTRATOR"
    status_code = 403


# ── Helpers ──────────────────────────────────────────────────────────────────
def _domain_allowed(email: str) -> bool:
    domains = settings.allowed_email_domain_list
    if not domains:
        return False  # empty -> registration closed (invite-only)
    if "*" in domains:
        return True
    return email.split("@")[-1].lower() in domains


def _set_refresh_cookie(
    response: Response,
    token: str,
    *,
    remember: bool = True,
    max_age_sec: int | None = None,
) -> None:
    # remember=False -> session cookie (no max_age): the browser drops it on
    # close, so an unchecked "remember me" doesn't keep the user signed in.
    if max_age_sec is None:
        max_age_sec = settings.refresh_ttl_days * 24 * 3600 if remember else None
    response.set_cookie(
        key=REFRESH_COOKIE,
        value=token,
        max_age=max_age_sec,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/api/v1/auth",
    )


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(REFRESH_COOKIE, path="/api/v1/auth")


async def _audit(
    db: AsyncSession, request: Request, user: User, action: str, **details: object
) -> None:
    """Record an account event with only what the sessions table keeps: the
    account and the caller's IP."""
    await audit_repo.add_audit_entry(
        db,
        study_id=None,
        action=action,
        actor_id=user.id,
        details={"ip": client_ip(request), **details},
    )


async def _issue_tokens(
    db: AsyncSession, response: Response, request: Request, user: User,
    *, remember: bool = True,
) -> tuple[TokenResponse, str]:
    """Create a session, set the refresh cookie, return (token, jti)."""
    jti = new_jti()
    is_anon = bool(getattr(user, "is_anonymous", False))
    await sessions_repo.create_session(
        db,
        user_id=user.id,
        refresh_jti=jti,
        ip=client_ip(request),
        user_agent=request.headers.get("User-Agent"),
    )
    max_age_sec = (
        settings.anonymous_session_ttl_hours * 3600
        if is_anon
        else (settings.refresh_ttl_days * 24 * 3600 if remember else None)
    )
    _set_refresh_cookie(
        response,
        create_refresh_token(
            user_id=user.id, jti=jti, remember=remember, is_anonymous=is_anon
        ),
        remember=remember,
        max_age_sec=max_age_sec,
    )
    access = create_access_token(
        user_id=user.id, role=user.role, email=user.email, is_anonymous=is_anon, sid=jti
    )
    return TokenResponse(access_token=access, user=UserOut.model_validate(user)), jti


# ── Lockout (Redis attempt counter, fail-closed) ─────────────────────────────
# Count and expiry run as one atomic script, so a dropped connection can't leave
# a counter without a TTL (a permanent lockout); it also repairs one that has none.
_COUNT_ATTEMPT = """
local n = redis.call('INCR', KEYS[1])
if redis.call('TTL', KEYS[1]) == -1 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return n
"""


def _lock_key(email: str) -> str:
    return f"login:fail:{email.lower()}"


async def _count_attempt(email: str) -> bool:
    """Count this attempt before the password is checked, so concurrent guesses
    can't all pass the limit. False once the account is locked. While attempts
    can't be counted, nobody signs in."""
    try:
        n = await get_redis().eval(
            _COUNT_ATTEMPT, 1, _lock_key(email), settings.login_lockout_min * 60
        )
    except Exception as exc:
        logger.error("Login lockout check failed; denying login: %s", exc)
        raise ServiceUnavailableError(
            "Sign-in is temporarily unavailable. Please retry shortly."
        ) from exc
    # At least one attempt per window is evaluated, so a 0 limit can't block all logins.
    return int(n) <= max(settings.login_max_failures, 1)


async def _clear_failures(email: str) -> None:
    try:
        await get_redis().delete(_lock_key(email))
    except Exception:
        pass


# ── Account email: per-recipient cooldown + approval notices ─────────────────
async def _within_email_cap(user: User) -> bool:
    """Claim this address's email cooldown (one email per 3600/N seconds); False
    while it runs. Refused requests don't extend it, so nobody can keep a
    victim's inbox blocked. Fail-open if Redis is unavailable."""
    limit = settings.emails_per_recipient_per_hour
    if limit <= 0:
        return True
    key = f"email:recipient:{user.email.lower()}"
    try:
        claimed = await get_redis().set(key, 1, nx=True, ex=max(1, 3600 // limit))
    except Exception as exc:  # noqa: BLE001 — fail open on Redis hiccup
        logger.warning("Email cooldown check skipped (redis unavailable): %s", exc)
        return True
    if not claimed:
        logger.warning("Email cooldown active for user %s; not sending", user.id)
    return bool(claimed)


async def _notify_admins_if_pending(db: AsyncSession, user: User) -> None:
    """Tell admins an account awaits approval. Called once its address is
    verified, so unverified signups can't spam them."""
    if user.approved or not user.is_active:
        return
    for admin_email in await users_repo.list_admin_emails(db):
        await send_admin_new_signup_email(
            to=admin_email, applicant_email=user.email, applicant_name=user.name
        )


# ── Routes ───────────────────────────────────────────────────────────────────
@router.post("/register", response_model=MessageResponse, status_code=201)
async def register(
    body: RegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    # The first account becomes the administrator. Where other people can reach the
    # instance, that would hand it to whoever signs up first each time its database
    # is new, emptied or restored, so there the operator creates that account.
    if not settings.is_local and not await users_repo.has_admin(db):
        raise NoAdministratorError(
            "Sign-up is closed until this instance has an administrator. Its operator "
            "creates one with: docker compose --profile seed run --rm seed (see DEPLOY.md)."
        )

    # The deploy check's domain is reserved, so nobody can plant an account it
    # would adopt or one that hides from the first-admin count.
    if await users_repo.get_by_email(db, body.email) or users_repo.is_deploy_check(body.email):
        raise EmailTakenError("An account with this email already exists.")

    # Reject passwords known to be compromised (HIBP, fail-open on network error).
    if settings.hibp_check and await password_breach_count(body.password) > 0:
        raise WeakPasswordError(
            "This password has appeared in a data breach. Please choose a different one."
        )

    # Registration is open, and everyone is a curator. Trusted-domain accounts
    # are approved automatically; anyone else (e.g. a personal Gmail) may still
    # register but stays pending until an admin approves them. Admin access is
    # always by request + admin approval, regardless of domain.
    approved_domain = _domain_allowed(body.email)
    is_bootstrap = await users_repo.count_users(db) == 0
    role = "admin" if is_bootstrap else "curator"
    approved = is_bootstrap or approved_domain
    admin_requested = body.request_admin and not is_bootstrap

    user = await users_repo.create_user(
        db,
        email=body.email,
        password_hash=hash_password(body.password),
        name=body.name,
        role=role,
        approved=approved,
        admin_requested=admin_requested,
    )
    # The bootstrap admin is auto-verified so the instance is never locked out
    # before email is configured; everyone else must confirm their address.
    if is_bootstrap:
        user.email_verified = True
    await db.commit()

    if is_bootstrap:
        return MessageResponse(message="Admin account created. You can sign in now.")

    token = create_email_verify_token(user_id=user.id, email=user.email)
    await send_verification_email(to=user.email, name=user.name, token=token)
    if approved:
        message = "Account created. Check your email to verify your address before signing in."
    else:
        message = (
            "Account created. Verify your email — then an administrator will approve "
            "your account before you can sign in."
        )
    return MessageResponse(message=message)


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    if not await _count_attempt(body.email):
        raise AccountLockedError("Too many failed attempts. Try again later.")
    user = await users_repo.get_by_email(db, body.email)
    if (
        not user
        or not user.password_hash
        or not verify_password(body.password, user.password_hash)
    ):
        AUTH_FAILURES.inc()
        if (
            user is not None
            and user.password_hash
            and user.is_active
            and user.email_verified
            and user.approved
        ):
            # Only accounts that could sign in are written down, so throwaway
            # sign-ups can't fill the log. Only attempts the lockout counted get
            # here, so each gets at most LOGIN_MAX_FAILURES rows per window.
            await _audit(db, request, user, "auth.sign_in_failed")
            await db.commit()
        raise AuthError("Incorrect email or password.")
    # A correct password ends the run of failures even if sign-in is refused below.
    await _clear_failures(body.email)
    if not user.is_active:
        raise AuthError("This account is disabled.")
    if not user.email_verified:
        # Credentials are valid but the address isn't confirmed yet — block sign-in
        # and let the client offer to resend the verification email.
        raise EmailNotVerifiedError(
            "Please verify your email address before signing in."
        )
    if not user.approved:
        # Verified, but an untrusted-domain account an admin hasn't approved yet.
        raise AccountPendingError(
            "Your account is awaiting administrator approval."
        )
    tokens, _ = await _issue_tokens(db, response, request, user, remember=body.remember)
    await _audit(db, request, user, "auth.sign_in")
    await db.commit()
    return tokens


# ── Email verification + password reset ──────────────────────────────────────
@router.post("/verify-email", response_model=MessageResponse)
async def verify_email(
    body: VerifyEmailRequest,
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    """Confirm an email address from the signed token in the verification link."""
    try:
        payload = decode_token(body.token)
    except jwt.PyJWTError:
        raise InvalidTokenError("This verification link is invalid or has expired.")
    if payload.get("type") != "email_verify":
        raise InvalidTokenError("This verification link is invalid.")
    user = await users_repo.get_by_id(db, int(payload.get("sub", 0)))
    if not user:
        raise InvalidTokenError("This verification link is invalid.")
    if await users_repo.set_email_verified(db, user):
        await db.commit()
        await _notify_admins_if_pending(db, user)
    return MessageResponse(message="Email verified. You can now sign in.")


@router.post("/resend-verification", response_model=MessageResponse)
async def resend_verification(
    body: ResendVerificationRequest,
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    """Resend the verification email. Always returns the same message so it
    can't be used to probe which addresses are registered."""
    user = await users_repo.get_by_email(db, body.email)
    if user and not user.email_verified and await _within_email_cap(user):
        token = create_email_verify_token(user_id=user.id, email=user.email)
        await send_verification_email(to=user.email, name=user.name, token=token)
    return MessageResponse(
        message="If that address needs verification, we've sent a new link.",
    )


@router.post("/forgot-password", response_model=MessageResponse)
async def forgot_password(
    body: ForgotPasswordRequest,
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    """Send a password-reset link. Always returns the same message regardless of
    whether the address exists (no account enumeration)."""
    user = await users_repo.get_by_email(db, body.email)
    if user and user.password_hash and await _within_email_cap(user):
        token = create_password_reset_token(
            user_id=user.id, password_hash=user.password_hash
        )
        await send_password_reset_email(to=user.email, name=user.name, token=token)
    return MessageResponse(
        message="If that address has an account, we've sent a reset link.",
    )


@router.post("/reset-password", response_model=MessageResponse)
async def reset_password(
    body: ResetPasswordRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    """Set a new password from a reset token. The token is single-use: it's bound
    to the old password's fingerprint, so once the password changes it's dead.
    All existing sessions and API tokens are revoked so a leaked link or
    password can't keep access."""
    try:
        payload = decode_token(body.token)
    except jwt.PyJWTError:
        raise InvalidTokenError("This reset link is invalid or has expired.")
    if payload.get("type") != "password_reset":
        raise InvalidTokenError("This reset link is invalid.")
    if settings.hibp_check and await password_breach_count(body.password) > 0:
        raise WeakPasswordError(
            "This password has appeared in a data breach. Please choose a different one."
        )
    user = await users_repo.get_by_id(db, int(payload.get("sub", 0)))
    if not user or payload.get("pwfp") != _pw_fingerprint(user.password_hash):
        raise InvalidTokenError("This reset link is invalid or has already been used.")
    await users_repo.set_password(db, user, hash_password(body.password))
    # Verifying via a reset also confirms control of the inbox.
    newly_verified = await users_repo.set_email_verified(db, user)
    await sessions_repo.revoke_all_for_user(db, user.id)
    await api_tokens_repo.revoke_all_for_user(db, user.id)
    await _audit(db, request, user, "auth.password_reset")
    await db.commit()
    if newly_verified:
        await _notify_admins_if_pending(db, user)
    return MessageResponse(message="Password updated. You can now sign in.")


async def _enforce_anonymous_creation_cap(request: Request) -> None:
    """Cap how many fresh anonymous sessions one IP may mint per hour (fail-open
    if Redis is unavailable) so automated callers cannot flood guest accounts or
    upload storage."""
    limit = settings.anonymous_sessions_per_ip_per_hour
    if limit <= 0:
        return
    window = 3600
    try:
        count = await sliding_window_count(f"anon:create:{client_ip(request)}", window)
    except Exception:  # noqa: BLE001 — fail open on Redis hiccup
        logger.warning("anonymous creation cap check skipped (redis unavailable)")
        return
    if count > limit:
        raise HTTPException(
            status_code=429,
            detail=(
                "Too many guest sessions started from this network in the last hour. "
                "Please sign in with an account or try again later."
            ),
            headers={"Retry-After": str(window)},
        )


@router.post("/anonymous", response_model=TokenResponse, status_code=201)
async def create_anonymous_session(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """Create an isolated, ephemeral no-login session for immediate end-to-end
    harmonization, review, preview, and export (Bioinformatics Application Notes
    requirement).

    The guest principal can only access studies it creates, has conservative
    upload/row/job caps, cannot access admin/federation/shared KB promotion or
    mint API tokens, and is automatically purged after
    ``ANONYMOUS_SESSION_TTL_HOURS`` (default 24h).
    """
    if not settings.anonymous_access_enabled:
        raise ForbiddenError("Anonymous guest sessions are disabled on this instance.")
    await _enforce_anonymous_creation_cap(request)

    token_id = uuid.uuid4().hex[:16]
    user = await users_repo.create_user(
        db,
        email=f"guest+{token_id}@anonymous.local",
        password_hash=None,
        name="Guest Session",
        role="curator",
        approved=True,
        admin_requested=False,
        is_anonymous=True,
    )
    await users_repo.set_email_verified(db, user)
    tokens, _ = await _issue_tokens(db, response, request, user, remember=True)
    await db.commit()
    return tokens


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """Exchange a valid refresh cookie for a new access token, rotating the
    underlying session (old refresh token is revoked)."""
    raw = request.cookies.get(REFRESH_COOKIE)
    if not raw:
        raise AuthError("Missing refresh token.")
    try:
        payload = decode_token(raw)
    except jwt.PyJWTError:
        raise AuthError("Invalid or expired refresh token.")
    if payload.get("type") != "refresh":
        raise AuthError("Wrong token type.")

    session = await sessions_repo.get_active_by_jti(db, payload.get("jti", ""))
    if session is None:
        raise AuthError("Session has been revoked.")
    user = await users_repo.get_by_id(db, int(payload["sub"]))
    if not user or not user.is_active:
        raise AuthError("Account not found or disabled.")
    if getattr(user, "is_anonymous", False):
        cutoff = datetime.now(timezone.utc) - timedelta(
            hours=settings.anonymous_session_ttl_hours
        )
        created = user.created_at
        if created is not None and created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        if created is not None and created < cutoff:
            await sessions_repo.revoke_by_jti(db, session.refresh_jti)
            await db.commit()
            _clear_refresh_cookie(response)
            raise AuthError("Guest session expired. Start a new guest session or sign in.")

    await sessions_repo.revoke_by_jti(db, session.refresh_jti)
    remember = bool(payload.get("remember", True))
    tokens, _ = await _issue_tokens(db, response, request, user, remember=remember)
    await db.commit()
    return tokens


@router.post("/logout", status_code=204)
async def logout(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> Response:
    raw = request.cookies.get(REFRESH_COOKIE)
    if raw:
        try:
            payload = decode_token(raw)
            await sessions_repo.revoke_by_jti(db, payload.get("jti", ""))
            sub = payload.get("sub")
            purged_uploads: list[str] = []
            if sub is not None:
                try:
                    purged_uploads = await studies_repo.purge_anonymous_user(db, int(sub))
                except (TypeError, ValueError):
                    pass
            await db.commit()
            # Failures are logged; the study rows are already gone.
            delete_keys(purged_uploads)
        except jwt.PyJWTError:
            pass
    _clear_refresh_cookie(response)
    response.status_code = 204
    return response


@router.get("/sessions", response_model=list[SessionOut])
async def list_sessions(
    request: Request,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> list[SessionOut]:
    """List the caller's active sessions (devices)."""
    current_jti = None
    raw = request.cookies.get(REFRESH_COOKIE)
    if raw:
        try:
            current_jti = decode_token(raw).get("jti")
        except jwt.PyJWTError:
            current_jti = None

    rows = await sessions_repo.list_for_user(db, user.id)
    out: list[SessionOut] = []
    for s in rows:
        item = SessionOut.model_validate(s)
        item.current = s.refresh_jti == current_jti
        out.append(item)
    return out


@router.delete("/sessions/{session_id}", status_code=204)
async def revoke_session(
    session_id: int,
    request: Request,
    response: Response,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Revoke one of the caller's sessions (remote logout of a device)."""
    if await sessions_repo.revoke(db, user_id=user.id, session_id=session_id):
        await _audit(
            db, request, user, "auth.session_revoked",
            target={"type": "session", "id": session_id},
        )
    await db.commit()
    response.status_code = 204
    return response


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(current_user)) -> UserOut:
    return UserOut.model_validate(user)


@router.post("/request-admin", response_model=UserOut)
async def request_admin(
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    """Let a signed-in curator request admin access for an admin to approve.

    Idempotent — sets the pending flag; no-op for admins.
    """
    if getattr(user, "is_anonymous", False):
        raise ForbiddenError("Create a registered account to request admin access.")
    if user.role == "curator" and not user.admin_requested:
        user.admin_requested = True
        await db.commit()
        await db.refresh(user)
    return UserOut.model_validate(user)

