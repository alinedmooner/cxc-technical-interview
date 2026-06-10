<?php

use Illuminate\Database\Migrations\Migration;
use Illuminate\Database\Schema\Blueprint;
use Illuminate\Support\Facades\Schema;

return new class extends Migration
{
    /**
     * Tabla de órdenes del sistema del cliente.
     *
     * Decisiones:
     *  - order_number: identificador de negocio ("ORD-001") expuesto en la API;
     *    unique porque es la llave de búsqueda pública (route model binding).
     *  - amount_cents: dinero como entero en centavos para evitar errores de
     *    punto flotante; el contrato API lo expone como float al serializar.
     *  - closed_at: nullable porque solo aplica a órdenes ya cerradas.
     */
    public function up(): void
    {
        Schema::create('orders', function (Blueprint $table) {
            $table->id();
            $table->string('order_number')->unique();
            $table->string('customer_email');
            $table->string('status');
            $table->unsignedBigInteger('amount_cents');
            $table->timestamp('closed_at')->nullable();
            $table->timestamps();
        });
    }

    public function down(): void
    {
        Schema::dropIfExists('orders');
    }
};
