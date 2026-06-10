# Alternativa B: n8n self-hosted (build-vs-buy)

Contraste low-code del MVP serverless (Parte 2 / `mvp/aws`). Mismo caso de uso:
ticket de Zendesk pasa a **solved** -> webhook firmado -> consultar la orden en la
API -> si `status == delivered`, confirmar al cliente y marcar el ticket con el tag
`confirmacion_enviada` (guarda anti-bucle).

> Los dos JSON de `workflows/` son **PLANTILLAS DE PARTIDA** escritas a mano
> (lo dice el propio JSON en una sticky note y el sufijo "(plantilla)" del nombre).
> Tras importar hay que revisar/reconectar nodos y crear credenciales. Lo honesto
> es reconstruir el flujo en la UI y re-exportar con `n8n export:workflow --backup`.

## Arrancar

```bash
cd mvp/n8n
docker compose up -d
# UI: http://localhost:5678  (primer arranque: crear la cuenta owner)
```

Versión objetivo: n8n 2.26.x (imagen `docker.n8n.io/n8nio/n8n`). Para
reproducibilidad, fija el tag exacto que pruebes en `docker-compose.yml`.

## Túnel para recibir webhooks de Zendesk

Zendesk necesita una URL pública HTTPS. Para el MVP usamos un quick tunnel de
cloudflared (gratis, URL aleatoria, sin cuenta):

```bash
cloudflared tunnel --url http://localhost:5678
# imprime algo como: https://algo-aleatorio.trycloudflare.com
```

Luego **fija `WEBHOOK_URL`** en `docker-compose.yml` (línea comentada) con esa URL
y recrea el contenedor (`docker compose up -d`). Sin `WEBHOOK_URL`, las
"Production URL" de los nodos Webhook apuntan a `http://localhost:5678/...` y
Zendesk jamás podrá entregar nada.

**Advertencia:** la opción `n8n start --tunnel` fue **ELIMINADA en n8n 2.0**. Si un
tutorial viejo la menciona, ignóralo: el camino soportado es un túnel externo
(cloudflared, ngrok) + `WEBHOOK_URL`. Cada vez que el quick tunnel cambia de URL
hay que actualizar `WEBHOOK_URL` y el endpoint del webhook en Zendesk.

## Credenciales (en n8n, nunca en git)

| Credencial | Tipo en n8n | Valores |
|---|---|---|
| Zendesk API | `Zendesk API` | subdominio (`ZENDESK_SUBDOMAIN`), email (`ZENDESK_EMAIL`), API token (`ZENDESK_API_TOKEN`). Auth real: Basic con username `{email}/token` y el token como password — el nodo lo arma solo. |
| Zendesk para HTTP Request | `Basic Auth` | username `correo@empresa.com/token`, password = `ZENDESK_API_TOKEN` (la usan los nodos HTTP Request del flujo genérico). |
| Orders API | `Bearer Auth` | token = `ORDERS_API_TOKEN`. |
| Secreto HMAC del webhook | credencial del nodo **Crypto** (n8n 2.x movió el secreto de parámetro a credencial) | `ZENDESK_WEBHOOK_SECRET`. Secret de prueba documentado por Zendesk: `dGhpc19zZWNyZXRfaXNfZm9yX3Rlc3Rpbmdfb25seQ==` (solo para tests; el webhook real entrega su propio secret al crearlo). |

Variables de entorno NO sensibles que usan las expresiones `{{ $env.* }}` de las
plantillas (descomentar en `docker-compose.yml`): `ORDERS_API_BASE_URL`
(p. ej. `http://host.docker.internal:8000/api`) y `ZENDESK_SUBDOMAIN`.

## Importar las plantillas

UI -> Workflows -> menú "..." -> *Import from File* -> elegir el JSON.

### `workflows/zendesk-solved-flow.json` — camino manual (control total)

