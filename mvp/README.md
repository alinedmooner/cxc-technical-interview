# MVP — Integración Zendesk · Laravel · AWS · IA/MCP · n8n (cxc-mvp)

> MVP **ejecutable end-to-end con servicios reales** (no mocks): cuando un ticket de Zendesk
> pasa a **SOLVED**, el sistema registra el evento, envía el email de confirmación con enlace
> CSAT y deja rastro auditable en AWS — todo asíncrono, sin bloquear al agente. Encima del
> núcleo: un **agente IA** "¿dónde está mi pedido?" (Claude Haiku 4.5 en Bedrock), un
> **servidor MCP** reutilizable, una **app de sidebar ZAF** y **n8n** como contraste
> build-vs-buy. Costo total estimado: **< $1 en créditos AWS**.
>
> La propuesta completa y la investigación verificada están en
> [`docs/00-PROPUESTA-MVP.md`](./docs/00-PROPUESTA-MVP.md). Las decisiones razonadas, en
> [`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md).

---

## Qué es (y qué demuestra)

Tres piezas reales conectadas:

1. **Zendesk real** (trial con subdominio `d3v-*`): trigger al resolver el ticket → webhook
   firmado HMAC-SHA256. Aprovisionado por scripts idempotentes (`zendesk/provisioning/`).
2. **AWS real** (SAM, stack `cxc-mvp`): API Gateway HTTP API → Lambda *ingest* (verifica la
   firma con el body crudo) → SQS + DLQ → Lambda *worker* (idempotencia DynamoDB + Powertools)
   → SES (sandbox) + CloudWatch + S3 + tag de vuelta a Zendesk.
3. **Laravel real** (`orders-api/`, local + túnel): la "app del cliente" con
   `GET /api/orders/{order_number}` (Bearer), seeders ORD-001..ORD-005 y colas `database`.
   También implementa la **variante C** (webhook directo a Laravel, sin AWS).

Contrato canónico de la API de órdenes (`closed_at` en **segundos** Unix):

```json
{"id":"ORD-001","customer_email":"cliente@mail.com","status":"delivered","amount":1500.00,"closed_at":1720000000}
```

## Arquitectura (Alternativa A — núcleo)

```
            CLIENTE (México · Colombia · Chile)
               │ abre/responde tickets
               v
 ┌──────────────────────────── ZENDESK (trial d3v-*) ─────────────────────────────┐
 │ Trigger 1 "ticket resuelto":  status = solved  Y  tags ∌ confirmacion_enviada  │
 │ Trigger 2 "consulta pedido":  ticket/comentario WISMO  Y  tags ∌ ia_respondido │
 │ (closed es inmutable: por eso se dispara en SOLVED, ver ARCHITECTURE.md)       │
 └────────┬───────────────────────────────────────────────┬───────────────────────┘
          │ webhook firmado                                │ webhook firmado
          │ HMAC-SHA256(timestamp + raw_body)              │ (mismo esquema)
          v                                                v
 ┌─ API Gateway HTTP API ──────────────────────────────────────────────────────────┐
 │  POST /webhooks/zendesk                                                         │
 └────────┬────────────────────────────────────────────────────────────────────────┘
          v
   Lambda INGEST (python3.13 arm64, stdlib+boto3)
          │  verifica firma con el body RAW + anti-replay (±300s)
          │  encola y responde 202 en <1s (Zendesk corta a los 12s)
          v
   SQS cxc-mvp-ticket-events ──(3 fallos)──> cxc-mvp-ticket-events-dlq ──> alarma CW
          │                                   (agente IA: cxc-mvp-ia-events + DLQ)
          ├──────────────────────────────┐
          v                              v
   Lambda WORKER (Powertools v3)   Lambda AGENT IA (agent/)
     │ idempotencia DynamoDB         │ clasifica intención (handoff sin LLM)
     │ cxc-mvp-idempotency (TTL)     │ GET /orders/{id} server-side
     │                               │ Claude Haiku 4.5 en Bedrock (grounding
     │                               │ estricto, PII redactada, tool use clásico)
     │                               │ comentario público + tag ia_respondido
     │                               └─ sin datos → plantilla + nota interna (handoff)
     ├─> GET {túnel}/api/orders/{id} ──────────────────────────────┐
     ├─> SES sandbox: email confirmación + enlace CSAT Qualtrics   │
     ├─> CloudWatch /cxc/order-events (JSON) + S3 (archivo)        │
     └─> Zendesk PUT /tickets/{id}/tags (Add Tags:                 │
         confirmacion_enviada — cierra el loop anti-bucle)         │
                                                                   v
                              LARAVEL orders-api (local + túnel cloudflared/ngrok)
                                GET /api/orders/{order_number}  (Bearer)
                                POST /api/webhooks/zendesk      (variante C)

   ── Piezas satélite ──────────────────────────────────────────────────────────────
   MCP SERVER (mcp-server/): FastMCP con tools de órdenes + Zendesk; demo stdio
     con Claude Desktop/Code (el MCP connector NO existe en Bedrock).
   ZAF SIDEBAR (zendesk/sidebar-app/): el agente humano ve la orden al abrir
     el ticket (zcli apps:server + ?zcli_apps=true).
   n8n (n8n/, alternativa B): Zendesk Trigger node (crea webhook+trigger y valida
     HMAC solo) → HTTP Request a la Orders API → email/log → Add Tags. Contraste
     build-vs-buy con el mismo Zendesk y la misma API.
   VARIANTE C (documentada y ejecutable en orders-api/): Zendesk → POST
     /api/webhooks/zendesk → middleware HMAC → Job en cola database → email+log+tag.
```

## Mapa de carpetas

| Carpeta | Qué contiene | README propio |
|---|---|---|
| [`orders-api/`](./orders-api/) | App Laravel del cliente: API de órdenes (contrato canónico) + receptor del webhook (variante C) + seeders + tests | [`orders-api/README.md`](./orders-api/README.md) |
| [`aws/`](./aws/) | Proyecto SAM (stack `cxc-mvp`): HTTP API, Lambdas ingest/worker, SQS+DLQ, DynamoDB idempotencia, S3, alarma, tests sin red | [`aws/README.md`](./aws/README.md) |
| [`agent/`](./agent/) | Lambda del agente IA WISMO (Bedrock + Claude Haiku 4.5, anti-alucinación, PII redactada) + snippet SAM para fusionar en `aws/` | [`agent/README.md`](./agent/README.md) |
| [`mcp-server/`](./mcp-server/) | Servidor MCP `cx-tools` (FastMCP): `get_order_status` + toolset Zendesk; demo con Claude Desktop/Code | [`mcp-server/README.md`](./mcp-server/README.md) |
| [`zendesk/provisioning/`](./zendesk/provisioning/) | Scripts idempotentes que crean custom field, webhooks y triggers vía API | [`zendesk/provisioning/README.md`](./zendesk/provisioning/README.md) |
| [`zendesk/sidebar-app/`](./zendesk/sidebar-app/) | App ZAF v2 de sidebar: estado de la orden en el ticket | [`zendesk/sidebar-app/README.md`](./zendesk/sidebar-app/README.md) |
| [`n8n/`](./n8n/) | Alternativa B: docker compose + workflows exportados a JSON (espejo del flujo A) | [`n8n/README.md`](./n8n/README.md) |
| [`docs/`](./docs/) | Documentación-producto: propuesta, arquitectura, env vars, runbook, checklist fase 0, Qualtrics, guion de demo | — |

## Quickstart por componente

Cada carpeta tiene su README con el detalle completo; esto es el camino feliz en orden de
arranque. Las variables de entorno de TODO el MVP están en
[`docs/ENVIRONMENT.md`](./docs/ENVIRONMENT.md). Antes de nada: completa la
[`docs/fase-0-checklist.md`](./docs/fase-0-checklist.md) (cuentas, budget, SES, Bedrock).

```bash
# 1. Orders API (Laravel) — la "app del cliente"
cd mvp/orders-api
composer install && cp .env.example .env && php artisan key:generate
php artisan migrate --seed          # SQLite + ORD-001..ORD-005
php artisan serve                   # http://127.0.0.1:8000
php artisan queue:listen            # (otra terminal; procesa el webhook de la variante C)
cloudflared tunnel --url http://127.0.0.1:8000   # o: ngrok http 8000 (dominio estático)

# 2. Núcleo AWS (SAM)
cd mvp/aws
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt && .venv/bin/pytest
sam validate --lint && sam build
sam deploy --guided --stack-name cxc-mvp --tags project=cxc-mvp
# Poblar SSM SecureString /cxc-mvp/* (secretos) — ver aws/README.md

# 3. Cableado Zendesk (webhook + triggers, idempotente)
cd mvp/zendesk/provisioning
python create_order_field.py && python create_webhook.py && python create_trigger.py

# 4. Agente IA (tests locales; recursos SAM se fusionan en aws/ vía template-snippet.yaml)
cd mvp/agent && .venv/bin/python -m pytest tests/ -v

# 5. Servidor MCP (demo con Claude Desktop / Claude Code, transporte stdio)
cd mvp/mcp-server && .venv/bin/python -m pytest tests/ -v   # conexión: ver su README

# 6. Sidebar ZAF (demo local sin publicar)
cd mvp/zendesk/sidebar-app && npx @zendesk/zcli apps:server .
# abrir https://<subdominio>.zendesk.com/agent/tickets/<id>?zcli_apps=true

# 7. n8n (alternativa B)
cd mvp/n8n && docker compose up -d    # importar workflows/*.json
```

Verificación end-to-end: resolver un ticket en Zendesk con Order ID `ORD-001` → llega el
email de SES, aparece el evento en `/cxc/order-events`, y el ticket queda con el tag
`confirmacion_enviada`. Si algo falla, [`docs/RUNBOOK.md`](./docs/RUNBOOK.md).

## Decisiones por defecto tomadas (todas reversibles)

Estas son las respuestas a las preguntas abiertas de la propuesta (sección 9 de
`docs/00-PROPUESTA-MVP.md`). Se tomaron para no bloquear la construcción; cambiar
cualquiera es barato y está documentado.

| # | Decisión por defecto | Por qué | Cómo se revierte |
|---|---|---|---|
| 1 | **A como núcleo + B (n8n) como contraste + C documentada** | Cubre las tres respuestas que un senior debe tener: build, buy y "camino más corto" | Cada alternativa es autocontenida; B y C comparten Zendesk y la Orders API con A |
| 2 | **100% Bedrock, sin API directa de Anthropic** | El MCP connector no existe en Bedrock (verificado); el agente usa tool use clásico y el servidor MCP se demuestra vía Claude Desktop/Code (stdio), sin costo extra | Invertir ~$5 en la API directa de Anthropic y demostrar el connector (streamable HTTP tras túnel) |
| 3 | **Auth del endpoint Laravel: middleware custom con `hash_equals`** | 6 líneas, menos piezas que mantener para un solo token estático | Upgrade a **Sanctum** (`php artisan install:api`, tokens con abilities) — documentado en `orders-api/` |
| 4 | **Laravel solo local + túnel (sin Lightsail)** | $0 y suficiente para la demo; ngrok free da dominio dev estático (no se reconfigura Zendesk en cada arranque) | Lightsail $5/mes (3 meses gratis) para demo siempre encendida |

## Documentación

| Documento | Para qué |
|---|---|
| [`docs/00-PROPUESTA-MVP.md`](./docs/00-PROPUESTA-MVP.md) | Propuesta de diseño + investigación verificada (fuente de verdad) |
| [`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md) | Decisiones razonadas (ADR-lite): por qué solved, HTTP API, SQS, DynamoDB, SSM, tool use, PII |
| [`docs/ENVIRONMENT.md`](./docs/ENVIRONMENT.md) | Tabla canónica de TODAS las variables de entorno y dónde vive cada una |
| [`docs/RUNBOOK.md`](./docs/RUNBOOK.md) | Operación: email que no llega, webhook que no dispara, duplicados, agente IA |
| [`docs/fase-0-checklist.md`](./docs/fase-0-checklist.md) | Checklist de cuentas y guardrails (Zendesk, AWS, SES, Bedrock, túnel, Qualtrics) |
| [`docs/qualtrics.md`](./docs/qualtrics.md) | CSAT real con cuenta free + stub fiel de la API de pago + diseño de producción |
| [`docs/demo-script.md`](./docs/demo-script.md) | Guion minuto a minuto de la demo en vivo, con plan B |
