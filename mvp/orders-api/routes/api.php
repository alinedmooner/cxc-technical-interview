<?php

declare(strict_types=1);

use App\Http\Controllers\OrderController;
use App\Http\Controllers\ZendeskWebhookController;
use App\Http\Middleware\EnsureApiTokenIsValid;
use App\Http\Middleware\VerifyZendeskWebhook;
use Illuminate\Support\Facades\Route;

/*
|--------------------------------------------------------------------------
| Rutas API
|--------------------------------------------------------------------------
|
| Este archivo NO existe por defecto en Laravel 11+: se crea a mano y se
| registra en bootstrap/app.php con ->withRouting(api: ...). Todas las rutas
| quedan bajo el prefijo /api con el grupo de middleware "api".
|
*/

// API de órdenes del cliente: lectura por número de orden ("ORD-001"),
// protegida con Bearer token estático (ORDERS_API_TOKEN).
Route::get('/orders/{order:order_number}', [OrderController::class, 'show'])
    ->middleware(EnsureApiTokenIsValid::class);

// Variante C: Zendesk llama directo a Laravel cuando el trigger
// de ticket resuelto dispara el webhook. La firma HMAC se valida en el
// middleware con el body crudo; el controlador solo encola y responde 204.
Route::post('/webhooks/zendesk', ZendeskWebhookController::class)
    ->middleware(VerifyZendeskWebhook::class);
