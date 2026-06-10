# orders-api — Sistema de órdenes del cliente (Laravel)

App Laravel real del MVP: expone la API de órdenes con el contrato canónico y
recibe el webhook de Zendesk (variante C: webhook directo, sin AWS).

## Requisitos

- PHP >= 8.4 con extensiones `pdo_sqlite` y `sqlite3` (paquete
  `php8.4-sqlite3` en Debian/Ubuntu). Sin ellas, `php artisan test` falla con
  "could not find driver".
- Composer 2.x.

> **Workaround sin root:** si no se pueden instalar las extensiones a nivel de
> sistema, se pueden extraer del paquete Debian a `~/.local/lib/php-ext/` y
> cargarlas con `PHP_INI_SCAN_DIR=':~/.local/etc/php' php artisan test`.
> Con root basta `sudo apt install php8.4-sqlite3` y no hace falta el prefijo.

## Puesta en marcha

```bash
composer install
cp .env.example .env            # si no existe
php artisan key:generate
# Editar .env: ORDERS_API_TOKEN y ZENDESK_WEBHOOK_SECRET reales.
php artisan migrate --seed      # crea SQLite + ORD-001..ORD-005
php artisan serve               # http://127.0.0.1:8000
```

El procesamiento del webhook corre en cola (connection `database`, default de
fábrica). En otra terminal:

```bash
php artisan queue:listen
```

ADVERTENCIA: `php artisan queue:work` cachea el código en memoria: si editas
un Job y el worker sigue corriendo, ejecuta la versión VIEJA. En desarrollo
usa `queue:listen` (recarga en cada job) o reinicia el worker con
`php artisan queue:restart` tras cada deploy.

## Endpoints

### GET /api/orders/{order_number}

Protegido con Bearer token estático (`ORDERS_API_TOKEN`).

```bash
curl -H "Authorization: Bearer $ORDERS_API_TOKEN" \
  http://127.0.0.1:8000/api/orders/ORD-001
```

Respuesta (contrato EXACTO — `closed_at` es Unix timestamp en SEGUNDOS,
null si la orden no está cerrada):

```json
{"id":"ORD-001","customer_email":"cliente+ord001@example.com","status":"delivered","amount":1500.00,"closed_at":1720000000}
```

Errores: `401` JSON sin token o con token inválido; `404` JSON si la orden
no existe.

### POST /api/webhooks/zendesk

Receptor del webhook del trigger de Zendesk (se dispara en status SOLVED).
Valida la firma `base64(HMAC-SHA256(timestamp + raw_body, secret))` contra
los headers `X-Zendesk-Webhook-Signature` y
`X-Zendesk-Webhook-Signature-Timestamp` usando el body CRUDO. Si la firma es
válida encola `ProcessTicketClosed` y responde `204` de inmediato (Zendesk
corta a los 12s y reintenta: el endpoint responde <1s y el procesamiento es
idempotente). Firma inválida o ausente: `401`.

Payload esperado (JSON body custom del trigger):

```json
{"ticket_id":"{{ticket.id}}","customer_email":"{{ticket.requester.email}}","order_id":"<custom field>","status":"{{ticket.status}}","subject":"{{ticket.title}}"}
```

## Exponer el endpoint a Zendesk (desarrollo)

Zendesk necesita una URL pública con HTTPS. Opciones:

```bash
# cloudflared (gratis, sin cuenta para túneles rápidos)
cloudflared tunnel --url http://127.0.0.1:8000

# ngrok
ngrok http 8000
```

Usar la URL resultante + `/api/webhooks/zendesk` como endpoint del webhook en
Zendesk Admin Center, y copiar el signing secret del webhook a
`ZENDESK_WEBHOOK_SECRET` en `.env`. Recuerda que el túnel cambia de URL en
cada arranque (en planes gratuitos): hay que actualizar el webhook.

## Datos de prueba (seeder)

| order_number | status    | amount  | closed_at  |
|--------------|-----------|---------|------------|
| ORD-001      | delivered | 1500.00 | 1720000000 |
| ORD-002      | shipped   | 899.90  | null       |
| ORD-003      | pending   | 2450.50 | null       |
| ORD-004      | delivered | 3200.00 | 1735000000 |
| ORD-005      | cancelled | 560.75  | null       |

El dinero se guarda como centavos (`amount_cents`, int); el contrato expone
`amount` como float. La moneda (MXN/COP/CLP) es pregunta abierta de discovery.

## Tests

```bash
php artisan test
```

Cubren: contrato exacto de `GET /api/orders/ORD-001` (incluye
`closed_at=1720000000`), 401 sin/with token inválido, 404 para `ORD-999`,
webhook con firma válida (secret de prueba documentado por Zendesk) → 204 +
job encolado, y firma inválida/ausente/body alterado → 401.

## Variables de entorno propias

| Variable                 | Uso                                              |
|--------------------------|--------------------------------------------------|
| `ORDERS_API_TOKEN`       | Bearer token de `GET /api/orders/{order_number}` |
| `ZENDESK_WEBHOOK_SECRET` | Signing secret del webhook de Zendesk            |

Se leen SOLO en `config/services.php` (nunca `env()` en runtime, para que
`php artisan config:cache` no las rompa).
