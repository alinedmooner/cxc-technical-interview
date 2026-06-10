# Propuesta de MVP real — Integración Zendesk · Laravel · AWS · IA/MCP · n8n

> **Estado:** registro de diseño e investigación previo a la construcción del MVP; las decisiones
> finales están en el [`README.md`](../README.md). Investigación verificada contra documentación
> oficial el 2026-06-09 (siete frentes: Zendesk, AWS, n8n, IA/MCP, Qualtrics, Laravel, auditoría del repo).
> El objetivo: un MVP **ejecutable end-to-end con servicios reales**, no mocks, gastando ~$0
> (créditos AWS + trials + open source), que sirva como demo viva del ejercicio técnico de CXC Global.

---

## 1. Resumen ejecutivo

Construiremos en `mvp/` el flujo completo del ejercicio con **tres piezas reales conectadas**:

1. **Zendesk real** (trial estándar de 14 días con subdominio `d3v-*`): trigger al resolver
   ticket → webhook firmado HMAC.
2. **AWS real** (SAM): API Gateway HTTP API → Lambda *ingest* (verifica firma) → SQS (+DLQ) → Lambda
   *worker* (idempotencia DynamoDB + Powertools) → SES (sandbox) + CloudWatch + S3 + tag de vuelta a Zendesk.
3. **Laravel 13 real** (local + túnel): la "app del cliente" con `GET /api/orders/{order_number}` Bearer,
   seeders ORD-001..ORD-005, colas database, tests Pest.

Encima de ese núcleo: **agente IA** "¿dónde está mi pedido?" con **Bedrock + Claude Haiku 4.5** y tool use,
**servidor MCP** (FastMCP) reutilizable, **app de sidebar ZAF** para que el agente vea la orden, **n8n**
como contraste build-vs-buy, y **Qualtrics** con encuesta CSAT real (enlace anónimo) + stub documentado de
su API (el free account no da acceso a API — verificado).

**Costo total estimado: < $1 en créditos AWS** (centavos de Bedrock y API Gateway; todo lo demás cae en
always-free o corre local).

---

## 2. Hallazgos clave del análisis (verificados, con trampas)

### 2.1 Zendesk — lo que cambia el diseño

