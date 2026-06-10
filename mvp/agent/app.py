"""
Lambda del agente WISMO ("Where Is My Order") — Zendesk + API de ordenes + Claude en Bedrock.

Patron de entrada: mensajes de SQS (cola cxc-mvp-ia-events), mismo patron ingest->SQS del
flujo principal del MVP. El trigger de Zendesk para tickets nuevos/comentarios lo
aprovisiona otro modulo; esta Lambda solo consume los eventos ya encolados.

Payload esperado en el body de cada mensaje (claves canonicas del webhook + comentario):
  {
    "ticket_id": "12345",                  # requerida ({{ticket.id}})
    "customer_email": "cliente@mail.com",  # requerida — SOLO backend, JAMAS viaja al LLM
    "comment": "Hola, donde esta mi pedido ORD-001?",  # {{ticket.latest_comment}}
    "subject": "Consulta de pedido",       # opcional ({{ticket.title}})
    "order_id": "ORD-001",                 # opcional (custom field, si existe)
    "status": "open"                       # opcional ({{ticket.status}})
  }

Flujo de decision (guardas anti-alucinacion, mismas del diseno de parte-4):
  1) clasificar intencion (heuristica regex+keywords) -> si es handoff, derivar SIN LLM
  2) extraer order_id con regex ORD-\\d+          -> si no hay, pedirlo SIN LLM (plantilla)
  3) consultar la API de ordenes (server-side)   -> si found=false, plantilla fija +
     nota interna de handoff (public:false + status open) SIN LLM
  4) solo con datos verificados -> Claude (Haiku 4.5 en Bedrock) con grounding estricto
  5) publicar respuesta como comentario publico + tag anti-bucle `ia_respondido`

Decisiones de diseno documentadas:
  - Clasificador de intencion: heuristica deterministica (regex + keywords). Para el MVP
    es defendible: barata, testeable y sin latencia extra. Evolucion natural: clasificador
    LLM con structured outputs (output_config json_schema) que devuelva
    {"intent": "wismo|handoff|otro", "confidence": ...} — ver README.
  - Grounding por inyeccion de contexto (el dato del tool va en el user message) en vez de
    tool-use loop: mas simple y suficiente para UNA herramienta determinista. La evolucion
    a tool-use loop completo (Claude decide que tool llamar) esta documentada en el README.
  - PII: el customer_email del payload y de la API de ordenes NUNCA se envia al LLM. El
    mensaje del cliente se pasa por redact_pii() antes del prompt. El dinero se maneja
    internamente como centavos (int) y tampoco viaja al LLM (no es operativo para WISMO).
  - Anti-bucle: el trigger de IA debe tener la condicion "Tags > Contains none of >
    ia_respondido"; esta Lambda agrega ese tag tras responder con Add Tags (endpoint
    aditivo /tags, que NO pisa las tags existentes).
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

import requests
from anthropic import AnthropicBedrock

logger = logging.getLogger("ia-agent")
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())

# --- Configuracion (env vars canonicas; secretos en SSM SecureString /cxc-mvp/*) -------
ORDERS_API_BASE_URL = os.environ.get("ORDERS_API_BASE_URL", "http://localhost:8000/api")
ZENDESK_SUBDOMAIN = os.environ.get("ZENDESK_SUBDOMAIN", "d3v-ejemplo")
ZENDESK_EMAIL = os.environ.get("ZENDESK_EMAIL", "bot@ejemplo.com")
BEDROCK_MODEL_ID = os.environ.get(
    "BEDROCK_MODEL_ID", "us.anthropic.claude-haiku-4-5-20251001-v1:0"
)
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")

# Timeout unico para TODA llamada HTTP saliente (regla del proyecto: timeouts SIEMPRE).
HTTP_TIMEOUT_SECONDS = 5

# Tag de control anti-bucle del trigger de IA (el trigger principal usa confirmacion_enviada).
CONTROL_TAG = "ia_respondido"

# Convencion del identificador de orden. Regex deterministico: NO delegamos al LLM la
# extraccion (barato, predecible, testeable; evita que el modelo "alucine" un order_id).
ORDER_ID_PATTERN = re.compile(r"\bORD-\d+\b", re.IGNORECASE)

# Estados canonicos del contrato; cualquier otro -> "unknown" (fallback de clientes).
KNOWN_ORDER_STATUSES = frozenset({"delivered", "shipped", "pending", "cancelled"})

# System prompt versionable en archivo (revisable en PR, separado del codigo).
SYSTEM_PROMPT_PATH = Path(__file__).parent / "prompts" / "system_prompt.md"


@lru_cache(maxsize=None)
def _secret(env_var: str, ssm_param: str) -> str:
    """
    Resuelve un secreto: primero por variable de entorno; si no esta, lo lee de SSM
    Parameter Store en runtime.

    Por que en runtime: CloudFormation NO permite {{resolve:ssm-secure:...}} en variables
    de entorno de Lambda, asi que los SecureString bajo /cxc-mvp/* se leen con boto3 al
    primer uso y quedan cacheados por la vida del contenedor (lru_cache).
    """
    value = os.environ.get(env_var, "")
    if value:
        return value
    try:
        import boto3  # provisto por el runtime de Lambda; import perezoso para tests

        ssm = boto3.client("ssm")
        return ssm.get_parameter(Name=ssm_param, WithDecryption=True)["Parameter"]["Value"]
    except Exception as exc:  # sin secreto -> las llamadas fallaran con 401 y se loguea
        logger.warning("No se pudo resolver %s desde SSM (%s): %s", env_var, ssm_param, exc)
        return ""


def _orders_token() -> str:
    return _secret("ORDERS_API_TOKEN", "/cxc-mvp/orders-api/token")


def _zendesk_token() -> str:
    return _secret("ZENDESK_API_TOKEN", "/cxc-mvp/zendesk/api-token")


# =======================================================================================
# Plantillas deterministas (NO las genera el LLM: cero riesgo de invencion)
# =======================================================================================
NO_ORDER_ID_MESSAGE = (
    "Para ayudarte con el estado de tu pedido necesito el numero de orden "
    "(por ejemplo, ORD-001). Me lo puedes compartir?"
)
HANDOFF_MESSAGE = (
    "Lo siento, no encontre informacion de ese pedido en el sistema en este momento. "
    "Estoy derivando tu consulta a un agente humano para que pueda ayudarte mejor."
)
HANDOFF_INTENT_MESSAGE = (
    "Gracias por escribirnos. Tu consulta requiere la atencion de un agente humano; "
    "ya derivamos el ticket y te contactaremos a la brevedad."
)


# =======================================================================================
# Paso 1 — Clasificador de intencion + decision de handoff (heuristica documentada)
# =======================================================================================
# Heuristica deterministica para el MVP: si el mensaje contiene keywords de intenciones
# fuera de alcance (reembolsos, cancelaciones, reclamos, pedir un humano), se deriva a
# humano SIN llamar al LLM. Todo lo demas se trata como WISMO (la unica capacidad del
# agente). Trade-off conocido: puede haber falsos positivos ("mi pedido aparece
# cancelado?" -> handoff), que para CX es el error barato: derivar de mas es seguro,
# responder de mas no.
#
# Evolucion a clasificador LLM (documentada, no implementada): una llamada corta a Haiku
# con structured outputs (output_config: {format: {type: "json_schema", ...}}) que
# devuelva {"intent": "wismo" | "handoff" | "otro"}; se mantiene esta heuristica como
# fallback si el LLM no responde. Ver README seccion "Evolucion".
HANDOFF_KEYWORDS = (
    "reembolso",
    "reembolsar",
    "devolucion",
    "devolución",
    "devolver",
    "cancelar",
    "cancelacion",
    "cancelación",
    "reclamo",
    "queja",
    "factura",
    "facturacion",
    "facturación",
    "humano",
    "supervisor",
    "gerente",
)


def classify_intent(text: str) -> str:
    """Devuelve "handoff" si detecta intencion fuera de alcance; si no, "wismo"."""
    lowered = (text or "").lower()
    if any(keyword in lowered for keyword in HANDOFF_KEYWORDS):
        return "handoff"
    return "wismo"


# =======================================================================================
# Paso 2 — Extraccion del order_id (regex, sin LLM)
# =======================================================================================
def extract_order_id(text: str) -> str | None:
    """Primer ORD-\\d+ del texto, normalizado a mayusculas. None si no hay."""
    match = ORDER_ID_PATTERN.search(text or "")
    return match.group(0).upper() if match else None


# =======================================================================================
# Paso 3 — Herramienta server-side: API de ordenes (el email NUNCA pasa por el LLM)
# =======================================================================================
@dataclass(frozen=True)
class OrderLookup:
    """Resultado de la consulta. found=False => NO llamar al LLM a inventar."""

    found: bool
    order_id: str
    status: str | None = None
    closed_at_iso: str | None = None
    carrier: str | None = None
    # Canon del proyecto: dinero internamente como centavos (int). Se conserva para el
    # backend/auditoria pero NO viaja al LLM (no es operativo para WISMO).
    amount_cents: int | None = None


def _closed_at_iso(raw: Any) -> str | None:
    """closed_at del contrato viene en SEGUNDOS Unix (1720000000 = jul-2024)."""
    try:
        return datetime.fromtimestamp(int(raw), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def get_order_status(order_id: str) -> OrderLookup:
    """
    GET {ORDERS_API_BASE_URL}/orders/{order_id} con Bearer. Funcion local server-side:
    el LLM no participa en la consulta y no ve credenciales ni customer_email.
    """
    url = f"{ORDERS_API_BASE_URL}/orders/{order_id}"
    headers = {
        "Authorization": f"Bearer {_orders_token()}",  # token solo en el header
        "Accept": "application/json",
    }
    try:
        resp = requests.get(url, headers=headers, timeout=HTTP_TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        logger.warning("orders: error de red consultando %s: %s", order_id, exc)
        return OrderLookup(found=False, order_id=order_id)

    if resp.status_code != 200:  # 404 (no existe) o cualquier otro fallo -> sin datos
        return OrderLookup(found=False, order_id=order_id)

    data = resp.json()
    # Contrato canonico: {"id","customer_email","status","amount","closed_at"}.
    # customer_email se DESCARTA aqui mismo: ni siquiera se guarda en el lookup.
    status = data.get("status")
    if status not in KNOWN_ORDER_STATUSES:
        status = "unknown"

    amount = data.get("amount")
    amount_cents = int(round(float(amount) * 100)) if isinstance(amount, (int, float)) else None

    return OrderLookup(
        found=True,
        order_id=data.get("id", order_id),
        status=status,
        closed_at_iso=_closed_at_iso(data.get("closed_at")),
        carrier=data.get("carrier"),  # solo si la API lo provee
        amount_cents=amount_cents,
    )


# =======================================================================================
# Paso 4 — LLM grounded (Claude Haiku 4.5 en Bedrock via anthropic[bedrock])
# =======================================================================================
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE_RE = re.compile(r"\b(?:\+?\d[\d\s().-]{7,}\d)\b")


def redact_pii(text: str) -> str:
    """
    Redacta PII evidente (email, telefono) antes de que el texto llegue al LLM o a los
    logs. Defensa en profundidad: aunque el cliente pegue su email en el mensaje, no se
    reenvia crudo al modelo.
    """
    text = _EMAIL_RE.sub("[EMAIL_REDACTADO]", text or "")
    text = _PHONE_RE.sub("[TEL_REDACTADO]", text)
    return text


def _load_system_prompt() -> str:
    return SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")


def _build_grounded_context(lookup: OrderLookup) -> str:
    """
    Serializa SOLO los datos verificados y operativos de la orden. El LLM responde a
    partir de este JSON y nada mas (grounding estricto). Sin email, sin monto: el modelo
    no los necesita para informar un estado, y asi no pueden filtrarse en la respuesta.
    """
    grounded: dict[str, Any] = {"order_id": lookup.order_id, "status": lookup.status}
    if lookup.closed_at_iso:
        grounded["closed_at"] = lookup.closed_at_iso
    if lookup.carrier:
        grounded["carrier"] = lookup.carrier
    return json.dumps(grounded, ensure_ascii=False)


def generate_reply_with_llm(user_message: str, lookup: OrderLookup) -> str:
    """
    Llama a Claude en Bedrock con el dato del tool YA inyectado como contexto en el
    turno del usuario (grounding por inyeccion). Es mas simple que un tool-use loop y
    suficiente aqui: hay UNA herramienta deterministica que el backend ya ejecuto. La
    evolucion a tool-use loop (Claude decide que tool invocar y el backend la ejecuta)
    queda documentada en el README.
    """
    client = AnthropicBedrock(aws_region=AWS_REGION)

    system_prompt = _load_system_prompt()
    grounded_context = _build_grounded_context(lookup)
    safe_user_message = redact_pii(user_message)  # nunca mandar PII cruda al modelo

    user_content = (
        f"Mensaje del cliente: {safe_user_message}\n\n"
        f"DATOS_DE_LA_ORDEN: {grounded_context}"
    )

    response = client.messages.create(
        model=BEDROCK_MODEL_ID,
        max_tokens=512,
        # Datos factuales -> salida determinista y breve. Haiku 4.5 si acepta
        # temperature (a diferencia de Opus 4.7+ donde fue removida).
        temperature=0.0,
        system=system_prompt,
        messages=[{"role": "user", "content": user_content}],
    )
    return next((b.text for b in response.content if b.type == "text"), "").strip()


# =======================================================================================
# Paso 5 — Escrituras en Zendesk (auth Basic "{email}/token" + API token)
# =======================================================================================
class ZendeskRateLimited(Exception):
    """429 de Zendesk: el record vuelve a SQS y se reintenta tras el visibility timeout."""

    def __init__(self, retry_after_seconds: int):
        super().__init__(f"Zendesk 429; reintentar en {retry_after_seconds}s")
        self.retry_after_seconds = retry_after_seconds


def _zendesk_auth() -> tuple[str, str]:
    return (f"{ZENDESK_EMAIL}/token", _zendesk_token())


def _zendesk_put(path: str, payload: dict[str, Any]) -> requests.Response:
    url = f"https://{ZENDESK_SUBDOMAIN}.zendesk.com/api/v2{path}"
    resp = requests.put(url, json=payload, auth=_zendesk_auth(), timeout=HTTP_TIMEOUT_SECONDS)
    if resp.status_code == 429:
        # Honrar Retry-After con clamp a 60s. No dormimos en la Lambda: lanzamos para
        # que SQS reentregue el mensaje (la operacion es idempotente a nivel ticket).
        try:
            retry_after = int(resp.headers.get("Retry-After", "60"))
        except (TypeError, ValueError):
            retry_after = 60
        raise ZendeskRateLimited(max(1, min(retry_after, 60)))
    resp.raise_for_status()
    return resp


def post_public_comment(ticket_id: int, body: str) -> None:
    """Respuesta visible al cliente: PUT /api/v2/tickets/{id} con public=true."""
    _zendesk_put(
        f"/tickets/{ticket_id}.json",
        {"ticket": {"comment": {"body": body, "public": True}}},
    )


def post_internal_handoff_note(ticket_id: int, note: str) -> None:
    """
    Nota interna de handoff (public:false) + status open en el MISMO PUT, para que el
    ticket entre a la cola de agentes humanos con el contexto de por que se escalo.
    """
    _zendesk_put(
        f"/tickets/{ticket_id}.json",
        {"ticket": {"comment": {"body": note, "public": False}, "status": "open"}},
    )


def add_control_tag(ticket_id: int) -> None:
    """
    Marca el ticket como respondido por la IA usando el endpoint ADITIVO
    PUT /api/v2/tickets/{id}/tags (agrega sin pisar las tags existentes; mandarlas en el
    update general del ticket REEMPLAZARIA todas). El trigger de IA debe excluir tickets
    con este tag: condicion "Tags > Contains none of > ia_respondido" (anti-bucle).
    """
    _zendesk_put(f"/tickets/{ticket_id}/tags.json", {"tags": [CONTROL_TAG]})


# =======================================================================================
# Orquestacion por evento de ticket
# =======================================================================================
def handle_ticket_event(payload: dict[str, Any]) -> str:
    """
    Procesa un evento de ticket. Devuelve el texto publicado (util para tests y logs).
    El customer_email del payload se ignora deliberadamente: no se necesita para el
    flujo y JAMAS debe acercarse al prompt del LLM.
    """
    ticket_id = int(payload["ticket_id"])
    comment = str(payload.get("comment") or "")
    subject = str(payload.get("subject") or "")
    full_text = f"{subject}\n{comment}".strip()

    # Observabilidad sin PII: el texto se redacta antes de loguear.
    logger.info("ticket=%s mensaje=%r", ticket_id, redact_pii(full_text)[:200])

    # Paso 1 — intencion fuera de alcance -> handoff SIN LLM
    if classify_intent(full_text) == "handoff":
        post_public_comment(ticket_id, HANDOFF_INTENT_MESSAGE)
        post_internal_handoff_note(
            ticket_id,
            "[agente-ia] Handoff: intencion fuera de alcance (keywords de "
            "reembolso/cancelacion/reclamo o pedido explicito de humano). "
            "No se llamo al LLM.",
        )
        add_control_tag(ticket_id)
        return HANDOFF_INTENT_MESSAGE

    # Paso 2 — order_id por regex en el texto; fallback al custom field del payload
    order_id = extract_order_id(full_text)
    if order_id is None:
        candidate = str(payload.get("order_id") or "")
        order_id = extract_order_id(candidate)  # valida formato tambien del custom field
    if order_id is None:
        # Sin identificador valido -> pedirlo con plantilla. SIN LLM.
        post_public_comment(ticket_id, NO_ORDER_ID_MESSAGE)
        add_control_tag(ticket_id)
        return NO_ORDER_ID_MESSAGE

    # Paso 3 — consulta server-side a la API de ordenes
    lookup = get_order_status(order_id)

    # GUARDA CLAVE: sin datos del tool NO se llama al LLM a "adivinar".
    if not lookup.found:
        logger.info("ticket=%s orden=%s sin datos -> handoff humano", ticket_id, order_id)
        post_public_comment(ticket_id, HANDOFF_MESSAGE)
        post_internal_handoff_note(
            ticket_id,
            f"[agente-ia] Handoff: la API de ordenes no encontro {order_id} "
            "(404/error). Plantilla fija enviada al cliente; revisar manualmente.",
        )
        add_control_tag(ticket_id)
        return HANDOFF_MESSAGE

    # Paso 4 — LLM con grounding estricto (solo datos verificados, sin PII)
    reply = generate_reply_with_llm(comment, lookup)

    # Guarda de salida: si el modelo devolviera vacio, no publicamos algo roto.
    if not reply:
        post_public_comment(ticket_id, HANDOFF_MESSAGE)
        post_internal_handoff_note(
            ticket_id, "[agente-ia] Handoff: el LLM devolvio respuesta vacia."
        )
        add_control_tag(ticket_id)
        return HANDOFF_MESSAGE

    # Paso 5 — publicar y marcar anti-bucle
    post_public_comment(ticket_id, reply)
    add_control_tag(ticket_id)
    logger.info("ticket=%s respondido por IA (orden=%s)", ticket_id, lookup.order_id)
    return reply


# =======================================================================================
# Handler de SQS (partial batch response: solo se reintentan los records fallidos)
# =======================================================================================
def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """
    Entry point Lambda para la cola cxc-mvp-ia-events. Requiere FunctionResponseTypes:
    ReportBatchItemFailures en el event source mapping (ver template-snippet.yaml):
    los records que fallan vuelven a la cola; el resto no se reprocesa.
    """
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            payload = json.loads(record["body"])
            handle_ticket_event(payload)
        except ZendeskRateLimited as exc:
            logger.warning(
                "record=%s rate limit de Zendesk; reintento via SQS en >=%ss",
                message_id,
                exc.retry_after_seconds,
            )
            failures.append({"itemIdentifier": message_id})
        except Exception:
            logger.exception("record=%s fallo procesando el evento", message_id)
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}
