"""Tarea 4.2 — Flujo del agente "¿Dónde está mi pedido?" (Zendesk + órdenes + LLM).

Pseudocódigo en Python válido: muestra dónde va cada pieza, no está pensado
para ejecutarse tal cual (faltan credenciales y el deploy del webhook).

Los 5 pasos del enunciado están marcados como PASO 1..5. Decisiones clave:
  - El order_id se extrae con REGEX, no con el LLM: barato, determinista y
    testeable; evita que el modelo "interprete" qué es una orden.
  - La orden se consulta SERVER-SIDE con el Bearer del backend; ni el token ni
    el email del cliente viajan jamás al modelo (PII).
  - Si la orden no existe o la API falla -> plantilla fija + handoff humano,
    SIN llamar al LLM (no se le pide al modelo que adivine).
  - El LLM solo ve el bloque DATOS_DE_LA_ORDEN con lo que devolvió la API
    (grounding estricto) y un system prompt con reglas duras anti-invención.
"""

from __future__ import annotations

import json
import logging
import os
import re

import requests  # cliente HTTP del backend hacia la API de órdenes y Zendesk

logger = logging.getLogger("agent_flow")

# --- Configuración por entorno (nunca secretos en el código ni en el prompt) ---
ORDERS_API_BASE_URL = os.environ.get("ORDERS_API_BASE_URL", "")
ORDERS_API_TOKEN = os.environ.get("ORDERS_API_TOKEN", "")
ZENDESK_SUBDOMAIN = os.environ.get("ZENDESK_SUBDOMAIN", "")
ZENDESK_EMAIL = os.environ.get("ZENDESK_EMAIL", "")
ZENDESK_API_TOKEN = os.environ.get("ZENDESK_API_TOKEN", "")

# Claude Haiku 4.5 vía Amazon Bedrock: el modelo vive en la cuenta AWS del
# cliente (datos en región, sin exponer claves a un tercero) y es suficiente
# para redactar una respuesta corta a partir de datos ya verificados.
BEDROCK_MODEL_ID = os.environ.get("BEDROCK_MODEL_ID", "us.anthropic.claude-haiku-4-5-20251001-v1:0")
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")

# Convención conocida del cliente: ORD-<dígitos>.
ORDER_ID_PATTERN = re.compile(r"\bORD-\d+\b", re.IGNORECASE)

# Reglas duras del modelo: responder SOLO con los datos provistos.
SYSTEM_PROMPT = (
    "Eres el asistente de soporte de una tienda. Respondes en español, breve y "
    "cordial. Usa ÚNICAMENTE la información del bloque DATOS_DE_LA_ORDEN. "
    "Si un dato no está en ese bloque, di que no lo tienes. NUNCA inventes "
    "estados, fechas, montos ni números de orden."
)

# Plantillas DETERMINISTAS (sin LLM): cero riesgo de invención en los casos borde.
NO_ORDER_ID_REPLY = (
    "Para ayudarte con el estado de tu pedido necesito el número de orden "
    "(por ejemplo, ORD-001). ¿Me lo puedes compartir?"
)
HANDOFF_REPLY = (
    "No encontré información de ese pedido en el sistema en este momento. "
    "Derivo tu consulta a un agente humano para que pueda ayudarte mejor."
)

# PII: redacción básica de emails/teléfonos antes de que el texto del cliente
# llegue al LLM o a los logs (defensa extra por si el cliente pegó sus datos).
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE_RE = re.compile(r"\b\+?\d[\d\s().-]{7,}\d\b")


def redact_pii(text: str) -> str:
    text = _EMAIL_RE.sub("[EMAIL_REDACTADO]", text)
    return _PHONE_RE.sub("[TEL_REDACTADO]", text)


# ---------------------------------------------------------------------------
# PASO 1 — Recibir el mensaje del usuario desde Zendesk (webhook de un trigger)
# ---------------------------------------------------------------------------
def parse_webhook(payload: dict) -> dict:
    """Extrae lo mínimo del webhook. El email del solicitante se queda en el
    backend (auditoría); NUNCA se incluye en lo que después ve el modelo."""
    return {
        "ticket_id": payload.get("ticket_id"),
        "message": payload.get("message", "") or "",
        "requester_email": payload.get("customer_email"),  # solo backend
    }


# ---------------------------------------------------------------------------
# PASO 2 — Extraer el número de orden del mensaje (regex, no LLM)
# ---------------------------------------------------------------------------
def extract_order_id(message: str) -> str | None:
    match = ORDER_ID_PATTERN.search(message)
    return match.group(0).upper() if match else None