| Hecho verificado | Implicación para el MVP |
|---|---|
| Un ticket **closed es inmutable**: no acepta comentarios ni tags (los endpoints de tags fallan explícitamente). El paso solved→closed lo hace una automation (4 días default) y una regla de sistema **fija e inamovible** a los 28 días. | **El trigger se dispara en `Status: Changed to Solved`, NO en closed.** Si disparáramos en closed no podríamos marcar el ticket como "procesado". Este matiz es clave en el diseño. |
| En la Triggers API el operador "Changed to" para status es `{"field":"status","operator":"value","value":"solved"}` (el operador `changed_to` **no existe** para status). | El script de aprovisionamiento del trigger usa ese JSON exacto. |
| Webhook: firma `base64(HMAC-SHA256(timestamp + raw_body))`, headers `X-Zendesk-Webhook-Signature` y `X-Zendesk-Webhook-Signature-Timestamp`. Secret de test documentado: `dGhpc19zZWNyZXRfaXNfZm9yX3Rlc3Rpbmdfb25seQ==`. | La verificación va **en el handler de la Lambda con el body RAW** (los authorizers de API Gateway no reciben el body — verificado). Tests unitarios con el secret de test ANTES de crear el webhook real. |
| Webhook: **timeout 12 s**, reintenta 5× en timeout, 3× en 409; circuit breaker si 70% de errores en 5 min. | El endpoint responde 200/202 en <1 s y encola; el procesamiento es asíncrono. Idempotencia obligatoria (Zendesk reintenta). |
| Tags: mandarlas en `PUT /api/v2/tickets/{id}` **reemplaza todas**. Para añadir sin pisar: `PUT /api/v2/tickets/{id}/tags` (Add Tags). | El worker usa Add Tags para poner `confirmacion_enviada`. |
| **Bucles de trigger**: si el worker actualiza el ticket, los triggers se re-evalúan. | Condición de guarda en el trigger: `Tags > Contains none of > confirmacion_enviada`. |
| Rate limits: Update Ticket = 30 updates/10 min/usuario/ticket; cuenta Team 200 req/min … Enterprise 700. 429 trae `Retry-After`. | El cliente Python honra `Retry-After` (ya lo hace `parte-3`). |
| Instancia gratis: **trial estándar de 14 días** ([registro](https://www.zendesk.com/register/free-trial/)), subdominio con prefijo `d3v-`. Para partners del Marketplace existe además la cuenta sponsored del Developer Program (Suite Enterprise, 5 agentes, no expira; [formulario](https://forms.gle/NDkrqK9xkZrnWoyk9)). | El MVP usa el trial estándar `d3v-<algo>`. Si el trial expira, los scripts de aprovisionamiento idempotentes reconstruyen la instancia en minutos. |
| ZAF sidebar app: `npx @zendesk/zcli apps:new` / `apps:server`, demo local con `?zcli_apps=true` sin publicar nada. API externa vía `client.request()` con secure settings + proxy de Zendesk. | Esfuerzo de horas. Cubre el requisito de Parte 6: "que los agentes vean la información del pedido al abrir el ticket". |

### 2.2 AWS — free tier 2026 y decisiones de costo

- **Modelo nuevo de free tier** (cuentas post 15-jul-2025): $100 al crear cuenta + hasta $100 por 5
  actividades de $20 (¡una es "probar un prompt en Bedrock" y otra "crear un budget"!). El *free account
  plan* dura 6 meses o hasta agotar créditos y **cierra la cuenta al expirar** (90 días para recuperar).
  Verificar en qué esquema está la cuenta y la letra pequeña de los créditos.
- **Always free** cubre casi todo el MVP: Lambda 1M req + 400k GB-s, SQS 1M, DynamoDB 25 GB, CloudWatch
  5 GB logs + 10 alarmas + 3 dashboards, EventBridge Scheduler 14M, SNS 1M, **SSM Parameter Store standard
  gratis** (ahí van los secretos — Secrets Manager cuesta $0.40/secreto/mes).
- **API Gateway HTTP API** ($1.00/M) en vez de REST ($3.50/M); alternativa $0: **Lambda Function URL**
  (hay tutorial oficial de webhook con Function URL). Implementamos HTTP API y documentamos el trade-off.
- **SES sandbox basta para la demo**: solo envía a identidades verificadas (200/24 h) — se verifican
  el email del remitente y el del "cliente" de prueba. Documentamos el proceso de production access sin ejecutarlo.
- **Bedrock**: sin free tier pero elegible para créditos. **Claude Haiku 4.5 ($1/$5 por MTok)** — una
  conversación de demo cuesta <$0.01. Hay que **habilitar model access en consola ANTES del día de la demo**.
  Dos integraciones: la nueva "Claude in Amazon Bedrock" (cliente `AnthropicBedrockMantle`, model id
  `anthropic.claude-haiku-4-5`) y la legacy InvokeModel/Converse (`us./global. + anthropic.claude-haiku-4-5-20251001-v1:0`).
  Confirmar IDs con `aws bedrock list-foundation-models --by-provider anthropic`.
- **Runtime Lambda**: python3.13 o python3.14, **arm64** (más barato). Powertools v3 (Logger + Idempotency
  con DynamoDB TTL).
- **Guardrails día 1**: budget de $10 con alerta (además da $20 de crédito), billing alarm en us-east-1,
  retención de logs 7 días en el template, tag `project=cxc-mvp` en todo.
- **Amazon Connect: NO desplegar número** (renta diaria). Instancia sin DID + contact flow en el editor
  con test chat = costo ~$0, o solo diagrama documentado.

### 2.3 IA + MCP — la trampa decisiva

- **El MCP connector de la API de Anthropic NO existe en Bedrock** (verificado). Con créditos AWS, el
  agente usa **tool use clásico** (nuestro loop llama a la API Laravel). El servidor MCP se demuestra
  aparte: **stdio con Claude Desktop/Code** (sin infraestructura) y opcionalmente streamable HTTP tras
  túnel con la API directa de Anthropic (~$5 de crédito) para enseñar el connector (beta header
  `mcp-client-2025-11-20`).
- Spec MCP vigente: **2025-11-25**; transports stdio y Streamable HTTP (HTTP+SSE deprecado). SDK: paquete
  `mcp`, `FastMCP`, `@mcp.tool()`.
- **Structured outputs GA** (`output_config.format` json_schema; `strict: true` en tools): el clasificador
  de intent/handoff los usa — argumento de seniority.
- **Anti-alucinación en 4 capas**: (1) grounding estricto en tool_results; (2) resolución de identidad
  server-side (el tool **nunca** acepta email libre); (3) fallback de plantilla si el tool falla;
  (4) clasificador con structured outputs decide handoff humano (nota interna + status open).
- **PII**: al LLM solo van order_id, estado, fechas, carrier. El email del cliente se queda server-side
  (el template SES lo rellena Python, no el LLM). En Bedrock se puede fijar `data_retention_mode: none`.
- Prompt caching: mínimo cacheable 4096 tokens en Haiku 4.5 — nuestros prompts CX cortos no se cachean
  (saberlo evita prometer ahorros falsos).

### 2.4 Laravel — actualización importante

- **Laravel 13 es la versión estable actual** (marzo 2026, requiere PHP 8.3–8.5; PHP 8.4 cumple).
  *Ojo: las partes 1–6 citan Laravel 12; el MVP usa Laravel 13.* Extras que lucen: atributos
  `#[Tries]`, `#[Backoff]` en jobs, JSON:API resources first-party.
- SQLite es default, **el driver de colas `database` es default de fábrica** — colas asíncronas sin Redis
  ni configuración.
- Auth del endpoint: middleware custom con `hash_equals` (6 líneas, menos piezas) vs **Sanctum**
  (`php artisan install:api`, tokens con abilities) — implementamos middleware y dejamos Sanctum
  documentado como upgrade (o al revés: Sanctum luce más).
- **Túnel**: ngrok free da **1 dominio dev estático** (la URL no cambia entre sesiones — crítico para no
  reconfigurar Zendesk/Lambda cada arranque); cloudflared quick tunnel como plan B sin cuenta (URL
  aleatoria por arranque, sin SSE). Laravel Cloud **ya no tiene free tier** ($5/mes Starter); Lightsail
  $5/mes (3 meses gratis) si quisiéramos demo siempre encendida.
- Webhook HMAC en Laravel (alternativa C): raw body con `$request->getContent()`, **nunca** re-serializar
  JSON, `hash_equals` + dispatch de Job `ShouldQueue`.

### 2.5 n8n — build vs buy con datos duros

- n8n 2.26.x self-hosted: **gratis, sin límite de ejecuciones** (Sustainable Use License; no se puede
  revender hosteado — punto honesto para build-vs-buy). Docker oficial `docker.n8n.io/n8nio/n8n`.
- El **Zendesk Trigger node crea el webhook y el trigger automáticamente vía API y verifica la firma HMAC
  él solo** — el argumento "buy" más fuerte frente a nuestra Lambda artesanal.
- Tiene **AI Agent node + Bedrock/Anthropic Chat Model + MCP Client Tool y MCP Server Trigger** — puede
  consumir nuestro servidor MCP de órdenes (streamable HTTP).
- **La opción `--tunnel` fue eliminada en n8n 2.0** (tutoriales viejos rotos) → cloudflared/ngrok.
- Versionado: `n8n export:workflow --backup` → JSONs commiteables (el Git nativo es Enterprise).
- Gotcha del nodo Zendesk: la operación Update con tags **reemplaza** la lista — mismo error que en la API
  cruda; en n8n también hay que hacer merge o usar HTTP Request al endpoint Add Tags.

### 2.6 Qualtrics — honestidad técnica

- **El free account NO da acceso a la API ni distribución por email** (verificado en la página oficial).
  La integración nativa Zendesk-Qualtrics requiere licencias enterprise.
- Plan realista: (a) encuesta CSAT **real** en cuenta gratuita, distribuida por **enlace anónimo embebido
  en el email SES**; (b) **stub fiel del contrato real** (`POST /API/v3/distributions` con `X-API-TOKEN`,
  envelope `{result, meta}`) + simulador del webhook `surveyengine.completedResponse`; (c) doc
  `qualtrics.md` con el mapeo stub↔real y el diseño de producción (híbrido webhook + reconciliación por
  export, citando la fiabilidad imperfecta reportada del webhook).
- El planteamiento: *"la API de Qualtrics es feature de pago; la simulé respetando su contrato verbatim
  y aquí está el curl real que ejecutaría con licencia"* — más honesto que un mock indocumentado.

### 2.7 Qué reutilizamos de las partes 1–6 (auditoría del repo)

| Pieza | Estado | Destino en el MVP |
|---|---|---|
| `parte-1` OrderApiClient, OrderData DTO, OrderStatus enum, Action, ZendeskClient, tests | Ejecutable | Se trasplanta a la app Laravel real (`mvp/orders-api/`) |
| `parte-2` handler.py worker + template.yaml SAM (SQS, DLQ, DynamoDB, alarmas) | SES simulado, resto real | Base de `mvp/aws/`; se completa SES real + **Lambda ingest (no existe — hay que escribirla)** |
| `parte-3` process_orders.py (retry tenacity, lógica pura, tests) | Ejecutable | Job horario con EventBridge Scheduler |
| `parte-4` agent_flow.py + mcp_orders_server.py + system_prompt.md | Pseudocódigo production-like | Se convierte en código real (Bedrock + FastMCP) |
| `parte-5` PR template, CODEOWNERS, branch protection, ENVIRONMENT/RUNBOOK/ARCHITECTURE.md | Listos | `.github/` y `mvp/docs/` del MVP |
| Convenciones: payload `{ticket_id, customer_email, order_id, closed_at}`, env vars `ORDERS_API_*`, `ZENDESK_*` | — | **Se respetan tal cual** |

Huecos a construir: Lambda ingest con HMAC, aprovisionamiento del webhook/trigger en Zendesk por API,
clientes Bedrock reales, app Laravel completa (hoy solo hay clases sueltas), e2e.

---

## 3. Alternativas de arquitectura

### Alternativa A — AWS-native "build" (recomendada como núcleo)

```
Cliente → Zendesk (trial d3v-*)
   Trigger [status Changed-to solved] + [tags contains-none-of confirmacion_enviada]
      └→ Webhook firmado (HMAC-SHA256 timestamp+body)
            ↓ HTTPS
   API Gateway HTTP API  POST /webhooks/zendesk        ($1/M; alt. gratis: Function URL)
            ↓
   Lambda INGEST (python3.13 arm64)                     ← verifica firma c/ raw body, anti-replay,
            ↓ encola y responde 202 en <1s                 secret en SSM Parameter Store (gratis)
   SQS standard ──→ DLQ (alarma CloudWatch)
            ↓
   Lambda WORKER (Powertools v3)
      ├─ Idempotencia: DynamoDB TTL (clave ticket_id)   ← Zendesk reintenta; nunca duplicar email
      ├─ GET https://<tunel>/api/orders/{id} (Bearer)   ← Laravel 13 local + ngrok dominio estático
      ├─ SES sandbox: email confirmación + link CSAT Qualtrics (encuesta real, enlace anónimo)
      ├─ CloudWatch log group /cxc/order-events (JSON estructurado) + S3 archivo del evento
      └─ Zendesk PUT /tickets/{id}/tags (Add Tags: confirmacion_enviada) ← cierra loop anti-bucle

   AGENTE IA (2º trigger: ticket nuevo/comentario con "dónde está mi pedido")
      Webhook → ingest → SQS → Lambda AGENT → Bedrock Haiku 4.5 (tool use get_order_status)
      → comentario público vía Tickets API; si duda/error → nota interna + handoff humano

   MCP SERVER (FastMCP, get_order_status) → demo stdio con Claude Desktop/Code
   ZAF SIDEBAR APP (zcli apps:server) → agente ve la orden al abrir el ticket
   BATCH HORARIO: EventBridge Scheduler → Lambda (process_orders de parte-3)
```

**Pros:** demuestra todo el stack del puesto (AWS sólido, Python de verdad, IaC SAM, observabilidad,
idempotencia, seguridad); es el "build" que el README del repo ya defiende; costo ~$0.
**Contras:** más piezas que armar (~3-4 sesiones de trabajo); dependencia del túnel para la API Laravel.

### Alternativa B — n8n iPaaS "buy" (contraste, mismo Zendesk y misma API Laravel)

```
Zendesk Trigger node (crea webhook+trigger por API y VALIDA HMAC solo)
   → HTTP Request → API Laravel órdenes
   → IF delivered → Email + log (nodos AWS o HTTP a API GW)
   → Zendesk HTTP Request (Add Tags)
AI Agent node + AWS Bedrock Chat Model + MCP Client Tool → nuestro MCP server (streamable HTTP)
n8n local (docker compose) + cloudflared; workflows exportados a JSON y commiteados
```

**Pros:** time-to-value de horas; el trigger resuelve webhook+firma gratis; demo visual potentísima del
discurso build-vs-buy ("usaría n8n para orquestación interna rápida; Lambda/SQS donde necesite control
fino, escala y compliance").
**Contras:** observabilidad/IaC débiles vs CloudWatch+SAM; Git nativo solo Enterprise; la licencia impide
revenderlo embebido — todo esto ES el argumento del trade-off.

### Alternativa C — Laravel monolito (el "camino más corto" que sugiere el enunciado)

```
Zendesk webhook → POST /api/webhooks/zendesk (Laravel)
   Middleware VerifyZendeskWebhook (hash_equals sobre raw body)
   → ProcessTicketClosed::dispatch() (cola database) → responde 204 ya
   → Job: consulta orden, envía email (SES SDK), loggea a CloudWatch (SDK), Add Tag
```

**Pros:** mínimo esfuerzo absoluto, una sola app, sin API Gateway/SQS; responde literalmente a "el camino
más rápido y de menor esfuerzo" del enunciado.
**Contras:** no demuestra AWS serverless ni desacoplamiento; la cola vive en el mismo proceso/BD (SQLite,
un solo escritor); menos vendible como "arquitectura que escala y se monitorea sola".

### Comparativa

| Criterio | A (AWS build) | B (n8n buy) | C (Laravel directo) |
|---|---|---|---|
| Cubre requisitos del puesto | ★★★★★ | ★★★☆☆ | ★★☆☆☆ |
| Esfuerzo | Alto (3-4 sesiones) | Bajo (1 sesión) | Bajo (1 sesión) |
| Costo | ~$0 (créditos) | $0 | $0 |
| Demo en vivo | Impactante pero más frágil | Visual e inmediata | Simple y robusta |
| Valor que demuestra | Arquitectura + código | Build-vs-buy + criterio | "Camino más corto" + honestidad |

**Recomendación: A como núcleo + B como contraste (comparten Zendesk, Laravel y MCP server) + C
documentada como variante de menor esfuerzo.** Así se cubren las tres respuestas que un senior debe tener.

---

## 4. Estructura de carpetas propuesta

```
mvp/
├── README.md                      # producto: qué es, cómo correrlo, diagrama, demo script
├── docs/
│   ├── 00-PROPUESTA-MVP.md        # este documento
│   ├── ARCHITECTURE.md            # diagrama + decisiones (por qué solved, por qué SQS, etc.)
│   ├── ENVIRONMENT.md             # TODAS las env vars (heredando convenciones de parte-5)
│   ├── RUNBOOK.md                 # operación: DLQ, reintentos, circuit breaker de Zendesk
│   ├── qualtrics.md               # mapeo stub ↔ API real + diseño de producción
│   ├── demo-script.md             # guion de la demo en vivo paso a paso (plan B incluido)
│   └── adr/                       # decisiones de arquitectura (ADRs cortos)
├── orders-api/                    # Laravel 13 (app del cliente)
├── aws/                           # proyecto SAM: template.yaml + src/{ingest,worker,agent}/ + tests
├── mcp-server/                    # FastMCP get_order_status (stdio + streamable-http)
├── zendesk/
│   ├── provisioning/              # scripts Python: crear webhook + trigger vía API (idempotentes)
│   └── sidebar-app/               # ZAF app (zcli)
├── n8n/                           # docker-compose.yml + workflows/*.json exportados
└── .github/workflows/             # CI: pest + pytest + sam validate (+ deploy con OIDC si da tiempo)
```

*Estructura final implementada con algunos ajustes: `agent/` quedó como carpeta top-level (no como
`aws/src/agent/`; `aws/src/` solo contiene `ingest/` y `worker/`), no hay `docs/adr/` ni CI en
`.github/` (los ADRs viven en `ARCHITECTURE.md`), y se añadió `docs/fase-0-checklist.md`.*

---

## 5. Plan paso a paso (fases con entregable verificable)

**Fase 0 — Cuentas y guardrails (~1 h, mayormente acción humana):**
crear trial Zendesk `d3v-*`; revisar esquema de free tier de la cuenta AWS;
crear budget $10 + billing alarm; verificar 2 identidades SES; habilitar model access de Claude en
Bedrock; cuenta ngrok free (dominio dev estático); instalar `cloudflared` y/o `ngrok`; cuenta Qualtrics
free + encuesta CSAT.
*Entregable: checklist de cuentas en `docs/` con URLs y estado.*

**Fase 1 — Laravel orders-api (1 sesión):**
`laravel new orders-api --pest`; modelo Order + migración + factory con `Sequence` (ORD-001..005, statuses
variados); `GET /api/orders/{order:order_number}` con middleware Bearer (`hash_equals`); JsonResource;
tests (200 con token, 401 sin, 404); túnel arriba y documentado.
*Entregable: `curl -H "Authorization: Bearer ..." https://<tunel>/api/orders/ORD-001` devuelve el JSON del enunciado.*

**Fase 2 — Núcleo AWS con SAM (1-2 sesiones):**
portar worker de parte-2 completándolo (SES real en sandbox, idempotencia Powertools+DynamoDB); escribir
**Lambda ingest** (HMAC con secret de test de Zendesk en unit tests, anti-replay, SQS, 202); template.yaml
con HTTP API, colas, DLQ, alarma, retención de logs 7d, SSM params; `sam build && sam local invoke -e
events/zendesk_solved.json`; deploy.
*Entregable: POST firmado al endpoint real → email SES recibido + evento en `/cxc/order-events` + item de idempotencia en DynamoDB.*

**Fase 3 — Cableado Zendesk real (½ sesión):**
script de aprovisionamiento (crear webhook + trigger por API con el JSON exacto de condiciones y guarda
anti-bucle); probar e2e: resolver ticket en la UI → email + log + tag `confirmacion_enviada`.
*Entregable: video/captura del flujo completo + e2e repetible.*

**Fase 4 — IA + MCP (1 sesión):**
Lambda agent con Bedrock Haiku 4.5 (tool use `get_order_status` → API Laravel; structured outputs para el
clasificador de handoff; 4 capas anti-alucinación; PII server-side); segundo trigger/webhook; respuesta
como comentario público, handoff como nota interna; **MCP server FastMCP** con demo stdio en Claude
Desktop/Code (y streamable HTTP opcional).
*Entregable: escribir "¿dónde está mi pedido ORD-003?" en un ticket → respuesta automática correcta; "ORD-999" → fallback + handoff.*

**Fase 5 — ZAF sidebar + batch horario (½ sesión):**
app sidebar con `zcli` (muestra la orden del requester vía secure settings + proxy); EventBridge Scheduler
→ Lambda con el script de parte-3.
*Entregable: abrir ticket → panel con datos de la orden; ejecución programada visible en CloudWatch.*

**Fase 6 — n8n + Qualtrics + producto (1 sesión):**
docker compose n8n + workflow espejo (Zendesk Trigger) + variante Webhook+Crypto para enseñar el HMAC
manual + AI Agent con MCP Client Tool; workflows exportados a JSON; stub Qualtrics + `qualtrics.md`;
README de producto, RUNBOOK, demo-script con plan B; CI en GitHub Actions; branch protection de parte-5
aplicada al repo.
*Entregable: repo navegable como producto + guion de demo con plan B.*

---

## 6. Costos estimados

| Concepto | Costo |
|---|---|
| Zendesk trial, Qualtrics free, n8n self-host, ngrok free, MCP SDK | $0 |
| Lambda, SQS, DynamoDB, CloudWatch (≤5 GB), SSM, EventBridge Scheduler, SNS | $0 (always free) |
| API Gateway HTTP API + SES sandbox + S3 | centavos (créditos) |
| Bedrock Haiku 4.5 (decenas de conversaciones de prueba) | < $0.50 (créditos) |
| Opcional: API Anthropic directa para demo del MCP connector | ~$5 (único costo real, opcional) |
| Opcional: Lightsail para Laravel siempre-on | $0 efectivo (3 meses gratis + créditos) |

## 7. Riesgos y mitigaciones

1. **Trial Zendesk expira en 14 días** → scripts de aprovisionamiento idempotentes para reconstruir
   la instancia en minutos; para partners del Marketplace, la cuenta sponsored del Developer Program
   es la alternativa de larga duración.
2. **SES sandbox rechaza emails no verificados** → demo solo con identidades verificadas; production
   access documentado.
3. **Túnel caído en la demo** → ngrok con dominio estático + cloudflared de respaldo + `demo-script.md`
   con plan B (evento grabado / `sam local`).
4. **Model access de Bedrock no habilitado** → activarlo en Fase 0, no el día de la demo.
5. **Free account plan de AWS expira a los 6 meses y cierra la cuenta** → confirmar fechas/esquema de
   los créditos en Fase 0.
6. **Bucles de trigger en Zendesk** → guarda por tag + idempotencia; revisar triggers huérfanos si se usa
   el Zendesk Trigger node de n8n.

## 8. Cobertura de las tareas del ejercicio (`CXC_Global_Ejercicio_Tecnico_Candidato_v1.1.pdf`)

Mapeo de las tareas del PDF a su resolución en el repo:

1. **Tareas escritas vs tareas en vivo.** El ejercicio distingue tareas escritas (1.1, 1.2, 2.2,
   3.1, 4.2, 4.3, 5.1, 5.2 — "directamente en el documento o en un archivo de código adjunto", de
   autoría propia) y tareas orales/en vivo (2.1 oral/diagrama, 3.2, 4.1, roleplay 06).
   → Las respuestas escritas y el código viven en las carpetas `parte-1` a `parte-6` del repo
   (una por sección del PDF); las tareas orales tienen una respuesta breve por escrito en su
   carpeta. El MVP complementa ese paquete como demostración ejecutable, no como entregable
   principal.
2. **Tarea 4.3** (escrita): (1) chatbot de reglas fijas vs LLM y cuándo usar cada uno — respondido
   en `parte-4-ia-mcp/README.md`; (2) qué es RAG y cuándo preferirlo sobre fine-tuning — respondido
   ahí mismo; (3) **MCP Server que
   exponga Zendesk Y el sistema de órdenes como herramientas** — implementado en
   `mvp/mcp-server/server.py` (`get_order_status` + toolset de Zendesk: `get_ticket`,
   `add_internal_comment`, `add_ticket_tags`).
3. **Contexto multi-país: México, Colombia y Chile.** Insumos de discovery y diseño: ¿`"amount": 1500.00`
   en qué moneda (MXN/COP/CLP difieren ~3 órdenes de magnitud)?, zonas horarias (3 países), idioma,
   residencia de datos. El manejo del monto en centavos de parte-1 apunta en esa dirección; el
   enfoque de discovery vive en `parte-6`.
4. **El brief del roleplay incluye**: "También queremos en el futuro que la IA ayude a responder
   preguntas de los clientes" — registrado en el enfoque de `parte-6` (fase posterior del roadmap)
   y cubierto por el agente IA del MVP.
5. **Detalles del contrato de datos**: el `closed_at` de referencia es `1720000000` (jul-2024) —
   es el valor usado en ejemplos y tests del repo. El contexto del PDF habla de "un help desk"
   genérico (Zendesk solo se nombra en 1.1 y 04), lo que la abstracción
   `App\Services\HelpDesk\ZendeskClient` de parte-1 refleja.

## 9. Preguntas abiertas (resueltas)

Estas preguntas quedaron abiertas al cerrar la propuesta; se resolvieron con las decisiones
por defecto documentadas en el [`README.md`](../README.md) del MVP (sección "Decisiones por
defecto tomadas"):

1. **¿Núcleo A + contraste B + C documentada** (recomendado) o empezar por B o C?
2. **Túnel**: ¿cuenta ngrok free (dominio estático, recomendado) o solo cloudflared?
3. **¿Invertir ~$5 en la API directa de Anthropic** para demostrar el MCP connector, o quedarse
   100% Bedrock (MCP demostrado vía Claude Desktop/stdio)?
4. **Auth del endpoint Laravel**: ¿middleware custom minimalista o Sanctum (luce más, más piezas)?
5. **¿Laravel solo local+túnel** o también desplegado en Lightsail (3 meses gratis)?
