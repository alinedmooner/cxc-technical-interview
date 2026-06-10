"""Tarea 4.3.3 — Servidor MCP: órdenes y Zendesk como herramientas nativas.

MCP (Model Context Protocol) es un protocolo abierto basado en JSON-RPC
(spec 2025-11-25) que estandariza cómo un host de IA descubre e invoca
herramientas. Transports soportados: stdio (el host lanza este archivo como
subproceso) y streamable HTTP (servicio en red detrás de un gateway).

Por qué un MCP server y no funciones dentro de un agente concreto: este MISMO
servidor lo consumen Claude Desktop/Claude Code, un agente propio o n8n, sin
reimplementar la integración por cada cliente. Las credenciales viven aquí
(entorno del server) y nunca se exponen al modelo.

FastMCP genera el inputSchema de cada tool desde la firma tipada de la función
y usa el docstring como descripción: por eso los docstrings son prescriptivos
(le dicen al modelo CUÁNDO usar cada herramienta, no solo qué hace).

Requisitos:  pip install "mcp[cli]" requests
Ejecutar:    python mcp_server.py
"""

from __future__ import annotations

import os

import requests

from mcp.server.fastmcp import FastMCP

ORDERS_API_BASE_URL = os.environ.get("ORDERS_API_BASE_URL", "")
ORDERS_API_TOKEN = os.environ.get("ORDERS_API_TOKEN", "")
ZENDESK_SUBDOMAIN = os.environ.get("ZENDESK_SUBDOMAIN", "")
ZENDESK_EMAIL = os.environ.get("ZENDESK_EMAIL", "")
ZENDESK_API_TOKEN = os.environ.get("ZENDESK_API_TOKEN", "")
TIMEOUT_SECONDS = 10  # timeout SIEMPRE: el host no debe quedarse colgado

# Nombre del server: aparece en el handshake MCP hacia el host.
mcp = FastMCP("cxc-retail")


def _zendesk_url(path: str) -> str:
    return f"https://{ZENDESK_SUBDOMAIN}.zendesk.com{path}"


def _zendesk_auth() -> tuple[str, str]:
    # Basic auth de Zendesk: usuario "{email}/token", password = API token.
    return (f"{ZENDESK_EMAIL}/token", ZENDESK_API_TOKEN)


# --------------------------- Toolset: órdenes --------------------------------
@mcp.tool()
def get_order_status(order_id: str) -> dict:
    """Consulta el estado de una orden por su identificador (formato ORD-<dígitos>).

    Úsala cuando el cliente pregunte por el estado o la ubicación de su pedido
    y haya provisto un número de orden. Devuelve datos verificados del sistema
    de órdenes: {"found": bool, "order_id": str, "status": str | None}.
    Si "found" es False, NO inventes un estado: informa que no se encontró.

    Args:
        order_id: Identificador de la orden, por ejemplo "ORD-001".
    """
    normalized = order_id.strip().upper()
    # Validación de formato dentro de la herramienta: el host no golpea la API
    # con identificadores arbitrarios inventados por el modelo.
    if not normalized.startswith("ORD-") or not normalized[4:].isdigit():
        return {"found": False, "order_id": normalized, "status": None}

    try:
        resp = requests.get(
            f"{ORDERS_API_BASE_URL}/orders/{normalized}",
            headers={"Authorization": f"Bearer {ORDERS_API_TOKEN}"},  # secreto solo aquí
            timeout=TIMEOUT_SECONDS,
        )
    except requests.RequestException:
        return {"found": False, "order_id": normalized, "status": None}

    if resp.status_code != 200:
        return {"found": False, "order_id": normalized, "status": None}

    data = resp.json()
    # Solo campos verificados; el email del cliente NO se expone al modelo.
    return {
        "found": True,
        "order_id": str(data.get("id", normalized)),
        "status": data.get("status"),
        "closed_at": data.get("closed_at"),
    }


# --------------------------- Toolset: Zendesk --------------------------------
@mcp.tool()
def get_ticket(ticket_id: int) -> dict:
    """Obtiene los datos básicos de un ticket de Zendesk (status, subject, tags).

    Úsala para verificar el estado actual de un ticket antes de comentarlo o
    etiquetarlo. No la uses para buscar tickets: requiere el id exacto.

    Args:
        ticket_id: Id numérico del ticket, por ejemplo 12345.
    """
    resp = requests.get(
        _zendesk_url(f"/api/v2/tickets/{ticket_id}.json"),
        auth=_zendesk_auth(),
        timeout=TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    ticket = resp.json().get("ticket", {})
    return {
        "id": ticket.get("id"),
        "status": ticket.get("status"),
        "subject": ticket.get("subject"),
        "tags": ticket.get("tags", []),
    }


@mcp.tool()
def add_internal_comment(ticket_id: int, body: str) -> dict:
    """Agrega un comentario INTERNO (no visible para el cliente) a un ticket.

    Úsala para dejar contexto a los agentes humanos (p. ej. "orden ORD-001
    confirmada como entregada"). NUNCA la uses para responder al cliente:
    el comentario se crea con public=false y solo lo ven los agentes.

    Args:
        ticket_id: Id numérico del ticket.
        body: Texto del comentario interno.
    """
    resp = requests.put(
        _zendesk_url(f"/api/v2/tickets/{ticket_id}.json"),
        json={"ticket": {"comment": {"body": body, "public": False}}},
        auth=_zendesk_auth(),
        timeout=TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    return {"ok": True, "ticket_id": ticket_id}


@mcp.tool()
def add_ticket_tags(ticket_id: int, tags: list[str]) -> dict:
    """AÑADE tags a un ticket sin pisar los existentes.

    Úsala para marcar estados de la integración (p. ej. "entregado" o
    "confirmacion_enviada"). Usa el endpoint Add Tags
    (PUT /api/v2/tickets/{id}/tags), que agrega al set actual; mandar tags en
    la actualización general del ticket REEMPLAZARÍA todas las existentes.

    Args:
        ticket_id: Id numérico del ticket.
        tags: Lista de tags a añadir, por ejemplo ["entregado"].
    """
    resp = requests.put(
        _zendesk_url(f"/api/v2/tickets/{ticket_id}/tags.json"),
        json={"tags": tags},
        auth=_zendesk_auth(),
        timeout=TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    return {"ok": True, "ticket_id": ticket_id, "added": tags}


if __name__ == "__main__":
    # stdio: el host (p. ej. Claude Desktop) lanza este archivo como subproceso
    # y conversa por stdin/stdout. Config en claude_desktop_config.json:
    #
    #   {
    #     "mcpServers": {
    #       "cxc-retail": {
    #         "command": "python",
    #         "args": ["/ruta/absoluta/mcp_server.py"],
    #         "env": {
    #           "ORDERS_API_BASE_URL": "https://api.cliente.com",
    #           "ORDERS_API_TOKEN": "...",
    #           "ZENDESK_SUBDOMAIN": "miempresa",
    #           "ZENDESK_EMAIL": "integraciones@miempresa.com",
    #           "ZENDESK_API_TOKEN": "..."
    #         }
    #       }
    #     }
    #   }
    #
    # Para exponerlo como servicio en red: mcp.run(transport="streamable-http").
    mcp.run(transport="stdio")
