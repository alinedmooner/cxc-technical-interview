<?php

declare(strict_types=1);

namespace App\Http\Resources;

use Illuminate\Http\Request;
use Illuminate\Http\Resources\Json\JsonResource;

/**
 * Contrato EXACTO de la API de órdenes (no cambiar claves ni tipos):
 *
 * {"id":"ORD-001","customer_email":"...","status":"delivered",
 *  "amount":1500.00,"closed_at":1720000000}
 *
 *  - id: el order_number de negocio (no el id interno autoincremental).
 *  - amount: float (internamente centavos int; aquí se divide entre 100).
 *  - closed_at: Unix timestamp en SEGUNDOS, o null si la orden sigue abierta.
 *
 * @property \App\Models\Order $resource
 */
class OrderResource extends JsonResource
{
    /**
     * Sin envoltorio "data": el contrato es el objeto plano.
     *
     * @var string|null
     */
    public static $wrap = null;

    /**
     * @return array<string, mixed>
     */
    public function toArray(Request $request): array
    {
        return [
            'id' => $this->resource->order_number,
            'customer_email' => $this->resource->customer_email,
            'status' => $this->resource->status,
            'amount' => round($this->resource->amount_cents / 100, 2),
            'closed_at' => $this->resource->closed_at?->getTimestamp(),
        ];
    }

    /**
     * Preserva la fracción cero al serializar (1500.0 en vez de 1500) para
     * que "amount" siempre llegue como float a los consumidores, tal como lo
     * declara el contrato.
     */
    public function jsonOptions(): int
    {
        return JSON_PRESERVE_ZERO_FRACTION;
    }
}
