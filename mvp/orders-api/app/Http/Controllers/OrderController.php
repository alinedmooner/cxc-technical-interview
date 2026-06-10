<?php

declare(strict_types=1);

namespace App\Http\Controllers;

use App\Http\Resources\OrderResource;
use App\Models\Order;

/**
 * Lectura de órdenes. La resolución por order_number la hace el route model
 * binding ({order:order_number}); si no existe, Laravel responde 404 (JSON en
 * rutas api/* gracias a shouldRenderJsonWhen en bootstrap/app.php).
 */
class OrderController extends Controller
{
    public function show(Order $order): OrderResource
    {
        return new OrderResource($order);
    }
}
