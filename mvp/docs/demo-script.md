# Demo script — guion minuto a minuto (con plan B)

> Guion de la demo en vivo (~15 minutos de demo + buffer). Regla de oro de
> demos: **todo lo que puede arrancarse antes, se arranca antes**; en vivo solo se
> ejecuta lo que cuenta la historia. Cada bloque tiene su evidencia visible ("qué se ve")
> y su salida de emergencia. El plan B completo está al final — leerlo ANTES del día de
> la demo, no durante.

## T-60 a T-15 — Pre-flight (antes de la llamada, sin público)

Orden de arranque (cada terminal queda abierta y visible para la demo):

```bash
# Terminal 1 — Laravel (la "app del cliente")
cd mvp/orders-api && php artisan serve                    # http://127.0.0.1:8000

# Terminal 2 — cola de Laravel (variante C y webhook directo)
cd mvp/orders-api && php artisan queue:listen

# Terminal 3 — túnel (ngrok con dominio estático; cloudflared de respaldo)
ngrok http 8000                                           # o: cloudflared tunnel --url http://127.0.0.1:8000

# Terminal 4 — logs de negocio en vivo (quedará proyectada)
aws logs tail /cxc/order-events --follow

# Terminal 5 — n8n (alternativa B, se usa al final)
cd mvp/n8n && docker compose up -d
```

Checklist de humo (el checklist exprés del [RUNBOOK](./RUNBOOK.md)):

- [ ] `curl -H "Authorization: Bearer $ORDERS_API_TOKEN" https://<tunel>/api/orders/ORD-001`
      → JSON canónico (`closed_at: 1720000000`).
- [ ] Stack `cxc-mvp` desplegado y **DLQ en 0** (`ApproximateNumberOfMessages = 0`).
- [ ] SES: 2 identidades `VERIFIED` (`aws sesv2 list-email-identities`); buzón del
      "cliente de prueba" abierto en una pestaña.
- [ ] Bedrock model access OK (`aws bedrock list-foundation-models --by-provider anthropic`).
- [ ] Zendesk: ticket de prueba **limpio** (sin tags `confirmacion_enviada` ni
      `ia_respondido`; status open) con el custom field Order ID = `ORD-001` y requester
      = email verificado en SES. Tener un segundo ticket limpio de repuesto.
- [ ] Pestañas abiertas en orden: Zendesk agent, buzón, consola SQS/DynamoDB, este guion.
- [ ] Carpeta `capturas/` del plan B accesible (ver final).
- [ ] Si el túnel es cloudflared (URL nueva): re-correr `create_webhook.py` con la
      `TARGET_URL` nueva y `sam deploy` si cambió `ORDERS_API_BASE_URL`. Con el dominio
      estático de ngrok este paso no existe (por eso es el recomendado).

## 0:00 – 2:00 — Contexto y arquitectura (hablar, no clickear)

- La historia: *"retail multi-país (México, Colombia, Chile), Zendesk como help desk, su
  propia API de órdenes. Al resolverse un ticket: registrar, confirmar por email con
  CSAT, y dejar rastro auditable en AWS — asíncrono, sin bloquear al agente."*
- Mostrar 20 segundos el diagrama del [`README.md`](../README.md): Zendesk trigger
  (solved, no closed — *"closed es inmutable, este matiz cambia el diseño"*) → HTTP API →
  ingest HMAC → SQS+DLQ → worker → SES/CloudWatch/S3/Add Tags.
- Anunciar el menú: flujo core, agente IA, sidebar, y el contraste build-vs-buy con n8n.

## 2:00 – 3:00 — La "app del cliente" está viva

- Terminal 1/3 visibles: `curl` al túnel → JSON del contrato. Señalar `closed_at` en
  segundos Unix y *"el monto viaja como float en el contrato del cliente; internamente
  son centavos — y EN QUÉ moneda es mi primera pregunta de discovery"*.

## 3:00 – 6:00 — Flujo core: resolver ticket → email + log + tag

1. **(3:00)** En Zendesk agent: abrir el ticket de prueba, mostrar el custom field
   Order ID = `ORD-001`, y marcarlo **Submit as Solved**.
