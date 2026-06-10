"""
MCP server "cx-tools" del MVP: integraciones reales del caso CX como herramientas MCP.

Dos toolsets en un mismo server:
  - orders:  get_order_status(order_id)             [lectura]
  - zendesk: get_ticket(ticket_id)                  [lectura]
             add_internal_comment(ticket_id, body)  [escritura acotada: nota interna]
             add_ticket_tags(ticket_id, tags)       [escritura aditiva: agrega sin pisar]

Por que un MCP server y no solo function-calling dentro del agente:
  construir para reutilizar. Cualquier host compatible con MCP (Claude Desktop, Claude
  Code, otro agente) consume estas herramientas sin reimplementar la integracion. Los
  secretos (Bearer de la API de ordenes, API token de Zendesk) viven SOLO en este
  proceso: el modelo nunca los ve.

Transporte (env MCP_TRANSPORT):
  - stdio (default)   -> el host lanza este archivo como subproceso (Claude Desktop/Code).
  - streamable-http   -> servicio HTTP en red; SOLO detras de un gateway con auth,
                         porque expone escritura sobre Zendesk.

Logs SIEMPRE a stderr: en transporte stdio, stdout es el canal del protocolo MCP
(JSON-RPC). Cualquier print/log a stdout corrompe el framing y rompe el handshake.

Requisitos:  pip install "mcp[cli]" httpx
Ejecutar:    python server.py
             MCP_TRANSPORT=streamable-http python server.py
"""

from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timezone

import httpx
from pydantic import BaseModel, Field

from mcp.server.fastmcp import FastMCP

