"""
Worker Lambda — consume eventos de "ticket SOLVED" desde SQS y, por registro:

  1) GET {ORDERS_API_BASE_URL}/orders/{order_id} con Bearer token (timeout 5s,
     retry simple honrando Retry-After con clamp a 60s),
  2) construye y envia el email de confirmacion via SES v2 (MessageRejected
     del sandbox se degrada a warning: no mata el batch),
  3) registra el evento de negocio: log estructurado (Powertools Logger ->
     CloudWatch /cxc/order-events via LoggingConfig) + JSON en S3 con key
     events/YYYY/MM/DD/{ticket_id}.json,
  4) agrega el tag confirmacion_enviada en Zendesk con el endpoint Add Tags
     (PUT /api/v2/tickets/{id}/tags: NO pisa los tags existentes).

Decisiones:
  - Powertools v3: Logger (correlacion por ticket_id), BatchProcessor +
    process_partial_response (fallos parciales: un mensaje veneno no obliga a
    reprocesar el lote), Idempotency sobre DynamoDB keyed por ticket_id con
    expires_after_seconds=3600 (la reentrega at-least-once de SQS dentro de la
    ventana es un no-op). NO es exactly-once absoluto: si SES acepta el correo
    y el PutItem de COMPLETED falla justo despues, hay riesgo residual de
    duplicado (dual-write SES/DynamoDB sin transaccion) — aceptado para un
    email de confirmacion.
  - urllib3 directo (ya es dependencia transitiva de botocore) en vez de
    requests: una dependencia menos y control fino del retry/timeout.
  - PII por OMISION: customer_email NUNCA se loguea ni se archiva en S3; la
    correlacion es por ticket_id/order_id.
  - Dinero: el contrato de la Orders API expone "amount" como float;
    internamente se convierte de inmediato a centavos (int). La MONEDA es
    pregunta abierta de discovery (MXN/COP/CLP): el email no asume simbolo de
    pais.
"""

from __future__ import annotations

import base64
import json
import os
import time
from datetime import datetime, timezone

import boto3
import urllib3
from botocore.exceptions import ClientError

from aws_lambda_powertools import Logger
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.idempotency import (
    DynamoDBPersistenceLayer,
    IdempotencyConfig,
    idempotent_function,
)
from aws_lambda_powertools.utilities.typing import LambdaContext

# ---------------------------------------------------------------------------
# Configuracion (12-factor). Los tokens se resuelven en runtime: primero env
# directa (tests/local), si no, SSM SecureString con cache de modulo.
# ---------------------------------------------------------------------------
SERVICE_NAME = os.environ.get("POWERTOOLS_SERVICE_NAME", "cxc-mvp-worker")
ORDERS_API_BASE_URL = os.environ.get("ORDERS_API_BASE_URL", "").rstrip("/")
ORDERS_API_TOKEN_PARAM = os.environ.get("ORDERS_API_TOKEN_PARAM", "/cxc-mvp/orders-api/token")
ZENDESK_API_TOKEN_PARAM = os.environ.get("ZENDESK_API_TOKEN_PARAM", "/cxc-mvp/zendesk/api-token")
ZENDESK_SUBDOMAIN = os.environ.get("ZENDESK_SUBDOMAIN", "")
ZENDESK_EMAIL = os.environ.get("ZENDESK_EMAIL", "")
SES_FROM_EMAIL = os.environ.get("SES_FROM_EMAIL", "")
EVENTS_BUCKET = os.environ.get("EVENTS_BUCKET", "")
IDEMPOTENCY_TABLE = os.environ.get("IDEMPOTENCY_TABLE", "cxc-mvp-idempotency")

