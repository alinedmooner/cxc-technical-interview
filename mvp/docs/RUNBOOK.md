# Runbook — operación del MVP (cxc-mvp)

> Guía de diagnóstico para cuando algo falla, pensada para que **cualquiera** (no solo
> quien lo construyó) pueda mitigar — incluida la versión bajo presión de "estoy en medio
> de la demo y no salió el email". Cada escenario va de lo más probable a lo más raro.
>
> Principios: **mitigar primero, entender después** (blameless); nada de parches a mano
> en recursos desplegados — el fix va por código + redeploy.

## Comandos base (tenerlos a mano)

```bash
# Logs de negocio en vivo (worker escribe aquí):
aws logs tail /cxc/order-events --follow

# Logs de TODO el stack (ingest + worker) con SAM:
sam logs --stack-name cxc-mvp --tail

# Profundidad de la DLQ:
DLQ_URL=$(aws sqs get-queue-url --queue-name cxc-mvp-ticket-events-dlq --query QueueUrl --output text)
aws sqs get-queue-attributes --queue-url "$DLQ_URL" \
  --attribute-names ApproximateNumberOfMessages

# Inspeccionar mensajes de la DLQ SIN consumirlos (visibility 0 = siguen visibles):
aws sqs receive-message --queue-url "$DLQ_URL" \
  --max-number-of-messages 5 --visibility-timeout 0 \
  --attribute-names All --message-attribute-names All

# Estado de la idempotencia (¿este ticket ya se procesó?):
aws dynamodb scan --table-name cxc-mvp-idempotency --max-items 20

# Identidades SES verificadas (sandbox: remitente Y destinatario deben estar):
aws sesv2 list-email-identities

# Salidas del stack (WebhookUrl, nombres de recursos):
aws cloudformation describe-stacks --stack-name cxc-mvp \
  --query "Stacks[0].Outputs" --output table
```

---

## Escenario 1 — El ticket se resolvió pero NO llega el email

**Síntoma:** el agente marca el ticket como solved y el cliente no recibe nada.

Diagnóstico en orden (cada paso descarta una capa):

1. **¿El evento llegó a AWS?** `aws logs tail /cxc/order-events --follow` y re-resolver
   (o re-enviar con *Test webhook*). Si no aparece nada → el problema está antes de AWS:
   ir al **Escenario 2** (webhook/trigger).
2. **¿Hay mensajes en la DLQ?** (comando arriba). Si hay, inspeccionarlos con
   `receive-message --visibility-timeout 0` y leer la excepción en
   `sam logs --stack-name cxc-mvp --tail`:
   - **Transitoria** (timeout de la Orders API porque el túnel estaba caído, 5xx, 429):
     levantar el upstream y hacer redrive:
     `aws sqs start-message-move-task --source-arn <arn-de-la-dlq>`.
   - **Envenenada** (payload sin `order_id`, orden inexistente): NO redrive a ciegas;
     corregir el origen (custom field vacío en el ticket) y descartar con registro.
