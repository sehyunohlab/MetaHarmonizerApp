"""
Cross-cutting HTTP middleware and exception handlers.

- RequestIdMiddleware: assigns/propagates a request id (honours an inbound
  ``X-Request-ID``), stores it in the logging contextvar, and echoes it on the
  response header.
- Exception handlers: every error response uses the unified envelope
  (spec §6.1) and includes the request id, so a user-visible failure is one
  grep away from its logs.

Registered in app/main.py via ``install_observability``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.errors import AppError, error_envelope
from app.core.logging import request_id_ctx

REQUEST_ID_HEADER = "X-Request-ID"


class RequestIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        rid = request.headers.get(REQUEST_ID_HEADER) or f"req_{uuid.uuid4().hex}"
        token = request_id_ctx.set(rid)
        request.state.request_id = rid
        try:
            response = await call_next(request)
        finally:
            request_id_ctx.reset(token)
        response.headers[REQUEST_ID_HEADER] = rid
        return response


# Static hardening headers applied to *every* response (including errors). The
# edge proxy sets its own, but the app must be safe behind any proxy (or none).
# Content-Security-Policy for the SPA is set at the proxy; these protect the API
# + docs surface. ``setdefault`` so a proxy/route override always wins.
_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), browsing-topics=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "X-XSS-Protection": "0",  # disable the legacy, buggy XSS auditor (modern best practice)
}


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        for key, value in _SECURITY_HEADERS.items():
            response.headers.setdefault(key, value)
        # HSTS only when the request actually arrived over TLS (directly or via
        # the proxy's X-Forwarded-Proto), so we never advertise it on plain-HTTP
        # dev where a browser would pin an un-servable https upgrade.
        proto = request.headers.get("x-forwarded-proto", request.url.scheme)
        if proto == "https":
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=63072000; includeSubDomains"
            )
        return response


class EngineReadinessMiddleware:
    """Reject harmonization before Starlette reads a multipart request body.

    ``readiness_error`` returns a user-facing reason the engine can't run, or
    ``None`` when it is ready. app/main.py wires it to the engine-status
    service, keeping core free of engine imports.
    """

    def __init__(self, app, readiness_error: Callable[[], str | None]):
        self.app = app
        self.readiness_error = readiness_error

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] == "http"
            and scope["method"] == "POST"
            and scope["path"] == "/api/v1/harmonize"
        ):
            if message := self.readiness_error():
                request_headers = dict(scope.get("headers", []))
                rid = request_headers.get(b"x-request-id", b"").decode() or (
                    f"req_{uuid.uuid4().hex}"
                )
                headers = {
                    "Retry-After": "30",
                    REQUEST_ID_HEADER: rid,
                    **_SECURITY_HEADERS,
                }
                response = JSONResponse(
                    status_code=503,
                    content=error_envelope(
                        "SERVICE_UNAVAILABLE",
                        message,
                        request_id=rid,
                    ),
                    headers=headers,
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _rid(request: Request) -> str:
    return getattr(request.state, "request_id", "") or request_id_ctx.get()


async def _app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    headers = {}
    if getattr(exc, "retry_after", None):
        headers["Retry-After"] = str(exc.retry_after)
    return JSONResponse(
        status_code=exc.status_code,
        content=error_envelope(exc.code, exc.message, details=exc.details, request_id=_rid(request)),
        headers=headers,
    )


async def _db_unavailable_handler(request: Request, exc: Exception) -> JSONResponse:
    # Postgres blip / connection loss -> degrade to 503 (retryable) instead of a
    # bare 500, so a brief outage doesn't look like an app crash.
    return JSONResponse(
        status_code=503,
        content=error_envelope(
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please retry shortly.",
            request_id=_rid(request),
        ),
        headers={"Retry-After": "5"},
    )


async def _http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=error_envelope("HTTP_ERROR", str(exc.detail), request_id=_rid(request)),
        headers=exc.headers,
    )


async def _validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content=error_envelope(
            "VALIDATION_ERROR",
            "Request validation failed.",
            details={"errors": jsonable_encoder(exc.errors())},
            request_id=_rid(request),
        ),
    )


async def _unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=500,
        content=error_envelope("INTERNAL_ERROR", "Internal server error.", request_id=_rid(request)),
    )


def install_observability(app: FastAPI) -> None:
    """Attach request-id middleware + unified error handlers."""
    from sqlalchemy.exc import InterfaceError, OperationalError

    app.add_middleware(RequestIdMiddleware)
    app.add_exception_handler(AppError, _app_error_handler)
    app.add_exception_handler(OperationalError, _db_unavailable_handler)
    app.add_exception_handler(InterfaceError, _db_unavailable_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_handler)
    app.add_exception_handler(Exception, _unhandled_handler)