CONFIRMATION_TAG = "confirmacion_enviada"
KNOWN_STATUSES = {"delivered", "shipped", "pending", "cancelled"}
STATUS_TEXT_ES = {
    "delivered": "entregada",
    "shipped": "enviada y en camino",
    "pending": "pendiente de despacho",
    "cancelled": "cancelada",
    "unknown": "en revision (te contactaremos con novedades)",
}
PARAM_CACHE_TTL_SECONDS = 300
MAX_RETRY_AFTER_SECONDS = 60  # clamp del Retry-After (canon)
HTTP_TIMEOUT = urllib3.Timeout(connect=2.0, read=5.0)

logger = Logger(service=SERVICE_NAME)
# raise_on_entire_batch_failure=False: aunque falle el lote COMPLETO, se
# devuelve batchItemFailures (la semantica de reintento de SQS es la misma,
# pero la invocacion no cuenta como Error de Lambda y los logs quedan limpios).
processor = BatchProcessor(event_type=EventType.SQS, raise_on_entire_batch_failure=False)
persistence_layer = DynamoDBPersistenceLayer(table_name=IDEMPOTENCY_TABLE)
idempotency_config = IdempotencyConfig(
    event_key_jmespath="ticket_id",      # clave logica de negocio
    expires_after_seconds=3600,
    raise_on_no_idempotency_key=True,    # mejor fallar (DLQ) que deduplicar mal
)

# Clientes a nivel de modulo: se reusan entre invocaciones warm. Lazy para que
# los tests puedan inyectar mocks sin tocar la red.
_http = urllib3.PoolManager()
_sesv2_client = None
_s3_client = None
_ssm_client = None
_param_cache: dict[str, tuple[str, float]] = {}


class OrdersApiError(RuntimeError):
    """La Orders API no devolvio 200: el mensaje se reintenta (y DLQ al agotar)."""


class ZendeskApiError(RuntimeError):
    """Zendesk no acepto el Add Tags: el mensaje se reintenta."""


def _sesv2():
    global _sesv2_client
    if _sesv2_client is None:
        _sesv2_client = boto3.client("sesv2")
    return _sesv2_client


def _s3():
    global _s3_client
    if _s3_client is None:
        _s3_client = boto3.client("s3")
    return _s3_client


def _ssm():
    global _ssm_client
    if _ssm_client is None:
        _ssm_client = boto3.client("ssm")
    return _ssm_client


def _get_secret(direct_env: str, param_name: str) -> str:
    """Token desde env directa (tests/local) o SSM SecureString con cache TTL."""
    direct = os.environ.get(direct_env)
    if direct:
        return direct
    cached = _param_cache.get(param_name)
    if cached and (time.monotonic() - cached[1]) < PARAM_CACHE_TTL_SECONDS:
        return cached[0]
    response = _ssm().get_parameter(Name=param_name, WithDecryption=True)
    value = response["Parameter"]["Value"]
    _param_cache[param_name] = (value, time.monotonic())
    return value


def _request_with_retry(method: str, url: str, *, headers: dict, body: str | None = None,
                        max_attempts: int = 3):
    """
    HTTP con timeout SIEMPRE y retry simple: 429 honra Retry-After (clamp a
    60s, canon); 502/503/504 reintenta con backoff de 1s. Cualquier otro
    status se devuelve al caller para que decida.
    """
    response = None
    for attempt in range(1, max_attempts + 1):
        response = _http.request(
            method,
            url,
            headers=headers,
            body=body.encode("utf-8") if isinstance(body, str) else body,
            timeout=HTTP_TIMEOUT,
            retries=False,
        )
        if response.status == 429 and attempt < max_attempts:
            try:
                retry_after = int(response.headers.get("Retry-After", "1"))
            except (TypeError, ValueError):
                retry_after = 1
            wait_seconds = min(max(retry_after, 0), MAX_RETRY_AFTER_SECONDS)
            logger.warning(
                "Rate limit (429): esperando Retry-After",
                extra={"url": url, "wait_seconds": wait_seconds, "attempt": attempt},
            )
            time.sleep(wait_seconds)
            continue
        if response.status in (502, 503, 504) and attempt < max_attempts:
            time.sleep(1)
            continue
        return response
    return response


