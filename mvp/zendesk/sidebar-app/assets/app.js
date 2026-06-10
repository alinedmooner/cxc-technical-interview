/*
 * CXC - Estado de orden (ZAF v2, ticket sidebar).
 *
 * Lee el Order ID del custom field del ticket y consulta la API de ordenes
 * via client.request() con secure setting ({{setting.orders_api_token}}):
 * el token nunca llega al navegador, lo inyecta el proxy de Zendesk.
 *
 * Contrato de la API (GET {base_url}/api/orders/{order_number}):
 *   {"id":"ORD-001","customer_email":"cliente@mail.com","status":"delivered",
 *    "amount":1500.00,"closed_at":1720000000}
 * closed_at es Unix timestamp en SEGUNDOS.
 */

/* global ZAFClient */

'use strict';

// Id numerico del custom field "Order ID".
// REEMPLAZAR con la salida de provisioning/create_order_field.py.
var ORDER_FIELD_ID = 'XXXXX';

var REQUEST_TIMEOUT_MS = 10000;

// Estados del contrato + unknown como fallback.
var STATUS_LABELS = {
  delivered: 'Entregada',
  shipped: 'Enviada',
  pending: 'Pendiente',
  cancelled: 'Cancelada',
  unknown: 'Desconocido'
};

var client = ZAFClient.init();

client.invoke('resize', { width: '100%', height: '340px' });

// ---------------------------------------------------------------------------
// Helpers de DOM (sin innerHTML con datos de la API: siempre textContent)
// ---------------------------------------------------------------------------

function byId(id) {
  return document.getElementById(id);
}

function showSection(id) {
  var sections = ['loading', 'error', 'no-order', 'order'];
  for (var i = 0; i < sections.length; i++) {
    byId(sections[i]).hidden = sections[i] !== id;
  }
}

function showError(message, detail) {
  byId('error-message').textContent = message;
  byId('error-detail').textContent = detail || '';
  showSection('error');
}

// ---------------------------------------------------------------------------
// Formato
// ---------------------------------------------------------------------------

function formatAmount(amount) {
  if (typeof amount !== 'number' || isNaN(amount)) {
    return '—';
  }
  // La moneda (MXN/COP/CLP) es pregunta abierta de discovery:
  // se muestra el monto sin simbolo de moneda.
  return amount.toLocaleString('es-MX', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2
  });
}

function formatClosedAt(closedAt) {
  if (typeof closedAt !== 'number' || closedAt <= 0) {
    return '—';
  }
  // closed_at viene en SEGUNDOS Unix; Date espera milisegundos.
  // Se muestra en la zona horaria local del agente.
  var date = new Date(closedAt * 1000);
  return date.toLocaleString('es-MX', {
    dateStyle: 'medium',
    timeStyle: 'short'
  });
}

function statusLabel(status) {
  return STATUS_LABELS[status] || STATUS_LABELS.unknown;
}

// ---------------------------------------------------------------------------
// Render
// ---------------------------------------------------------------------------

function renderOrder(order) {
  var status = STATUS_LABELS[order.status] ? order.status : 'unknown';

  byId('order-id').textContent = order.id || '—';

  var badge = byId('order-status');
  badge.textContent = statusLabel(order.status);
  badge.className = 'badge badge-' + status;

  byId('order-amount').textContent = formatAmount(order.amount);
  byId('order-closed-at').textContent = formatClosedAt(order.closed_at);
  byId('order-email').textContent = order.customer_email || '—';

  showSection('order');
}

function renderNoOrder(requesterEmail) {
  // Fallback SOLO informativo: la API se consulta por Order ID, no por email.
  byId('requester-email').textContent = requesterEmail || '(sin email)';
  showSection('no-order');
}

// ---------------------------------------------------------------------------
// Datos
// ---------------------------------------------------------------------------

function fetchOrder(baseUrl, orderId) {
  var url = String(baseUrl).replace(/\/+$/, '') +
    '/api/orders/' + encodeURIComponent(orderId);

  return client.request({
    url: url,
    type: 'GET',
    dataType: 'json',
    timeout: REQUEST_TIMEOUT_MS,
    headers: {
      // Secure setting: el proxy de Zendesk sustituye el placeholder;
      // requiere secure:true y el dominio en domainWhitelist.
      Authorization: 'Bearer {{setting.orders_api_token}}'
    },
    secure: true
  });
}

function loadApp() {
  var orderFieldPath = 'ticket.customField:custom_field_' + ORDER_FIELD_ID;

  client.get([orderFieldPath, 'ticket.requester.email']).then(function (data) {
    var orderId = (data[orderFieldPath] || '').toString().trim();
    var requesterEmail = data['ticket.requester.email'];

    if (!orderId) {
      renderNoOrder(requesterEmail);
      return;
    }

    byId('loading-order-id').textContent = orderId;

    client.metadata().then(function (metadata) {
      var baseUrl = (metadata.settings && metadata.settings.orders_api_base_url) || '';
      if (!baseUrl) {
        showError(
          'Falta configurar la app.',
          'Define el setting "orders_api_base_url" en la instalacion de la app.'
        );
        return;
      }

      fetchOrder(baseUrl, orderId)
        .then(renderOrder)
        .catch(function (response) {
          if (response && response.status === 404) {
            showError(
              'Orden no encontrada.',
              'La orden "' + orderId + '" no existe en la API de ordenes. ' +
              'Verifica el campo Order ID del ticket.'
            );
          } else if (response && response.status === 401) {
            showError(
              'Token invalido.',
              'La API rechazo el token (401). Revisa el setting seguro ' +
              '"orders_api_token".'
            );
          } else {
            showError(
              'No se pudo consultar la API de ordenes.',
              'La API no respondio o fallo (status: ' +
              ((response && response.status) || 'sin respuesta') +
              '). Verifica que el tunel este arriba y el dominio este en ' +
              'domainWhitelist.'
            );
          }
        });
    });
  }).catch(function () {
    showError(
      'No se pudo leer el ticket.',
      'Verifica que ORDER_FIELD_ID en app.js sea el id real del custom field ' +
      '"Order ID" (provisioning/create_order_field.py).'
    );
  });
}

loadApp();
