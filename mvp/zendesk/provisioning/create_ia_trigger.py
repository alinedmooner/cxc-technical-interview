"""Crea/actualiza el trigger del agente IA: "MVP - consulta de pedido → agente IA".

Decision de diseno (documentada tambien en el README)
-----------------------------------------------------
Disparar por contenido de comentarios en cada update ("comment_includes_word"
sobre cualquier actualizacion) es fragil: re-dispara con notas internas,
respuestas de agentes y frases que solo mencionan la palabra de pasada.

Para el MVP elegimos la variante mas robusta disponible sin formularios:

- Solo en CREACION del ticket: {"field":"update_type","operator":"is",
  "value":"Create"}. Asi cada ticket dispara a lo sumo una vez por contenido.
- El asunto O la primera descripcion contienen la palabra "pedido"
  (subject_includes_word / comment_includes_word en el bloque "any").
  Al combinarse con update_type=Create, comment_includes_word evalua la
  descripcion inicial del requester, no comentarios posteriores de agentes.
- Guarda anti-bucle/anti-doble-respuesta: current_tags / not_includes /
  "ia_respondido". El agente IA agrega ese tag (via Add Tags:
  PUT /api/v2/tickets/{id}/tags) despues de responder.

Alternativa aun mas robusta para despues del MVP: un formulario o campo
dedicado "tipo de consulta" + tag al crear (ej. desde el widget), y disparar
por ese tag en vez de por palabras. Se descarta aqui para no agregar
configuracion de formularios al MVP.

El trigger apunta al webhook del agente IA (otro endpoint distinto al de
confirmaciones): crearlo antes con
    TARGET_URL=https://agente... python create_webhook.py --name cxc-mvp-ticket-ia

Env requeridas: ZENDESK_SUBDOMAIN, ZENDESK_EMAIL, ZENDESK_API_TOKEN,
ZENDESK_IA_WEBHOOK_ID, ZENDESK_ORDER_FIELD_ID.

Uso:
    ZENDESK_IA_WEBHOOK_ID=... ZENDESK_ORDER_FIELD_ID=... python create_ia_trigger.py
"""

from __future__ import annotations

import os
from typing import Any

from create_trigger import build_webhook_payload, ensure_trigger
from zd import ZendeskClient

IA_TRIGGER_TITLE = "MVP - consulta de pedido → agente IA"
IA_CONTROL_TAG = "ia_respondido"
KEYWORD = "pedido"


def build_ia_trigger_definition(
    webhook_id: str, order_field_id: str
) -> dict[str, Any]:
    """Definicion del trigger del agente IA (ver decision de diseno arriba)."""
    return {
        "trigger": {
            "title": IA_TRIGGER_TITLE,
            "active": True,
            "conditions": {
                "all": [
                    # Solo al CREAR el ticket: evita re-disparos en cada update.
                    {"field": "update_type", "operator": "is", "value": "Create"},
                    {
                        # Guarda anti doble respuesta del agente IA.
                        "field": "current_tags",
                        "operator": "not_includes",
                        "value": IA_CONTROL_TAG,
                    },
                ],
                "any": [
                    # Asunto O descripcion inicial mencionan "pedido".
                    {
                        "field": "subject_includes_word",
                        "operator": "includes",
                        "value": KEYWORD,
                    },
                    {
                        "field": "comment_includes_word",
                        "operator": "includes",
                        "value": KEYWORD,
                    },
                ],
            },
            "actions": [
                {
                    "field": "notification_webhook",
                    "value": [webhook_id, build_webhook_payload(order_field_id)],
                }
            ],
        }
    }


def main() -> int:
    webhook_id = os.environ.get("ZENDESK_IA_WEBHOOK_ID", "").strip()
    order_field_id = os.environ.get("ZENDESK_ORDER_FIELD_ID", "").strip()
    if not webhook_id or not order_field_id:
        raise SystemExit(
            "Faltan env vars: ZENDESK_IA_WEBHOOK_ID (webhook del agente IA, "
            "crearlo con create_webhook.py --name cxc-mvp-ticket-ia) y/o "
            "ZENDESK_ORDER_FIELD_ID."
        )

    client = ZendeskClient()
    definition = build_ia_trigger_definition(webhook_id, order_field_id)
    ensure_trigger(client, definition)

    print("\nRecordatorio: el agente IA debe agregar el tag "
          f"\"{IA_CONTROL_TAG}\" con PUT /api/v2/tickets/{{id}}/tags "
          "(Add Tags) despues de responder, para no responder dos veces.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
