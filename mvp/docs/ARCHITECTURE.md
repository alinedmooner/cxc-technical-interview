# Arquitectura — decisiones razonadas (ADR-lite)

> Cada sección es una decisión con **Contexto / Decisión / Consecuencias**. El diagrama
> completo está en el [`README.md`](../README.md) del MVP; la investigación que respalda
> cada hecho verificado, en [`00-PROPUESTA-MVP.md`](./00-PROPUESTA-MVP.md). Formato
> ADR-lite a propósito: lo que importa en una decisión es el *por qué* y el *costo de
> revertirla*, no la burocracia.

Estado de todas las decisiones: **aceptadas** (2026-06-09). Ninguna es irreversible;
cada una indica qué la haría cambiar.

---

## ADR-01 — El trigger se dispara en `solved`, no en `closed`

**Contexto.** El enunciado dice "cuando un ticket se cierra". En Zendesk, un ticket
**closed es inmutable**: no acepta comentarios ni tags (los endpoints fallan
explícitamente). El paso solved→closed lo hace una automation (4 días por defecto) y una
regla de sistema fija a los 28 días. Además, en la Triggers API el operador "Changed to"
**no existe** para status: la condición correcta es
`{"field":"status","operator":"value","value":"solved"}`.

**Decisión.** El trigger se dispara cuando el ticket pasa a **SOLVED**, con guarda
anti-bucle `Tags > Contains none of > confirmacion_enviada` (el worker actualiza el
ticket y los triggers se re-evalúan: sin la guarda habría bucle infinito).

**Consecuencias.**
- El worker puede cerrar el loop: añade el tag `confirmacion_enviada` con **Add Tags**
  (`PUT /api/v2/tickets/{id}/tags`, que añade sin pisar; mandar tags en el update general
  del ticket las reemplazaría todas).
- "Resuelto" para el negocio = solved; si el cliente exigiera literalmente "closed",
  habría que registrar el evento sin tocar el ticket (no hay marca de procesado posible)
  y la idempotencia pasaría a ser la única defensa contra duplicados.
- El tag además sirve de evidencia visual en la demo.

---

## ADR-02 — API Gateway HTTP API, no REST API ni Function URL

**Contexto.** El webhook de Zendesk necesita un endpoint HTTPS público. Opciones: REST
API ($3.50/M requests), **HTTP API** ($1.00/M), o Lambda Function URL ($0, hay tutorial
oficial de webhooks con ella). Restricción dura: la verificación HMAC necesita el **body
crudo**, y los authorizers de API Gateway **no reciben el body** (verificado) — la firma
se valida sí o sí dentro del handler.

**Decisión.** **HTTP API** (API Gateway v2) con `POST /webhooks/zendesk` y verificación
de firma en la Lambda ingest.

**Consecuencias.**
- 3.5x más barato que REST API; con volúmenes de MVP, centavos.
- Renunciamos a features de REST API que no usamos (API keys, usage plans, request
  validation) — la auth real es la firma HMAC, no una API key.
- Function URL queda documentada como alternativa $0: el trade-off es perder throttling
  configurable, métricas por ruta y dominios custom; para producción multi-cliente
  preferimos el gateway.
- Como la firma se valida en el handler, un atacante puede *invocar* la Lambda (costo
  mínimo de invocaciones basura); mitigable con throttling del stage si hiciera falta.

---

## ADR-03 — SQS estándar + DLQ, no EventBridge custom bus

**Contexto.** Zendesk corta el webhook a los **12 segundos** y reintenta (5x en timeout);
el endpoint debe responder <1s y el procesamiento (consultar la Orders API, SES, S3, tag)
es lento y falible. Hace falta un buffer asíncrono. Candidatos: SQS, EventBridge custom
bus, Step Functions.

**Decisión.** **SQS estándar** (`cxc-mvp-ticket-events`) con **DLQ**
(`cxc-mvp-ticket-events-dlq`, `maxReceiveCount=3`) y alarma CloudWatch sobre la DLQ.
El agente IA usa su propio par de colas (`cxc-mvp-ia-events` + DLQ).

