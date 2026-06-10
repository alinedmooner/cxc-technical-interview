<?php

declare(strict_types=1);

namespace App\Http\Controllers;

use App\Jobs\ProcessTicketClosed;
use Illuminate\Http\Request;
use Illuminate\Http\Response;

/**
 * Receptor del webhook de Zendesk (variante C: webhook directo, sin AWS).
 *
 * La firma ya fue validada por el middleware VerifyZendeskWebhook. Aquí solo
 * se encola el procesamiento y se responde 204 de inmediato: Zendesk corta a
 * los 12s y reintenta, por lo que el endpoint debe responder <1s y el
 * procesamiento debe ser idempotente.
 */
class ZendeskWebhookController extends Controller
{
    public function __invoke(Request $request): Response
    {
        /** @var array<string, mixed> $payload */
        $payload = $request->json()->all();

        ProcessTicketClosed::dispatch($payload);

        return response()->noContent();
    }
}