2. **(3:30)** Cambiar a la Terminal 4 (`aws logs tail /cxc/order-events --follow`): en
   segundos aparece el evento JSON estructurado (ticket_id, order_id, `email_sent: true`).
   Narrar mientras tanto: *"el trigger disparó el webhook firmado; el ingest verificó el
   HMAC con el body crudo y respondió 202 en menos de un segundo; el worker hizo el
   resto en asíncrono"*.
3. **(4:30)** Pestaña del buzón: llega el **email de confirmación** con el enlace CSAT
   de Qualtrics. Clic al enlace → la encuesta real abre (no responderla, no hace falta).
4. **(5:00)** Volver al ticket en Zendesk: refrescar → tag **`confirmacion_enviada`**
   visible. *"Este tag es la guarda anti-bucle del trigger Y la marca de procesado — y
   es la razón por la que disparamos en solved: a un ticket closed no se le pueden poner
   tags."*
5. **(5:30)** Golpe de gracia idempotencia: reabrir y re-resolver el ticket → NO llega
   segundo email. Mostrar el item en DynamoDB (`cxc-mvp-idempotency`) o el log del
   no-op. *"Zendesk reintenta y SQS es at-least-once: sin esto, clientes con bandeja
   llena de duplicados."*

## 6:00 – 9:00 — Agente IA "¿dónde está mi pedido?"

1. **(6:00)** Crear/usar un ticket donde el "cliente" escribe: *"Hola, ¿dónde está mi
   pedido ORD-003?"* (ticket sin tag `ia_respondido`).
2. **(6:30)** Mientras procesa, contar las guardas: *"el modelo solo habla con datos
   verificados del tool; el email del cliente JAMÁS entra al prompt — hay un test que
   inspecciona los kwargs reales de la llamada al modelo; sin datos, plantilla + handoff
   humano, el modelo no adivina"*.
3. **(7:00)** Refrescar el ticket: **comentario público** del agente con el estado real
   (pending) + tag `ia_respondido`. Es Claude Haiku 4.5 **en Bedrock** con tool use
   clásico — *"el MCP connector no existe en Bedrock; por eso el server MCP se demuestra
   aparte"* (puente al siguiente bloque si hay tiempo).
4. **(8:00)** El caso que vende: otro ticket con *"¿dónde está mi pedido ORD-999?"* →
   respuesta de plantilla (sin inventar) + **nota interna** de handoff + status open.
   *"Esto vale más que el caso feliz: el agente sabe cuándo NO responder."*
5. (Opcional, si preguntan por MCP) 60 segundos: Claude Desktop/Code con el server
   `cx-tools` conectado por stdio → pedir *"estado de la orden ORD-004 y agrégale una
   nota interna al ticket 1"* → las tools `get_order_status` y `add_internal_comment`
   ejecutándose. *"La misma herramienta, reutilizable entre hosts."*

## 9:00 – 11:00 — Sidebar ZAF (lo que ve el agente humano)

1. **(9:00)** Terminal: `cd mvp/zendesk/sidebar-app && npx @zendesk/zcli apps:server .`
   (si no quedó arrancada en pre-flight).
2. **(9:30)** Abrir un ticket con `?zcli_apps=true` en la URL → el panel muestra estado,
   monto y fecha de cierre de la orden. *"El requisito de discovery 'que el agente vea
   el pedido al abrir el ticket' — sin publicar app, demo local con zcli; el token va
   por secure settings y el proxy de Zendesk, nunca por el navegador."*

## 11:00 – 14:00 — Build vs buy: el mismo flujo en n8n

1. **(11:00)** Abrir n8n (`http://localhost:5678`), workflow espejo importado de
   `n8n/workflows/`. Señalar el **Zendesk Trigger node**: *"este nodo crea el webhook y
   el trigger por API y valida la firma HMAC él solo — todo lo que mi Lambda ingest hace
   a mano. Ese es el argumento 'buy' honesto."*
2. **(12:00)** Ejecutar el flujo (resolver el segundo ticket de prueba o replay de la
   última ejecución) → se ve el grafo encenderse nodo a nodo.
3. **(13:00)** El trade-off en una frase: *"n8n para orquestación interna rápida y
   visual; Lambda/SQS donde necesito control fino, IaC, observabilidad y compliance. La
   licencia de n8n además impide revenderlo embebido — importa si esto se productiza
   para varios clientes."*