def fetch_order(order_id: str) -> dict:
    """
    GET /orders/{order_id} con Bearer. Contrato de respuesta:
      {"id","customer_email","status","amount","closed_at"} con closed_at en
      SEGUNDOS Unix y status delivered|shipped|pending|cancelled (unknown como
      fallback del cliente). amount float -> centavos int de inmediato.
    """
    token = _get_secret("ORDERS_API_TOKEN", ORDERS_API_TOKEN_PARAM)
    url = f"{ORDERS_API_BASE_URL}/orders/{order_id}"
    response = _request_with_retry(
        "GET",
        url,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    if response.status != 200:
        raise OrdersApiError(f"Orders API devolvio {response.status} para la orden {order_id}")
    order = json.loads(response.data.decode("utf-8"))
    status = order.get("status")
    if status not in KNOWN_STATUSES:
        status = "unknown"
    return {
        "id": order.get("id", order_id),
        "status": status,
        "amount_cents": int(round(float(order.get("amount", 0)) * 100)),
        "closed_at": order.get("closed_at"),
    }


def build_email(order_id: str, status: str, amount_cents: int,
                survey_url: str | None = None) -> tuple[str, str]:
    """Asunto y cuerpo (texto plano, es-LATAM neutro). CSAT solo si hay URL."""
    if survey_url is None:
        survey_url = os.environ.get("QUALTRICS_SURVEY_URL", "")
    status_text = STATUS_TEXT_ES.get(status, STATUS_TEXT_ES["unknown"])
    amount_text = f"{amount_cents / 100:,.2f}"
    lines = [
        "Hola:",
        "",
        f"Tu caso de soporte fue resuelto. Tu orden {order_id} se encuentra {status_text}.",
        f"Monto de la orden: $ {amount_text}.",
        "",
    ]
    if survey_url:
        lines += [
            f"Nos encantaria conocer tu opinion. Responde nuestra encuesta aqui: {survey_url}",
            "",
        ]
    lines += [
        "Si tienes alguna duda adicional, responde a este correo y con gusto te ayudamos.",
        "",
        "Saludos,",
        "Equipo de Atencion al Cliente",
    ]
    subject = f"Resolvimos tu caso: confirmacion de tu orden {order_id}"
    return subject, "\n".join(lines)


def send_confirmation_email(to_address: str, subject: str, body_text: str) -> str | None:
    """
    SES v2 send_email. MessageRejected (tipico del sandbox: destinatario no
    verificado) se loggea como warning y devuelve None: NO mata el batch (el
    resto del flujo —archivo + tag— sigue, y el caso queda visible en logs).
    """
    try:
        response = _sesv2().send_email(
            FromEmailAddress=SES_FROM_EMAIL,
            Destination={"ToAddresses": [to_address]},
            Content={
                "Simple": {
                    "Subject": {"Data": subject, "Charset": "UTF-8"},
                    "Body": {"Text": {"Data": body_text, "Charset": "UTF-8"}},
                }
            },
        )
        return response.get("MessageId")
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "")
        if code == "MessageRejected":
            logger.warning(
                "SES rechazo el envio (sandbox: identidad no verificada); se continua sin email",
                extra={"error_code": code},
            )
            return None
        raise


def archive_event(business_event: dict, ticket_id: str, when: datetime) -> str:
    """put_object del JSON del evento a S3: events/YYYY/MM/DD/{ticket_id}.json."""
    key = f"events/{when:%Y/%m/%d}/{ticket_id}.json"
    _s3().put_object(
        Bucket=EVENTS_BUCKET,
        Key=key,
        Body=json.dumps(business_event, ensure_ascii=False).encode("utf-8"),
        ContentType="application/json",
    )
    return key


