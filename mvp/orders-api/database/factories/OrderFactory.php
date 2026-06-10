<?php

declare(strict_types=1);

namespace Database\Factories;

use App\Models\Order;
use Illuminate\Database\Eloquent\Factories\Factory;

/**
 * Factory de órdenes. El estado por defecto genera datos plausibles; el
 * seeder usa Sequence para fijar exactamente ORD-001..ORD-005.
 *
 * @extends Factory<Order>
 */
class OrderFactory extends Factory
{
    /**
     * Estado por defecto del modelo.
     *
     * @return array<string, mixed>
     */
    public function definition(): array
    {
        $status = $this->faker->randomElement(['delivered', 'shipped', 'pending', 'cancelled']);

        return [
            'order_number' => 'ORD-'.str_pad((string) $this->faker->unique()->numberBetween(1, 999), 3, '0', STR_PAD_LEFT),
            'customer_email' => $this->faker->unique()->safeEmail(),
            'status' => $status,
            // Centavos: entre 100.00 y 9999.99 en la moneda local.
            'amount_cents' => $this->faker->numberBetween(10_000, 999_999),
            // Solo las órdenes entregadas tienen fecha de cierre.
            'closed_at' => $status === 'delivered'
                ? $this->faker->dateTimeBetween('-1 year', 'now')
                : null,
        ];
    }

    /**
     * Orden entregada con fecha de cierre conocida.
     */
    public function delivered(): static
    {
        return $this->state(fn (array $attributes) => [
            'status' => 'delivered',
            'closed_at' => $this->faker->dateTimeBetween('-1 year', 'now'),
        ]);
    }
}
