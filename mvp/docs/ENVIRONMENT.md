# Variables de entorno — fuente única de verdad (cxc-mvp)

> Tabla canónica de TODA la configuración del MVP: qué variable existe, qué componente la
> usa y **dónde vive en cada entorno** (local `.env`/export vs AWS). Sigue la
> convención de documentación de variables de la parte 5 (tarea 5.2) adaptada a la
> decisión del MVP: **secretos en SSM Parameter Store SecureString bajo `/cxc-mvp/*`**
> (gratis), **no** Secrets Manager (ver [ADR-05](./ARCHITECTURE.md)).

## Reglas de oro

- **Los secretos NO se commitean.** En AWS viven en **SSM Parameter Store SecureString
  bajo `/cxc-mvp/*`**; en local, en `.env`/exports que están en `.gitignore`.
- **`.env.example` SÍ se commitea** (placeholders, nunca valores reales).
- **Las Lambdas no reciben el secreto por env var.** Reciben el *nombre* del parámetro
  (`*_PARAM`) y lo leen en runtime con `ssm:GetParameter` scoped (CloudFormation no
  resuelve `{{resolve:ssm-secure:...}}` en env vars de Lambda). El valor se cachea por
  contenedor (TTL ≤300s); rotar = actualizar el parámetro y esperar el TTL.
- **Laravel solo lee `env()` en `config/`** (`config/services.php`): con `php artisan
  config:cache` activo, `env()` en runtime devuelve null.
- Si un secreto se commitea por error: **rotarlo de inmediato** en Zendesk/AWS; borrarlo
  del historial no basta.

## Tabla canónica (las 10 variables del canon)

| Variable | Descripción | Componentes que la usan | Local (dev/tests) | AWS (prod/demo) |
|---|---|---|---|---|
| `ORDERS_API_BASE_URL` | URL base de la API de órdenes (en la demo: el túnel hacia Laravel) | `aws/` worker · `agent/` · `mcp-server/` · sidebar (setting `orders_api_base_url`) | `.env` / export | Parámetro del stack SAM → env var (no secreto) |
| `ORDERS_API_TOKEN` | Bearer token de `GET /api/orders/{order_number}`. **Secreto** | `orders-api/` (lo valida) · `aws/` worker · `agent/` · `mcp-server/` · sidebar (setting secure) | `.env` / export | **SSM SecureString `/cxc-mvp/orders-api/token`** (la Lambda recibe `ORDERS_API_TOKEN_PARAM`) |
| `ZENDESK_SUBDOMAIN` | Subdominio de la instancia (`https://{sub}.zendesk.com`), p. ej. `d3v-cxc` | `aws/` worker · `agent/` · `mcp-server/` · `zendesk/provisioning/` | `.env` / export | Env var SAM (no secreto) |
| `ZENDESK_EMAIL` | Email del agente dueño del API token (auth Basic: username `{email}/token`) | `aws/` worker · `agent/` · `mcp-server/` · `zendesk/provisioning/` | `.env` / export | Env var SAM (no secreto) |
| `ZENDESK_API_TOKEN` | API token de Zendesk. **Secreto** | `aws/` worker (Add Tags) · `agent/` (comentarios/tags) · `mcp-server/` · `zendesk/provisioning/` | `.env` / export | **SSM SecureString `/cxc-mvp/zendesk/api-token`** (`ZENDESK_API_TOKEN_PARAM`) |
| `ZENDESK_WEBHOOK_SECRET` | Signing secret del webhook (verificación `base64(HMAC-SHA256(timestamp + raw_body))`). **Secreto** | `aws/` ingest · `orders-api/` (variante C) | `.env` / export (tests usan el secret de test documentado por Zendesk) | **SSM SecureString `/cxc-mvp/zendesk/webhook-secret`** (`ZENDESK_WEBHOOK_SECRET_PARAM`) |
| `BEDROCK_MODEL_ID` | Modelo del agente IA. Default: `us.anthropic.claude-haiku-4-5-20251001-v1:0` | `agent/` | export (solo si se prueba contra Bedrock real) | Env var SAM (no secreto) |
| `AWS_REGION` | Región de despliegue (`us-east-1`) | todas las piezas AWS + scripts | export / perfil AWS CLI | La define el runtime de Lambda |
| `SES_FROM_EMAIL` | Identidad remitente verificada en SES | `aws/` worker | export (tests la mockean) | Parámetro del stack SAM → env var |
| `LOG_LEVEL` | Nivel de logging estructurado (`INFO` default) | todas | `.env` / export | Env var SAM |

### Parámetros SSM — resumen (poblar ANTES del primer evento real)

```bash
aws ssm put-parameter --name /cxc-mvp/zendesk/webhook-secret --type SecureString --value "<signing secret>"
aws ssm put-parameter --name /cxc-mvp/zendesk/api-token      --type SecureString --value "<API token Zendesk>"
aws ssm put-parameter --name /cxc-mvp/orders-api/token        --type SecureString --value "<Bearer Orders API>"
```

> **Nota de fusión (agent/):** los paths SSM de `agent/` ya están unificados al canon
> jerárquico de arriba (`app.py` lee `/cxc-mvp/orders-api/token` y
> `/cxc-mvp/zendesk/api-token`; el snippet resuelve los String no secretos
> `/cxc-mvp/orders-api/base-url`, `/cxc-mvp/zendesk/subdomain` y `/cxc-mvp/zendesk/email`).
> Al fusionar el snippet en `aws/template.yaml`, considerar convertir esos String en
> `Parameters` del template (como hace el principal) en vez de crearlos en SSM.

