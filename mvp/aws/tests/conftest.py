"""
Fixtures comunes. TODO corre SIN red ni AWS reales:
  - env vars dummy ANTES de importar los modulos (los tokens via env directa
    evitan SSM; POWERTOOLS_IDEMPOTENCY_DISABLED=1 apaga Idempotency),
  - ambos handlers se llaman app.py, asi que se cargan con importlib bajo
    alias distintos (ingest_app / worker_app),
  - los clientes boto3/urllib3 a nivel de modulo se reemplazan por MagicMock.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import importlib.util
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Secret de TEST documentado por Zendesk (solo para desarrollo).
TEST_SECRET = "dGhpc19zZWNyZXRfaXNfZm9yX3Rlc3Rpbmdfb25seQ=="

CANONICAL_PAYLOAD = {
    "ticket_id": "12345",
    "customer_email": "cliente@mail.com",
    "order_id": "ORD-001",
    "status": "solved",
    "subject": "Problema con mi pedido",
}

# Contrato EXACTO de la Orders API (closed_at en SEGUNDOS Unix).
ORDER_RESPONSE = {
    "id": "ORD-001",
    "customer_email": "cliente@mail.com",
    "status": "delivered",
    "amount": 1500.00,
    "closed_at": 1720000000,
}

# --- Entorno ANTES de importar los modulos bajo test -------------------------
_TEST_ENV = {
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "testing",
    "AWS_SECRET_ACCESS_KEY": "testing",
    "AWS_SESSION_TOKEN": "testing",
    "POWERTOOLS_IDEMPOTENCY_DISABLED": "1",
    "ZENDESK_WEBHOOK_SECRET": TEST_SECRET,
    "QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/123456789012/cxc-mvp-ticket-events",
    "ORDERS_API_BASE_URL": "https://orders.test.local/api",
    "ORDERS_API_TOKEN": "test-orders-token",
    "ZENDESK_SUBDOMAIN": "cxctest",
    "ZENDESK_EMAIL": "integraciones@cxctest.com",
    "ZENDESK_API_TOKEN": "test-zendesk-token",
    "SES_FROM_EMAIL": "confirmaciones@test.local",
    "EVENTS_BUCKET": "cxc-mvp-order-events-test",
    "IDEMPOTENCY_TABLE": "cxc-mvp-idempotency",
}
for _key, _value in _TEST_ENV.items():
    os.environ.setdefault(_key, _value)
os.environ["POWERTOOLS_IDEMPOTENCY_DISABLED"] = "1"


def _load_module(alias: str, relative_path: str):
    path = ROOT / relative_path
    spec = importlib.util.spec_from_file_location(alias, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


ingest_app = _load_module("ingest_app", "src/ingest/app.py")
worker_app = _load_module("worker_app", "src/worker/app.py")


# --- Helpers compartidos ------------------------------------------------------
def sign_payload(timestamp: str, body: str, secret: str = TEST_SECRET) -> str:
    digest = hmac.new(
        secret.encode("utf-8"), (timestamp + body).encode("utf-8"), hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


def make_webhook_event(
    body: str,
    *,
    timestamp: str | None = None,
    signature: str | None = None,
    base64_encode: bool = False,
) -> dict:
    """Evento HTTP API v2 minimo con headers de firma de Zendesk."""
    ts = timestamp or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    sig = signature if signature is not None else sign_payload(ts, body)
    return {
        "version": "2.0",
        "routeKey": "POST /webhooks/zendesk",
        "rawPath": "/webhooks/zendesk",
        "headers": {
            "content-type": "application/json",
            "x-zendesk-webhook-signature": sig,
            "x-zendesk-webhook-signature-timestamp": ts,
        },
        "requestContext": {"http": {"method": "POST", "path": "/webhooks/zendesk"}},
        "body": base64.b64encode(body.encode()).decode() if base64_encode else body,
        "isBase64Encoded": base64_encode,
    }


def make_sqs_event(*bodies_with_ids: tuple[str, str]) -> dict:
    records = []
    for message_id, body in bodies_with_ids:
        records.append(
            {
                "messageId": message_id,
                "receiptHandle": "receipt-handle",
                "body": body,
                "attributes": {
                    "ApproximateReceiveCount": "1",
                    "SentTimestamp": "1749470000000",
                    "SenderId": "sender",
                    "ApproximateFirstReceiveTimestamp": "1749470000000",
                },
                "messageAttributes": {},
                "md5OfBody": "",
                "eventSource": "aws:sqs",
                "eventSourceARN": "arn:aws:sqs:us-east-1:123456789012:cxc-mvp-ticket-events",
                "awsRegion": "us-east-1",
            }
        )
    return {"Records": records}


class FakeLambdaContext:
    function_name = "test-function"
    memory_limit_in_mb = 256
    invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:test-function"
    aws_request_id = "00000000-0000-0000-0000-000000000000"

    def get_remaining_time_in_millis(self) -> int:
        return 60000


class FakeHttpResponse:
    """Respuesta minima compatible con urllib3 (status, data, headers)."""

    def __init__(self, status: int, payload=None, headers: dict | None = None):
        self.status = status
        self.data = (
            payload.encode("utf-8")
            if isinstance(payload, str)
            else json.dumps(payload or {}).encode("utf-8")
        )
        self.headers = headers or {}


# --- Fixtures -----------------------------------------------------------------
@pytest.fixture()
def lambda_context():
    return FakeLambdaContext()


@pytest.fixture()
def ingest(monkeypatch):
    """ingest_app con SQS/SSM mockeados y cache de secret limpio."""
    ingest_app._sqs_client = MagicMock()
    ingest_app._ssm_client = MagicMock()
    ingest_app._secret_cache["value"] = None
    ingest_app._secret_cache["fetched_at"] = 0.0
    yield ingest_app
    ingest_app._sqs_client = None
    ingest_app._ssm_client = None


@pytest.fixture()
def worker(monkeypatch):
    """worker_app con SES/S3/SSM/HTTP mockeados (cero red)."""
    original_http = worker_app._http
    worker_app._sesv2_client = MagicMock()
    worker_app._sesv2_client.send_email.return_value = {"MessageId": "ses-message-001"}
    worker_app._s3_client = MagicMock()
    worker_app._ssm_client = MagicMock()
    worker_app._http = MagicMock()
    worker_app._param_cache.clear()
    yield worker_app
    worker_app._http = original_http
    worker_app._sesv2_client = None
    worker_app._s3_client = None
    worker_app._ssm_client = None


@pytest.fixture()
def worker_http_ok(worker):
    """HTTP feliz: Orders API 200 con el contrato exacto; Zendesk Add Tags 200."""

    def dispatch(method, url, **kwargs):
        if method == "GET" and "/orders/" in url:
            return FakeHttpResponse(200, ORDER_RESPONSE)
        if method == "PUT" and url.endswith("/tags"):
            return FakeHttpResponse(200, {"tags": ["confirmacion_enviada"]})
        raise AssertionError(f"Llamada HTTP inesperada: {method} {url}")

    worker._http.request.side_effect = dispatch
    return worker
