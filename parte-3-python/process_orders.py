#!/usr/bin/env python3
"""Tarea 3.1 — Script de automatización: órdenes entregadas -> tag en el Help Desk.

Flujo por orden (lista de prueba ORD-001..ORD-005):
  1. GET {ORDERS_API_BASE_URL}/orders/{id} con autenticación Bearer.
  2. Si status == 'delivered' -> añade el tag 'entregado' al ticket en Zendesk.
  3. Ante 429: espera y reintenta hasta 3 veces con backoff exponencial + jitter,
     honrando el header Retry-After (con tope de 60 s).
  4. Resumen final por consola y exit code != 0 si hubo fallos (apto para cron).

Variables de entorno requeridas:
  ORDERS_API_BASE_URL, ORDERS_API_TOKEN,
  ZENDESK_SUBDOMAIN, ZENDESK_EMAIL, ZENDESK_API_TOKEN
Opcional: LOG_LEVEL (default INFO).
"""

from __future__ import annotations

import logging
import os
import random
import sys
import time

import requests

ORDER_IDS = ["ORD-001", "ORD-002", "ORD-003", "ORD-004", "ORD-005"]
DELIVERED_TAG = "entregado"
MAX_RETRIES = 3           # reintentos ante 429/transitorios (además del intento inicial)
TIMEOUT_SECONDS = 10      # timeout SIEMPRE en cada llamada HTTP
RETRY_AFTER_CAP = 60.0    # nunca dormir más de 60 s aunque el servidor pida más
# El enunciado pide reintentar 429; los 5xx transitorios usan la misma política.
RETRYABLE_STATUSES = {429, 502, 503, 504}

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("process_orders")


class FatalRequestError(Exception):
    """Error no recuperable: 4xx distinto de 429, o reintentos agotados."""


def load_config() -> dict:
    """Lee la configuración del entorno y falla rápido si falta algo."""
    required = [
        "ORDERS_API_BASE_URL",
        "ORDERS_API_TOKEN",
        "ZENDESK_SUBDOMAIN",
        "ZENDESK_EMAIL",
        "ZENDESK_API_TOKEN",
    ]
    missing = [name for name in required if not os.environ.get(name, "").strip()]
    if missing:
        raise RuntimeError(f"Faltan variables de entorno: {', '.join(missing)}")
    return {name: os.environ[name].strip() for name in required}


def compute_wait(attempt: int, response: requests.Response | None) -> float:
    """Espera entre reintentos.

    Si el servidor mandó Retry-After (típico en 429), lo honramos con tope de
    60 s: ignorarlo es martillar a quien ya nos pidió calma, y obedecerlo a
    ciegas puede dormir el worker una hora. Sin header: backoff exponencial
    (1, 2, 4 s) + jitter para no sincronizarnos con otros clientes.
    """
    if response is not None:
        retry_after = response.headers.get("Retry-After")
        if retry_after is not None:
            try:
                return min(float(retry_after), RETRY_AFTER_CAP)
            except ValueError:
                pass  # formato fecha u otro: caemos al backoff
    return min(2 ** attempt + random.uniform(0, 1), RETRY_AFTER_CAP)


def request_with_retries(session: requests.Session, method: str, url: str, **kwargs) -> requests.Response:
    """Ejecuta la petición con hasta MAX_RETRIES reintentos ante 429/transitorios."""
    for attempt in range(MAX_RETRIES + 1):  # intento inicial + 3 reintentos
        try:
            response = session.request(method, url, timeout=TIMEOUT_SECONDS, **kwargs)
        except requests.RequestException as exc:
            if attempt == MAX_RETRIES:
                raise FatalRequestError(f"error de red tras {MAX_RETRIES} reintentos: {exc}") from exc
            wait = compute_wait(attempt, None)
        else:
            if response.status_code < 400:
                return response
            if response.status_code not in RETRYABLE_STATUSES:
                # 400/401/404...: reintentar no ayuda; se reporta de inmediato.
                raise FatalRequestError(f"HTTP {response.status_code} en {url}: {response.text[:200]}")
            if attempt == MAX_RETRIES:
                raise FatalRequestError(f"HTTP {response.status_code} en {url}: reintentos agotados")
            wait = compute_wait(attempt, response)

        log.warning("reintento %d/%d en %.1fs (%s %s)", attempt + 1, MAX_RETRIES, wait, method, url)
        time.sleep(wait)

    raise FatalRequestError("inalcanzable")  # defensa: el bucle siempre retorna o lanza


