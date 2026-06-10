# Agente IA WISMO — Lambda (Zendesk + API de órdenes + Claude en Bedrock)

Lambda **ejecutable y testeada sin red** que responde tickets de Zendesk del tipo
"¿dónde está mi pedido?" usando Claude Haiku 4.5 en Amazon Bedrock, con guardas
anti-alucinación por diseño.

## Flujo

```
Zendesk (trigger ticket nuevo/comentario — lo aprovisiona otro módulo)
  └─> ingest (verifica firma HMAC) ─> SQS cxc-mvp-ia-events ─> esta Lambda (app.py)
        1. Clasificar intención (heurística regex+keywords)
           fuera de alcance ──> handoff SIN LLM (nota interna + status open + plantilla)
        2. Extraer order_id con regex ORD-\d+
           no hay ──────────> plantilla pidiendo el número (SIN LLM)
        3. GET /orders/{id} a la API Laravel (server-side, Bearer, timeout 5s)
           found=false ─────> plantilla fija + nota interna handoff + status open (SIN LLM)
        4. found=true ──────> Claude Haiku 4.5 en Bedrock con grounding estricto
                              (system prompt en prompts/system_prompt.md + datos del
                              tool inyectados en el user message; PII redactada)
        5. PUT comentario público con la respuesta + tag anti-bucle ia_respondido
```

**Reglas duras del diseño** (heredadas de `parte-4-ia-mcp/`):
- El LLM **solo** se llama cuando hay datos verificados de la orden. Sin datos → plantilla
  determinista + handoff humano. El modelo nunca "adivina".
- El `customer_email` (del payload del webhook y de la respuesta de la API) **jamás viaja
  al LLM**; el mensaje del cliente pasa por `redact_pii()` (emails/teléfonos) antes del
  prompt. Hay un test que lo asegura inspeccionando los kwargs reales del mock.
- Dinero internamente como **centavos (int)** (`amount_cents`); tampoco se envía al LLM.
- `closed_at` del contrato viene en **segundos Unix** (1720000000 = jul-2024) y se
  convierte a ISO-8601 antes de pasarlo al modelo.

## Anti-bucle (tag `ia_respondido`)

Tras responder (cualquier rama), la Lambda agrega el tag `ia_respondido` con
**Add Tags** (`PUT /api/v2/tickets/{id}/tags` — añade sin pisar; mandar tags en el
update general del ticket reemplazaría todas).

**Condición que debe tener el trigger de IA en Zendesk:**
`Tags > Contains none of > ia_respondido` — así el propio comentario del bot no
re-dispara el trigger.

Limitación conocida del MVP: con esta guarda, un segundo mensaje del cliente en el mismo
ticket ya no re-dispara al agente (el tag persiste). Evolución: un trigger adicional
"comentario público de end-user" que **quite** el tag (Set Tags vía API o automation),
habilitando conversaciones multi-turno.

## Variables de entorno

| Variable | Default | Notas |
|---|---|---|
| `ORDERS_API_BASE_URL` | `http://localhost:8000/api` | API Laravel de órdenes |
| `ORDERS_API_TOKEN` | — | SecureString `/cxc-mvp/orders-api/token` (fallback runtime vía boto3) |
| `ZENDESK_SUBDOMAIN` | `d3v-ejemplo` | |
| `ZENDESK_EMAIL` | `bot@ejemplo.com` | Auth Basic: `{email}/token` + API token |
| `ZENDESK_API_TOKEN` | — | SecureString `/cxc-mvp/zendesk/api-token` (fallback runtime) |
| `BEDROCK_MODEL_ID` | `us.anthropic.claude-haiku-4-5-20251001-v1:0` | Inference profile de Haiku 4.5 |
| `AWS_REGION` | `us-east-1` | La define el runtime de Lambda |
| `LOG_LEVEL` | `INFO` | Logs sin PII (texto redactado) |

Los dos tokens **no** se inyectan como env vars en AWS: CloudFormation no resuelve
`{{resolve:ssm-secure:...}}` en variables de entorno de Lambda, así que `app.py` los lee
de SSM en runtime (cacheados por contenedor con `lru_cache`).

## Tests (sin red)

```bash
cd mvp/agent
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests/ -v    # 9 tests; mocks de requests y AnthropicBedrock
```

