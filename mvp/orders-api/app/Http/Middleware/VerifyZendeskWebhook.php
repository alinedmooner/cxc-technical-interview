<?php

declare(strict_types=1);

namespace App\Http\Middleware;

use Closure;
use Illuminate\Http\Request;
use Symfony\Component\HttpFoundation\Response;

/**
 * Verifica la firma HMAC de los webhooks de Zendesk.
 *
 * Esquema documentado por Zendesk:
 *   firma = base64(HMAC-SHA256(timestamp + raw_body, secret))
 * con headers X-Zendesk-Webhook-Signature y
 * X-Zendesk-Webhook-Signature-Timestamp.
 *
 * CRÍTICO: se firma el body CRUDO ($request->getContent()). Jamás
 * re-serializar el JSON: cualquier diferencia de espacios/orden de claves
 * rompe la firma.
 */
class VerifyZendeskWebhook
{
    /**
     * @param  Closure(Request): (Response)  $next
     */
    public function handle(Request $request, Closure $next): Response
    {
        $secret = (string) config('services.zendesk.webhook_secret');
        $signature = (string) $request->header('X-Zendesk-Webhook-Signature', '');
        $timestamp = (string) $request->header('X-Zendesk-Webhook-Signature-Timestamp', '');

        // Sin secret configurado se rechaza todo (nunca abrir el endpoint).
        if ($secret === '' || $signature === '' || $timestamp === '') {
            return response()->json(['message' => 'Invalid webhook signature.'], 401);
        }

        $computed = base64_encode(
            hash_hmac('sha256', $timestamp.$request->getContent(), $secret, true)
        );

        if (! hash_equals($computed, $signature)) {
            return response()->json(['message' => 'Invalid webhook signature.'], 401);
        }

        return $next($request);
    }
}
