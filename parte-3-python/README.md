# Parte 3 — Python

## Tarea 3.1 — Script de automatización

[`process_orders.py`](./process_orders.py)

Itera `ORD-001`..`ORD-005`, hace `GET /orders/{id}` con Bearer y, si la orden está
`delivered`, añade el tag `entregado` al ticket con el endpoint Add Tags de Zendesk
(`PUT /api/v2/tickets/{id}/tags`), que agrega sin pisar los tags existentes —
mandarlos en el update general del ticket los reemplazaría todos. Ante un 429
reintenta hasta 3 veces con backoff exponencial con jitter (evita que varios
clientes reintenten sincronizados), honrando el header `Retry-After` cuando el
servidor lo manda, con tope de 60 segundos. Los 4xx que no son 429 fallan de
inmediato: reintentar un 401 o un 404 no ayuda. Una orden que falla no aborta a las
demás; al final imprime el resumen (procesadas / etiquetadas / sin acción /
fallidas) y devuelve exit code distinto de cero si hubo fallos, para que el
scheduler detecte la corrida mala. Toda llamada HTTP lleva timeout y la
configuración sale del entorno.

Asumo un mapeo determinista orden→ticket (ORD-001 → ticket 1) para que el script
sea autónomo; en producción lo resolvería con un `external_id` o un custom field en
Zendesk. Alternativa: `tenacity` o `urllib3.Retry` dan esta política de forma
declarativa, pero para un script de este tamaño la versión explícita es más fácil
de leer y de revisar en un code review.

Validación local: `python3 -m py_compile process_orders.py`.

## Tarea 3.2 — Ejecutarlo cada hora en AWS

Era oral; respuesta corta: EventBridge Scheduler con una regla horaria
(`rate(1 hour)`) invocando el script empaquetado como Lambda. Da reintentos,
permisos por IAM y métricas/alarma sobre errores sin mantener servidor. Si el job
creciera más allá de los 15 minutos de límite de Lambda, lo movería a una ECS
Fargate Scheduled Task con el mismo código en contenedor. Cron en una EC2 dedicada
no: se paga 24/7 y no tiene alta disponibilidad, reintentos ni alertas.
