"""Tests del mini-cliente zd.py (sin red: session mockeada)."""

from unittest.mock import MagicMock, patch

import pytest

from zd import ZendeskAPIError, ZendeskClient


def _make_client(session):
    return ZendeskClient(
        subdomain="acme",
        email="agente@acme.com",
        api_token="t0ken",
        session=session,
    )


def _response(status_code, headers=None, payload=None):
    response = MagicMock()
    response.status_code = status_code
    response.headers = headers or {}
    response.content = b"{}" if payload is not None else b""
    response.json.return_value = payload
    response.text = ""
    return response


def test_auth_uses_email_slash_token_scheme():
    session = MagicMock()
    session.headers = {}
    client = _make_client(session)
    assert session.auth == ("agente@acme.com/token", "t0ken")
    assert client.base_url == "https://acme.zendesk.com"


def test_every_request_carries_the_10s_timeout():
    session = MagicMock()
    session.headers = {}
    session.request.return_value = _response(200, payload={"ok": True})

    _make_client(session).get("/api/v2/webhooks")

    assert session.request.call_args.kwargs["timeout"] == 10.0


def test_429_honors_retry_after_with_60s_clamp():
    session = MagicMock()
    session.headers = {}
    session.request.side_effect = [
        _response(429, headers={"Retry-After": "93"}),
        _response(200, payload={"ok": True}),
    ]

    with patch("zd.time.sleep") as sleep:
        data = _make_client(session).get("/api/v2/triggers")

    sleep.assert_called_once_with(60.0)  # 93s -> clamp a 60s
    assert data == {"ok": True}
    assert session.request.call_count == 2


def test_non_429_error_raises_without_retry():
    session = MagicMock()
    session.headers = {}
    session.request.return_value = _response(404)
    session.request.return_value.text = "Not Found"

    with pytest.raises(ZendeskAPIError) as excinfo:
        _make_client(session).get("/api/v2/webhooks/nope/signing_secret")

    assert excinfo.value.status_code == 404
    assert session.request.call_count == 1