# ---------------------------------------------------------------------------
# PASO 3 — Consultar la API del cliente (la "herramienta", server-side)
# ---------------------------------------------------------------------------
def get_order(order_id: str) -> dict | None:
    """GET /orders/{id} con Bearer. Devuelve None si no hay datos confiables:
    el caso 'sin datos' se resuelve ANTES del LLM, nunca dentro de él."""
    try:
        resp = requests.get(
            f"{ORDERS_API_BASE_URL}/orders/{order_id}",
            headers={"Authorization": f"Bearer {ORDERS_API_TOKEN}"},  # token solo en el header
            timeout=5,  # el webhook de Zendesk espera respuesta rápida
        )
    except requests.RequestException as exc:
        logger.warning("orden %s: error de red (%s) -> handoff", order_id, exc)
        return None

    if resp.status_code != 200:
        logger.info("orden %s: HTTP %s -> handoff", order_id, resp.status_code)
        return None

    data = resp.json()
    # Subconjunto controlado: SOLO lo que el modelo debe informar.
    # Ni customer_email ni nada que no haga falta (minimización de PII).
    return {"order_id": str(data.get("id", order_id)), "status": data.get("status")}


# ---------------------------------------------------------------------------
# PASO 4 — Pasar la información al LLM como contexto (grounding estricto)
# ---------------------------------------------------------------------------
def generate_reply(user_message: str, grounded_order: dict) -> str:
    """Llama a Claude en Bedrock. El modelo recibe: reglas duras (system),
    el mensaje del cliente ya redactado de PII y el bloque DATOS_DE_LA_ORDEN."""
    from anthropic import AnthropicBedrock  # pip install "anthropic[bedrock]"

    client = AnthropicBedrock(aws_region=AWS_REGION)

    user_content = (
        f"Mensaje del cliente: {redact_pii(user_message)}\n\n"
        f"DATOS_DE_LA_ORDEN: {json.dumps(grounded_order, ensure_ascii=False)}"
    )

    response = client.messages.create(
        model=BEDROCK_MODEL_ID,
        max_tokens=400,  # respuesta corta y factual; no hay nada que "crear"
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_content}],
    )
    return next((block.text for block in response.content if block.type == "text"), "").strip()


# ---------------------------------------------------------------------------
# PASO 5 — Devolver la respuesta al usuario en Zendesk (comentario público)
# ---------------------------------------------------------------------------
def post_public_comment(ticket_id: int, body: str) -> None:
    """PUT /api/v2/tickets/{id} con comment.public=true (visible al cliente)."""
    requests.put(
        f"https://{ZENDESK_SUBDOMAIN}.zendesk.com/api/v2/tickets/{ticket_id}.json",
        json={"ticket": {"comment": {"body": body, "public": True}}},
        auth=(f"{ZENDESK_EMAIL}/token", ZENDESK_API_TOKEN),
        timeout=5,
    ).raise_for_status()


def escalate_to_human(ticket_id: int) -> None:
    """Marca el ticket para revisión humana SIN pisar tags existentes
    (PUT /tickets/{id}/tags = Add Tags)."""
    requests.put(
        f"https://{ZENDESK_SUBDOMAIN}.zendesk.com/api/v2/tickets/{ticket_id}/tags.json",
        json={"tags": ["handoff_humano", "wismo_sin_datos"]},
        auth=(f"{ZENDESK_EMAIL}/token", ZENDESK_API_TOKEN),
        timeout=5,
    ).raise_for_status()


# ---------------------------------------------------------------------------
# Orquestación: une los 5 pasos con las guardas anti-alucinación
# ---------------------------------------------------------------------------
def handle_ticket_webhook(payload: dict) -> str:
    """Punto de entrada (lo dispara el webhook HTTP). Devuelve lo publicado."""
    event = parse_webhook(payload)  # PASO 1
    ticket_id = event["ticket_id"]

    # Observabilidad sin PII: el mensaje se loguea redactado, el email jamás.
    logger.info("ticket=%s mensaje=%r", ticket_id, redact_pii(event["message"])[:200])

    order_id = extract_order_id(event["message"])  # PASO 2
    if order_id is None:
        # Sin identificador válido: pedimos el dato con plantilla fija. Sin LLM.
        post_public_comment(ticket_id, NO_ORDER_ID_REPLY)
        return NO_ORDER_ID_REPLY

    order = get_order(order_id)  # PASO 3

    # GUARDA CLAVE: sin datos verificados NO se llama al LLM a "adivinar".
    if order is None:
        post_public_comment(ticket_id, HANDOFF_REPLY)
        escalate_to_human(ticket_id)
        return HANDOFF_REPLY

    reply = generate_reply(event["message"], order)  # PASO 4

    # Defensa en profundidad: respuesta vacía o rota -> handoff, no publicar basura.
    if not reply:
        post_public_comment(ticket_id, HANDOFF_REPLY)
        escalate_to_human(ticket_id)
        return HANDOFF_REPLY

    post_public_comment(ticket_id, reply)  # PASO 5
    logger.info("ticket=%s respondido por IA (orden=%s)", ticket_id, order["order_id"])
    return reply


if __name__ == "__main__":
    # Ejemplo local (pseudo). En producción esto lo invoca el endpoint del webhook.
    logging.basicConfig(level=logging.INFO)
    sample = {
        "ticket_id": 12345,
        "customer_email": "cliente@mail.com",  # se queda en el backend, no va al LLM
        "message": "Hola, ¿dónde está mi pedido ORD-001?",
    }
    print(handle_ticket_webhook(sample))
