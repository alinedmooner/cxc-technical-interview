<?php

declare(strict_types=1);

namespace Tests\Feature;

use App\Jobs\ProcessTicketClosed;
use Illuminate\Foundation\Testing\RefreshDatabase;
use Illuminate\Support\Facades\Queue;
use Tests\TestCase;

/**
 * Cobertura de POST /api/webhooks/zendesk: verificación de la firma HMAC
 * (base64(HMAC-SHA256(timestamp + raw_body, secret))) y encolado del Job.
 *
 * El secret es el valor de prueba documentado por Zendesk para tests de
 * firma; se usa tal cual (string), sin decodificar el base64.
 */
class ZendeskWebhookTest extends TestCase
{
    use RefreshDatabase;

    private const string WEBHOOK_SECRET = 'dGhpc19zZWNyZXRfaXNfZm9yX3Rlc3Rpbmdfb25seQ==';

    protected $seed = true;

    protected function setUp(): void
    {
        parent::setUp();

        config(['services.zendesk.webhook_secret' => self::WEBHOOK_SECRET]);
    }

    /**
     * Payload canónico del trigger de Zendesk (JSON body custom).
     */
    private function payload(): string
    {
        return json_encode([
            'ticket_id' => '12345',
            'customer_email' => 'cliente+ord001@example.com',
            'order_id' => 'ORD-001',
            'status' => 'solved',
            'subject' => 'Consulta sobre mi pedido',
        ], JSON_THROW_ON_ERROR);
    }

    /**
     * Envía el webhook con el body CRUDO (sin re-serializar) y los headers
     * de firma de Zendesk calculados sobre timestamp + raw_body.
     */
    private function postSignedWebhook(string $rawBody, string $signature, string $timestamp): \Illuminate\Testing\TestResponse
    {
        return $this->call(
            method: 'POST',
            uri: '/api/webhooks/zendesk',
            server: [
                'CONTENT_TYPE' => 'application/json',
                'HTTP_ACCEPT' => 'application/json',
                'HTTP_X_ZENDESK_WEBHOOK_SIGNATURE' => $signature,
                'HTTP_X_ZENDESK_WEBHOOK_SIGNATURE_TIMESTAMP' => $timestamp,
            ],
            content: $rawBody,
        );
    }

    public function test_valid_signature_queues_job_and_returns_204(): void
    {
        Queue::fake();

        $rawBody = $this->payload();
        $timestamp = '2026-06-09T12:00:00Z';
        $signature = base64_encode(
            hash_hmac('sha256', $timestamp.$rawBody, self::WEBHOOK_SECRET, true)
        );

        $this->postSignedWebhook($rawBody, $signature, $timestamp)
            ->assertNoContent();

        Queue::assertPushed(ProcessTicketClosed::class, function (ProcessTicketClosed $job): bool {
            return $job->payload['ticket_id'] === '12345'
                && $job->payload['order_id'] === 'ORD-001';
        });
    }

    public function test_invalid_signature_is_rejected_with_401(): void
    {
        Queue::fake();

        $rawBody = $this->payload();
        $timestamp = '2026-06-09T12:00:00Z';
        $forgedSignature = base64_encode(
            hash_hmac('sha256', $timestamp.$rawBody, 'otro-secret-cualquiera', true)
        );

        $this->postSignedWebhook($rawBody, $forgedSignature, $timestamp)
            ->assertUnauthorized();

        Queue::assertNothingPushed();
    }

    public function test_missing_signature_headers_are_rejected_with_401(): void
    {
        Queue::fake();

        $this->call(
            method: 'POST',
            uri: '/api/webhooks/zendesk',
            server: ['CONTENT_TYPE' => 'application/json', 'HTTP_ACCEPT' => 'application/json'],
            content: $this->payload(),
        )->assertUnauthorized();

        Queue::assertNothingPushed();
    }

    public function test_tampered_body_breaks_signature(): void
    {
        Queue::fake();

        $rawBody = $this->payload();
        $timestamp = '2026-06-09T12:00:00Z';
        $signature = base64_encode(
            hash_hmac('sha256', $timestamp.$rawBody, self::WEBHOOK_SECRET, true)
        );

        // Mismo timestamp y firma, pero body alterado en tránsito.
        $tampered = str_replace('ORD-001', 'ORD-004', $rawBody);

        $this->postSignedWebhook($tampered, $signature, $timestamp)
            ->assertUnauthorized();

        Queue::assertNothingPushed();
    }
}
