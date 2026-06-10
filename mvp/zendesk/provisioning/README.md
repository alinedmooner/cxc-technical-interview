# Provisioning de Zendesk (cxc-mvp)

Scripts Python **idempotentes** contra la API de Zendesk: se pueden correr el
dia que exista la instancia, y re-correr sin crear duplicados (buscan por
nombre/titulo y actualizan si ya existe).

## Requisitos y setup

```bash
cd mvp/zendesk/provisioning
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt   # requests + pytest
pytest                                 # 25 tests, sin red
```

## Variables de entorno

| Variable | Descripcion | Sale de |
|---|---|---|
| `ZENDESK_SUBDOMAIN` | Subdominio de la instancia (`https://{sub}.zendesk.com`) | Admin |
| `ZENDESK_EMAIL` | Email del agente dueno del API token | Admin |
| `ZENDESK_API_TOKEN` | API token (auth Basic: username `{email}/token`, password el token) | Admin Center > Apps e integraciones > Zendesk API |
| `TARGET_URL` | URL publica del endpoint receptor del webhook | Tunel / API Gateway |
| `ZENDESK_ORDER_FIELD_ID` | Id numerico del custom field "Order ID" | `create_order_field.py` |
| `ZENDESK_WEBHOOK_ID` | Id del webhook de confirmaciones | `create_webhook.py` |
| `ZENDESK_IA_WEBHOOK_ID` | Id del webhook del agente IA | `create_webhook.py --name cxc-mvp-ticket-ia` |
| `ZENDESK_WEBHOOK_SECRET` | Signing secret del webhook (para el endpoint receptor) | salida de `create_webhook.py` o Admin Center |

## Orden de ejecucion

```bash
# 1. Custom field "Order ID" (imprime ZENDESK_ORDER_FIELD_ID)
python create_order_field.py
export ZENDESK_ORDER_FIELD_ID=<id impreso>

# 2. Webhook de confirmaciones (imprime ZENDESK_WEBHOOK_ID y el signing secret)
TARGET_URL=https://mi-endpoint.example.com/api/webhooks/zendesk python create_webhook.py
export ZENDESK_WEBHOOK_ID=<id impreso>

# 3a. Trigger de ticket resuelto -> webhook
python create_trigger.py

# 3b. (Agente IA) segundo webhook + su trigger
TARGET_URL=https://agente.example.com/webhook python create_webhook.py --name cxc-mvp-ticket-ia
export ZENDESK_IA_WEBHOOK_ID=<id impreso>
python create_ia_trigger.py
```

## Que crea cada script

| Script | Recurso | Idempotencia |
|---|---|---|
| `create_order_field.py` | Ticket field "Order ID" (`type: text`) via `POST /api/v2/ticket_fields` | busca por titulo; si existe, solo imprime el id |
| `create_webhook.py` | Webhook `cxc-mvp-ticket-solved` (`POST /api/v2/webhooks`, http_method POST, request_format json, status active) | busca por nombre exacto; si existe, `PUT` |
| `create_trigger.py` | Trigger `MVP - ticket resuelto → webhook` | busca por titulo; si existe, `PUT` |
| `create_ia_trigger.py` | Trigger `MVP - consulta de pedido → agente IA` | idem |
| `verify_signature.py` | (utilidad, no crea nada) verifica firmas HMAC localmente | n/a |
| `zd.py` | (libreria) cliente con auth, timeout 10s y manejo de 429 | n/a |

## Hechos clave del diseno

### Por que `solved` y no `closed`

El trigger dispara cuando el ticket pasa a **solved**. `closed` es **inmutable**
en Zendesk: no acepta comentarios ni tags, asi que el flujo no podria escribir
de vuelta (tag `confirmacion_enviada` ni nota interna). La condicion API es
exactamente:

```json
{"field": "status", "operator": "value", "value": "solved"}
```

El operador `changed_to` **no existe** para `status` en triggers. El anti-bucle
no depende de "cambio a": lo da la segunda condicion de tags.

### Guarda anti-bucle

```json
{"field": "current_tags", "operator": "not_includes", "value": "confirmacion_enviada"}
```

