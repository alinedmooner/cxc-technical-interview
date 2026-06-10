<?php

declare(strict_types=1);

namespace App\Http\Middleware;

use Closure;
use Illuminate\Http\Request;
use Symfony\Component\HttpFoundation\Response;

/**
 * Protege la API de órdenes con un Bearer token estático.
 *
 * El token vive en .env (ORDERS_API_TOKEN) y se lee vía config('services...')
 * — nunca env() directo — para sobrevivir a `php artisan config:cache`.
 * La comparación usa hash_equals para evitar timing attacks.
 */
class EnsureApiTokenIsValid
{
    /**
     * @param  Closure(Request): (Response)  $next
     */
    public function handle(Request $request, Closure $next): Response
    {
        $expected = (string) config('services.orders.token');

        // Si el token no está configurado se rechaza todo: nunca aceptar
        // "" == "" como autenticación válida.
        if ($expected === '' || ! hash_equals($expected, (string) $request->bearerToken())) {
            return response()->json(['message' => 'Unauthenticated.'], 401);
        }

        return $next($request);
    }
}
