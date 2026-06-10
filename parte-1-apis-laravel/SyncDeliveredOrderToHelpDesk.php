<?php

declare(strict_types=1);

namespace App\Services;

use Carbon\CarbonImmutable;
use Illuminate\Http\Client\ConnectionException;
use Illuminate\Http\Client\PendingRequest;
use Illuminate\Http\Client\RequestException;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Log;
use RuntimeException;
use Throwable;

/**
 * Tarea 1.2 — Consume GET /orders/{id} de la API del cliente y, si la orden
 * está 'delivered', agrega un comentario INTERNO al ticket del Help Desk.
 *
 * Decisiones de diseño:
 *  - Token y URLs salen de config/services.php (alimentado por .env / SSM en
 *    producción); nunca del código. Ver bloque de configuración al final.
 *  - timeout() + connectTimeout() SIEMPRE: un proveedor lento no puede colgar
 *    los workers de la aplicación.
 *  - Reintentos SOLO para fallos transitorios (429 / 5xx / conexión), honrando
 *    Retry-After con tope de 60 s. Un 400 o 401 falla de inmediato.
 *  - 400 / 401 / 429 / 500 se manejan de forma diferenciada: log con contexto
 *    y excepción con mensaje claro por familia de status.
 */
class SyncDeliveredOrderToHelpDesk
{
    /** Intentos totales por petición: 1 inicial + 2 reintentos. */
    private const MAX_ATTEMPTS = 3;

    /** Tope para Retry-After: no dormimos el worker más de 60 s. */
    private const RETRY_AFTER_CAP_SECONDS = 60;

    /**
     * Punto de entrada: sincroniza la orden hacia el ticket indicado.
     */
    public function handle(string $orderId, int $ticketId): void
    {
        $order = $this->fetchOrder($orderId);

        // Estados del contrato: delivered|shipped|pending|cancelled.
        // Cualquier valor desconocido se trata como 'unknown' (no se inventa).
        $status = is_string($order['status'] ?? null) ? $order['status'] : 'unknown';

        if ($status !== 'delivered') {
            Log::info('orders.sync_skipped', ['order_id' => $orderId, 'status' => $status]);

            return;
        }

        $this->addInternalComment($ticketId, $this->buildCommentBody($order));

        Log::info('orders.sync_done', ['order_id' => $orderId, 'ticket_id' => $ticketId]);
    }

    /**
     * GET {ORDERS_API_BASE_URL}/orders/{id} con Bearer, timeouts y reintentos.
     *
     * @return array<string, mixed> JSON de la orden ya validado.
     */
    private function fetchOrder(string $orderId): array
    {
        try {
            $response = $this->ordersRequest()
                ->get("/orders/{$orderId}")
                // throw() convierte 4xx/5xx en RequestException una vez
                // agotados los reintentos: todos los fallos pasan por un catch.
                ->throw();
        } catch (RequestException $e) {
            throw $this->mapOrderApiError($e, $orderId);
        } catch (ConnectionException $e) {
            // Timeout o red caída: no hubo respuesta HTTP.
            Log::warning('orders.connection_failed', [
                'order_id' => $orderId,
                'error' => $e->getMessage(),
            ]);

            throw new RuntimeException(
                "No se pudo conectar con la API de órdenes para '{$orderId}' (timeout o red).",
                0,
                $e,
            );
        }

        $payload = $response->json();

        if (! is_array($payload) || ! isset($payload['id'], $payload['status'])) {
            // 200 con cuerpo inesperado = fallo de contrato; no seguimos a ciegas.
            throw new RuntimeException("La API devolvió 200 pero el cuerpo de la orden '{$orderId}' es inválido.");
        }

        return $payload;
    }

