"""
Tests del agente WISMO — SIN RED: se mockean `requests` (API de ordenes + Zendesk) y el
cliente `AnthropicBedrock` (Bedrock).

Cobertura pedida por el MVP:
  - extraccion de order_id (regex ORD-\\d+)
  - found=false -> handoff SIN llamar al LLM (plantilla fija + nota interna + status open)
  - found=true  -> llama al LLM y publica comentario PUBLICO + tag anti-bucle
  - TEST ESTRELLA: el customer_email JAMAS viaja al LLM (se inspeccionan los kwargs
    reales de messages.create del mock)
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import requests as real_requests

import app


# ---------------------------------------------------------------------------
# Helpers de mocks
# ---------------------------------------------------------------------------
ORDER_OK = {
    "id": "ORD-001",
    "customer_email": "cliente@mail.com",  # contrato canonico: la API SI lo devuelve
    "status": "delivered",
    "amount": 1500.00,
    "closed_at": 1720000000,  # SEGUNDOS Unix = 2024-07-03 UTC
}

PAYLOAD_BASE = {
    "ticket_id": "12345",
    "customer_email": "cliente@mail.com",
    "comment": "Hola, donde esta mi pedido ORD-001?",
    "subject": "Consulta de pedido",
    "status": "open",
}


def _mk_requests_mock(order_json=ORDER_OK, order_status=200):
    """Mock del modulo requests: GET (API de ordenes) y PUT (Zendesk) exitosos."""
    m = MagicMock()
    # `except requests.RequestException` se evalua sobre el modulo parchado:
    # debe seguir siendo una clase de excepcion real.
    m.RequestException = real_requests.RequestException

    get_resp = MagicMock(status_code=order_status)
    get_resp.json.return_value = order_json
    m.get.return_value = get_resp

    put_resp = MagicMock(status_code=200)
    put_resp.json.return_value = {"tags": [app.CONTROL_TAG]}
    m.put.return_value = put_resp
    return m


def _mk_bedrock_mock(reply_text="Segun nuestro sistema, tu orden ORD-001 fue entregada."):
    """Mock de la clase AnthropicBedrock con respuesta de texto configurable."""
    bedrock_cls = MagicMock(name="AnthropicBedrock")
    client = bedrock_cls.return_value
    client.messages.create.return_value = SimpleNamespace(
        content=[SimpleNamespace(type="text", text=reply_text)]
    )
    return bedrock_cls


def _put_calls(m):
    """Lista de (url, json_payload) de todas las escrituras PUT a Zendesk."""
    return [(c.args[0], c.kwargs.get("json")) for c in m.put.call_args_list]


# ---------------------------------------------------------------------------
# Extraccion de order_id
# ---------------------------------------------------------------------------
def test_extract_order_id_formatos_validos():
    assert app.extract_order_id("donde esta mi pedido ORD-001?") == "ORD-001"
    assert app.extract_order_id("pedido ord-77 por favor") == "ORD-77"  # case-insensitive
    assert app.extract_order_id("ORD-123456 y ORD-9") == "ORD-123456"  # primer match


def test_extract_order_id_sin_match():
    assert app.extract_order_id("hola, mi pedido no llega") is None
    assert app.extract_order_id("orden 12345") is None  # sin prefijo ORD- no es valido
    assert app.extract_order_id("") is None
    assert app.extract_order_id(None) is None


# ---------------------------------------------------------------------------
# Sin order_id -> plantilla pidiendo el numero, SIN LLM
# ---------------------------------------------------------------------------
def test_sin_order_id_pide_numero_sin_llm():
    m = _mk_requests_mock()
    bedrock = _mk_bedrock_mock()
    payload = dict(PAYLOAD_BASE, comment="Hola, mi pedido no llega y estoy preocupado")

    with patch.object(app, "requests", m), patch.object(app, "AnthropicBedrock", bedrock):
        result = app.handle_ticket_event(payload)

    assert result == app.NO_ORDER_ID_MESSAGE
    bedrock.assert_not_called()  # ni se instancia el cliente: cero tokens gastados
    m.get.assert_not_called()  # tampoco se consulta la API de ordenes

    puts = _put_calls(m)
    # Comentario publico con la plantilla + tag anti-bucle (endpoint aditivo /tags).
    assert any(
        url.endswith("/tickets/12345.json")
        and body == {"ticket": {"comment": {"body": app.NO_ORDER_ID_MESSAGE, "public": True}}}
        for url, body in puts
    )
    assert any(
        url.endswith("/tickets/12345/tags.json") and body == {"tags": ["ia_respondido"]}
        for url, body in puts
    )


# ---------------------------------------------------------------------------
# found=false -> handoff SIN LLM (plantilla + nota interna + status open)
# ---------------------------------------------------------------------------
def test_found_false_handoff_sin_llm():
    m = _mk_requests_mock(order_json={"message": "Not Found"}, order_status=404)
    bedrock = _mk_bedrock_mock()
    payload = dict(PAYLOAD_BASE, comment="donde esta mi pedido ORD-999?")

    with patch.object(app, "requests", m), patch.object(app, "AnthropicBedrock", bedrock):
        result = app.handle_ticket_event(payload)

    assert result == app.HANDOFF_MESSAGE
    bedrock.assert_not_called()  # GUARDA CLAVE: sin datos del tool, el LLM no adivina

    puts = _put_calls(m)
    # 1) plantilla fija publica al cliente
    assert any(
        body == {"ticket": {"comment": {"body": app.HANDOFF_MESSAGE, "public": True}}}
        for _, body in puts
    )
    # 2) nota interna de handoff (public:false) + status open en el MISMO PUT
    internal = [
        body
        for _, body in puts
        if body and body.get("ticket", {}).get("comment", {}).get("public") is False
    ]
    assert len(internal) == 1
    assert internal[0]["ticket"]["status"] == "open"
    assert "ORD-999" in internal[0]["ticket"]["comment"]["body"]
    # 3) tag anti-bucle
    assert any(url.endswith("/tickets/12345/tags.json") for url, _ in puts)


# ---------------------------------------------------------------------------
# found=true -> LLM + comentario publico + tag anti-bucle
# ---------------------------------------------------------------------------
def test_found_true_llama_llm_y_publica_comentario_publico():
    m = _mk_requests_mock()
    bedrock = _mk_bedrock_mock(reply_text="Tu orden ORD-001 fue entregada el 3 de julio.")

    with patch.object(app, "requests", m), patch.object(app, "AnthropicBedrock", bedrock):
        result = app.handle_ticket_event(dict(PAYLOAD_BASE))

    assert result == "Tu orden ORD-001 fue entregada el 3 de julio."

    # La API de ordenes se consulto server-side con Bearer y timeout.
    get_call = m.get.call_args
    assert get_call.args[0].endswith("/orders/ORD-001")
    assert get_call.kwargs["headers"]["Authorization"].startswith("Bearer ")
    assert get_call.kwargs["timeout"] == app.HTTP_TIMEOUT_SECONDS

    # El LLM se llamo exactamente una vez con el modelo y max_tokens canonicos.
    create_kwargs = bedrock.return_value.messages.create.call_args.kwargs
    assert create_kwargs["model"] == app.BEDROCK_MODEL_ID
    assert create_kwargs["max_tokens"] == 512
    # El contexto grounded incluye el estado verificado y la fecha ISO derivada del
    # Unix timestamp en segundos (1720000000 -> 2024-07-03).
    user_content = create_kwargs["messages"][0]["content"]
    assert "DATOS_DE_LA_ORDEN" in user_content
    assert '"status": "delivered"' in user_content
    assert "2024-07-03" in user_content

    puts = _put_calls(m)
    # Respuesta del LLM publicada como comentario PUBLICO (forma canonica del PUT).
    assert any(
        body
        == {
            "ticket": {
                "comment": {
                    "body": "Tu orden ORD-001 fue entregada el 3 de julio.",
                    "public": True,
                }
            }
        }
        for _, body in puts
    )
    # Tag anti-bucle via endpoint aditivo (no pisa tags existentes).
    assert any(
        url.endswith("/tickets/12345/tags.json") and body == {"tags": ["ia_respondido"]}
        for url, body in puts
    )


# ---------------------------------------------------------------------------
# TEST ESTRELLA — el customer_email JAMAS viaja al LLM
# ---------------------------------------------------------------------------
def test_estrella_no_se_envia_customer_email_al_llm():
    """
    Inspecciona los kwargs REALES con los que se invoco messages.create y verifica que
    ni el customer_email del payload, ni el email pegado por el cliente en su mensaje,
    ni el customer_email que devuelve la API de ordenes, llegan al modelo.
    """
    m = _mk_requests_mock()  # ORDER_OK incluye customer_email: la API SI lo devuelve
    bedrock = _mk_bedrock_mock()
    payload = dict(
        PAYLOAD_BASE,
        comment=(
            "Hola, mi correo es cliente@mail.com y mi telefono +52 55 1234 5678. "
            "Donde esta mi pedido ORD-001?"
        ),
    )

    with patch.object(app, "requests", m), patch.object(app, "AnthropicBedrock", bedrock):
        app.handle_ticket_event(payload)

    create_call = bedrock.return_value.messages.create.call_args
    serialized = json.dumps(
        {"args": [str(a) for a in create_call.args], "kwargs": create_call.kwargs},
        ensure_ascii=False,
        default=str,
    )

    assert "cliente@mail.com" not in serialized, "PII: el email llego al LLM"
    assert "@mail.com" not in serialized
    assert "1234 5678" not in serialized, "PII: el telefono llego al LLM"
    # La redaccion ocurrio (no se borro el mensaje: se enmascaro).
    assert "[EMAIL_REDACTADO]" in serialized
    assert "[TEL_REDACTADO]" in serialized
    # Y el monto tampoco viaja (dinero = centavos internos, fuera del prompt).
    assert "1500" not in serialized


# ---------------------------------------------------------------------------
# Intencion fuera de alcance -> handoff sin LLM y sin consultar ordenes
# ---------------------------------------------------------------------------
def test_intencion_handoff_por_keywords_sin_llm():
    m = _mk_requests_mock()
    bedrock = _mk_bedrock_mock()
    payload = dict(PAYLOAD_BASE, comment="Quiero un reembolso de mi pedido ORD-001")

    with patch.object(app, "requests", m), patch.object(app, "AnthropicBedrock", bedrock):
        result = app.handle_ticket_event(payload)

    assert result == app.HANDOFF_INTENT_MESSAGE
    bedrock.assert_not_called()
    m.get.assert_not_called()  # ni siquiera se consulta la API: se deriva directo
    # Nota interna + status open para que entre a la cola humana.
    internal = [
        body
        for _, body in _put_calls(m)
        if body and body.get("ticket", {}).get("comment", {}).get("public") is False
    ]
    assert len(internal) == 1 and internal[0]["ticket"]["status"] == "open"


# ---------------------------------------------------------------------------
# Handler SQS: partial batch failures
# ---------------------------------------------------------------------------
def test_lambda_handler_reporta_solo_los_records_fallidos():
    m = _mk_requests_mock()
    bedrock = _mk_bedrock_mock()
    event = {
        "Records": [
            {"messageId": "ok-1", "body": json.dumps(dict(PAYLOAD_BASE))},
            {"messageId": "roto-2", "body": "esto no es json {"},
        ]
    }

    with patch.object(app, "requests", m), patch.object(app, "AnthropicBedrock", bedrock):
        result = app.lambda_handler(event, context=None)

    # Solo el record invalido vuelve a la cola (ReportBatchItemFailures).
    assert result == {"batchItemFailures": [{"itemIdentifier": "roto-2"}]}


def test_lambda_handler_429_de_zendesk_reintenta_el_record():
    """Ante 429, se honra Retry-After (clamp 60) dejando que SQS reentregue el record."""
    m = _mk_requests_mock()
    put_429 = MagicMock(status_code=429, headers={"Retry-After": "120"})
    m.put.return_value = put_429
    bedrock = _mk_bedrock_mock()
    event = {"Records": [{"messageId": "r-1", "body": json.dumps(dict(PAYLOAD_BASE))}]}

    with patch.object(app, "requests", m), patch.object(app, "AnthropicBedrock", bedrock):
        result = app.lambda_handler(event, context=None)

    assert result == {"batchItemFailures": [{"itemIdentifier": "r-1"}]}
