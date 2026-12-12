"""The API refuses an oversized request body before reading it.

FastAPI reads a request body before the route's dependencies run, so without a
cap an anonymous client could make the API spool a multi-GB upload to disk (or
buffer it in memory) before the auth check answered 401.
"""

from __future__ import annotations

import pytest

from app.core.settings import settings
from app.engine_adapter import _ontology

pytestmark = pytest.mark.asyncio

_BOUNDARY = "body-limit-test"
_FORM = (
    f"--{_BOUNDARY}\r\n"
    'Content-Disposition: form-data; name="file"; filename="study.csv"\r\n'
    "Content-Type: text/csv\r\n\r\n"
    "SEX\r\nFemale\r\n"
    f"--{_BOUNDARY}--\r\n"
).encode()


async def _post_upload(declared_length: int) -> tuple[int, bool]:
    """Send a small form to ``POST /api/v1/harmonize`` of the full app, without
    a token, declaring ``declared_length`` body bytes. Returns the response
    status and whether the app read the body."""
    from app.main import app

    pending = [{"type": "http.request", "body": _FORM, "more_body": False}]
    body_read = False

    async def receive():
        nonlocal body_read
        body_read = True
        return pending.pop() if pending else {"type": "http.disconnect"}

    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/v1/harmonize",
        "raw_path": b"/api/v1/harmonize",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"test"),
            (b"content-type", f"multipart/form-data; boundary={_BOUNDARY}".encode()),
            (b"content-length", str(declared_length).encode()),
        ],
        "client": ("198.51.100.7", 50000),
        "server": ("test", 80),
    }
    await app(scope, receive, send)
    return sent[0]["status"], body_read


async def test_an_oversized_upload_is_refused_before_it_is_read_or_authenticated(monkeypatch):
    monkeypatch.setattr(_ontology, "runtime_asset_error", lambda **_: None)

    status, body_read = await _post_upload(10 * 1024**3)

    assert status == 413
    assert not body_read


async def test_an_upload_at_the_size_cap_still_reaches_auth(monkeypatch):
    monkeypatch.setattr(_ontology, "runtime_asset_error", lambda **_: None)

    status, body_read = await _post_upload(settings.max_upload_mb * 1024 * 1024 + 64 * 1024)

    assert status == 401
    assert body_read
