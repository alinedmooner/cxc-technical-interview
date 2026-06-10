"""Crea el ticket field "Order ID" (tipo text) y devuelve su id.

Idempotente: si ya existe un ticket field activo con el mismo titulo, no
crea otro; imprime el id existente.

El id resultante se usa en dos lugares:
- create_trigger.py / create_ia_trigger.py via env ZENDESK_ORDER_FIELD_ID
  (placeholder {{ticket.ticket_field_<ID>}} en el payload del webhook).
- sidebar-app/assets/app.js (constante ORDER_FIELD_ID para
  ticket.customField:custom_field_<ID>).

Env requeridas: ZENDESK_SUBDOMAIN, ZENDESK_EMAIL, ZENDESK_API_TOKEN.

Uso:
    python create_order_field.py [--title "Order ID"]
"""

from __future__ import annotations

import argparse
from typing import Any

from zd import ZendeskClient

DEFAULT_FIELD_TITLE = "Order ID"


def find_ticket_field_by_title(
    client: ZendeskClient, title: str
) -> dict[str, Any] | None:
    """Busca un ticket field por titulo exacto paginando el listado."""
    path: str | None = "/api/v2/ticket_fields"
    while path:
        data = client.get(path)
        for field in data.get("ticket_fields", []):
            if field.get("title") == title:
                return field
        next_url = data.get("next_page")
        path = next_url.replace(client.base_url, "", 1) if next_url else None
    return None


def build_field_definition(title: str) -> dict[str, Any]:
    return {
        "ticket_field": {
            "type": "text",
            "title": title,
            "description": "Numero de orden del cliente (ej. ORD-001).",
            "visible_in_portal": True,
            "editable_in_portal": True,
            "required_in_portal": False,
        }
    }


def ensure_order_field(client: ZendeskClient, title: str) -> dict[str, Any]:
    """Devuelve el ticket field, creandolo solo si no existe."""
    existing = find_ticket_field_by_title(client, title)
    if existing is not None:
        print(f"Ticket field ya existia: \"{title}\" (id={existing['id']})")
        return existing

    data = client.post("/api/v2/ticket_fields", json=build_field_definition(title))
    field = data["ticket_field"]
    print(f"Ticket field creado: \"{title}\" (id={field['id']})")
    return field


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--title",
        default=DEFAULT_FIELD_TITLE,
        help=f'Titulo del custom field (default: "{DEFAULT_FIELD_TITLE}").',
    )
    args = parser.parse_args(argv)

    client = ZendeskClient()
    field = ensure_order_field(client, args.title)

    print("\nPara los triggers y la sidebar app, exporta:")
    print(f"  export ZENDESK_ORDER_FIELD_ID={field['id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