**Consecuencias.**
- Reintentos con backoff y aislamiento de mensajes veneno **gratis** (DLQ +
  `ReportBatchItemFailures`): un mensaje malo no bloquea el lote.
- EventBridge brillaría con N consumidores heterogéneos y content-based routing; aquí hay
  UN consumidor por flujo y el routing ya lo hizo el trigger de Zendesk. EventBridge
  además necesita una DLQ por target (SQS al final de todos modos) y hace el reintento
  menos observable.
- SQS estándar es **at-least-once**: la idempotencia es obligatoria (ADR-04). FIFO no
  aporta: el orden entre tickets distintos no importa y el dedupe de 5 minutos de FIFO es
  más débil que nuestra ventana de idempotencia.
- Si mañana hay 3+ consumidores del mismo evento (analytics, CRM, billing), se antepone
  EventBridge o SNS fan-out a las colas — cambio aditivo, no destructivo.

---

## ADR-04 — Idempotencia con DynamoDB + TTL (clave `ticket_id`)

**Contexto.** Hay duplicados por tres vías: Zendesk reintenta el webhook (timeout/409),
SQS estándar es at-least-once, y un agente puede re-resolver un ticket reabierto. El peor
efecto es **duplicar el email al cliente**.

**Decisión.** Idempotencia en el worker con **Powertools v3 Idempotency** sobre la tabla
**`cxc-mvp-idempotency`** (on-demand, **TTL** `expires_after_seconds=3600`), clave por
`ticket_id`.

**Consecuencias.**
- Re-entregas dentro de la ventana son no-op; la tabla se autolimpia con TTL (costo ~$0
  en always-free).
- **No es exactly-once absoluto**: hay dual-write (SES y DynamoDB no son transaccionales).
  Riesgo residual aceptado para un email de confirmación; si el side-effect fuera un
  cobro, haríamos outbox/saga.
- Un ticket re-resuelto **después** de 1h vuelve a enviar email: comportamiento elegido
  (la reapertura legítima merece nueva confirmación). El TTL es el dial.
- DynamoDB y no ElastiCache/estado en memoria: Lambda es efímera y multi-instancia; el
  estado compartido debe vivir fuera.

---

## ADR-05 — Secretos en SSM Parameter Store SecureString, no Secrets Manager

**Contexto.** Hay tres secretos (`ORDERS_API_TOKEN`, `ZENDESK_API_TOKEN`,
`ZENDESK_WEBHOOK_SECRET`). Secrets Manager cuesta **$0.40/secreto/mes** y ofrece rotación
automática y replicación cross-region. SSM Parameter Store standard con SecureString es
**gratis** (cifrado KMS con la llave administrada).

**Decisión.** Todos los secretos viven en **SSM Parameter Store SecureString bajo
`/cxc-mvp/*`**. Las Lambdas reciben el *nombre* del parámetro por env var (`*_PARAM`) y lo
leen en runtime con `ssm:GetParameter` scoped al prefijo, cacheado por contenedor (TTL
300s en el ingest, `lru_cache` en el agente). CloudFormation no resuelve
`{{resolve:ssm-secure:...}}` en variables de entorno de Lambda — por eso la lectura es en
runtime, que además es la práctica correcta (el valor no queda plano en la configuración
de la función).

**Consecuencias.**
- $0 vs $1.20/mes — irrelevante en dinero, relevante como criterio: usar el servicio caro
  solo cuando se usa lo que lo encarece.
- La rotación es manual: actualizar el parámetro y esperar el TTL del cache (≤300s). Sin
  rotación automática ni replicación — aceptable para un MVP de un solo entorno.
- Migrar a Secrets Manager es cambiar el ARN y la llamada de lectura; se haría si el
  cliente exige rotación automática auditada o secretos compartidos cross-account.

---

## ADR-06 — Agente IA con tool use clásico, no MCP connector (no existe en Bedrock)

**Contexto.** Queremos demostrar MCP como pieza reutilizable Y un agente que corre con
créditos AWS. Hecho verificado: **el MCP connector de la API de Anthropic NO existe en
Amazon Bedrock**. Usar la API directa de Anthropic costaría ~$5 de crédito propio.