## 14:00 – 15:00 — Cierre

- Recapitular con el diagrama: qué es always-free, qué costó centavos (*"toda la demo:
  menos de $1 en créditos"*).
- Variante C en 30 segundos: *"el camino más corto que pide el enunciado existe y está
  implementado en el propio Laravel — webhook directo, middleware HMAC, job en cola
  database; lo descartaría como núcleo porque no desacopla ni escala, pero sé cuándo
  elegirlo."*
- Abrir preguntas. Tener [`ARCHITECTURE.md`](./ARCHITECTURE.md) a un clic para "por qué X".

---

## Plan B — fallos previstos y salida por cada uno

> Regla: **nunca debuggear en vivo más de 60 segundos.** Se nombra el fallo con calma
> (*"esto en producción lo cubre la DLQ — lo muestro con el plan B"*), se cambia de
> rama y la demo sigue. Manejar el fallo con un runbook ES parte de la demo de seniority.

### B1 — El túnel se cae (o cloudflared cambió de URL)

- Síntoma: el worker loguea timeout/refused contra la Orders API; el curl de humo falla.
- En vivo: NO reconfigurar Zendesk. Cambiar a **`sam local invoke` + evento canónico**:

```bash
cd mvp/aws
python3 events/make_event.py     # regenera el evento con timestamp fresco (anti-replay ±300s)
ZENDESK_WEBHOOK_SECRET="dGhpc19zZWNyZXRfaXNfZm9yX3Rlc3Rpbmdfb25seQ==" \
  sam local invoke IngestFunction -e events/zendesk_solved.json
```

  → muestra la verificación HMAC y el encolado SIN Zendesk ni túnel. Para el flujo
  completo, capturas pregrabadas (B4).
- Post-demo: levantar el túnel de nuevo; si la URL cambió, `create_webhook.py` con la
  nueva `TARGET_URL` (idempotente) + `sam deploy` con el nuevo `ORDERS_API_BASE_URL`.

### B2 — Zendesk no dispara (trigger, circuit breaker, trial expirado)

- Primer intento (≤60s): **Test webhook** desde Admin Center (aísla trigger vs webhook,
  ver RUNBOOK Escenario 2). Si el test llega al ingest, usar el ticket de repuesto
  (el original probablemente ya tenía el tag).
- Si no hay Zendesk utilizable: **POST firmado a mano al endpoint real** — es
  exactamente el mismo payload canónico que mandaría Zendesk:

```bash
cd mvp/aws && python3 events/make_event.py   # genera body + firma válida
# extraer body/headers del evento y mandarlos al WebhookUrl real del stack con curl
```

  → el resto del flujo (SQS → worker → SES → log) es real y se demuestra igual; solo
  falta el clic en la UI de Zendesk, que se enseña con captura (B4).

### B3 — Bedrock falla (AccessDenied / throttling)

- Decir el diagnóstico (*"model access es un paso de consola que está en mi checklist de
  Fase 0; el agente además degrada a plantilla + handoff si el LLM no responde"*) y
  mostrar EXACTAMENTE eso: el caso ORD-999 no usa LLM y funciona igual → la demo de las
  guardas anti-alucinación sobrevive sin Bedrock.
- La conversación con respuesta del modelo se enseña con captura pregrabada (B4).

### B4 — Capturas pregrabadas (el paracaídas de todo)

Grabar ANTES del día de la demo (carpeta local `capturas/`, no se commitea):

- [ ] Video/GIF del e2e completo: resolver ticket → log en vivo → email con CSAT → tag.
- [ ] Captura del email de SES con el enlace Qualtrics.
- [ ] Captura del comentario público del agente IA (ORD-003) y del handoff (ORD-999).
- [ ] Captura del sidebar ZAF con la orden visible.
- [ ] Captura del workflow n8n ejecutado (nodos en verde).
- [ ] Captura de la consola: DLQ con alarma, tabla de idempotencia con un item.

### B5 — Sin internet / sin AWS (catástrofe)

Todo lo local sigue funcionando: tests (`pytest` en aws/agent/mcp-server/provisioning,
`php artisan test` en orders-api), `sam local invoke`, y las capturas. La narrativa
cambia a *"les muestro el sistema por sus costuras: los tests son el contrato"* — que
es, también, un final digno.
