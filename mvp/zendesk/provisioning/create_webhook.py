"""Crea (o encuentra por nombre y actualiza) el webhook de Zendesk.

Idempotente: si ya existe un webhook con el mismo nombre, lo actualiza con
PUT en lugar de crear un duplicado.

Webhook por defecto: "cxc-mvp-ticket-solved" apuntando a TARGET_URL (env),
metodo POST, formato json, estado active. La suscripcion
"conditional_ticket_events" es la requerida para webhooks invocados desde
triggers/automations.

Tras crear/actualizar intenta obtener el signing secret via
GET /api/v2/webhooks/{id}/signing_secret. Si ese path devuelve 404 en tu
instancia, obtenlo a mano en:
  Admin Center > Apps e integraciones > Webhooks > (tu webhook) > Reveal secret

Ese secret es el valor de ZENDESK_WEBHOOK_SECRET para el endpoint receptor.

Env requeridas: ZENDESK_SUBDOMAIN, ZENDESK_EMAIL, ZENDESK_API_TOKEN, TARGET_URL.

Uso:
    TARGET_URL=https://mi-endpoint.example.com/api/webhooks/zendesk \
        python create_webhook.py [--name cxc-mvp-ticket-solved]
"""

from __future__ import annotations

import argparse
import os
from typing import Any

from zd import ZendeskAPIError, ZendeskClient

DEFAULT_WEBHOOK_NAME = "cxc-mvp-ticket-solved"


def find_webhook_by_name(client: ZendeskClient, name: str) -> dict[str, Any] | None:
    """Busca un webhook por nombre EXACTO paginando el listado.

    Se usa filter[name_contains] como pre-filtro del lado de Zendesk y se
    compara exacto del lado nuestro (el filtro del API es "contains").
    """
    path: str | None = "/api/v2/webhooks"
    params: dict[str, Any] | None = {"filter[name_contains]": name, "page[size]": 100}

    while path:
        data = client.get(path, params=params)
        for webhook in data.get("webhooks", []):
            if webhook.get("name") == name:
                return webhook

        # Paginacion por cursor: links.next ya trae el query string completo.
        next_url = (data.get("links") or {}).get("next")
        if next_url:
            path = next_url.replace(client.base_url, "", 1)
            params = None
        else:
            path = None

    return None


def build_webhook_definition(name: str, endpoint: str) -> dict[str, Any]:
    """Definicion canonica del webhook que dispara el trigger."""
    return {
        "webhook": {
            "name": name,
            "endpoint": endpoint,
            "http_method": "POST",
            "request_format": "json",
            "status": "active",
            "subscriptions": ["conditional_ticket_events"],
        }
    }


def ensure_webhook(client: ZendeskClient, name: str, endpoint: str) -> dict[str, Any]:
    """Crea el webhook si no existe; si existe (por nombre), lo actualiza.

    Devuelve el dict del webhook resultante (con su "id").
    """
    definition = build_webhook_definition(name, endpoint)
    existing = find_webhook_by_name(client, name)

    if existing is not None:
        webhook_id = existing["id"]
        client.put(f"/api/v2/webhooks/{webhook_id}", json=definition)
        # PUT de webhooks puede responder 204 sin body: re-usamos el id conocido.
        updated = dict(existing)
        updated.update(definition["webhook"])
        print(f"Webhook existente actualizado: {name} (id={webhook_id})")
        return updated

    data = client.post("/api/v2/webhooks", json=definition)
    webhook = data["webhook"]
    print(f"Webhook creado: {name} (id={webhook['id']})")
    return webhook


def fetch_signing_secret(client: ZendeskClient, webhook_id: str) -> str | None:
    """Obtiene el signing secret; None si el endpoint no esta disponible."""
    try:
        data = client.get(f"/api/v2/webhooks/{webhook_id}/signing_secret")
    except ZendeskAPIError as error:
        if error.status_code == 404:
            return None
        raise
    return (data.get("signing_secret") or {}).get("secret")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--name",
        default=DEFAULT_WEBHOOK_NAME,
        help=f"Nombre del webhook (default: {DEFAULT_WEBHOOK_NAME}).",
    )
    args = parser.parse_args(argv)

    target_url = os.environ.get("TARGET_URL", "").strip()
    if not target_url:
        raise SystemExit(
            "Falta TARGET_URL (URL publica del endpoint que recibira el webhook)."
        )

    client = ZendeskClient()
    webhook = ensure_webhook(client, args.name, target_url)
    webhook_id = str(webhook["id"])

    secret = fetch_signing_secret(client, webhook_id)
    if secret:
        print("Signing secret (guardalo como ZENDESK_WEBHOOK_SECRET):")
        print(f"  {secret}")
    else:
        print(
            "No se pudo leer el signing secret por API (404 en "
            f"/api/v2/webhooks/{webhook_id}/signing_secret).\n"
            "Obtenlo a mano: Admin Center > Apps e integraciones > Webhooks > "
            f"{args.name} > Reveal secret, y exportalo como ZENDESK_WEBHOOK_SECRET."
        )

    print("\nPara los triggers, exporta:")
    print(f"  export ZENDESK_WEBHOOK_ID={webhook_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
