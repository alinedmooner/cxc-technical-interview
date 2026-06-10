# `cx-tools` — Servidor MCP del MVP (órdenes + Zendesk)

Servidor MCP **real y ejecutable** (SDK oficial de Python, `FastMCP`) que expone las
integraciones del caso CX como herramientas reutilizables por cualquier host compatible
con MCP (Claude Desktop, Claude Code, clientes propios).

## Herramientas expuestas

| Toolset | Tool | Tipo | Qué hace |
|---|---|---|---|
| orders | `get_order_status(order_id)` | lectura | `GET {ORDERS_API_BASE_URL}/orders/{id}` con Bearer. 404 → respuesta tipada `found=false` (nunca inventa). |
| zendesk | `get_ticket(ticket_id)` | lectura | Estado, asunto y tags del ticket. Sin PII del solicitante. |
| zendesk | `add_internal_comment(ticket_id, body)` | escritura acotada | Nota interna (`public:false` fijo). No puede publicar al cliente. |
| zendesk | `add_ticket_tags(ticket_id, tags)` | escritura aditiva | `PUT /api/v2/tickets/{id}/tags` — **añade sin pisar** (el update general del ticket reemplazaría todas las tags). |

**PII por diseño:** `get_order_status` devuelve SOLO campos operativos (`status`,
`closed_at`, `carrier` si existe). El `customer_email` y el `amount` del contrato de la
API se **filtran antes de retornar** — el modelo nunca los ve. Lo mismo aplica a
`get_ticket` (no expone el email del solicitante).

**Logs siempre a stderr:** en transporte stdio, stdout es el canal JSON-RPC del
protocolo MCP; escribir logs ahí rompe el handshake.

## Instalación y tests

```bash
cd mvp/mcp-server
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt   # runtime: solo requirements.txt
.venv/bin/python -m pytest tests/ -v            # 10 tests, sin red (respx)
```

Variables de entorno: ver `.env.example`. En AWS los secretos viven en SSM Parameter
Store SecureString bajo `/cxc-mvp/*`; en local, expórtalas o usa el bloque `env` del host.

## Conectarlo a Claude Desktop

Editar `claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/`;
Windows: `%APPDATA%\Claude\`; Linux: `~/.config/Claude/`):

```json
{
  "mcpServers": {
    "cx-tools": {
      "command": "/ruta/absoluta/a/mvp/mcp-server/.venv/bin/python",
      "args": ["/ruta/absoluta/a/mvp/mcp-server/server.py"],
      "env": {
        "ORDERS_API_BASE_URL": "http://localhost:8000/api",
        "ORDERS_API_TOKEN": "<token>",
        "ZENDESK_SUBDOMAIN": "d3v-ejemplo",
        "ZENDESK_EMAIL": "bot@ejemplo.com",
        "ZENDESK_API_TOKEN": "<token>"
      }
    }
  }
}
```

Reiniciar Claude Desktop; las 4 tools aparecen bajo el server `cx-tools`. Usar **rutas
absolutas** (Claude Desktop no resuelve rutas relativas ni el `PATH` del shell).

## Conectarlo a Claude Code

Opción CLI:

```bash
claude mcp add cx-tools \
  -e ORDERS_API_BASE_URL=http://localhost:8000/api \
  -e ORDERS_API_TOKEN=<token> \
  -e ZENDESK_SUBDOMAIN=d3v-ejemplo \
  -e ZENDESK_EMAIL=bot@ejemplo.com \
  -e ZENDESK_API_TOKEN=<token> \
  -- /ruta/absoluta/a/mvp/mcp-server/.venv/bin/python /ruta/absoluta/a/mvp/mcp-server/server.py
```

Opción declarativa — `.mcp.json` en la raíz del proyecto (mismo formato `mcpServers`
que Claude Desktop, se versiona en el repo y se comparte con el equipo):

```json
{
  "mcpServers": {
    "cx-tools": {
      "command": "/ruta/absoluta/a/mvp/mcp-server/.venv/bin/python",
      "args": ["/ruta/absoluta/a/mvp/mcp-server/server.py"],
      "env": { "ORDERS_API_BASE_URL": "http://localhost:8000/api" }
    }
  }
}
```

## Probarlo con MCP Inspector (sin host)

```bash
npx @modelcontextprotocol/inspector .venv/bin/python server.py
```

Abre una UI web donde se ven las tools, sus schemas (generados desde los type hints y
los modelos Pydantic) y se pueden invocar manualmente. Ideal para la demo: se ve el
`outputSchema` tipado y el `found=false` del 404 sin tocar un LLM.

### Transporte HTTP (opcional)

```bash
MCP_TRANSPORT=streamable-http .venv/bin/python server.py
```

Solo detrás de un gateway con autenticación: este server expone **escritura** sobre
Zendesk. Para la demo del MVP basta stdio.

## Nota de arquitectura: por qué el agente del MVP NO consume este server

El **MCP connector de la API de Anthropic no existe en Amazon Bedrock** (verificado en
la propuesta del MVP). Como el agente WISMO corre con créditos AWS sobre Bedrock
(`mvp/agent/`), usa **tool use clásico** (el backend llama a la API de órdenes
directamente, server-side). Este servidor MCP se demuestra por separado vía Claude
Desktop / Claude Code / Inspector, y es la pieza de reutilización: la misma integración
sirve a cualquier host MCP sin reimplementarla. Si el agente migrara a la API directa de
Anthropic, podría consumir este server con el connector MCP (beta `mcp-client-2025-11-20`).
