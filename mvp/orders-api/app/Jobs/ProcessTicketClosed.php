<?php

declare(strict_types=1);

namespace App\Jobs;

use Illuminate\Contracts\Queue\ShouldQueue;
use Illuminate\Foundation\Queue\Queueable;
use Illuminate\Support\Facades\Log;

/**
 * Procesa el evento "ticket resuelto" recibido vía webhook de Zendesk
 * (variante C: webhook directo a Laravel, sin pasar por AWS).
 *
 * Se despacha a la cola (connection "database", default de fábrica) para que
 * el endpoint del webhook responda en <1s: Zendesk corta a los 12s y
 * reintenta, así que el handler HTTP solo valida firma y encola.
 */
class ProcessTicketClosed implements ShouldQueue
{
    use Queueable;

    /**
     * @param  array<string, mixed>  $payload  Body del webhook con las claves
     *         canónicas: ticket_id, customer_email, order_id (requeridas),
     *         status, subject (opcionales).
     */
    public function __construct(
        public readonly array $payload,
    ) {}

    public function handle(): void
    {
        // Log estructurado del evento: contexto consultable, no string suelto.
        Log::info('zendesk.ticket_closed.received', [
            'ticket_id' => $this->payload['ticket_id'] ?? null,
            'order_id' => $this->payload['order_id'] ?? null,
            'customer_email' => $this->payload['customer_email'] ?? null,
            'status' => $this->payload['status'] ?? null,
        ]);

        // Punto de extensión (variante C): aquí va la lógica de negocio que en la variante A
        // vive en la Lambda de AWS:
        //  1. Consultar la orden en la API interna (GET /api/orders/{order_id})
        //     y verificar status === 'delivered'.
        //  2. Enviar el correo de confirmación al cliente vía SES
        //     (SES_FROM_EMAIL); en local, MAIL_MAILER=log.
        //  3. Emitir métrica/log a CloudWatch (log group /cxc/order-events)
        //     o al canal de logs local equivalente.
        //  4. Añadir el tag anti-bucle "confirmacion_enviada" al ticket con
        //     PUT /api/v2/tickets/{id}/tags (NUNCA PUT al ticket completo:
        //     reemplaza todas las tags) y dejar comentario interno.
        // Todo idempotente: Zendesk reintenta el webhook ante timeouts.
    }
}
