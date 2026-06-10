<?php

declare(strict_types=1);

namespace Tests\Feature;

use Illuminate\Foundation\Testing\RefreshDatabase;
use Tests\TestCase;

/**
 * Cobertura del endpoint GET /api/orders/{order_number}:
 * contrato exacto, autenticación Bearer y 404 JSON.
 */
class OrderApiTest extends TestCase
{
    use RefreshDatabase;

    private const string API_TOKEN = 'test-orders-api-token';

    /**
     * Corre DatabaseSeeder tras migrar (ORD-001..ORD-005 deterministas).
     */
    protected $seed = true;

    protected function setUp(): void
    {
        parent::setUp();

        config(['services.orders.token' => self::API_TOKEN]);
    }

    public function test_returns_exact_contract_for_existing_order(): void
    {
        $response = $this->withToken(self::API_TOKEN)
            ->getJson('/api/orders/ORD-001');

        // Contrato EXACTO del canon: id es el order_number, amount es float
        // (centavos / 100) y closed_at es Unix timestamp en SEGUNDOS.
        $response->assertOk()
            ->assertExactJson([
                'id' => 'ORD-001',
                'customer_email' => 'cliente+ord001@example.com',
                'status' => 'delivered',
                'amount' => 1500.00,
                'closed_at' => 1720000000,
            ]);
    }

    public function test_non_delivered_order_has_null_closed_at(): void
    {
        $response = $this->withToken(self::API_TOKEN)
            ->getJson('/api/orders/ORD-003');

        $response->assertOk()
            ->assertExactJson([
                'id' => 'ORD-003',
                'customer_email' => 'cliente+ord003@example.com',
                'status' => 'pending',
                'amount' => 2450.50,
                'closed_at' => null,
            ]);
    }

    public function test_rejects_request_without_token(): void
    {
        $this->getJson('/api/orders/ORD-001')
            ->assertUnauthorized()
            ->assertJson(['message' => 'Unauthenticated.']);
    }

    public function test_rejects_request_with_wrong_token(): void
    {
        $this->withToken('wrong-token')
            ->getJson('/api/orders/ORD-001')
            ->assertUnauthorized()
            ->assertJson(['message' => 'Unauthenticated.']);
    }

    public function test_returns_404_json_for_unknown_order(): void
    {
        $response = $this->withToken(self::API_TOKEN)
            ->getJson('/api/orders/ORD-999');

        $response->assertNotFound()
            ->assertHeader('Content-Type', 'application/json');
    }
}
