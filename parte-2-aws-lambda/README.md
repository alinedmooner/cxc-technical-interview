# Parte 2 — AWS & Lambda

## Tarea 2.1 — Arquitectura en AWS

Era oral/diagrama; la dejo por escrito.

```
Zendesk (trigger: agente cierra el ticket)
   │  webhook firmado (HMAC sobre el body crudo)
   ▼
API Gateway ── POST /webhooks/zendesk
   ▼
Lambda ingest      valida la firma, encola y responde 202 de inmediato
   ▼
SQS ticket-events ──(reintentos agotados)──> DLQ + alarma CloudWatch
   ▼
Lambda worker ──┬─> SES: email de confirmación al cliente
                ├─> CloudWatch Logs: evento como línea JSON (log centralizado)
                └─> S3 (opcional): copia del evento para archivo/auditoría
```

El requisito duro es que nada bloquee la respuesta al agente, así que el trabajo
pesado va detrás de una cola: el ingest solo valida y encola (milisegundos) y el
worker procesa a su ritmo. SQS entrega "al menos una vez", de modo que el worker es
idempotente por `ticket_id` (tabla DynamoDB con TTL) para no mandar correos
duplicados. Los mensajes que fallan repetidamente caen a la DLQ con una alarma
encima: un evento malo no se pierde ni frena a los demás. EventBridge y SNS no
hacen falta aquí; los sumaría solo si aparecieran múltiples consumidores del mismo
evento.

## Tarea 2.2 — Código Lambda

[`lambda_handler.py`](./lambda_handler.py)

Es la Lambda worker del diagrama (el consumidor de SQS), que es la que pide el
enunciado; el ingest solo valida la firma y encola. El worker consume el batch de
SQS, extrae `customer_email` y `ticket_id` del
payload y registra cada evento como línea JSON, que CloudWatch Logs indexa (con
Logs Insights se filtra por `ticket_id` sin grep heroico). Devuelvo partial batch
response (`batchItemFailures`): un mensaje malformado no fuerza el reproceso del
lote completo, solo ese mensaje se reentrega y, agotados los reintentos, cae en la
DLQ. Esto requiere `ReportBatchItemFailures` habilitado en el event source mapping;
sin eso la respuesta se ignora y los fallos pasarían en silencio. El email del
cliente nunca se loguea completo (lo enmascaro). El envío por SES queda simulado
con el bloque real comentado, como pide el enunciado; antes del envío real iría la
verificación de idempotencia por `ticket_id`. Responde `statusCode: 200` cuando
todo salió bien.

Validación local: `python3 -m py_compile lambda_handler.py`.
