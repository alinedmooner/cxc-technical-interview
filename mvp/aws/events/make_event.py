#!/usr/bin/env python3
"""
Regenera events/zendesk_solved.json: evento HTTP API v2 con payload canonico y
firma HMAC valida (secret de test documentado por Zendesk).

Uso (la firma queda fresca para pasar el anti-replay de 300s en sam local):
    python3 events/make_event.py
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import datetime, timezone
from pathlib import Path

# Secret de TEST documentado por Zendesk (solo para desarrollo local).
TEST_SECRET = "dGhpc19zZWNyZXRfaXNfZm9yX3Rlc3Rpbmdfb25seQ=="

# Payload canonico del webhook (JSON body custom del trigger).
PAYLOAD = {
    "ticket_id": "12345",
    "customer_email": "cliente@mail.com",
    "order_id": "ORD-001",
    "status": "solved",
    "subject": "Problema con mi pedido",
}


def sign(secret: str, timestamp: str, body: str) -> str:
    digest = hmac.new(
        secret.encode("utf-8"), (timestamp + body).encode("utf-8"), hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


def build_event(timestamp: str | None = None) -> dict:
    ts = timestamp or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = json.dumps(PAYLOAD)
    signature = sign(TEST_SECRET, ts, body)
    return {
        "version": "2.0",
        "routeKey": "POST /webhooks/zendesk",
        "rawPath": "/webhooks/zendesk",
        "rawQueryString": "",
        "headers": {
            "content-type": "application/json",
            "user-agent": "Zendesk Webhook",
            "x-zendesk-webhook-signature": signature,
            "x-zendesk-webhook-signature-timestamp": ts,
        },
        "requestContext": {
            "accountId": "123456789012",
            "apiId": "api-id",
            "domainName": "api-id.execute-api.us-east-1.amazonaws.com",
            "http": {
                "method": "POST",
                "path": "/webhooks/zendesk",
                "protocol": "HTTP/1.1",
                "sourceIp": "192.0.2.10",
                "userAgent": "Zendesk Webhook",
            },
            "requestId": "id-example",
            "routeKey": "POST /webhooks/zendesk",
            "stage": "$default",
            "time": ts,
            "timeEpoch": int(datetime.now(timezone.utc).timestamp() * 1000),
        },
        "body": body,
        "isBase64Encoded": False,
    }


if __name__ == "__main__":
    target = Path(__file__).with_name("zendesk_solved.json")
    target.write_text(json.dumps(build_event(), indent=2) + "\n", encoding="utf-8")
    print(f"Evento regenerado: {target}")
