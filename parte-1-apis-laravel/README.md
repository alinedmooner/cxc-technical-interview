# Parte 1 — APIs, JSON, PHP & Laravel

## Tarea 1.1 — Diseño de la integración

**¿Cómo estructuraría la llamada desde un Controller?**

No hago la llamada HTTP en el controller. Inyecto por constructor un cliente
dedicado (`OrderApiClient`) que encapsula base URL, autenticación, timeouts y
reintentos, y devuelve un DTO tipado en lugar del array crudo. El controller queda
en delegar y responder: es testeable (fakeo el cliente sin tocar HTTP), reutilizable
desde jobs y commands, y si mañana cambia el proveedor solo cambia esa clase. Para
integraciones con muchos endpoints usaría Saloon o un SDK generado; para un solo
`GET /orders/{id}` sería sobre-ingeniería.

**¿Dónde almacenaría el token y por qué?**

En una variable de entorno (`ORDERS_API_TOKEN`) referenciada desde
`config/services.php`, y en el código siempre `config('services.orders.token')`.
Nunca `env()` fuera de los archivos de config, porque con `php artisan config:cache`
(estándar en producción) `env()` devuelve `null`. El token jamás va al repositorio:
`.env` está en `.gitignore` y se commitea un `.env.example` con placeholders. En
producción sobre AWS el valor real vive en SSM Parameter Store como SecureString y
se inyecta como variable de entorno en el deploy. Secrets Manager haría lo mismo con
rotación automática, pero cuesta por secreto; para este caso SSM resuelve gratis.

**¿Cómo manejaría un 401 o un timeout?**

Son fallos de naturaleza distinta y los trato distinto:

- 401: la credencial fue rechazada. No reintento a ciegas; repetir la misma petición
  con el mismo token muerto solo gasta rate limit. Fallo rápido, log con contexto
  (`order_id`, status) y alerta para rotar el token. Si la API usara OAuth, ahí sí:
  refrescar el token una vez y reintentar. Con token estático no hay nada que
  refrescar.
- Timeout: primero, que exista. Configuro `timeout()` y `connectTimeout()` siempre;
  sin ellos un proveedor lento cuelga workers indefinidamente. Un timeout sí es
  candidato a reintento porque suele ser transitorio: uso `retry()` con backoff solo
  para timeout/conexión, 429 y 5xx, y todo error queda logueado con contexto.

**¿Qué haría si `closed_at` viene como Unix timestamp y el Help Desk necesita ISO 8601?**

Valido y convierto en el borde, al hidratar el DTO, para que el resto del código
nunca vea un entero crudo:

```php
CarbonImmutable::createFromTimestampUTC($payload['closed_at'])->toIso8601String()
// 1720000000 -> "2024-07-03T09:46:40+00:00"
```

Valido que sea un entero plausible en segundos (un valor como `172000000` caería en
1975: bandera de timestamp corrupto o en otra unidad). Y como el cliente opera en
México, Colombia y Chile, guardo y transporto siempre UTC y convierto a zona local
solo en presentación.

## Tarea 1.2 — Código práctico

[`SyncDeliveredOrderToHelpDesk.php`](./SyncDeliveredOrderToHelpDesk.php)

Decisiones principales: uso el facade `Http` con `withToken()` leyendo de
`config('services.orders.token')` (el bloque de `config/services.php` y el
`.env.example` van comentados al final del archivo). Los errores 400/401/429/500 se
manejan diferenciados: 400 y 401 fallan de inmediato con log claro (reintentar no
los arregla); 429 y 5xx se reintentan con backoff honrando `Retry-After` con tope de
60 segundos. El comentario en el ticket se crea vía `PUT /api/v2/tickets/{id}` con
`comment.public = false` — ese flag es la diferencia entre una nota interna y un
correo al cliente. El monto lo manejo en centavos (int) para evitar errores de
redondeo con float, y `closed_at` se convierte a ISO 8601 en UTC dentro de la clase.
Nota operativa: la sincronización se dispara cuando el ticket pasa a `solved`, no a
`closed` — en Zendesk un ticket closed es inmutable y rechaza comentarios y tags.

Validación local: `php -l SyncDeliveredOrderToHelpDesk.php`.
