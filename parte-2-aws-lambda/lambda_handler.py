"""Tarea 2.2 — Lambda en Python que procesa eventos de "ticket resuelto" desde SQS.

Flujo: trigger de Zendesk -> webhook -> cola SQS cxc-mvp-ticket-events -> esta
Lambda (runtime python3.13 arm64). Solo stdlib: boto3 ya viene en el runtime y
únicamente se necesitaría para el envío real por SES (aquí simulado).

Decisiones:
  - Logging estructurado: cada línea es un JSON que CloudWatch Logs indexa y
    que se puede consultar con Logs Insights (filtrar por ticket_id, etc.).
  - PII: el email del cliente nunca se loguea completo (se enmascara).
  - Fallos PARCIALES: un mensaje malformado no obliga a reprocesar el lote;
    se reporta solo ese messageId en batchItemFailures y SQS lo reentrega
    (hasta caer en la DLQ cxc-mvp-ticket-events-dlq tras agotar maxReceiveCount).
    REQUISITO: el event source mapping SQS->Lambda debe tener
    FunctionResponseTypes: ["ReportBatchItemFailures"] (en SAM/CloudFormation);
    sin él, batchItemFailures se ignora y, como este handler atrapa toda
    excepción, los fallos se darían por procesados en silencio — habría que
    volver a lanzar la excepción para forzar el reintento del lote.
  - Idempotencia: SQS entrega "al menos una vez"; antes del envío real se
    registraría el ticket_id en la tabla DynamoDB cxc-mvp-idempotency (con TTL)
    para que una reentrega sea un no-op. Ver nota en send_confirmation_email.

Payload esperado en el body de cada mensaje (webhook canónico de Zendesk):
  {"ticket_id": "123", "customer_email": "cliente@mail.com",
   "order_id": "ORD-001", "status": "solved", "subject": "..."}
"""

from __future__ import annotations

import json
import logging
import os

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

SES_FROM_EMAIL = os.environ.get("SES_FROM_EMAIL", "no-reply@example.com")

# Campos sin los cuales el evento no se puede procesar.
REQUIRED_FIELDS = ("ticket_id", "customer_email")


def log_json(level: int, message: str, **context) -> None:
    """Emite una línea JSON; en Lambda, stdout/stderr van a CloudWatch Logs."""
    logger.log(level, json.dumps({"message": message, **context}, ensure_ascii=False, default=str))


def mask_email(email: str) -> str:
    """Enmascara el email para los logs (PII): 'cliente@mail.com' -> 'c***@mail.com'."""
    local, _, domain = email.partition("@")
    if not domain:
        return "***"
    return (local[:1] or "*") + "***@" + domain


def send_confirmation_email(customer_email: str, ticket_id: str) -> None:
    """Envío del correo de confirmación — SIMULADO (el ejercicio no exige SES real).

    El bloque real sería (boto3 viene incluido en el runtime de Lambda):

        import boto3
        ses = boto3.client("ses")
        ses.send_email(
            Source=SES_FROM_EMAIL,
            Destination={"ToAddresses": [customer_email]},
            Message={
                "Subject": {"Data": f"Tu ticket #{ticket_id} fue resuelto"},
                "Body": {"Text": {"Data": "Gracias por contactarnos. Tu caso fue resuelto."}},
            },
        )

    Antes del send_email real iría la verificación de idempotencia contra
    DynamoDB (tabla cxc-mvp-idempotency, clave ticket_id, TTL): si el ticket ya
    fue procesado dentro de la ventana, no se reenvía el correo.
    """
    log_json(
        logging.INFO,
        "confirmation_email_simulated",
        ticket_id=ticket_id,
        to=mask_email(customer_email),
        source=SES_FROM_EMAIL,
    )


def process_record(record: dict) -> None:
    """Procesa UN mensaje de SQS.

    Si esta función lanza una excepción, el handler reporta ese messageId en
    batchItemFailures; el resto del lote se da por procesado con éxito.
    """
    payload = json.loads(record["body"])  # lanza si el body no es JSON válido

    missing = [field for field in REQUIRED_FIELDS if not payload.get(field)]
    if missing:
        # Mensaje "veneno": preferible que falle y termine en la DLQ para
        # inspección humana, antes que tragarlo en silencio.
        raise ValueError(f"payload sin campos requeridos: {missing}")

    ticket_id = str(payload["ticket_id"])
    customer_email = str(payload["customer_email"])

    log_json(
        logging.INFO,
        "ticket_event_received",
        ticket_id=ticket_id,
        order_id=payload.get("order_id"),
        status=payload.get("status"),
        customer=mask_email(customer_email),
    )

    send_confirmation_email(customer_email, ticket_id)


def handler(event: dict, context) -> dict:
    """Punto de entrada de la Lambda (evento batch de SQS).

    Devuelve respuesta de fallos parciales: Lambda/SQS solo lee la clave
    batchItemFailures (vacía = lote 100% exitoso). El statusCode 200 cubre lo
    que pide el enunciado cuando todo salió bien.
    """
    failures: list[dict] = []

    for record in event.get("Records", []):
        try:
            process_record(record)
        except Exception:
            # logger.exception conserva la traza en CloudWatch para diagnóstico.
            logger.exception("record_failed message_id=%s", record.get("messageId"))
            failures.append({"itemIdentifier": record.get("messageId", "")})

    log_json(
        logging.INFO,
        "batch_done",
        received=len(event.get("Records", [])),
        failed=len(failures),
    )

    return {"statusCode": 200, "batchItemFailures": failures}