    /**
     * Request base hacia la API de órdenes: auth, timeouts y política de retry.
     */
    private function ordersRequest(): PendingRequest
    {
        return Http::baseUrl((string) config('services.orders.base_url'))
            // El token sale de config (que lee .env). Nunca env() directo aquí:
            // con `php artisan config:cache`, env() devuelve null en producción.
            ->withToken((string) config('services.orders.token'))
            ->acceptJson()
            ->timeout(10)        // tope de la respuesta completa
            ->connectTimeout(3)  // tope para establecer la conexión
            ->retry(
                self::MAX_ATTEMPTS,
                fn (int $attempt, Throwable $e): int => $this->retryDelayMs($attempt, $e),
                fn (Throwable $e): bool => $this->isRetryable($e),
                throw: false, // el throw lo hacemos nosotros para añadir contexto
            );
    }

    /**
     * Solo se reintenta lo transitorio: 429, 5xx y fallos de conexión.
     * 401 jamás: reintentar con la misma credencial muerta es inútil y gasta
     * rate limit; lo correcto es alertar/rotar el token (o refrescarlo si
     * hubiera OAuth). 400 tampoco: la misma petición volverá a ser inválida.
     */
    private function isRetryable(Throwable $e): bool
    {
        if ($e instanceof ConnectionException) {
            return true;
        }

        if (! $e instanceof RequestException) {
            return false;
        }

        $status = $e->response->status();

        return $status === 429 || $status >= 500;
    }

    /**
     * Espera entre reintentos: honra Retry-After si el servidor lo manda
     * (con tope de 60 s); si no, backoff exponencial (500 ms, 1 s, 2 s...)
     * con jitter para que varios workers no reintenten sincronizados.
     */
    private function retryDelayMs(int $attempt, Throwable $e): int
    {
        if ($e instanceof RequestException) {
            $retryAfter = $e->response->header('Retry-After');

            if (is_numeric($retryAfter)) {
                return (int) (min((float) $retryAfter, self::RETRY_AFTER_CAP_SECONDS) * 1000);
            }
        }

        return 500 * (2 ** ($attempt - 1)) + random_int(0, 250);
    }

    /**
     * Traduce el status HTTP a un error claro y diferenciado (400/401/429/500).
     */
    private function mapOrderApiError(RequestException $e, string $orderId): RuntimeException
    {
        $status = $e->response->status();

        // 5xx puede ser alerta on-call; 4xx suele ser problema de datos/credencial.
        Log::log($status >= 500 ? 'error' : 'warning', 'orders.request_failed', [
            'order_id' => $orderId,
            'status' => $status,
            'body' => mb_substr($e->response->body(), 0, 500), // nunca volcar cuerpos enormes
        ]);

        $message = match (true) {
            $status === 400 => "Petición inválida (400) al consultar la orden '{$orderId}': revisar el formato del id.",
            $status === 401 => "Token rechazado por la API de órdenes (401). No se reintenta: alertar y rotar credencial.",
            $status === 404 => "La orden '{$orderId}' no existe en la API (404).",
            $status === 429 => "Rate limit (429) de la API de órdenes: reintentos agotados para '{$orderId}'.",
            $status >= 500 => "Error del servidor de órdenes ({$status}) para '{$orderId}' tras agotar reintentos.",
            default => "Error HTTP {$status} de la API de órdenes para '{$orderId}'.",
        };

        return new RuntimeException($message, $status, $e);
    }