## Variables auxiliares por componente (no canon, pero existen)

| Variable | Componente | Descripción | Dónde vive |
|---|---|---|---|
| `QUEUE_URL` | `aws/` ingest | URL de la cola SQS destino | Inyectada por el template SAM |
| `EVENTS_BUCKET`, `IDEMPOTENCY_TABLE`, `LOG_GROUP` | `aws/` worker | Recursos del stack (S3, DynamoDB, log group) | Inyectadas por el template SAM |
| `QUALTRICS_SURVEY_URL` | `aws/` worker | Enlace anónimo de la encuesta CSAT; si está vacía, el email sale sin bloque CSAT | Parámetro del stack SAM (ver [`qualtrics.md`](./qualtrics.md)) |
| `*_PARAM` (`ZENDESK_WEBHOOK_SECRET_PARAM`, `ORDERS_API_TOKEN_PARAM`, `ZENDESK_API_TOKEN_PARAM`) | `aws/` ingest/worker | Nombre del parámetro SSM a leer en runtime | Env var SAM |
| `POWERTOOLS_LOG_LEVEL`, `POWERTOOLS_IDEMPOTENCY_DISABLED` | `aws/` worker | Powertools; la segunda SOLO en tests (`tests/conftest.py`) | Env var SAM / pytest |
| `TARGET_URL` | `zendesk/provisioning/` | URL pública del endpoint receptor al crear el webhook | export puntual al correr el script |
| `ZENDESK_ORDER_FIELD_ID` | `zendesk/provisioning/` · sidebar (`app.js`) | Id numérico del custom field "Order ID" (lo imprime `create_order_field.py`) | export / constante en `app.js` |
| `ZENDESK_WEBHOOK_ID`, `ZENDESK_IA_WEBHOOK_ID` | `zendesk/provisioning/` | Ids de los webhooks creados (los imprimen los scripts) | export puntual |
| `ORDERS_API_TIMEOUT_SECONDS`, `ORDERS_API_MAX_RETRIES` | clientes HTTP | Timeout (siempre obligatorio) y reintentos | `.env` / defaults en código |
| `orders_api_base_url`, `orders_api_token` | `zendesk/sidebar-app/` | Settings de la app ZAF; el token es **secure** (lo sustituye el proxy de Zendesk, nunca llega al navegador) | `zcli apps:server` los pide (quedan en `zcli.apps.config.json`, gitignored) |
| `APP_KEY`, `DB_*`, `QUEUE_CONNECTION` | `orders-api/` | Config estándar Laravel (SQLite + colas `database` default) | `.env` de Laravel |

## `.env.example` global de referencia (SE COMMITEA, solo placeholders)

Cada componente tiene el suyo (`orders-api/.env.example`, `mcp-server/.env.example`);
este es el consolidado de referencia del MVP:

```dotenv
# === Orders API (Laravel local + túnel) ===
ORDERS_API_BASE_URL=http://127.0.0.1:8000/api      # en AWS: https://<tunel>/api
ORDERS_API_TOKEN=replace-me-orders-token            # AWS: SSM /cxc-mvp/orders-api/token
ORDERS_API_TIMEOUT_SECONDS=5
ORDERS_API_MAX_RETRIES=3

# === Zendesk (trial d3v-*) ===
ZENDESK_SUBDOMAIN=d3v-ejemplo
ZENDESK_EMAIL=automation@ejemplo.com
ZENDESK_API_TOKEN=replace-me-zendesk-token          # AWS: SSM /cxc-mvp/zendesk/api-token
ZENDESK_WEBHOOK_SECRET=replace-me-webhook-secret    # AWS: SSM /cxc-mvp/zendesk/webhook-secret
# Secret de TEST documentado por Zendesk (solo unit tests, nunca prod):
# dGhpc19zZWNyZXRfaXNfZm9yX3Rlc3Rpbmdfb25seQ==

# === AWS ===
AWS_REGION=us-east-1
SES_FROM_EMAIL=confirmaciones@ejemplo.com           # identidad verificada en SES
LOG_LEVEL=INFO

# === Agente IA (Bedrock) ===
BEDROCK_MODEL_ID=us.anthropic.claude-haiku-4-5-20251001-v1:0

# === Qualtrics (enlace anónimo; vacío = email sin CSAT) ===
QUALTRICS_SURVEY_URL=

# === Provisioning Zendesk (exports puntuales, no .env persistente) ===
# TARGET_URL=https://<endpoint-publico>/webhooks/zendesk
# ZENDESK_ORDER_FIELD_ID=
# ZENDESK_WEBHOOK_ID=
# ZENDESK_IA_WEBHOOK_ID=
```

## Quién valida qué (mapa rápido de secretos)

```
ORDERS_API_TOKEN ────── lo EMITE orders-api (config/services.php)
                        lo USAN worker, agent, mcp-server, sidebar (Bearer)
ZENDESK_API_TOKEN ───── lo EMITE Zendesk (Admin Center > Zendesk API)
                        lo USAN worker/agent/mcp-server/provisioning (Basic {email}/token)
ZENDESK_WEBHOOK_SECRET  lo EMITE Zendesk al crear el webhook (Reveal secret)
                        lo USAN ingest (A) y orders-api (C) para verificar la firma
```