def get_order(session: requests.Session, cfg: dict, order_id: str) -> dict:
    """GET /orders/{id} con Bearer. Devuelve el JSON de la orden."""
    url = f"{cfg['ORDERS_API_BASE_URL'].rstrip('/')}/orders/{order_id}"
    headers = {
        "Authorization": f"Bearer {cfg['ORDERS_API_TOKEN']}",
        "Accept": "application/json",
    }
    return request_with_retries(session, "GET", url, headers=headers).json()


def resolve_ticket_id(order_id: str) -> str:
    """Deriva el ticket asociado a la orden (ORD-001 -> 1).

    En un sistema real esto se resolvería con un custom field / external_id en
    Zendesk; aquí se mantiene determinista para que el script sea autónomo.
    """
    return order_id.replace("ORD-", "").lstrip("0") or "0"


def add_delivered_tag(session: requests.Session, cfg: dict, ticket_id: str) -> None:
    """Añade el tag SIN pisar los existentes: PUT /api/v2/tickets/{id}/tags
    (endpoint "Add Tags" de Zendesk, que agrega al set y deduplica, por lo que
    es seguro de reintentar). Ojo: mandar tags dentro del update general
    PUT /api/v2/tickets/{id} REEMPLAZARÍA todas las del ticket.
    """
    url = f"https://{cfg['ZENDESK_SUBDOMAIN']}.zendesk.com/api/v2/tickets/{ticket_id}/tags.json"
    request_with_retries(
        session,
        "PUT",
        url,
        json={"tags": [DELIVERED_TAG]},
        # Basic auth de Zendesk: usuario "{email}/token", password = API token.
        auth=(f"{cfg['ZENDESK_EMAIL']}/token", cfg["ZENDESK_API_TOKEN"]),
    )


def process_order(session: requests.Session, cfg: dict, order_id: str) -> str:
    """Procesa una orden y devuelve 'tagged' | 'skipped' | 'failed'.

    Una orden que falla NO aborta las demás: se registra y cuenta en el resumen.
    """
    try:
        order = get_order(session, cfg, order_id)
        status = str(order.get("status") or "unknown").lower()

        if status != "delivered":
            log.info("%s status=%s -> sin acción", order_id, status)
            return "skipped"

        ticket_id = resolve_ticket_id(order_id)
        add_delivered_tag(session, cfg, ticket_id)
        log.info("%s entregada -> ticket %s etiquetado '%s'", order_id, ticket_id, DELIVERED_TAG)
        return "tagged"

    except (FatalRequestError, ValueError) as exc:
        # ValueError cubre respuestas 200 con cuerpo que no es JSON.
        log.error("%s falló: %s", order_id, exc)
        return "failed"


def main() -> int:
    try:
        cfg = load_config()
    except RuntimeError as exc:
        print(f"[CONFIG] {exc}", file=sys.stderr)
        return 2

    results = {"tagged": 0, "skipped": 0, "failed": 0}
    with requests.Session() as session:  # keep-alive: reusa conexiones TLS
        for order_id in ORDER_IDS:
            results[process_order(session, cfg, order_id)] += 1

    print()
    print("=" * 46)
    print(" RESUMEN DE PROCESAMIENTO")
    print("=" * 46)
    ok = results["tagged"] + results["skipped"]
    print(f" Órdenes intentadas:        {len(ORDER_IDS)}")
    print(f" Procesadas con éxito:      {ok}")
    print(f"   Etiquetadas (delivered): {results['tagged']}")
    print(f"   Sin acción (otro estado): {results['skipped']}")
    print(f" Fallidas:                  {results['failed']}")
    print("=" * 46)

    # Exit code != 0 si hubo fallos: cron/EventBridge/alertas lo detectan.
    return 1 if results["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
