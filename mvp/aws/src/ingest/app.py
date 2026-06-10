"""
Ingest Lambda — recibe el webhook de Zendesk (ticket SOLVED), verifica la firma
HMAC del webhook, aplica anti-replay, valida el payload canonico y encola el
evento en SQS. Responde 202 {"queued": true} en bien menos de 1 segundo
(Zendesk corta a los 12s y reintenta; este endpoint debe ser rapido y la
deduplicacion real la hace el worker con idempotencia por ticket_id).

Decisiones:
  - SOLO stdlib + boto3 (que ya viene en el runtime de Lambda): el paquete de
    despliegue queda vacio de dependencias => cold start minimo para el unico
    componente que esta en la ruta sincrona del webhook. Por eso NO se usa
    Powertools Parameters aqui; el cache del secret es un dict a nivel de
    modulo con TTL simple (mismo efecto, cero dependencias). Justificacion
    completa en el README.
  - Verificacion de firma de Zendesk: base64(HMAC-SHA256(secret,
    timestamp + raw_body)) comparada con hmac.compare_digest (tiempo
    constante). El raw body se toma TAL CUAL llego (ojo con isBase64Encoded):
    re-serializar el JSON rompe la firma.
  - Anti-replay: el header X-Zendesk-Webhook-Signature-Timestamp es ISO 8601;
    se parsea con datetime.fromisoformat y se rechaza si |now - ts| > 300s.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from datetime import datetime, timezone

import boto3  # provisto por el runtime de Lambda; no se empaqueta

QUEUE_URL = os.environ.get("QUEUE_URL", "")
WEBHOOK_SECRET_PARAM = os.environ.get(
    "ZENDESK_WEBHOOK_SECRET_PARAM", "/cxc-mvp/zendesk/webhook-secret"
)
REPLAY_TOLERANCE_SECONDS = 300
SECRET_CACHE_TTL_SECONDS = 300
REQUIRED_KEYS = ("ticket_id", "customer_email", "order_id")

# Clientes y cache a nivel de modulo: se reusan entre invocaciones "warm".
_sqs_client = None
_ssm_client = None
_secret_cache: dict = {"value": None, "fetched_at": 0.0}


def _sqs():
    global _sqs_client
    if _sqs_client is None:
        _sqs_client = boto3.client("sqs")
    return _sqs_client


def _ssm():
    global _ssm_client
    if _ssm_client is None:
        _ssm_client = boto3.client("ssm")
    return _ssm_client


def get_webhook_secret() -> str:
    """
    Devuelve el secret del webhook. Orden de resolucion:
      1) env ZENDESK_WEBHOOK_SECRET (tests / sam local; NUNCA en produccion),
      2) cache de modulo (TTL 300s) para no pegarle a SSM en cada invocacion,
      3) SSM Parameter Store (SecureString) /cxc-mvp/zendesk/webhook-secret.
    """
    direct = os.environ.get("ZENDESK_WEBHOOK_SECRET")
    if direct:
        return direct
    now = time.monotonic()
    if (
        _secret_cache["value"] is not None
        and (now - _secret_cache["fetched_at"]) < SECRET_CACHE_TTL_SECONDS
    ):
        return _secret_cache["value"]
    response = _ssm().get_parameter(Name=WEBHOOK_SECRET_PARAM, WithDecryption=True)
    secret = response["Parameter"]["Value"]
    _secret_cache["value"] = secret
    _secret_cache["fetched_at"] = now
    return secret


def extract_raw_body(event: dict) -> bytes:
    """Raw body del evento HTTP API v2. Si isBase64Encoded, decodificar ANTES de firmar/parsear."""
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        return base64.b64decode(body)
    return body.encode("utf-8")


def verify_signature(secret: str, timestamp: str, raw_body: bytes, signature: str) -> bool:
    """base64(HMAC-SHA256(secret, timestamp + raw_body)) == X-Zendesk-Webhook-Signature."""
    digest = hmac.new(
        secret.encode("utf-8"),
        timestamp.encode("utf-8") + raw_body,
        hashlib.sha256,
    ).digest()
    expected = base64.b64encode(digest).decode("utf-8")
    return hmac.compare_digest(expected, signature or "")


def timestamp_is_fresh(timestamp: str, *, now: datetime | None = None) -> bool:
    """Anti-replay: el timestamp (ISO 8601) debe estar a <= 300s de ahora."""
    try:
        parsed = datetime.fromisoformat(timestamp)
    except (TypeError, ValueError):
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    reference = now or datetime.now(timezone.utc)
    return abs((reference - parsed).total_seconds()) <= REPLAY_TOLERANCE_SECONDS


def _response(status_code: int, payload: dict) -> dict:
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(payload),
    }


def handler(event: dict, context) -> dict:
    # HTTP API v2 entrega los headers en minusculas, pero normalizamos por si acaso.
    headers = {key.lower(): value for key, value in (event.get("headers") or {}).items()}
    signature = headers.get("x-zendesk-webhook-signature", "")
    timestamp = headers.get("x-zendesk-webhook-signature-timestamp", "")
    raw_body = extract_raw_body(event)

    # 1) Firma primero (401 sin dar pistas), luego frescura del timestamp.
    secret = get_webhook_secret()
    if not verify_signature(secret, timestamp, raw_body, signature):
        return _response(401, {"error": "invalid signature"})
    if not timestamp_is_fresh(timestamp):
        return _response(401, {"error": "stale or invalid timestamp"})

    # 2) Payload canonico del trigger: ticket_id, customer_email, order_id
    #    requeridos; status y subject opcionales.
    try:
        payload = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return _response(400, {"error": "body is not valid JSON"})
    if not isinstance(payload, dict):
        return _response(400, {"error": "body must be a JSON object"})
    missing = [key for key in REQUIRED_KEYS if not payload.get(key)]
    if missing:
        return _response(400, {"error": "missing required keys", "missing": missing})

    # 3) Encolar el body tal cual (el worker re-valida) con atributos para
    #    filtrado/observabilidad sin parsear el body.
    _sqs().send_message(
        QueueUrl=QUEUE_URL,
        MessageBody=raw_body.decode("utf-8"),
        MessageAttributes={
            "ticket_id": {"DataType": "String", "StringValue": str(payload["ticket_id"])},
            "order_id": {"DataType": "String", "StringValue": str(payload["order_id"])},
            "source": {"DataType": "String", "StringValue": "zendesk-webhook"},
        },
    )
    return _response(202, {"queued": True})