```
Webhook (POST /webhook/zendesk-solved, Raw Body ON, responde Immediately)
  -> Extract from File (binario -> texto: el raw body, intacto para la firma)
  -> Crypto (HMAC SHA256, encoding base64, sobre timestamp + raw_body)
  -> IF computedSignature == header X-Zendesk-Webhook-Signature
       true  -> HTTP Request GET {ORDERS_API_BASE_URL}/orders/{order_id} (Bearer)
                -> IF status == "delivered"
                     true  -> NoOp placeholder (email de confirmación / log)
                              -> HTTP Request PUT .../tickets/{id}/tags  (añade el tag SIN pisar)
                     false -> NoOp (sin acción)
       false -> NoOp (descartar)
```

Detalles que importan:

- **Firma Zendesk:** `base64(HMAC-SHA256(timestamp + raw_body))` con headers
  `X-Zendesk-Webhook-Signature` y `X-Zendesk-Webhook-Signature-Timestamp`. Hay que
  firmar el **cuerpo crudo** (por eso Raw Body ON + Extract from File); re-serializar
  el JSON rompería la firma.
- **Limitación consciente vs. la Alternativa A:** el nodo IF compara la firma con
  igualdad de strings, que no es comparación en tiempo constante (la Lambda ingest usa
  `hmac.compare_digest`). El riesgo práctico de un timing attack sobre HMAC vía red es
  bajo; si se quiere paridad, sustituir el IF por un nodo Code con
  `require('crypto').timingSafeEqual(...)` (con guard de longitudes).
- **Timeout 12 s con reintentos** del lado Zendesk: el Webhook responde
  *Immediately* (200, <1 s) y el flujo debe ser **idempotente**. n8n no trae
  deduplicación: los reintentos de Zendesk ejecutan el flujo otra vez (en la
  Alternativa A eso lo resuelve DynamoDB `cxc-mvp-idempotency`). El tag
  `confirmacion_enviada` reduce el daño (Zendesk no re-dispara el trigger), pero
  no cubre reintentos del mismo evento.
- El payload esperado es el JSON custom del trigger canónico del MVP:
  `{"ticket_id","customer_email","order_id","status","subject"}`.

### `workflows/zendesk-trigger-flow.json` — camino nativo (esqueleto)

Solo el nodo **Zendesk Trigger** + placeholder. Al activar el workflow, el nodo
crea el webhook y el trigger en Zendesk automáticamente y **valida la firma él
solo** (y los borra al desactivar). A cambio: payload estándar de Zendesk (no el
JSON custom canónico), menos control del trigger, y el anti-bucle hay que
añadirlo aparte. Condición equivalente en la API de Zendesk:
`{"field":"status","operator":"value","value":"solved"}` — el operador
`changed_to` NO existe para status, y se dispara en **solved** porque `closed`
es inmutable (no acepta comentarios ni tags).

## Gotcha: tags con el nodo Zendesk

El nodo **Zendesk** (operación *Update* con el campo Tags) manda los tags dentro de
`PUT /api/v2/tickets/{id}`, y eso **REEMPLAZA la lista completa de tags** del
ticket — pisa los tags que pusieron agentes u otras automatizaciones. Para
**añadir sin pisar** hay que usar un nodo **HTTP Request**:

```
PUT https://{subdominio}.zendesk.com/api/v2/tickets/{id}/tags
Body: {"tags": ["confirmacion_enviada"]}
```

(Es exactamente lo que hace la plantilla.) Si Zendesk responde `429`, honrar el
header `Retry-After` (con tope de 60 s) antes de reintentar. Comentario interno,
si se quiere dejar rastro: `PUT /api/v2/tickets/{id}` con body
`{"ticket":{"comment":{"body":"...","public":false}}}`.

## Versionar workflows en git (export/import)

