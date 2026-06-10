# Parte 4 — Inteligencia Artificial & MCP

## Tarea 4.1 — Diseño del agente IA

Era oral; respuesta corta. Componentes: un trigger de Zendesk que dispara un
webhook al backend cuando entra una pregunta tipo "¿dónde está mi pedido?", el
backend que orquesta (extrae el número de orden, consulta la API del cliente), el
LLM, y la publicación de la respuesta en el ticket. El modelo vive en Amazon
Bedrock, dentro de la cuenta AWS del cliente: no hay que mover datos a un tercero
ni gestionar API keys externas, y Bedrock no entrena con los datos del cliente.

Contra la alucinación, tres guardas: el modelo solo recibe los datos que devolvió
la API (grounding estricto, con instrucción explícita de no inventar); si la orden
no existe o la API falla, se responde con una plantilla fija y se escala a un
humano sin pasar por el LLM; y la extracción del número de orden es por regex, no
por el modelo. Sobre los datos del cliente: el email y demás PII se quedan en el
backend — al LLM solo viaja el estado de la orden, que es lo único que necesita
para redactar.

## Tarea 4.2 — Flujo práctico

[`agent_flow.py`](./agent_flow.py)

El flujo en 5 pasos:

1. Recepción: el webhook de Zendesk llega al backend con `ticket_id` y el mensaje
   del cliente. El email del solicitante se queda en el backend; no viaja al modelo.
2. Extracción: el `order_id` se saca con regex (`ORD-\d+`), no con el LLM — es
   determinista, gratis y testeable.
3. Consulta: el backend llama `GET /orders/{id}` con el Bearer del servidor (el
   token nunca aparece en un prompt). Si la orden no existe o la API falla,
   plantilla fija y handoff a un agente humano sin llamar al LLM.
4. Generación: solo con datos verificados se llama al LLM (Claude en Bedrock) con
   reglas duras y un bloque que contiene exclusivamente lo que devolvió la API.
5. Publicación: la respuesta se publica como comentario público en el ticket
   (`PUT /api/v2/tickets/{id}` con `comment.public = true`).

## Tarea 4.3 — Preguntas de razonamiento

**1. Chatbot de reglas fijas vs chatbot con LLM. ¿Cuándo usaría cada uno?**

Un chatbot de reglas es un árbol de decisión: determinista, auditable y barato. Si
la pregunta encaja en el flujo, la respuesta es exacta; si no encaja, el bot no
entiende. Ideal para flujos cerrados y de alto volumen: horarios, reset de
contraseña, estado de un trámite con folio.

Un chatbot con LLM entiende lenguaje natural abierto — intención ambigua, errores
de tipeo, varios idiomas — pero no es determinista: necesita grounding, guardrails
y monitoreo, y cada respuesta tiene costo de inferencia.

Mi criterio: reglas para lo crítico y repetitivo, LLM para la cola larga de
preguntas que las reglas no cubren. En producción casi siempre termino en un
híbrido: un router de intents que manda lo conocido al flujo de reglas y lo demás
al LLM con herramientas, con handoff humano como salida de ambos.

**2. ¿Qué es RAG y cuándo lo preferiría sobre fine-tuning?**

RAG (Retrieval-Augmented Generation): recuperar en tiempo de consulta los
fragmentos relevantes de una base de conocimiento e inyectarlos en el prompt para
que el modelo responda a partir de ellos. El conocimiento vive fuera del modelo.

Prefiero RAG cuando el conocimiento cambia con frecuencia (políticas, catálogo,
FAQ: actualizo el índice sin reentrenar), cuando necesito respuestas citables y
auditables, y cuando hay poco presupuesto o pocos datos. El fine-tuning lo reservo
para enseñar estilo, formato de salida o una tarea estrecha y estable — no para
inyectar hechos volátiles, porque quedan congelados en los pesos.

El matiz importante para este caso: para el estado de una orden no usaría ni RAG ni
fine-tuning. Es un dato transaccional que cambia en tiempo real; no hay nada que
indexar ni que aprender. Lo correcto es tool-calling: el agente llama a la API en
el momento y responde con el dato fresco.

**3. ¿Cómo implementaría un MCP Server para que el agente consulte Zendesk y el
sistema de órdenes como herramientas nativas?**

MCP (Model Context Protocol) es un protocolo abierto sobre JSON-RPC que estandariza
cómo un host de IA descubre e invoca herramientas: cada tool expone nombre,
descripción y un JSON Schema de entrada, y el host las negocia en el handshake.
Transports: stdio (subproceso local) y streamable HTTP (servicio en red).

La implementación está en [`mcp_server.py`](./mcp_server.py): un servidor FastMCP
con los dos sistemas como toolsets en el mismo server.

- Órdenes: `get_order_status(order_id)` — valida el formato `ORD-\d+` antes de
  llamar a la API y devuelve `found=False` en vez de inventar cuando no hay datos.
- Zendesk: `get_ticket(ticket_id)`, `add_internal_comment(ticket_id, body)` (nota
  privada) y `add_ticket_tags(ticket_id, tags)` (Add Tags, agrega sin pisar).

Los docstrings de cada tool son prescriptivos — le dicen al modelo cuándo usarla,
no solo qué hace — porque FastMCP los convierte en la descripción que ve el LLM.
Las credenciales viven en el entorno del server y nunca pasan por el modelo. El
valor de hacerlo como MCP server y no como funciones dentro de un agente: el mismo
server se conecta hoy a Claude Desktop, mañana al agente automatizado y pasado a un
workflow de n8n de otro cliente — se construye una vez y se reutiliza.

Validación local: `python3 -m py_compile agent_flow.py mcp_server.py`.
