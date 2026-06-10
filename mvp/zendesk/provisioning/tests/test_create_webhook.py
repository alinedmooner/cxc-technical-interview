"""Tests de idempotencia de create_webhook (sin red: client mockeado)."""

from unittest.mock import MagicMock

from create_webhook import (
    DEFAULT_WEBHOOK_NAME,
    build_webhook_definition,
    ensure_webhook,
    fetch_signing_secret,
    find_webhook_by_name,
)
from zd import ZendeskAPIError

TARGET_URL = "https://tunel.example.com/api/webhooks/zendesk"

EXISTING_WEBHOOK = {
    "id": "01ABCDEF",
    "name": DEFAULT_WEBHOOK_NAME,
    "endpoint": "https://viejo.example.com/hook",
    "http_method": "POST",
    "request_format": "json",
    "status": "active",
}


def _client_with_webhooks(webhooks):
    """Mock de ZendeskClient cuyo GET de /api/v2/webhooks devuelve una pagina."""
    client = MagicMock()
    client.base_url = "https://acme.zendesk.com"
    client.get.return_value = {"webhooks": webhooks, "links": {"next": None}}
    return client


def test_ensure_webhook_creates_when_missing():
    client = _client_with_webhooks([])
    client.post.return_value = {
        "webhook": {"id": "01NEW", "name": DEFAULT_WEBHOOK_NAME}
    }

    webhook = ensure_webhook(client, DEFAULT_WEBHOOK_NAME, TARGET_URL)

    client.post.assert_called_once_with(
        "/api/v2/webhooks",
        json=build_webhook_definition(DEFAULT_WEBHOOK_NAME, TARGET_URL),
    )
    client.put.assert_not_called()
    assert webhook["id"] == "01NEW"


def test_ensure_webhook_is_idempotent_updates_existing_by_name():
    """Si ya existe un webhook con el mismo nombre: PUT (update), nunca POST."""
    client = _client_with_webhooks([EXISTING_WEBHOOK])
    client.put.return_value = {}

    webhook = ensure_webhook(client, DEFAULT_WEBHOOK_NAME, TARGET_URL)

    client.put.assert_called_once_with(
        f"/api/v2/webhooks/{EXISTING_WEBHOOK['id']}",
        json=build_webhook_definition(DEFAULT_WEBHOOK_NAME, TARGET_URL),
    )
    client.post.assert_not_called()
    assert webhook["id"] == EXISTING_WEBHOOK["id"]
    assert webhook["endpoint"] == TARGET_URL


def test_find_webhook_requires_exact_name_match():
    """El filtro del API es "contains": el match exacto se hace del lado nuestro."""
    parecido = dict(EXISTING_WEBHOOK, id="01OTRO", name=DEFAULT_WEBHOOK_NAME + "-v2")
    client = _client_with_webhooks([parecido])

    assert find_webhook_by_name(client, DEFAULT_WEBHOOK_NAME) is None


def test_webhook_definition_is_canonical():
    definition = build_webhook_definition(DEFAULT_WEBHOOK_NAME, TARGET_URL)
    webhook = definition["webhook"]
    assert webhook["name"] == "cxc-mvp-ticket-solved"
    assert webhook["endpoint"] == TARGET_URL
    assert webhook["http_method"] == "POST"
    assert webhook["request_format"] == "json"
    assert webhook["status"] == "active"
    assert webhook["subscriptions"] == ["conditional_ticket_events"]


def test_fetch_signing_secret_returns_none_on_404():
    client = MagicMock()
    client.get.side_effect = ZendeskAPIError(404, "Not Found")

    assert fetch_signing_secret(client, "01ABCDEF") is None


def test_fetch_signing_secret_returns_secret():
    client = MagicMock()
    client.get.return_value = {
        "signing_secret": {"algorithm": "SHA256", "secret": "s3cr3t"}
    }

    assert fetch_signing_secret(client, "01ABCDEF") == "s3cr3t"