3. **¿SES rechazó el envío? (la causa #1 en sandbox).** Buscar `MessageRejected` en los
   logs: en sandbox SES **solo envía a identidades verificadas**. El worker lo degrada a
   warning y continúa (el evento queda con `email_sent: false` en S3/CloudWatch — por eso
   puede haber tag `confirmacion_enviada` sin email). Verificar:
   ```bash
   aws sesv2 list-email-identities    # ¿están remitente Y destinatario, VERIFIED?
   aws sesv2 create-email-identity --email-identity cliente-prueba@mail.com  # si falta
   ```
   El email del requester del ticket de prueba debe ser una identidad verificada.
4. **¿La Orders API respondió?** Buscar el GET en los logs. Si hay timeout/connection
   refused: el túnel está caído o `ORDERS_API_BASE_URL` apunta a una URL vieja
   (cloudflared quick tunnel cambia de URL en cada arranque). Probar a mano:
   `curl -H "Authorization: Bearer $ORDERS_API_TOKEN" https://<tunel>/api/orders/ORD-001`.
   Si la URL cambió: actualizar el parámetro del stack (`sam deploy` con el nuevo valor).
5. **¿Token rotado?** 401 de la Orders API o de Zendesk en logs → comparar el SSM
   (`aws ssm get-parameter --name /cxc-mvp/orders-api/token --with-decryption`) con el
   valor real. Tras actualizar el parámetro, esperar ≤300s (TTL del cache en la Lambda).
6. **Revisar spam** del buzón destino. En serio: es sandbox, sin dominio con DKIM propio.

## Escenario 2 — El webhook no dispara (no llega nada a AWS)

**Síntoma:** resolver el ticket no produce NINGÚN log de ingest.

1. **Test webhook primero** (aísla trigger vs webhook): Admin Center > Apps and
   integrations > Webhooks > el webhook > **Test webhook**. Manda un payload de prueba al
   endpoint:
   - Llega 401 → la firma/secret no coincide en el ingest (¿se pobló
     `/cxc-mvp/zendesk/webhook-secret` con el secret REAL del webhook, no el de test?).
   - Llega 202 → el webhook está sano; el problema es el **trigger**.
   - No llega nada → URL del endpoint mal configurada (comparar con el output
     `WebhookUrl` del stack) o **circuit breaker** (punto 3).
2. **Condiciones del trigger.** Verificar en Admin Center (o por API) que el trigger
   tiene exactamente: status `{"field":"status","operator":"value","value":"solved"}` —
   el operador `changed_to` NO existe para status — y la guarda
   `Tags > Contains none of > confirmacion_enviada`. Trampas frecuentes:
   - El ticket de prueba **ya tiene** el tag `confirmacion_enviada` (de una corrida
     anterior) → el trigger jamás disparará. Quitar el tag o usar ticket nuevo.
   - El ticket se marcó **closed** (no solved): closed es inmutable y el flujo no aplica.
   - El trigger quedó desactivado o reordenado tras otro trigger que corta la cadena.
   - Re-correr `zendesk/provisioning/create_trigger.py` lo deja en el estado canónico
     (es idempotente).
3. **Circuit breaker de Zendesk.** Si el endpoint falló ≥70% en 5 minutos, Zendesk
   desactiva temporalmente el webhook. Revisar Admin Center > Webhooks > el webhook >
   **Activity**: ahí está el historial de invocaciones, códigos de respuesta y si está
   en breaker. Arreglar el endpoint ANTES de reintentar (si sigue fallando, el breaker
   vuelve). Recordar: Zendesk corta a los **12s** y reintenta — si el ingest tarda, eso
   cuenta como fallo.
4. **Túnel caído** (afecta a la variante C y a la Orders API): `curl -sS https://<tunel>`
   desde fuera. Si murió, relevantar `cloudflared tunnel --url http://127.0.0.1:8000` y —
   si la URL cambió — actualizar el webhook (`TARGET_URL=... python create_webhook.py`
   re-apunta el existente, es idempotente). Con ngrok y dominio estático esto no pasa:
   por eso es el recomendado para la demo.

## Escenario 3 — Emails duplicados / el ticket se procesó dos veces

**Síntoma:** el cliente recibió dos confirmaciones del mismo ticket.

1. **¿Existe el registro de idempotencia?**
   `aws dynamodb scan --table-name cxc-mvp-idempotency --max-items 20` — debería haber un
   item por `ticket_id` procesado, con atributo de expiración (TTL 3600s).
2. Si NO hay items: la idempotencia está apagada o mal cableada. Verificar que
   `POWERTOOLS_IDEMPOTENCY_DISABLED` **no** esté seteada en la Lambda desplegada (solo
   existe para pytest) y que `IDEMPOTENCY_TABLE` apunte a la tabla del stack.
3. Si SÍ hay items y aun así hubo doble email: ¿pasó **más de 1h** entre los dos envíos?
   El TTL expira a los 3600s a propósito (un ticket re-resuelto después de 1h re-envía:
   comportamiento elegido, ver ADR-04). Si el negocio quiere otra ventana, es un
   parámetro, no un bug.
4. Caso residual conocido: dual-write (el email salió y el worker murió antes de
   confirmar la idempotencia; SQS reentregó). Ventana de milisegundos, riesgo aceptado
   para un email de confirmación — documentado en ADR-04.
5. Bucle de trigger (muchos eventos, no dos): verificar que el worker SÍ está poniendo el
   tag (`confirmacion_enviada` visible en el ticket) y que la guarda *contains none of*
   sigue en el trigger.

## Escenario 4 — El agente IA no responde o responde mal

**Síntoma A — no responde nada en el ticket:**

1. **¿Disparó el trigger de IA?** Mismo diagnóstico del Escenario 2 pero con el webhook
   `cxc-mvp-ticket-ia` y la guarda `Tags > Contains none of > ia_respondido`. Trampa
   conocida: tras la primera respuesta el tag persiste y el segundo mensaje del cliente
   ya no re-dispara (limitación documentada del MVP — quitar el tag a mano para repetir
   la demo).
2. **¿Model access habilitado?** `AccessDeniedException` en los logs de la Lambda agent →
   no se habilitó el acceso a Claude en Bedrock (consola > Bedrock > Model access). Debió
   quedar hecho en Fase 0:
   ```bash
   aws bedrock list-foundation-models --by-provider anthropic \
     --query "modelSummaries[].modelId" --output table
   ```
   Verificar que `BEDROCK_MODEL_ID` (`us.anthropic.claude-haiku-4-5-20251001-v1:0`)
   existe en la región y que el rol de la Lambda tiene `bedrock:InvokeModel`.
3. **DLQ del agente:** misma mecánica con `cxc-mvp-ia-events-dlq`. 429 de Zendesk al
   publicar el comentario → el handler honra `Retry-After` (clamp 60s) y deja que SQS
   reentregue: esperar, no intervenir.
4. **¿Los SecureString existen?** El agente lee sus tokens de SSM en runtime; si el
   parámetro no existe, falla al primer uso (visible en logs).

**Síntoma B — responde, pero "alucina" o da datos raros:**

1. Por diseño **no puede inventar órdenes**: si la API devolvió `found=false`, responde
   plantilla fija + nota interna de handoff (sin LLM). Si "inventó" un estado, revisar en
   los logs qué devolvió REALMENTE `GET /orders/{id}` — lo más probable es que la API
   haya respondido datos viejos del seeder, no que el modelo haya creado nada.
2. Verificar que el bloque `DATOS_DE_LA_ORDEN` del prompt (visible en logs con
   `LOG_LEVEL=DEBUG`, ya redactado de PII) coincide con la respuesta de la API.
3. Si la respuesta contiene email/teléfono/monto: eso es un bug grave de la capa
   `redact_pii()` — hay un test que lo cubre; reproducirlo en pytest antes de tocar nada.
4. Respuestas fuera de tono/idioma: el system prompt vive en
   `agent/prompts/system_prompt.md`; cambiarlo es deploy, no incidente.

## Escenario 5 — Alarma de la DLQ disparada (CloudWatch)

1. Es la señal agregada de los escenarios 1-4: inspeccionar la DLQ (comandos base),
   clasificar transitoria vs envenenada, y seguir el escenario que corresponda.
2. Tras resolver la causa: redrive con `aws sqs start-message-move-task
   --source-arn <arn-dlq>` (o consola SQS > *Start DLQ redrive*).
3. Si la causa fue un bug de código: issue + fix por PR **con un test que reproduzca el
   mensaje envenenado**. Nada de editar la Lambda en la consola.

## Checklist exprés para la demo (60 segundos antes de empezar)

```bash
curl -sS -H "Authorization: Bearer $ORDERS_API_TOKEN" https://<tunel>/api/orders/ORD-001   # Laravel+túnel OK
aws sqs get-queue-attributes --queue-url "$DLQ_URL" --attribute-names ApproximateNumberOfMessages  # DLQ en 0
aws sesv2 list-email-identities                                                            # 2 identidades VERIFIED
aws bedrock list-foundation-models --by-provider anthropic --query "length(modelSummaries)" # acceso a modelos
aws logs tail /cxc/order-events --since 5m                                                  # sin errores recientes
```

Plan B completo de la demo (túnel caído, Zendesk caído): [`demo-script.md`](./demo-script.md).
