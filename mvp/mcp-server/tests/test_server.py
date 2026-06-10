"""
Tests del MCP server cx-tools — sin red (respx mockea httpx).

Cobertura pedida por el MVP:
  - get_order_status: happy path (200) y orden inexistente (404).
  - get_order_status: NUNCA expone customer_email ni amount (filtro de PII).
  - add_ticket_tags: usa el endpoint ADITIVO correcto (PUT /api/v2/tickets/{id}/tags),
    no el update general del ticket (que reemplazaria todas las tags).
"""

from __future__ import annotations

import json

import httpx
import respx

import server


# ---------------------------------------------------------------------------
# get_order_status
# ---------------------------------------------------------------------------
@respx.mock
def test_get_order_status_happy_path():
    # Contrato canonico de la API de ordenes (closed_at en SEGUNDOS Unix).
    respx.get(f"{server.ORDERS_API_BASE_URL}/orders/ORD-001").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "ORD-001",
                "customer_email": "cliente@mail.com",
                "status": "delivered",
                "amount": 1500.00,
                "closed_at": 1720000000,
            },
        )
    )

    result = server.get_order_status("ORD-001")

    assert result.found is True
    assert result.order_id == "ORD-001"
    assert result.status == "delivered"
    # 1720000000 segundos = 2024-07-03 UTC (si fuera milisegundos seria 1975: trampa canon)
    assert result.closed_at is not None and result.closed_at.startswith("2024-07-03")


@respx.mock
def test_get_order_status_filtra_pii():
    """Test de minimizacion: la salida tipada NO contiene email ni monto del cliente."""
    respx.get(f"{server.ORDERS_API_BASE_URL}/orders/ORD-002").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "ORD-002",
                "customer_email": "pii-sensible@mail.com",
                "status": "shipped",
                "amount": 999.99,
                "closed_at": 1720000000,
                "carrier": "DHL",
            },
        )
    )

    result = server.get_order_status("ORD-002")
    dumped = result.model_dump()

    assert "customer_email" not in dumped
    assert "amount" not in dumped
    assert "pii-sensible@mail.com" not in str(dumped)
    assert result.carrier == "DHL"  # carrier SI es operativo y se expone si existe


@respx.mock
def test_get_order_status_404_devuelve_found_false():
    respx.get(f"{server.ORDERS_API_BASE_URL}/orders/ORD-999").mock(
        return_value=httpx.Response(404, json={"message": "Not Found"})
    )

    result = server.get_order_status("ORD-999")

    assert result.found is False
    assert result.order_id == "ORD-999"
    assert result.status is None  # NUNCA inventar un estado


@respx.mock
def test_get_order_status_normaliza_estado_desconocido_a_unknown():
    respx.get(f"{server.ORDERS_API_BASE_URL}/orders/ORD-003").mock(
        return_value=httpx.Response(
            200, json={"id": "ORD-003", "status": "en_la_luna", "closed_at": None}
        )
    )

    result = server.get_order_status("ORD-003")

    assert result.found is True
    assert result.status == "unknown"  # fallback canonico de clientes


def test_get_order_status_formato_invalido_no_llama_a_la_api():
    # Sin respx.mock: si la funcion intentara salir a la red, el test fallaria.
    result = server.get_order_status("DROP TABLE orders")
    assert result.found is False


# ---------------------------------------------------------------------------
# add_ticket_tags — debe usar el endpoint aditivo /tags con PUT
# ---------------------------------------------------------------------------
@respx.mock
def test_add_ticket_tags_usa_endpoint_aditivo_put_tags():
    route = respx.put(
        f"https://{server.ZENDESK_SUBDOMAIN}.zendesk.com/api/v2/tickets/12345/tags.json"
    ).mock(
        return_value=httpx.Response(
            200, json={"tags": ["existente", "ia_respondido"]}
        )
    )

    result = server.add_ticket_tags(12345, ["IA_Respondido", " ia_respondido "])

    assert route.called, "debe llamar PUT /api/v2/tickets/{id}/tags (aditivo, no pisa)"
    # Verifica metodo y body exactos: tags normalizadas (minusculas, sin duplicados).
    request = route.calls.last.request
    assert request.method == "PUT"
    assert json.loads(request.read()) == {"tags": ["ia_respondido"]}
    assert result.ok is True
    assert result.tags == ["existente", "ia_respondido"]


@respx.mock
def test_add_ticket_tags_honra_retry_after_en_429():
    respx.put(
        f"https://{server.ZENDESK_SUBDOMAIN}.zendesk.com/api/v2/tickets/12345/tags.json"
    ).mock(return_value=httpx.Response(429, headers={"Retry-After": "93"}))

    result = server.add_ticket_tags(12345, ["ia_respondido"])

    assert result.ok is False
    assert result.retry_after_seconds == 60  # clamp canonico a 60s


def test_add_ticket_tags_lista_vacia_no_llama_a_la_api():
    result = server.add_ticket_tags(12345, ["  ", ""])
    assert result.ok is False
    assert result.error == "lista de tags vacia"


# ---------------------------------------------------------------------------
# add_internal_comment — body canonico {"ticket":{"comment":{...,"public":false}}}
# ---------------------------------------------------------------------------
@respx.mock
def test_add_internal_comment_es_siempre_privado():
    route = respx.put(
        f"https://{server.ZENDESK_SUBDOMAIN}.zendesk.com/api/v2/tickets/777.json"
    ).mock(return_value=httpx.Response(200, json={"ticket": {"id": 777}}))

    result = server.add_internal_comment(777, "API de ordenes devolvio 404 para ORD-9")

    assert result.ok is True
    body = json.loads(route.calls.last.request.read())
    # Nota interna fija (public=false): este server no publica comentarios al cliente.
    assert body == {
        "ticket": {
            "comment": {"body": "API de ordenes devolvio 404 para ORD-9", "public": False}
        }
    }


# ---------------------------------------------------------------------------
# get_ticket — minimizacion de PII
# ---------------------------------------------------------------------------
@respx.mock
def test_get_ticket_no_expone_email_del_solicitante():
    respx.get(
        f"https://{server.ZENDESK_SUBDOMAIN}.zendesk.com/api/v2/tickets/555.json"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "ticket": {
                    "id": 555,
                    "status": "solved",
                    "subject": "Donde esta mi pedido",
                    "tags": ["confirmacion_enviada"],
                    "requester": {"email": "pii@mail.com"},
                }
            },
        )
    )

    result = server.get_ticket(555)

    assert result.found is True
    assert result.status == "solved"
    assert result.tags == ["confirmacion_enviada"]
    assert "pii@mail.com" not in str(result.model_dump())
