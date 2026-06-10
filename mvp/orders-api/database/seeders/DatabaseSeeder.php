<?php

declare(strict_types=1);

namespace Database\Seeders;

use App\Models\Order;
use Illuminate\Database\Console\Seeds\WithoutModelEvents;
use Illuminate\Database\Eloquent\Factories\Sequence;
use Illuminate\Database\Seeder;
use Illuminate\Support\Carbon;

class DatabaseSeeder extends Seeder
{
    use WithoutModelEvents;

    /**
     * Siembra exactamente ORD-001..ORD-005 con datos deterministas.
     *
     * ORD-001 es el caso canónico del enunciado: delivered, 1500.00 y
     * closed_at = 1720000000 (jul-2024, Unix en SEGUNDOS). Las órdenes no
     * entregadas quedan con closed_at null.
     */
    public function run(): void
    {
        Order::factory()
            ->count(5)
            ->state(new Sequence(
                [
                    'order_number' => 'ORD-001',
                    'customer_email' => 'cliente+ord001@example.com',
                    'status' => 'delivered',
                    'amount_cents' => 150_000, // 1500.00
                    'closed_at' => Carbon::createFromTimestamp(1_720_000_000),
                ],
                [
                    'order_number' => 'ORD-002',
                    'customer_email' => 'cliente+ord002@example.com',
                    'status' => 'shipped',
                    'amount_cents' => 89_990, // 899.90
                    'closed_at' => null,
                ],
                [
                    'order_number' => 'ORD-003',
                    'customer_email' => 'cliente+ord003@example.com',
                    'status' => 'pending',
                    'amount_cents' => 245_050, // 2450.50
                    'closed_at' => null,
                ],
                [
                    'order_number' => 'ORD-004',
                    'customer_email' => 'cliente+ord004@example.com',
                    'status' => 'delivered',
                    'amount_cents' => 320_000, // 3200.00
                    'closed_at' => Carbon::createFromTimestamp(1_735_000_000),
                ],
                [
                    'order_number' => 'ORD-005',
                    'customer_email' => 'cliente+ord005@example.com',
                    'status' => 'cancelled',
                    'amount_cents' => 56_075, // 560.75
                    'closed_at' => null,
                ],
            ))
            ->create();
    }
}
