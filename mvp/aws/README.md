# cxc-mvp / aws — Flujo asíncrono de confirmación post-cierre (Alternativa A)

Proyecto SAM del MVP: cuando un ticket pasa a **SOLVED** en Zendesk, un webhook
firmado llega a una HTTP API, se encola en SQS y un worker consulta la Orders
API, envía el email de confirmación (SES), archiva el evento de negocio
(CloudWatch + S3) y marca el ticket con el tag `confirmacion_enviada`
(guarda anti-bucle del trigger).

## Arquitectura

```
 Zendesk (trigger: status = solved, sin tag confirmacion_enviada)
    |
    | POST JSON firmado (HMAC-SHA256, headers X-Zendesk-Webhook-Signature[-Timestamp])
    v
 HTTP API (API Gateway v2)  POST /webhooks/zendesk
    |
    v
 IngestFunction (python3.13 arm64, solo stdlib + boto3)
    |  1. verifica firma: base64(HMAC-SHA256(secret, timestamp + raw_body))
    |  2. anti-replay: |now - timestamp| <= 300s (ISO 8601)
    |  3. valida payload canonico (ticket_id, customer_email, order_id)
    |  4. SendMessage -> responde 202 {"queued": true} en <1s
    v
 SQS cxc-mvp-ticket-events ----(3 fallos)----> cxc-mvp-ticket-events-dlq
    |  batch 10, ReportBatchItemFailures              |
    v                                                 v
 WorkerFunction (python3.13 arm64, Powertools v3)   Alarma CloudWatch
    |  idempotencia por ticket_id (DynamoDB           (>= 1 msg visible)
    |  cxc-mvp-idempotency, TTL 3600s)
    |
    |--> GET {ORDERS_API_BASE_URL}/orders/{order_id}   (Bearer, timeout 5s,
    |        retry honrando Retry-After con clamp 60s)
    |--> SES v2 send_email (email es-LATAM con estado de la orden + CSAT
    |        si QUALTRICS_SURVEY_URL; MessageRejected del sandbox => warning)
    |--> Log estructurado -> CloudWatch /cxc/order-events (retencion 7 dias)
    |--> S3 put_object events/YYYY/MM/DD/{ticket_id}.json (publico bloqueado)
    '--> PUT https://{sub}.zendesk.com/api/v2/tickets/{id}/tags
             {"tags":["confirmacion_enviada"]}  (Add Tags: NO pisa los tags)
```

Recursos: stack `cxc-mvp`, runtime `python3.13` `arm64`, tag `project=cxc-mvp`
en todo. Los logs del worker van al log group `/cxc/order-events` vía
`LoggingConfig` de Lambda (un solo grupo con retención corta = costo acotado).

## Estructura

```
mvp/aws/
├── template.yaml              # SAM: HTTP API, 2 Lambdas, SQS+DLQ, DynamoDB, S3, alarma
├── samconfig.toml.example     # copiar a samconfig.toml (este SI esta en .gitignore)
├── events/
│   ├── zendesk_solved.json    # evento HTTP API v2 con firma de test valida
│   └── make_event.py          # regenera el evento con timestamp fresco
├── src/
│   ├── ingest/  app.py + requirements.txt (vacio: stdlib + boto3 del runtime)
│   └── worker/  app.py + requirements.txt (aws-lambda-powertools[all], urllib3)
├── tests/                     # pytest, SIN red ni AWS reales
├── requirements-dev.txt
└── README.md
```

## Decisiones clave

- **Ingest sin Powertools (stdlib + boto3 del runtime).** Es el único
  componente en la ruta síncrona del webhook (Zendesk corta a los 12s y
  reintenta): paquete sin dependencias = cold start mínimo y menos superficie.
  El secret del webhook se cachea a nivel de módulo con TTL simple de 300s
  (mismo efecto que Powertools Parameters, cero dependencias). El worker, que
  es asíncrono, sí usa Powertools v3 (Logger, Batch, Idempotency) porque ahí
  el valor supera el costo del paquete.