Cobertura: extracción de order_id, handoff por intención, found=false sin LLM,
found=true publica comentario público, **test estrella de PII** (ningún email/teléfono/
monto en los kwargs de `messages.create`), partial batch failures y 429 con Retry-After.

## Costo estimado por conversación (~$0.002)

Haiku 4.5: $1 / MTok entrada, $5 / MTok salida.

| Componente | Tokens aprox. | Costo |
|---|---|---|
| System prompt (`prompts/system_prompt.md`) | ~900 entrada | $0.0009 |
| Mensaje del cliente + DATOS_DE_LA_ORDEN | ~150 entrada | $0.00015 |
| Respuesta (max_tokens 512, típico ~120) | ~120 salida | $0.0006 |
| **Total por conversación** | | **~$0.0017 ≈ $0.002** |

Lambda/SQS caen en always-free; una demo de 50 conversaciones cuesta ~$0.10 de Bedrock.

## Fusión en `mvp/aws` (template-snippet.yaml)

`template-snippet.yaml` contiene los recursos SAM de este módulo: cola
`cxc-mvp-ia-events` + DLQ `cxc-mvp-ia-events-dlq` + función `cxc-mvp-ia-agent`
(python3.13, arm64, tag `project=cxc-mvp`). **No tocar `mvp/aws/` desde este módulo**
(es de otro flujo de trabajo); cuando el template principal esté listo:

1. Copiar los tres recursos del snippet dentro de `Resources:` de `mvp/aws/template.yaml`.
2. Ajustar `CodeUri` a la ruta relativa real desde `mvp/aws/` (p. ej. `../agent/`).
3. Crear los parámetros SSM no-secretos referenciados (`/cxc-mvp/orders-api/base-url`,
   `/cxc-mvp/zendesk/subdomain`, `/cxc-mvp/zendesk/email`) o reemplazar los
   `{{resolve:ssm:...}}` por `Parameters` del template si se prefiere (el template
   principal usa `Parameters` para estos valores; es la opción más consistente).
4. Verificar que los SecureString canónicos `/cxc-mvp/orders-api/token` y
   `/cxc-mvp/zendesk/api-token` existan (los lee la función en runtime).
5. `sam validate && sam build && sam deploy` desde `mvp/aws/`.
6. Habilitar **model access** de Claude Haiku 4.5 en la consola de Bedrock ANTES de la demo.

## Decisiones y evolución

**Clasificador de intención: heurística (hoy) → LLM con structured outputs (mañana).**
Hoy: regex + keywords (`reembolso`, `cancelar`, `reclamo`, `humano`, ...) → handoff sin
LLM. Determinista, testeable, latencia cero y sesgada al error barato (derivar de más es
seguro; responder de más no). Evolución: una llamada corta a Haiku con
`output_config: {format: {type: "json_schema", ...}}` que devuelva
`{"intent": "wismo"|"handoff"|"otro", "confidence": ...}`, manteniendo la heurística como
fallback.

**Grounding por inyección (hoy) → tool-use loop (mañana).** Hoy el backend ejecuta
`get_order_status()` y le inyecta el resultado al modelo como bloque `DATOS_DE_LA_ORDEN`
en el user message: más simple, una sola llamada al LLM, y suficiente con UNA herramienta
determinista. Evolución a tool-use clásico: declarar `get_order_status` en `tools=[...]`,
dejar que Claude emita `tool_use`, ejecutar server-side y devolver `tool_result` en bucle
hasta `end_turn`. Eso habilita multi-herramienta (consultar ticket, buscar por otros
criterios) sin tocar el prompt. El paso siguiente es consumir el **servidor MCP**
(`mvp/mcp-server/`) — pero el MCP connector de la API de Anthropic **no existe en
Bedrock**, por eso este agente usa tool use clásico y el server MCP se demuestra vía
Claude Desktop/Code (ver README de `mvp/mcp-server/`).

**Idempotencia.** El handler devuelve `batchItemFailures` (partial batch): solo los
records fallidos vuelven a la cola. Ante 429 de Zendesk se honra `Retry-After` (clamp
60s) dejando que SQS reentregue. Las escrituras son idempotentes a nivel de efecto
(re-publicar el mismo comentario es el peor caso; el tag aditivo es naturalmente
idempotente). Para deduplicación estricta entre reintentos del webhook, el flujo
principal ya aporta la tabla `cxc-mvp-idempotency` (DynamoDB TTL) en el ingest.
