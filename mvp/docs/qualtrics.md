# Qualtrics — CSAT real con cuenta free + contrato fiel de la API de pago

> Honestidad técnica primero: **la cuenta free de Qualtrics NO da acceso a la API ni a
> la distribución por email** (verificado contra la página oficial de planes,
> 2026-06-09). En vez de un mock indocumentado, el MVP hace tres cosas: (a) una encuesta
> CSAT **real** distribuida por **enlace anónimo** en el email de SES, (b) un **stub fiel
> del contrato real** de la API v3, y (c) el **diseño de producción** que se ejecutaría
> con licencia, curl incluido. El planteamiento: *"la API de Qualtrics es feature de
> pago; la simulé respetando su contrato verbatim y aquí está el curl real que ejecutaría
> con licencia"*.

## 1. Qué SÍ y qué NO da la cuenta free (verificado)

| Capacidad | Free | Con licencia (CoreXM/CX) |
|---|---|---|
| Crear encuestas (CSAT 3 preguntas) | Sí | Sí |
| Distribución por **enlace anónimo** | Sí | Sí |
| Distribución por **email** desde Qualtrics | **No** | Sí |
| **API v3** (distributions, responses, export) | **No** (no se emite API token) | Sí |
| Webhooks (event subscriptions) | **No** | Sí |
| Integración nativa con Zendesk (Workflows) | **No** | Requiere licencias **CX** |

## 2. Plan real del MVP — enlace anónimo en el email de SES

1. Encuesta CSAT de 3 preguntas creada en la cuenta free y publicada
   (ver [`fase-0-checklist.md`](./fase-0-checklist.md), sección 6).
2. El **enlace anónimo** (Distributions > Anonymous link) se pasa al stack SAM como
   parámetro `QUALTRICS_SURVEY_URL`.
3. El **worker** (`aws/src/worker/`) lo embebe en el email de confirmación de SES. Si la
   variable está vacía, el email sale sin bloque CSAT (la encuesta es opcional, no
   bloqueante).
4. Las respuestas se ven en la UI de Qualtrics (Results). Sin API no hay pull
   programático: la correlación respuesta↔ticket queda fuera del alcance free (ver
   sección 4 para cómo se hace en producción).

Limitación aceptada del enlace anónimo: no identifica al encuestado ni al ticket. Con
licencia se anexarían *embedded data* (`ticket_id`, `order_id`) como query params del
enlace (`?ticket_id=123&order_id=ORD-001`) — eso SÍ funciona incluso en free para
registrar metadata en la respuesta, y es la mejora barata si se quiere correlación
parcial sin API.

## 3. Contrato real de la API v3 (lo que el stub respeta verbatim)

Datos del contrato (de la documentación oficial de la API v3):

- **Base URL:** `https://{datacenterid}.qualtrics.com/API/v3/` (el datacenter id sale de
  Account Settings > Qualtrics IDs).
- **Auth:** header `X-API-TOKEN: <token>` (alternativa OAuth2 para apps).
- **Envelope de TODA respuesta:** `{"result": {...}, "meta": {"httpStatus": "200 - OK", "requestId": "..."}}`.
- **Distribución por email:** `POST /API/v3/distributions` (requiere una mailing
  list/contacto, un mensaje de librería y el survey id).
- **Webhook de respuesta completada:** suscripción vía
  `POST /API/v3/eventsubscriptions/` al tópico
  `surveyengine.completedResponse.{SurveyID}` — Qualtrics hace POST a nuestra URL
  pública cada vez que alguien termina la encuesta.

### El curl real que se ejecutaría con licencia

Distribución por email del CSAT al cliente del ticket (lo que el worker haría en lugar
de embeber el enlace anónimo):

```bash
curl -sS -X POST "https://${QUALTRICS_DC}.qualtrics.com/API/v3/distributions" \
  -H "X-API-TOKEN: ${QUALTRICS_API_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "message": { "libraryId": "UR_XXXXXXXXXXXX", "messageId": "MS_XXXXXXXXXXXX" },
    "recipients": { "mailingListId": "CG_XXXXXXXXXXXX", "contactId": "CID_XXXXXXXXXXXX" },
    "header": {
      "fromEmail": "confirmaciones@ejemplo.com",
      "fromName": "Soporte",
      "subject": "Cuentanos como fue tu experiencia"
    },
    "surveyLink": { "surveyId": "SV_XXXXXXXXXXXX", "type": "Individual" },
    "sendDate": "2026-06-09T18:00:00Z"
  }'
# Respuesta esperada (envelope):
# {"result":{"id":"EMD_XXXXXXXXXXXX"},"meta":{"httpStatus":"200 - OK","requestId":"..."}}
```