# --- Logging a stderr (stdout pertenece al protocolo MCP en stdio) ---------------------
logging.basicConfig(
    stream=sys.stderr,  # NUNCA stdout: lo usa el framing JSON-RPC del transporte stdio
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("cx-tools")

# --- Configuracion por entorno (secretos solo aqui, jamas en el prompt ni en el modelo) -
ORDERS_API_BASE_URL = os.environ.get("ORDERS_API_BASE_URL", "http://localhost:8000/api")
ORDERS_API_TOKEN = os.environ.get("ORDERS_API_TOKEN", "")

ZENDESK_SUBDOMAIN = os.environ.get("ZENDESK_SUBDOMAIN", "d3v-ejemplo")
ZENDESK_EMAIL = os.environ.get("ZENDESK_EMAIL", "bot@ejemplo.com")
ZENDESK_API_TOKEN = os.environ.get("ZENDESK_API_TOKEN", "")

# Timeout unico para TODA llamada HTTP saliente (regla del proyecto: timeouts SIEMPRE).
HTTP_TIMEOUT_SECONDS = 5.0

# Estados canonicos del contrato de la API de ordenes. Cualquier otro valor se normaliza
# a "unknown" (fallback canonico de los clientes) para que el host no propague basura.
KNOWN_ORDER_STATUSES = frozenset({"delivered", "shipped", "pending", "cancelled"})

mcp = FastMCP("cx-tools")


# =======================================================================================
# Toolset de ordenes
# =======================================================================================
class OrderStatus(BaseModel):
    """
    Salida estructurada de get_order_status (genera el outputSchema del Tool MCP).

    PII por minimizacion: el contrato de la API devuelve tambien `customer_email` y
    `amount`, pero esta tool expone SOLO campos operativos (estado, fechas, carrier).
    El email se FILTRA antes de retornar: un host/LLM que consume esta tool no necesita
    PII para informar el estado de un pedido, y asi es imposible que se filtre al modelo.
    El monto tampoco es operativo para WISMO, asi que tampoco se expone.
    """

    found: bool = Field(description="True si la orden existe en el sistema del cliente.")
    order_id: str = Field(description="Identificador de la orden, p. ej. ORD-001.")
    status: str | None = Field(
        default=None,
        description=(
            "Estado del pedido: delivered|shipped|pending|cancelled|unknown. "
            "None si la orden no se encontro."
        ),
    )
    closed_at: str | None = Field(
        default=None,
        description="Fecha de cierre en ISO-8601 UTC si la API la provee; None si no.",
    )
    carrier: str | None = Field(
        default=None,
        description="Transportista, solo si la API lo provee. None si no existe el dato.",
    )


def _closed_at_iso(raw: object) -> str | None:
    """
    El contrato expone closed_at como Unix timestamp en SEGUNDOS (p. ej. 1720000000 =
    jul-2024). Lo convertimos a ISO-8601 UTC para que el host no tenga que adivinar la
    unidad. Cualquier valor no numerico se descarta (no se inventa una fecha).
    """
    try:
        return datetime.fromtimestamp(int(raw), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


@mcp.tool()
def get_order_status(order_id: str) -> OrderStatus:
    """
    Consulta el estado de un pedido por su identificador (convencion: ORD-<digitos>).

    Call this when el cliente pregunta por el estado o la ubicacion de su pedido y ya
    provisto un numero de orden. Devuelve datos verificados del sistema de pedidos del
    cliente. Si la orden no existe, `found` es False y NUNCA debes inventar un estado:
    informa que no se encontro. No devuelve email del cliente ni montos (minimizacion).

    Args:
        order_id: Identificador de la orden, por ejemplo "ORD-001".
    """
    # Validacion de formato como barrera anti-alucinacion: no golpeamos la API con
    # identificadores arbitrarios que el modelo pudiera haber "interpretado".
    normalized = order_id.strip().upper()
    if not normalized.startswith("ORD-") or not normalized[4:].isdigit():
        return OrderStatus(found=False, order_id=normalized)

    url = f"{ORDERS_API_BASE_URL}/orders/{normalized}"
    headers = {
        "Authorization": f"Bearer {ORDERS_API_TOKEN}",  # secreto solo en el header
        "Accept": "application/json",
    }
    try:
        resp = httpx.get(url, headers=headers, timeout=HTTP_TIMEOUT_SECONDS)
    except httpx.HTTPError as exc:
        # Error de red/timeout -> respuesta tipada found=False. NUNCA inventar.
        logger.warning("orders: error de red consultando %s: %s", normalized, exc)
        return OrderStatus(found=False, order_id=normalized)

    if resp.status_code == 404:
        # 404 -> respuesta tipada found=False (caso esperado, no es un error del server).
        return OrderStatus(found=False, order_id=normalized)
    if resp.status_code != 200:
        logger.warning(
            "orders: respuesta inesperada %s para %s", resp.status_code, normalized
        )
        return OrderStatus(found=False, order_id=normalized)

    data = resp.json()
    # Contrato canonico: {"id":"ORD-001","customer_email":...,"status":...,"amount":...,
    # "closed_at":<unix seg>}. Filtramos customer_email (PII) y amount ANTES de retornar:
    # el modelo solo recibe campos operativos.
    status = data.get("status")
    if status not in KNOWN_ORDER_STATUSES:
        status = "unknown"  # fallback canonico en clientes ante estados no reconocidos

    return OrderStatus(
        found=True,
        order_id=data.get("id", normalized),
        status=status,
        closed_at=_closed_at_iso(data.get("closed_at")),
        carrier=data.get("carrier"),  # solo si existe; None si la API no lo provee
    )


# =======================================================================================
# Toolset de Zendesk
# =======================================================================================
def _zendesk_url(path: str) -> str:
    return f"https://{ZENDESK_SUBDOMAIN}.zendesk.com/api/v2{path}"


def _zendesk_auth() -> tuple[str, str]:
    # Auth Basic de Zendesk: username "{email}/token" y el API token como password.
    # El secreto vive aqui (server-side): nunca viaja por el protocolo MCP ni al modelo.
    return (f"{ZENDESK_EMAIL}/token", ZENDESK_API_TOKEN)


def _retry_after_seconds(resp: httpx.Response) -> int:
    """
    Zendesk responde 429 con header Retry-After. Lo honramos con clamp a 60s, pero NO
    dormimos dentro del tool (un tool MCP debe responder rapido): devolvemos el valor
    en la salida estructurada y el host decide cuando reintentar.
    """
    try:
        retry_after = int(resp.headers.get("Retry-After", "60"))
    except (TypeError, ValueError):
        retry_after = 60
    return max(1, min(retry_after, 60))


class TicketInfo(BaseModel):
    """
    Salida estructurada de get_ticket.

    PII por minimizacion: NO se expone el email del solicitante ni otros datos
    personales del ticket. El host solo necesita estado/asunto/tags para razonar.
    """

    found: bool = Field(description="True si el ticket existe en el Zendesk del cliente.")
    ticket_id: int = Field(description="Identificador numerico del ticket.")
    status: str | None = Field(
        default=None,
        description="Estado del ticket (new|open|pending|hold|solved|closed). None si no se encontro.",
    )
    subject: str | None = Field(
        default=None, description="Asunto del ticket. None si no se encontro."
    )
    tags: list[str] = Field(
        default_factory=list,
        description="Etiquetas actuales del ticket (p. ej. confirmacion_enviada).",
    )


class ZendeskWriteResult(BaseModel):
    """
    Salida estructurada de las tools de ESCRITURA sobre Zendesk.

    ok=False + error ante cualquier fallo: el host decide reintentar/escalar y el modelo
    NO debe asumir que la escritura ocurrio. Ante 429, retry_after_seconds indica cuanto
    esperar antes de reintentar (clampeado a 60s).
    """

    ok: bool = Field(description="True si la escritura se aplico en Zendesk.")
    ticket_id: int = Field(description="Ticket sobre el que se intento la operacion.")
    error: str | None = Field(default=None, description="Detalle del fallo si ok=False.")
    retry_after_seconds: int | None = Field(
        default=None,
        description="Solo ante 429: segundos a esperar antes de reintentar (clamp a 60).",
    )
    tags: list[str] | None = Field(
        default=None,
        description="Solo en add_ticket_tags: set completo de tags tras la operacion.",
    )


def _zendesk_write_error(ticket_id: int, resp: httpx.Response) -> ZendeskWriteResult:
    """Mapea respuestas no-2xx de Zendesk a un ZendeskWriteResult accionable."""
    if resp.status_code == 429:
        return ZendeskWriteResult(
            ok=False,
            ticket_id=ticket_id,
            error="rate limit de Zendesk (429)",
            retry_after_seconds=_retry_after_seconds(resp),
        )
    if resp.status_code == 404:
        return ZendeskWriteResult(ok=False, ticket_id=ticket_id, error="ticket no encontrado (404)")
    if resp.status_code == 422:
        # Hecho verificado: los tickets en estado `closed` son INMUTABLES en Zendesk
        # (no aceptan comentarios ni tags). Por eso el flujo del MVP actua sobre `solved`.
        return ZendeskWriteResult(
            ok=False,
            ticket_id=ticket_id,
            error="Zendesk rechazo la operacion (422); si el ticket esta closed, es inmutable",
        )
    return ZendeskWriteResult(
        ok=False,
        ticket_id=ticket_id,
        error=f"respuesta inesperada de Zendesk ({resp.status_code})",
    )


@mcp.tool()
def get_ticket(ticket_id: int) -> TicketInfo:
    """
    Consulta un ticket de Zendesk por su identificador numerico.

    Call this when necesites el estado, el asunto o las etiquetas actuales de un
    ticket — por ejemplo, para verificar si ya tiene el tag `confirmacion_enviada` o
    `ia_respondido` antes de actuar. Si el ticket no existe, `found` es False y NO
    debes inventar datos. No devuelve datos personales del solicitante (PII).

    Args:
        ticket_id: Identificador numerico del ticket, por ejemplo 12345.
    """
    url = _zendesk_url(f"/tickets/{ticket_id}.json")
    try:
        resp = httpx.get(url, auth=_zendesk_auth(), timeout=HTTP_TIMEOUT_SECONDS)
    except httpx.HTTPError as exc:
        logger.warning("zendesk: error de red en get_ticket %s: %s", ticket_id, exc)
        return TicketInfo(found=False, ticket_id=ticket_id)

    if resp.status_code != 200:
        return TicketInfo(found=False, ticket_id=ticket_id)

    ticket = resp.json().get("ticket", {})
    return TicketInfo(
        found=True,
        ticket_id=ticket.get("id", ticket_id),
        status=ticket.get("status"),
        subject=ticket.get("subject"),
        tags=ticket.get("tags") or [],
    )


@mcp.tool()
def add_internal_comment(ticket_id: int, body: str) -> ZendeskWriteResult:
    """
    Agrega un comentario INTERNO (nota privada, no visible para el cliente) a un ticket.

    Call this when necesites dejar trazabilidad operativa: que verifico el agente, que
    devolvio la API de ordenes, por que se escalo a un humano. NUNCA la uses para
    responder al cliente: el comentario se envia con public=false de forma fija y este
    server no expone comentarios publicos (minimo privilegio: el peor caso de un mal
    uso es ruido interno auditable, no un mensaje erroneo al cliente). Recuerda que los
    tickets `closed` son inmutables y rechazan comentarios.

    Args:
        ticket_id: Identificador numerico del ticket.
        body: Texto del comentario interno (no vacio).
    """
    if not body or not body.strip():
        return ZendeskWriteResult(ok=False, ticket_id=ticket_id, error="body vacio")

    # Forma canonica del comentario interno:
    #   PUT /api/v2/tickets/{id}  body {"ticket":{"comment":{"body":"...","public":false}}}
    url = _zendesk_url(f"/tickets/{ticket_id}.json")
    payload = {"ticket": {"comment": {"body": body.strip(), "public": False}}}
    try:
        resp = httpx.put(
            url, json=payload, auth=_zendesk_auth(), timeout=HTTP_TIMEOUT_SECONDS
        )
    except httpx.HTTPError as exc:
        return ZendeskWriteResult(ok=False, ticket_id=ticket_id, error=f"error de red: {exc}")

    if resp.status_code != 200:
        return _zendesk_write_error(ticket_id, resp)
    return ZendeskWriteResult(ok=True, ticket_id=ticket_id)


@mcp.tool()
def add_ticket_tags(ticket_id: int, tags: list[str]) -> ZendeskWriteResult:
    """
    AGREGA etiquetas a un ticket SIN pisar las existentes.

    Call this when necesites marcar estados de proceso, por ejemplo el tag
    `confirmacion_enviada` (guarda anti-bucle del trigger principal) o `ia_respondido`
    (guarda anti-bucle del trigger de IA). Implementacion: PUT /api/v2/tickets/{id}/tags
    con {"tags":[...]}, endpoint que ANIADE al set actual.

    TRAMPA documentada (por que NO se usa la otra via): mandar "tags" dentro de
    PUT /api/v2/tickets/{id} (update general del ticket) REEMPLAZA el set completo de
    etiquetas — pisa las que hayan puesto agentes humanos u otros procesos entre tu
    lectura y tu escritura. Esta tool usa el endpoint aditivo para que la operacion sea
    segura sin un leer-modificar-escribir propenso a carreras.

    Args:
        ticket_id: Identificador numerico del ticket.
        tags: Etiquetas a agregar, por ejemplo ["ia_respondido"].
    """
    # Normalizacion: Zendesk guarda las tags en minusculas; limpiamos vacios y duplicados.
    normalized = list(dict.fromkeys(t.strip().lower() for t in tags if t and t.strip()))
    if not normalized:
        return ZendeskWriteResult(ok=False, ticket_id=ticket_id, error="lista de tags vacia")

    url = _zendesk_url(f"/tickets/{ticket_id}/tags.json")
    try:
        resp = httpx.put(
            url,
            json={"tags": normalized},
            auth=_zendesk_auth(),
            timeout=HTTP_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        return ZendeskWriteResult(ok=False, ticket_id=ticket_id, error=f"error de red: {exc}")

    if resp.status_code != 200:
        return _zendesk_write_error(ticket_id, resp)

    # Zendesk devuelve el set completo de tags resultante; lo exponemos para verificacion.
    return ZendeskWriteResult(ok=True, ticket_id=ticket_id, tags=resp.json().get("tags"))


if __name__ == "__main__":
    # Transporte elegible por entorno:
    #   stdio (default)  -> el host (Claude Desktop/Code) lanza este proceso y habla por
    #                       stdin/stdout. Por eso los logs van a stderr (ver arriba).
    #   streamable-http  -> servicio HTTP; util para hosts remotos. OBLIGATORIO detras
    #                       de un gateway con auth: este server expone ESCRITURA en Zendesk.
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    logger.info("cx-tools iniciando con transporte %s", transport)
    mcp.run(transport=transport)
