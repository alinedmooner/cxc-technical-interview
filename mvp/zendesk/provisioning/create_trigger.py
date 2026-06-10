"""Crea/actualiza el trigger "MVP - ticket resuelto → webhook".

Idempotente: si ya existe un trigger con el mismo titulo, lo actualiza.

Hechos clave del diseno (verificados contra la API de Zendesk):
- Se dispara en status SOLVED, no closed: "closed" es inmutable (no acepta
  comentarios ni tags), asi que ahi ya no se puede marcar confirmacion_enviada
  ni dejar nota interna.
- La condicion de status es {"field":"status","operator":"value","value":"solved"}.
  El operador "changed_to" NO existe para status en triggers.
- Guarda anti-bucle: current_tags / not_includes / confirmacion_enviada.
  A VERIFICAR en la primera ejecucion real: que current_tags + not_includes
  sea el par que la UI muestra como "Tags > contains none of" (es lo que
  documenta la referencia de condiciones; si la instancia lo rechaza,
  revisar GET /api/v2/triggers de un trigger creado a mano desde la UI).
- La accion es "notification_webhook" con value = [webhook_id, json_string].

Payload canonico del webhook (con placeholders de Zendesk):
    {"ticket_id":"{{ticket.id}}","customer_email":"{{ticket.requester.email}}",
     "order_id":"{{ticket.ticket_field_<ID>}}","status":"{{ticket.status}}",
     "subject":"{{ticket.title}}"}

Env requeridas: ZENDESK_SUBDOMAIN, ZENDESK_EMAIL, ZENDESK_API_TOKEN,
ZENDESK_WEBHOOK_ID (de create_webhook.py), ZENDESK_ORDER_FIELD_ID
(de create_order_field.py).

Uso:
    ZENDESK_WEBHOOK_ID=... ZENDESK_ORDER_FIELD_ID=... python create_trigger.py
"""

from __future__ import annotations

import json
import os
from typing import Any

from zd import ZendeskClient

TRIGGER_TITLE = "MVP - ticket resuelto → webhook"
CONTROL_TAG = "confirmacion_enviada"

# Condicion canonica: el ticket pasa a solved. NO usar "changed_to" (no existe
# para status) ni "closed" (inmutable: el flujo no podria escribir de vuelta).
SOLVED_CONDITION = {"field": "status", "operator": "value", "value": "solved"}


def build_webhook_payload(order_field_id: str) -> str:
    """JSON (string) que el trigger envia al webhook, con placeholders."""
    payload = {
        "ticket_id": "{{ticket.id}}",
        "customer_email": "{{ticket.requester.email}}",
        "order_id": f"{{{{ticket.ticket_field_{order_field_id}}}}}",
        "status": "{{ticket.status}}",
        "subject": "{{ticket.title}}",
    }
    return json.dumps(payload, ensure_ascii=False)


def build_trigger_definition(webhook_id: str, order_field_id: str) -> dict[str, Any]:
    """Definicion completa del trigger lista para POST/PUT /api/v2/triggers."""
    return {
        "trigger": {
            "title": TRIGGER_TITLE,
            "active": True,
            "conditions": {
                "all": [
                    SOLVED_CONDITION,
                    {
                        # "Tags > contains none of": evita re-disparar cuando el
                        # flujo ya marco el ticket (guarda anti-bucle).
                        "field": "current_tags",
                        "operator": "not_includes",
                        "value": CONTROL_TAG,
                    },
                ],
                "any": [],
            },
            "actions": [
                {
                    "field": "notification_webhook",
                    "value": [webhook_id, build_webhook_payload(order_field_id)],
                }
            ],
        }
    }


def find_trigger_by_title(client: ZendeskClient, title: str) -> dict[str, Any] | None:
    """Busca un trigger por titulo exacto paginando el listado."""
    path: str | None = "/api/v2/triggers"
    while path:
        data = client.get(path)
        for trigger in data.get("triggers", []):
            if trigger.get("title") == title:
                return trigger
        next_url = data.get("next_page")
        path = next_url.replace(client.base_url, "", 1) if next_url else None
    return None


def ensure_trigger(
    client: ZendeskClient, definition: dict[str, Any]
) -> dict[str, Any]:
    """Crea el trigger si no existe; si existe (por titulo), lo actualiza."""
    title = definition["trigger"]["title"]
    existing = find_trigger_by_title(client, title)

    if existing is not None:
        trigger_id = existing["id"]
        data = client.put(f"/api/v2/triggers/{trigger_id}", json=definition)
        print(f"Trigger existente actualizado: \"{title}\" (id={trigger_id})")
        return data.get("trigger", existing)

    data = client.post("/api/v2/triggers", json=definition)
    trigger = data["trigger"]
    print(f"Trigger creado: \"{title}\" (id={trigger['id']})")
    return trigger


def main() -> int:
    webhook_id = os.environ.get("ZENDESK_WEBHOOK_ID", "").strip()
    order_field_id = os.environ.get("ZENDESK_ORDER_FIELD_ID", "").strip()
    if not webhook_id or not order_field_id:
        raise SystemExit(
            "Faltan env vars: ZENDESK_WEBHOOK_ID (sale de create_webhook.py) y/o "
            "ZENDESK_ORDER_FIELD_ID (sale de create_order_field.py)."
        )

    client = ZendeskClient()
    definition = build_trigger_definition(webhook_id, order_field_id)
    ensure_trigger(client, definition)

    print("\nRecordatorio: el endpoint receptor debe responder < 1s y ser")
    print("idempotente (Zendesk corta a los 12s y reintenta).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
