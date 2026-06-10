<?php

declare(strict_types=1);

namespace App\Models;

use Illuminate\Database\Eloquent\Factories\HasFactory;
use Illuminate\Database\Eloquent\Model;

/**
 * Orden del sistema del cliente retail.
 *
 * El identificador público es order_number ("ORD-001"); el id autoincremental
 * es solo interno. El dinero se guarda como centavos (int) y el contrato API
 * lo expone como float (amount = amount_cents / 100).
 */
class Order extends Model
{
    /** @use HasFactory<\Database\Factories\OrderFactory> */
    use HasFactory;

    protected $fillable = [
        'order_number',
        'customer_email',
        'status',
        'amount_cents',
        'closed_at',
    ];

    /**
     * closed_at se castea a datetime para poder exponerlo como Unix timestamp
     * en segundos desde el recurso de la API.
     *
     * @return array<string, string>
     */
    protected function casts(): array
    {
        return [
            'amount_cents' => 'integer',
            'closed_at' => 'datetime',
        ];
    }
}