El flujo downstream agrega el tag `confirmacion_enviada` **sin pisar** las tags
existentes con `PUT /api/v2/tickets/{id}/tags` body `{"tags":["confirmacion_enviada"]}`
(Add Tags). Ojo: mandar tags dentro de `PUT /api/v2/tickets/{id}` REEMPLAZA todas.

> **A VERIFICAR en la primera ejecucion real:** que el par
> `current_tags` + `not_includes` sea el que la UI muestra como
> "Tags > contains none of" (es lo que documenta la referencia de condiciones
> de triggers). Si la instancia lo rechaza, crear el trigger a mano en la UI y
> comparar con `GET /api/v2/triggers/{id}`.

### Payload canonico del webhook

```json
{"ticket_id":"{{ticket.id}}","customer_email":"{{ticket.requester.email}}","order_id":"{{ticket.ticket_field_<ID>}}","status":"{{ticket.status}}","subject":"{{ticket.title}}"}
```

Claves requeridas: `ticket_id`, `customer_email`, `order_id`. Opcionales:
`status`, `subject`. `order_id` viene del custom field "Order ID"
(`{{ticket.ticket_field_<ZENDESK_ORDER_FIELD_ID>}}`).

### Timeout de 12s y reintentos del webhook

Zendesk corta el request del webhook a los **12 segundos** y **reintenta** ante
fallo. Consecuencias para el endpoint receptor:

- Responder en **menos de 1 segundo**: aceptar (2xx) y encolar; el trabajo
  pesado va despues, nunca inline.
- Ser **idempotente**: el mismo evento puede llegar 2+ veces (reintentos).
  Deduplicar por `ticket_id` (+ estado) antes de actuar.

### Firma del webhook

```
firma = base64( HMAC-SHA256( key=signing_secret, msg=timestamp + raw_body ) )
```

Headers: `X-Zendesk-Webhook-Signature` y `X-Zendesk-Webhook-Signature-Timestamp`.
El body debe usarse **crudo** (byte a byte); re-serializar el JSON rompe la firma.

El signing secret se obtiene con `GET /api/v2/webhooks/{id}/signing_secret`
(lo intenta `create_webhook.py`). Si ese path devuelve 404 en tu instancia:
Admin Center > Apps e integraciones > Webhooks > (webhook) > **Reveal secret**.

### Probar con el boton "Test webhook"

1. Admin Center > Apps e integraciones > Webhooks > (webhook) > **Test webhook**.
2. Pegar el payload canonico de arriba con valores de ejemplo y enviar.
3. Importante: el test usa el secret de prueba documentado por Zendesk
   (`dGhpc19zZWNyZXRfaXNfZm9yX3Rlc3Rpbmdfb25seQ==`), **no** el secret real del
   webhook. El endpoint receptor debe aceptar ambos solo en modo debug, o
   validarse localmente con la utilidad:

```bash
# Calcular la firma esperada de un body
python verify_signature.py --timestamp "2026-06-09T12:00:00Z" --body '{"ticket_id":"1"}'

# Verificar una firma recibida (exit 0 = valida, 1 = invalida)
python verify_signature.py --timestamp "..." --body-file request.json --signature "..."
```

### Trigger del agente IA: por que NO disparar por comentarios sueltos

Disparar por `comment_includes_word` en cualquier actualizacion es fragil:
re-dispara con notas internas y respuestas de agentes. Diseno elegido para el
MVP (ver `create_ia_trigger.py`):

- `update_type is Create` (solo al **crear** el ticket: maximo un disparo por
  contenido) + `current_tags not_includes ia_respondido` en `all`.
- `subject_includes_word includes "pedido"` O `comment_includes_word includes
  "pedido"` en `any` (en la creacion, el comentario es la descripcion inicial
  del requester).
- El agente IA agrega el tag `ia_respondido` (Add Tags) tras responder.

Alternativa post-MVP mas robusta: formulario/campo "tipo de consulta" + tag al
crear, y disparar por tag en vez de por palabras.

### Rate limiting

`zd.py` honra `Retry-After` ante 429 con clamp a 60s y maximo 3 reintentos.
Todas las llamadas llevan timeout de 10s.

### Comentario interno (referencia para el flujo downstream)

```
PUT /api/v2/tickets/{id}
{"ticket": {"comment": {"body": "...", "public": false}}}
```