    /**
     * Comentario INTERNO en Zendesk: PUT /api/v2/tickets/{id} con
     * ticket.comment.public = false. Ese flag es la diferencia entre una nota
     * privada para agentes y un correo que le llega al cliente.
     *
     * Nota sobre reintentos: crear un comentario NO es idempotente (un timeout
     * después de que Zendesk aplicó el update duplicaría la nota). Asumo el
     * trade-off porque una nota interna duplicada es inocua; si no lo fuera,
     * verificaría los comentarios existentes o usaría una clave de idempotencia
     * antes de reintentar.
     */
    private function addInternalComment(int $ticketId, string $body): void
    {
        $subdomain = (string) config('services.zendesk.subdomain');

        try {
            Http::baseUrl("https://{$subdomain}.zendesk.com")
                // Basic auth de Zendesk: usuario "{email}/token", password = API token.
                ->withBasicAuth(config('services.zendesk.email').'/token', (string) config('services.zendesk.token'))
                ->acceptJson()
                ->asJson()
                ->timeout(10)
                ->connectTimeout(3)
                ->retry(
                    self::MAX_ATTEMPTS,
                    fn (int $attempt, Throwable $e): int => $this->retryDelayMs($attempt, $e),
                    fn (Throwable $e): bool => $this->isRetryable($e),
                    throw: false,
                )
                ->put("/api/v2/tickets/{$ticketId}.json", [
                    'ticket' => [
                        'comment' => [
                            'body' => $body,
                            'public' => false, // nota interna: solo visible para agentes
                        ],
                    ],
                ])
                ->throw();
        } catch (RequestException $e) {
            $status = $e->response->status();

            Log::log($status >= 500 ? 'error' : 'warning', 'zendesk.add_comment_failed', [
                'ticket_id' => $ticketId,
                'status' => $status,
            ]);

            throw new RuntimeException(
                "Zendesk rechazó la nota interna del ticket {$ticketId} (HTTP {$status}).",
                $status,
                $e,
            );
        } catch (ConnectionException $e) {
            throw new RuntimeException(
                "No se pudo conectar con Zendesk para el ticket {$ticketId} (timeout o red).",
                0,
                $e,
            );
        }
    }

    /**
     * Construye la nota interna con los datos verificados de la orden.
     *
     * @param array<string, mixed> $order
     */
    private function buildCommentBody(array $order): string
    {
        // El contrato expone el monto como float; internamente lo paso a
        // centavos (int) para no arrastrar errores de redondeo binario.
        $amountCents = (int) round(((float) ($order['amount'] ?? 0)) * 100);

        // closed_at llega como Unix timestamp en SEGUNDOS y Zendesk/los agentes
        // necesitan ISO 8601: convierto en el borde y SIEMPRE en UTC. La zona
        // del cliente (México/Colombia/Chile) se aplica solo en presentación.
        $closedAtIso = isset($order['closed_at'])
            ? CarbonImmutable::createFromTimestampUTC((int) $order['closed_at'])->toIso8601String()
            : 'n/d';

        return sprintf(
            "Orden %s confirmada como entregada por el sistema de órdenes.\n".
            "Monto: %s (moneda según país, pendiente de discovery)\n".
            "Email del cliente: %s\n".
            'Entregada (UTC): %s',
            (string) $order['id'],
            number_format($amountCents / 100, 2),
            (string) ($order['customer_email'] ?? 'n/d'),
            $closedAtIso,
        );
    }
}

/*
|------------------------------------------------------------------------------
| config/services.php (fragmento que acompaña a esta clase)
|------------------------------------------------------------------------------
|
|   'orders' => [
|       'base_url' => env('ORDERS_API_BASE_URL'),
|       'token'    => env('ORDERS_API_TOKEN'),
|   ],
|
|   'zendesk' => [
|       'subdomain' => env('ZENDESK_SUBDOMAIN'),
|       'email'     => env('ZENDESK_EMAIL'),
|       'token'     => env('ZENDESK_API_TOKEN'),
|   ],
|
|------------------------------------------------------------------------------
| .env.example (SÍ se commitea; el .env real va en .gitignore)
|------------------------------------------------------------------------------
|
|   ORDERS_API_BASE_URL=https://api.cliente.com
|   ORDERS_API_TOKEN=reemplazar-token
|   ZENDESK_SUBDOMAIN=miempresa
|   ZENDESK_EMAIL=integraciones@miempresa.com
|   ZENDESK_API_TOKEN=reemplazar-token
|
| En producción (AWS) los valores sensibles viven en SSM Parameter Store
| como SecureString bajo /cxc-mvp/* y se inyectan como variables de entorno.
*/