def add_confirmation_tag(ticket_id: str) -> None:
    """
    Add Tags de Zendesk: PUT /api/v2/tickets/{id}/tags con {"tags":[...]}
    AGREGA sin pisar (mandar tags en PUT /api/v2/tickets/{id} REEMPLAZA todas).
    Auth Basic con username "{email}/token" y el API token como password.
    El tag es ademas la guarda anti-bucle del trigger en Zendesk.
    """
    token = _get_secret("ZENDESK_API_TOKEN", ZENDESK_API_TOKEN_PARAM)
    credentials = base64.b64encode(f"{ZENDESK_EMAIL}/token:{token}".encode("utf-8")).decode("ascii")
    url = f"https://{ZENDESK_SUBDOMAIN}.zendesk.com/api/v2/tickets/{ticket_id}/tags"
    response = _request_with_retry(
        "PUT",
        url,
        headers={
            "Authorization": f"Basic {credentials}",
            "Content-Type": "application/json",
        },
        body=json.dumps({"tags": [CONFIRMATION_TAG]}),
    )
    if response.status not in (200, 201):
        raise ZendeskApiError(
            f"Zendesk devolvio {response.status} al agregar el tag al ticket {ticket_id}"
        )


def _process_ticket(ticket: dict) -> dict:
    """
    Unidad IDEMPOTENTE (keyed por ticket_id, TTL 3600s): orden -> email ->
    evento (log + S3) -> tag. Si algo lanza, Powertools borra el registro
    INPROGRESS y SQS reentrega (hasta maxReceiveCount=3, luego DLQ).
    """
    ticket_id = str(ticket["ticket_id"])
    order_id = str(ticket["order_id"])
    customer_email = ticket["customer_email"]

    order = fetch_order(order_id)
    subject, body_text = build_email(order_id, order["status"], order["amount_cents"])
    ses_message_id = send_confirmation_email(customer_email, subject, body_text)

    now = datetime.now(timezone.utc)
    business_event = {
        "event_type": "order_confirmation_sent",
        "ticket_id": ticket_id,
        "order_id": order_id,
        "order_status": order["status"],
        "amount_cents": order["amount_cents"],
        "closed_at": order["closed_at"],
        "email_sent": ses_message_id is not None,
        "ses_message_id": ses_message_id,
        "processed_at": now.isoformat(),
    }
    # PII por omision: el evento NO incluye customer_email.
    logger.info("Evento de negocio: confirmacion procesada", extra=business_event)
    s3_key = archive_event(business_event, ticket_id, now)
    add_confirmation_tag(ticket_id)
    return {**business_event, "s3_key": s3_key}


# Idempotencia keyed por ticket_id sobre el payload (data_keyword_argument).
# En tests se desactiva con POWERTOOLS_IDEMPOTENCY_DISABLED=1 (lo evalua
# Powertools en cada llamada, no en el import).
_process_ticket = idempotent_function(
    data_keyword_argument="ticket",
    persistence_store=persistence_layer,
    config=idempotency_config,
)(_process_ticket)


def record_handler(record: SQSRecord) -> None:
    """
    Procesa UN registro. Si lanza, BatchProcessor marca SOLO ese messageId en
    batchItemFailures y SQS lo reentrega; el resto del lote queda OK.
    """
    payload: dict = record.json_body  # lanza si el body no es JSON => veneno => DLQ
    ticket_id = payload["ticket_id"]  # KeyError si falta => veneno => DLQ
    logger.append_keys(ticket_id=str(ticket_id))
    try:
        logger.info("Ticket resuelto recibido", extra={"order_id": payload.get("order_id")})
        _process_ticket(ticket=payload)
        logger.info("Registro procesado con exito")
    finally:
        logger.remove_keys(["ticket_id"])


@logger.inject_lambda_context(log_event=False)  # no volcar el evento crudo (PII)
def handler(event: dict, context: LambdaContext) -> dict:
    # Idempotency necesita el deadline de la invocacion para no dejar
    # registros INPROGRESS colgados si la Lambda hace timeout.
    idempotency_config.register_lambda_context(context)
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