- **Secretos en SSM Parameter Store SecureString bajo `/cxc-mvp/*`** (gratis;
  no Secrets Manager). Las funciones reciben el *nombre* del parámetro por env
  (`*_PARAM`) y lo leen en runtime con `ssm:GetParameter` scoped. Para tests y
  `sam local` se aceptan las env directas canónicas (`ZENDESK_WEBHOOK_SECRET`,
  `ORDERS_API_TOKEN`, `ZENDESK_API_TOKEN`).
- **Idempotencia por `ticket_id`** (DynamoDB, `expires_after_seconds=3600`):
  la reentrega at-least-once de SQS dentro de la ventana es un no-op. No es
  exactly-once absoluto (dual-write SES/DynamoDB): riesgo residual aceptado
  para un email de confirmación.
- **Fallos parciales**: `ReportBatchItemFailures` + `process_partial_response`.
  Un mensaje veneno reintenta solo, y tras `maxReceiveCount=3` cae a la DLQ
  (con alarma). `raise_on_entire_batch_failure=False`: misma semántica de
  reintento, sin contar la invocación como error de Lambda.
- **SES sandbox**: `MessageRejected` (destinatario no verificado) se degrada a
  warning y el flujo continúa (archivo + tag); el evento queda con
  `email_sent: false` para auditoría.
- **PII por omisión**: `customer_email` no se loguea ni se archiva en S3; la
  correlación es por `ticket_id` / `order_id`.
- **Dinero**: el contrato de la Orders API expone `amount` float; internamente
  se convierte de inmediato a centavos (int). La **moneda** (MXN/COP/CLP) es
  pregunta abierta de discovery: el email no asume símbolo de país.

## Requisitos

- Python 3.14 local (runtime objetivo: python3.13 arm64), SAM CLI >= 1.161.

## Tests (sin red ni AWS)

```bash
cd mvp/aws
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
```

Cubren: firma válida/ inválida/ body manipulado/ base64 (secret de test
documentado por Zendesk), anti-replay (viejo, futuro, no parseable), payload
malformado, happy path del worker (orden + email + S3 + tag), fallo parcial de
lote (solo el messageId malo en `batchItemFailures`), Orders API 500 y Zendesk
caído (reintento), `MessageRejected` del sandbox, y el contenido del email
(CSAT condicional, estados en español). `POWERTOOLS_IDEMPOTENCY_DISABLED=1`
se fija en `tests/conftest.py`.

## Validar, construir, desplegar

```bash
sam validate --lint --region us-east-1

sam build

# Primer deploy interactivo (genera samconfig.toml, que NO se commitea):
sam deploy --guided --stack-name cxc-mvp --tags project=cxc-mvp

# Probar el ingest localmente (regenerar el evento primero: el anti-replay
# rechaza timestamps con mas de 300s):
python3 events/make_event.py
ZENDESK_WEBHOOK_SECRET="dGhpc19zZWNyZXRfaXNfZm9yX3Rlc3Rpbmdfb25seQ==" \
  sam local invoke IngestFunction -e events/zendesk_solved.json

# Logs en vivo:
sam logs --stack-name cxc-mvp --tail
```

## Poblar los parámetros SSM (antes del primer evento real)

```bash
aws ssm put-parameter --name /cxc-mvp/zendesk/webhook-secret \
  --type SecureString --value "<signing secret del webhook en Zendesk>"

aws ssm put-parameter --name /cxc-mvp/zendesk/api-token \
  --type SecureString --value "<API token de Zendesk>"

aws ssm put-parameter --name /cxc-mvp/orders-api/token \
  --type SecureString --value "<token Bearer de la Orders API>"
```