```bash
# Exportar TODOS los workflows, uno por archivo, formateados
# (--backup ya implica --all --pretty --separate)
docker exec -u node cxc-mvp-n8n n8n export:workflow --backup --separate --output=/home/node/.n8n/git-export/
docker cp cxc-mvp-n8n:/home/node/.n8n/git-export ./workflows-export

# Importar de vuelta (o usar la UI, recomendado para las plantillas)
docker exec -u node cxc-mvp-n8n n8n import:workflow --separate --input=/home/node/.n8n/git-export/
```

**Credenciales NUNCA:** no commitear la salida de `n8n export:credentials`
(y jamás usar `--decrypted`). Las credenciales viven cifradas en el volumen
`n8n_data` con la encryption key del instance; en el MVP serverless los secretos
equivalentes viven en SSM Parameter Store SecureString bajo `/cxc-mvp/*`.
El `.gitignore` de esta carpeta bloquea los patrones obvios.

## IA dentro de n8n: AI Agent + Bedrock + el MCP server del MVP

n8n puede reutilizar las mismas piezas de IA del MVP (Parte 4) sin reescribir nada:

1. **AI Agent** (Tools Agent) como nodo principal.
2. Sub-nodo de modelo: **AWS Bedrock Chat Model** con una credencial AWS
   (`AWS_REGION`) y el modelo `BEDROCK_MODEL_ID` — default del proyecto:
   `us.anthropic.claude-haiku-4-5-20251001-v1:0`.
3. Sub-nodo de herramientas: **MCP Client Tool** apuntando al MCP server del MVP
   (`mvp/mcp-server`) por **streamable HTTP**:

   ```bash
   # en el host (el server expone get_order_status, etc.)
   cd mvp/mcp-server
   MCP_TRANSPORT=streamable-http python server.py
   # endpoint para el nodo MCP Client Tool:
   #   http://host.docker.internal:8000/mcp
   ```

   `host.docker.internal` ya está mapeado en `docker-compose.yml`
   (`extra_hosts: host-gateway`). Si la orders API Laravel ocupa el puerto 8000,
   mueve el MCP server de puerto y ajusta la URL. En red, el MCP server debe ir
   detrás de un gateway con auth (mismo criterio que documenta su README).

Moraleja build-vs-buy de esta sección: el MCP server se construyó una vez y lo
consumen Claude Desktop, el agente Python **y** n8n — la integración no se
reescribe por herramienta.

## Guion build-vs-buy (5 líneas)

1. **n8n** cuando el volumen es bajo (decenas/cientos de eventos al día), el equipo quiere iterar visualmente con el cliente y las integraciones son estándar; el costo es un VPS pequeño siempre encendido.
2. **Lambda/SQS (Alternativa A)** cuando hay picos o volumen alto y se exige DLQ, reintentos e idempotencia auditables (DynamoDB), IaC y tests en CI; costo por evento ~cero en free tier.
3. El webhook de Zendesk reintenta y corta a los 12 s: ambos cumplen respondiendo rápido, pero n8n es una instancia única que debe estar siempre arriba — single point of failure que en serverless no existe.
4. **Licencia Sustainable Use:** self-host para uso interno del negocio está permitido; ofrecer n8n a terceros como servicio (hosting/white-label, "revender" el flujo como producto) requiere licencia comercial Embed — relevante si CXC quisiera productizar esto para sus clientes.
5. Recomendación MVP: arrancar serverless (Parte 2) por costo y robustez, y usar n8n como sandbox de prototipado/demos con el cliente; este directorio existe para que esa conversación sea con evidencia y no con opiniones.

## Estructura

```
mvp/n8n/
├── docker-compose.yml             # n8n 2.26.x self-hosted (sin secretos)
├── workflows/
│   ├── zendesk-solved-flow.json   # plantilla: Webhook + Crypto HMAC + IFs + HTTP
│   └── zendesk-trigger-flow.json  # plantilla: esqueleto con Zendesk Trigger nativo
├── .gitignore
└── README.md
```
