"""
Idempotency + rate-limit middleware (spec §6.1, §6.4).

IdempotencyMiddleware
  Mutating routes that a curator might retry (POST /studies, /harmonize,
  /federation/import) accept an ``Idempotency-Key`` header. The first response
  is cached in Redis for 24h keyed by (route, key); a retry replays the cached
  response instead of re-running the work.

RateLimitMiddleware
  Sliding-window limiter backed by a Redis sorted set. Authenticated callers get
  a higher budget than anonymous ones. On limit, returns 429 with ``Retry-After``
  and the unified error envelope.

Availability note: if Redis is unreachable, both middlewares **fail open**
(allow the request, log a warning) so a cache blip degrades one feature rather
than taking the app down. The spec's stricter "fail closed" stance can be
enabled later via settings if required.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable

import jwt
from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.errors import error_envelope
from app.core.redis import get_redis
from app.core.security import API_TOKEN_PREFIX, decode_token
from app.core.settings import settings

logger = logging.getLogger("app.ratelimit")

# Resolves a personal API token to its owner's user id (None if not active).
ApiTokenOwner = Callable[[str], Awaitable[int | None]]

IDEMPOTENCY_HEADER = "Idempotency-Key"
IDEMPOTENT_ROUTES = ("/studies", "/harmonize", "/federation/import")
IDEMPOTENCY_TTL_SECONDS = 24 * 60 * 60
ACTIVE_USERS_KEY = "ops:active-users:5m"
ACTIVE_USERS_WINDOW_SECONDS = 5 * 60

# Paths exempt from rate limiting. These are authenticated, high-frequency, and
# not unauthenticated brute-force vectors:
#   - /auth/refresh fires on every page load and is gated by a valid refresh
#     cookie; counting it would log legitimate users out on reload.
#   - /jobs/ is polled while a study is processing (live progress).
# Login/register stay limited.
RATE_LIMIT_EXEMPT_PREFIXES = (
    "/healthz",
    "/readyz",
    "/health/engine",
    "/api/v1/config",
    "/api/v1/auth/refresh",
    "/api/v1/jobs/",
)


def client_ip(request: Request) -> str:
    """Resolve the caller IP behind Caddy's reverse proxy.

    Caddy appends the TCP peer address to ``X-Forwarded-For``; taking the
    rightmost entry prevents clients behind a single proxy from spoofing their
    own leftmost header while giving each external user an independent bucket
    instead of collapsing everyone onto Caddy's Docker bridge IP.
    """
    fwd = request.headers.get("X-Forwarded-For")
    if fwd:
        parts = [part.strip() for part in fwd.split(",") if part.strip()]
        if parts:
            return parts[-1]
    return request.client.host if request.client else "unknown"


def _is_rate_limit_exempt(request: Request) -> bool:
    path = request.url.path
    if path.startswith(RATE_LIMIT_EXEMPT_PREFIXES):
        return True
    # Public read-only sample catalog / downloads do not consume the 20/min
    # anti-brute-force auth budget (mutations like POST /samples/{id}/harmonize
    # still require an authenticated session and remain rate-limited).
    if request.method == "GET" and (
        path == "/api/v1/samples"
        or (path.startswith("/api/v1/samples/") and path.endswith("/download"))
    ):
        return True
    return False


async def _client_id(
    request: Request, api_token_owner: ApiTokenOwner | None
) -> tuple[str, str]:
    """Return ``(identity, tier)`` where tier is ``'auth'``, ``'guest'``, or ``'anon'``."""
    user = getattr(request.state, "user_id", None)
    if user:
        is_guest = bool(getattr(request.state, "is_anonymous", False))
        return f"user:{user}", ("guest" if is_guest else "auth")

    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        token = auth[7:]
        if token.startswith(API_TOKEN_PREFIX):
            owner_id = await api_token_owner(token) if api_token_owner else None
            if owner_id is not None:
                return f"user:{owner_id}", "auth"
        else:
            try:
                payload = decode_token(token)
                if payload.get("type") == "access" and payload.get("sub"):
                    tier = "guest" if payload.get("anon") else "auth"
                    return f"user:{int(payload['sub'])}", tier
            except (jwt.PyJWTError, TypeError, ValueError):
                pass

    ip = client_ip(request)
    if settings.auth_mode == "none":
        return f"dev:{ip}", "auth"
    return f"ip:{ip}", "anon"


def _add_window_hit(pipe, key: str, window: int, now: float) -> None:
    """Queue one hit on ``key``'s sliding window; the pipeline's third result
    is then the number of hits inside the window."""
    pipe.zremrangebyscore(key, 0, now - window)
    # Member must be globally unique per request. Using id(request)
    # is unsafe: CPython reuses the address of a freed Request across
    # sequential calls and time.time() has coarse resolution on some
    # platforms, so {now}:{id(request)} can collide and make zadd
    # overwrite an existing member — under-counting the window and
    # letting callers exceed the limit (fails open). A uuid4 token
    # guarantees each request adds a distinct member.
    pipe.zadd(key, {f"{now}:{uuid.uuid4().hex}": now})
    pipe.zcard(key)
    pipe.expire(key, window)


async def sliding_window_count(key: str, window: int) -> int:
    """Record one hit on ``key``'s sliding window and return the hits in it.
    Raises if Redis is unavailable; callers decide to fail open."""
    async with get_redis().pipeline(transaction=True) as pipe:
        _add_window_hit(pipe, key, window, time.time())
        results = await pipe.execute()
    return int(results[2])


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, api_token_owner: ApiTokenOwner | None = None) -> None:
        super().__init__(app)
        self.api_token_owner = api_token_owner

    async def dispatch(self, request: Request, call_next):
        identity, tier = await _client_id(request, self.api_token_owner)
        is_auth = tier in ("auth", "guest")
        if _is_rate_limit_exempt(request):
            if is_auth:
                now = time.time()
                try:
                    r = get_redis()
                    async with r.pipeline(transaction=True) as pipe:
                        pipe.zremrangebyscore(
                            ACTIVE_USERS_KEY, 0, now - ACTIVE_USERS_WINDOW_SECONDS
                        )
                        pipe.zadd(ACTIVE_USERS_KEY, {identity: now})
                        pipe.expire(ACTIVE_USERS_KEY, ACTIVE_USERS_WINDOW_SECONDS * 2)
                        await pipe.execute()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("active-user tracking skipped (redis unavailable): %s", exc)
            return await call_next(request)

        window = settings.rate_limit_window_sec
        if tier == "auth":
            limit = settings.rate_limit_auth
        elif tier == "guest":
            limit = settings.rate_limit_guest
        else:
            limit = settings.rate_limit_anon
        now = time.time()
        key = f"ratelimit:{identity}"

        try:
            r = get_redis()
            async with r.pipeline(transaction=True) as pipe:
                _add_window_hit(pipe, key, window, now)
                if is_auth:
                    pipe.zremrangebyscore(
                        ACTIVE_USERS_KEY, 0, now - ACTIVE_USERS_WINDOW_SECONDS
                    )
                    pipe.zadd(ACTIVE_USERS_KEY, {identity: now})
                    pipe.expire(ACTIVE_USERS_KEY, ACTIVE_USERS_WINDOW_SECONDS * 2)
                results = await pipe.execute()
                count = results[2]
        except Exception as exc:  # noqa: BLE001 — fail open on Redis trouble
            logger.warning("rate-limit check skipped (redis unavailable): %s", exc)
            return await call_next(request)

        if count > limit:
            rid = getattr(request.state, "request_id", "")
            return JSONResponse(
                status_code=429,
                content=error_envelope(
                    "RATE_LIMITED",
                    "Too many requests.",
                    details={"limit": limit, "window_seconds": window},
                    request_id=rid,
                ),
                headers={"Retry-After": str(window)},
            )
        return await call_next(request)


class IdempotencyMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, api_token_owner: ApiTokenOwner | None = None) -> None:
        super().__init__(app)
        self.api_token_owner = api_token_owner

    async def dispatch(self, request: Request, call_next):
        key = request.headers.get(IDEMPOTENCY_HEADER)
        applies = (
            request.method == "POST"
            and key
            and any(request.url.path.endswith(r) or r in request.url.path for r in IDEMPOTENT_ROUTES)
        )
        if not applies:
            return await call_next(request)

        # Scope idempotency strictly to the verified authenticated principal so
        # unauthenticated callers cannot replay cached responses before route
        # auth runs and tenants cannot collide or poison each other's keys.
        identity, tier = await _client_id(request, self.api_token_owner)
        if tier == "anon":
            return await call_next(request)

        cache_key = f"idem:{identity}:{request.url.path}:{key}"
        try:
            r = get_redis()
            cached = await r.get(cache_key)
        except Exception as exc:  # noqa: BLE001 — fail open
            logger.warning("idempotency lookup skipped (redis unavailable): %s", exc)
            return await call_next(request)

        if cached:
            data = json.loads(cached)
            return Response(
                content=data["body"],
                status_code=data["status"],
                media_type=data.get("media_type", "application/json"),
                headers={"Idempotent-Replayed": "true"},
            )

        response = await call_next(request)

        # Only cache successful, fully-buffered responses.
        body = b""
        async for chunk in response.body_iterator:
            body += chunk
        if 200 <= response.status_code < 300:
            try:
                await get_redis().set(
                    cache_key,
                    json.dumps(
                        {
                            "status": response.status_code,
                            "body": body.decode("utf-8", "replace"),
                            "media_type": response.media_type,
                            "hash": hashlib.sha256(body).hexdigest(),
                        }
                    ),
                    ex=IDEMPOTENCY_TTL_SECONDS,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("idempotency store skipped (redis unavailable): %s", exc)

        return Response(
            content=body,
            status_code=response.status_code,
            media_type=response.media_type,
            headers=dict(response.headers),
        )


def install_limits(app, *, api_token_owner: ApiTokenOwner | None) -> None:
    """Attach rate-limit + idempotency middleware (registered inside the
    request-id scope set by install_observability). ``api_token_owner`` maps a
    personal API token to its owner so token callers are limited and
    idempotency-scoped per user."""
    app.add_middleware(IdempotencyMiddleware, api_token_owner=api_token_owner)
    app.add_middleware(RateLimitMiddleware, api_token_owner=api_token_owner)