El signing secret real se obtiene al crear el webhook en Zendesk
(Admin Center > Apps and integrations > Webhooks > el webhook > Reveal secret).
Para rotarlo: actualizar el parámetro y esperar <= 300s (TTL del cache).

## SES sandbox (pasos)

1. Verificar la identidad remitente (`SES_FROM_EMAIL`):
   `aws sesv2 create-email-identity --email-identity confirmaciones@midominio.com`
   y confirmar el correo de verificación (o verificar el dominio con DKIM).
2. En sandbox también hay que verificar **cada destinatario** de prueba
   (mismo comando con el email del cliente de prueba). Si no, SES devuelve
   `MessageRejected`: el worker lo loguea como warning y sigue
   (`email_sent: false` en el evento archivado).
3. Para producción: solicitar salida del sandbox (Service Quotas / SES
   production access) y configurar SPF/DKIM/DMARC del dominio remitente.
4. La policy del worker solo permite `ses:SendEmail` cuando
   `ses:FromAddress` = `SesFromEmail` (no puede mandar como otra identidad).

## Configurar Zendesk (resumen)

- Webhook: endpoint = output `WebhookUrl` del stack, método POST, JSON.
- Trigger: condición `{"field":"status","operator":"value","value":"solved"}`
  + `tags` NO contiene `confirmacion_enviada` (anti-bucle), acción
  `notification_webhook` con el JSON body canónico:
  `{"ticket_id":"{{ticket.id}}","customer_email":"{{ticket.requester.email}}","order_id":"<custom field>","status":"{{ticket.status}}","subject":"{{ticket.title}}"}`.
- Nota verificada: el trigger se dispara en SOLVED (closed es inmutable: no
  acepta comentarios ni tags) y `changed_to` no existe para status.

## Guardrails de costo

- **Presupuesto**: crear un AWS Budget (p. ej. 10 USD/mes) con alerta al 80%:
  `aws budgets create-budget ...` o consola > Billing > Budgets.
- **Logs**: retención 7 días en `/cxc/order-events` y en el log group del
  ingest (definidos en el template; nada de retención infinita).
- **S3**: lifecycle de 90 días sobre `events/`; acceso público bloqueado.
- **DynamoDB**: on-demand + TTL (`expiration`): la tabla se autolimpia.
- **Lambda/SQS**: `MaximumConcurrency: 10` en el event source (el cuello real
  es la cuota de SES sandbox y el rate limit de Zendesk, no Lambda);
  arm64 + 128/256 MB. Todo el stack queda dentro o muy cerca del free tier
  con volúmenes de MVP.
- **Alarma DLQ** incluida; agregar `AlarmActions` (SNS) al pasar a producción.

## Variables de entorno (canon)

| Variable | Donde | Notas |
|---|---|---|
| `ZENDESK_WEBHOOK_SECRET_PARAM` | ingest | nombre del parámetro SSM del secret |
| `ZENDESK_WEBHOOK_SECRET` | tests/local | bypass directo (nunca en prod) |
| `QUEUE_URL` | ingest | inyectada por el template |
| `ORDERS_API_BASE_URL` | worker | parámetro del stack |
| `ORDERS_API_TOKEN_PARAM` / `ORDERS_API_TOKEN` | worker | SSM / bypass tests |
| `ZENDESK_SUBDOMAIN`, `ZENDESK_EMAIL` | worker | auth Basic `{email}/token` |
| `ZENDESK_API_TOKEN_PARAM` / `ZENDESK_API_TOKEN` | worker | SSM / bypass tests |
| `SES_FROM_EMAIL` | worker | identidad verificada en SES |
| `QUALTRICS_SURVEY_URL` | worker | si está vacía no se incluye CSAT |
| `EVENTS_BUCKET`, `IDEMPOTENCY_TABLE`, `LOG_GROUP` | worker | inyectadas por el template |
| `LOG_LEVEL` / `POWERTOOLS_LOG_LEVEL` | ambas | default INFO |
