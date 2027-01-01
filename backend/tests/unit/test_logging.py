"""Outgoing requests leave no password hash and no uploaded value in the API's log."""

from __future__ import annotations

import hashlib
import io
import logging

import httpx
import pytest
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from app.core.hibp import password_breach_count
from app.core.logging import configure_logging


@pytest.fixture
def api_log():
    """The log as the API process writes it, at its most verbose."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    configure_logging("debug")
    log = io.StringIO()
    root.handlers[0].setStream(log)
    logging.getLogger("app").debug("captured")
    assert "captured" in log.getvalue()
    yield log
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.mark.parametrize("reason", ["HTTP 503", "ConnectError"])
async def test_failed_breach_check_is_logged_without_the_password_hash(
    monkeypatch, api_log, reason
):
    requested = []

    def answer(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        if reason == "ConnectError":
            raise httpx.ConnectError(f"cannot reach {request.url}")
        return httpx.Response(503)

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(answer), **kwargs),
    )
    chosen = "a phrase nobody has breached"
    await password_breach_count(chosen)

    prefix = hashlib.sha1(chosen.encode()).hexdigest().upper()[:5]
    assert requested == [f"/range/{prefix}"]
    assert reason in api_log.getvalue()
    assert prefix not in api_log.getvalue()


def test_retried_lookup_keeps_the_uploaded_value_out_of_the_log(api_log):
    # As the engine's NCI client does it: the cell value is the query, and
    # urllib3 warns with the whole URL before each retry.
    session = requests.Session()
    session.mount("http://", HTTPAdapter(max_retries=Retry(total=1, backoff_factor=0)))
    with pytest.raises(requests.ConnectionError):
        session.get("http://127.0.0.1:9/search", params={"term": "UploadedValue"}, timeout=2)

    assert "UploadedValue" not in api_log.getvalue()