Suscripción al webhook de respuesta completada (apuntando a nuestro API Gateway):

```bash
curl -sS -X POST "https://${QUALTRICS_DC}.qualtrics.com/API/v3/eventsubscriptions/" \
  -H "X-API-TOKEN: ${QUALTRICS_API_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "topics": "surveyengine.completedResponse.SV_XXXXXXXXXXXX",
    "publicationUrl": "https://<api-gateway>/webhooks/qualtrics",
    "encrypt": false
  }'
# Respuesta esperada:
# {"result":{"id":"SUB_XXXXXXXXXXXX"},"meta":{"httpStatus":"200 - OK","requestId":"..."}}
```

### Mapeo stub ↔ real

| Pieza del stub | Contrato real que respeta | Diferencia única |
|---|---|---|
| `POST /API/v3/distributions` simulado (mismo body, mismo envelope `{result,meta}`, mismo header `X-API-TOKEN`) | Distributions API | El stub responde localmente con un `EMD_*` sintético; no sale email |
| Simulador del webhook: POST a nuestro endpoint con el shape del evento `completedResponse` (surveyId, responseId, completedDate) | Event subscriptions | Lo dispara un script en vez de Qualtrics |
| Validación de `X-API-TOKEN` y error 401 con envelope `{meta:{httpStatus:"401 ..."}}` | Convención de errores v3 | Token de mentira documentado |

Con licencia, el cambio es **una URL base y un token**: el código cliente no se toca.
Ese es el punto del stub fiel.

## 4. Diseño de producción (con licencias)

**Opción nativa (la que vendería primero):** la integración **Zendesk de Qualtrics
Workflows** — el workflow se dispara con un *Zendesk Event* (p. ej. ticket solved) y
distribuye la encuesta, devolviendo resultados al ticket. **Requiere licencias CX** de
Qualtrics; cero código nuestro, gobernanza del lado de Qualtrics. Es la respuesta
"buy" del build-vs-buy de encuestas.

**Opción API (cuando hay que controlar el momento y el contenido del envío):** nuestro
worker llama a Distributions API tras confirmar la entrega (sección 3). La arquitectura
de retorno de datos es **híbrida**, porque la fiabilidad del webhook de Qualtrics
reportada por usuarios no es perfecta (eventos que ocasionalmente no llegan):

```
[tiempo real]  surveyengine.completedResponse.{SurveyID}
                  └─> API GW /webhooks/qualtrics ─> SQS ─> Lambda
                        └─> nota interna en el ticket con el CSAT + tag csat_recibido
[reconciliación] EventBridge Scheduler (horario, reusa el patrón de parte-3)
                  └─> export de respuestas de 3 pasos (API v3):
                        1. POST /surveys/{id}/export-responses        (inicia el job)
                        2. GET  /surveys/{id}/export-responses/{progressId}  (poll hasta 100%)
                        3. GET  /surveys/{id}/export-responses/{fileId}/file (descarga el archivo)
                  └─> diff contra lo recibido por webhook ─> repone los faltantes
```

- El webhook da latencia de segundos para el caso feliz; el export horario garantiza
  consistencia eventual aunque el webhook pierda eventos.
- La correlación respuesta↔ticket viaja como *embedded data* (`ticket_id`) puesta en el
  enlace individual al distribuir.
- PII: misma regla del resto del MVP — al pipeline solo entran `ticket_id`/`order_id` y
  el score; el email del cliente ya lo conoce Zendesk, no hace falta moverlo.

## 5. En síntesis

1. **No fingí una integración que el plan free no permite**: encuesta y enlace son
   reales; la API está simulada respetando su contrato verbatim (base URL, header,
   envelope, tópicos de webhook) y aquí están los curl que ejecutaría con licencia.
2. **Conozco la opción nativa** (Qualtrics Workflows + Zendesk Event, licencias CX) y
   cuándo conviene sobre la API: si el cliente ya paga CX, no se escribe código.
3. **El diseño de producción es híbrido** (webhook + reconciliación por export de 3
   pasos) porque diseñar asumiendo que el webhook nunca pierde eventos es el mismo error
   que no poner DLQ en SQS.