**Decisión.** Dos piezas separadas:
1. El **agente productivo** (`agent/`) corre 100% en Bedrock (Claude Haiku 4.5,
   `BEDROCK_MODEL_ID` default `us.anthropic.claude-haiku-4-5-20251001-v1:0`) con **tool
   use clásico**: el backend ejecuta `get_order_status()` server-side y el modelo recibe
   los datos verificados (grounding por inyección hoy, loop de tool use documentado como
   evolución).
2. El **servidor MCP** (`mcp-server/`, FastMCP) se demuestra por **stdio con Claude
   Desktop/Code**, sin infraestructura ni costo.

**Consecuencias.**
- $0 extra y cero dependencia de una API key personal; la demo MCP no necesita red.
- El agente y el servidor MCP comparten el mismo contrato de tool (`get_order_status`),
  así que la historia "la herramienta se escribe una vez y se reusa entre hosts" se
  sostiene con código, no con slides.
- Si se aprueba ~$5 de crédito Anthropic, el connector se demuestra con streamable HTTP
  tras túnel (beta header `mcp-client-2025-11-20`) sin tocar el servidor.
- Trampa evitada: prometer "MCP en Bedrock" sería un error verificable.

---

## ADR-07 — PII se resuelve server-side; el LLM nunca ve el email del cliente

**Contexto.** El payload del webhook y el contrato de la Orders API incluyen
`customer_email`. Un agente LLM que recibe PII la puede filtrar en una respuesta, en logs
del proveedor o en un prompt injection. Además el monto (`amount`) es dato sensible de
negocio que el agente no necesita para responder "dónde está mi pedido".

**Decisión.** Resolución de identidad **server-side** en todas las capas:
- Al LLM solo viajan datos operativos: `order_id`, estado, fechas, carrier. El
  `customer_email` y el `amount` se **filtran antes** de armar el prompt; el texto del
  cliente pasa por `redact_pii()` (emails/teléfonos).
- El tool **nunca acepta email libre** como argumento: se consulta por `order_id` que
  llega del custom field del ticket, no de lo que diga el modelo.
- El email de SES lo rellena Python con datos del webhook (el LLM no redacta el correo).
- Mismo criterio en el servidor MCP (`get_order_status` y `get_ticket` filtran PII) y en
  los logs/S3 del worker (correlación por `ticket_id`/`order_id`, nunca por email).

**Consecuencias.**
- Hay un **test estrella** que inspecciona los kwargs reales de la llamada al modelo y
  falla si aparece un email/teléfono/monto — la política es ejecutable, no aspiracional.
- El agente no puede responder preguntas que requieran PII ("¿a qué correo me llegó?");
  esas van a handoff humano por diseño.
- Bedrock ya no entrena con datos de clientes, pero el diseño no depende de esa promesa:
  la PII simplemente no sale del backend.

---

## Decisiones menores (registradas, sin ADR completo)

| Decisión | Razón corta |
|---|---|
| Runtime `python3.13` `arm64` en todas las Lambdas | arm64 ~20% más barato; Powertools v3 soportado |
| Ingest sin Powertools (stdlib + boto3) | Está en la ruta síncrona del webhook: cold start mínimo; el worker asíncrono sí usa Powertools (Logger/Batch/Idempotency) |
| Log group único `/cxc/order-events`, retención 7 días | Un solo lugar para la demo y costo acotado; nada de retención infinita |
| Dinero como centavos (int) internamente | Float para dinero es bug en potencia; el contrato API expone float porque es del cliente, la frontera convierte. La **moneda** (MXN/COP/CLP) es pregunta abierta de discovery |
| 429 de Zendesk: honrar `Retry-After` con clamp 60s | No martillar al rate limit; el clamp evita que un header malicioso/roto duerma el worker minutos |
| Triggers con doble guarda (tag + idempotencia) | Defensa en profundidad contra bucles: el tag corta el re-disparo en Zendesk, DynamoDB corta el duplicado en AWS |
| n8n como alternativa B, no como núcleo | Su Zendesk Trigger node resuelve webhook+HMAC solo (argumento "buy" honesto), pero observabilidad/IaC débiles vs CloudWatch+SAM para el caso de control fino |
