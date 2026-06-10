"""
Tests del WorkerFunction: happy path, fallos parciales de lote y tag de
Zendesk. Sin red: HTTP (urllib3), SES, S3 y SSM van mockeados; la idempotencia
se desactiva con POWERTOOLS_IDEMPOTENCY_DISABLED=1 (conftest).
"""

from __future__ import annotations

import base64
import json
import re

from conftest import (
    CANONICAL_PAYLOAD,
    FakeHttpResponse,
    FakeLambdaContext,
    make_sqs_event,
)


def _canonical_body() -> str:
    return json.dumps(CANONICAL_PAYLOAD)


class TestHappyPath:
    def test_processes_batch_without_failures(self, worker_http_ok, lambda_context):
        event = make_sqs_event(("msg-1", _canonical_body()))

        result = worker_http_ok.handler(event, lambda_context)

        assert result == {"batchItemFailures": []}

    def test_calls_orders_api_with_bearer_and_timeout(self, worker_http_ok, lambda_context):
        worker_http_ok.handler(make_sqs_event(("msg-1", _canonical_body())), lambda_context)

        get_calls = [
            call
            for call in worker_http_ok._http.request.call_args_list
            if call.args[0] == "GET"
        ]
        assert len(get_calls) == 1
        method, url = get_calls[0].args[:2]
        assert url == "https://orders.test.local/api/orders/ORD-001"
        headers = get_calls[0].kwargs["headers"]
        assert headers["Authorization"] == "Bearer test-orders-token"
        assert get_calls[0].kwargs["timeout"] is not None  # timeout SIEMPRE

    def test_sends_confirmation_email_via_sesv2(self, worker_http_ok, lambda_context):
        worker_http_ok.handler(make_sqs_event(("msg-1", _canonical_body())), lambda_context)

        worker_http_ok._sesv2_client.send_email.assert_called_once()
        kwargs = worker_http_ok._sesv2_client.send_email.call_args.kwargs
        assert kwargs["FromEmailAddress"] == "confirmaciones@test.local"
        assert kwargs["Destination"]["ToAddresses"] == ["cliente@mail.com"]
        body_text = kwargs["Content"]["Simple"]["Body"]["Text"]["Data"]
        # delivered -> "entregada"; 1500.00 -> centavos (150000) -> "1,500.00"
        assert "entregada" in body_text
        assert "1,500.00" in body_text

    def test_archives_business_event_to_s3_with_dated_key(self, worker_http_ok, lambda_context):
        worker_http_ok.handler(make_sqs_event(("msg-1", _canonical_body())), lambda_context)

        worker_http_ok._s3_client.put_object.assert_called_once()
        kwargs = worker_http_ok._s3_client.put_object.call_args.kwargs
        assert kwargs["Bucket"] == "cxc-mvp-order-events-test"
        assert re.fullmatch(r"events/\d{4}/\d{2}/\d{2}/12345\.json", kwargs["Key"])
        archived = json.loads(kwargs["Body"].decode("utf-8"))
        assert archived["ticket_id"] == "12345"
        assert archived["order_id"] == "ORD-001"
        assert archived["order_status"] == "delivered"
        assert archived["amount_cents"] == 150000  # dinero interno en centavos (int)
        assert archived["closed_at"] == 1720000000  # segundos Unix (contrato)
        assert "customer_email" not in archived  # PII fuera del archivo

    def test_ses_message_rejected_is_warning_not_batch_failure(self, worker_http_ok, lambda_context):
        from botocore.exceptions import ClientError

        worker_http_ok._sesv2_client.send_email.side_effect = ClientError(
            {"Error": {"Code": "MessageRejected", "Message": "Email address is not verified."}},
            "SendEmail",
        )

        result = worker_http_ok.handler(make_sqs_event(("msg-1", _canonical_body())), lambda_context)

        # El sandbox de SES no debe matar el batch: se archiva y taguea igual.
        assert result == {"batchItemFailures": []}
        worker_http_ok._s3_client.put_object.assert_called_once()
        archived = json.loads(
            worker_http_ok._s3_client.put_object.call_args.kwargs["Body"].decode("utf-8")
        )
        assert archived["email_sent"] is False


class TestPartialBatchFailure:
    def test_only_bad_message_is_reported(self, worker_http_ok, lambda_context):
        event = make_sqs_event(
            ("msg-good", _canonical_body()),
            ("msg-bad", "esto-no-es-json"),
        )

        result = worker_http_ok.handler(event, lambda_context)

        assert result == {"batchItemFailures": [{"itemIdentifier": "msg-bad"}]}
        # El bueno SI se proceso completo (email + archivo).
        worker_http_ok._sesv2_client.send_email.assert_called_once()
        worker_http_ok._s3_client.put_object.assert_called_once()

    def test_missing_required_key_goes_to_failures(self, worker_http_ok, lambda_context):
        no_order = json.dumps({"ticket_id": "777", "customer_email": "x@mail.com"})
        event = make_sqs_event(("msg-no-order", no_order))

        result = worker_http_ok.handler(event, lambda_context)

        assert result == {"batchItemFailures": [{"itemIdentifier": "msg-no-order"}]}

    def test_orders_api_500_marks_message_for_retry(self, worker, lambda_context):
        worker._http.request.side_effect = lambda method, url, **kwargs: FakeHttpResponse(
            500, {"error": "boom"}
        )

        result = worker.handler(make_sqs_event(("msg-1", _canonical_body())), lambda_context)

        assert result == {"batchItemFailures": [{"itemIdentifier": "msg-1"}]}
        worker._sesv2_client.send_email.assert_not_called()


class TestZendeskTag:
    def test_marks_ticket_with_add_tags_endpoint(self, worker_http_ok, lambda_context):
        worker_http_ok.handler(make_sqs_event(("msg-1", _canonical_body())), lambda_context)

        put_calls = [
            call
            for call in worker_http_ok._http.request.call_args_list
            if call.args[0] == "PUT"
        ]
        assert len(put_calls) == 1
        method, url = put_calls[0].args[:2]
        # Add Tags (NO pisa los tags existentes), sobre el ticket correcto.
        assert url == "https://cxctest.zendesk.com/api/v2/tickets/12345/tags"
        body = json.loads(put_calls[0].kwargs["body"].decode("utf-8"))
        assert body == {"tags": ["confirmacion_enviada"]}

    def test_uses_basic_auth_with_email_token_convention(self, worker_http_ok, lambda_context):
        worker_http_ok.handler(make_sqs_event(("msg-1", _canonical_body())), lambda_context)

        put_calls = [
            call
            for call in worker_http_ok._http.request.call_args_list
            if call.args[0] == "PUT"
        ]
        authorization = put_calls[0].kwargs["headers"]["Authorization"]
        assert authorization.startswith("Basic ")
        decoded = base64.b64decode(authorization.removeprefix("Basic ")).decode("utf-8")
        assert decoded == "integraciones@cxctest.com/token:test-zendesk-token"

    def test_zendesk_failure_marks_message_for_retry(self, worker, lambda_context):
        def dispatch(method, url, **kwargs):
            if method == "GET":
                return FakeHttpResponse(
                    200,
                    {
                        "id": "ORD-001",
                        "customer_email": "cliente@mail.com",
                        "status": "delivered",
                        "amount": 1500.00,
                        "closed_at": 1720000000,
                    },
                )
            return FakeHttpResponse(500, {"error": "zendesk caido"})

        worker._http.request.side_effect = dispatch

        result = worker.handler(make_sqs_event(("msg-1", _canonical_body())), lambda_context)

        assert result == {"batchItemFailures": [{"itemIdentifier": "msg-1"}]}


class TestEmailBuilder:
    def test_includes_csat_link_when_qualtrics_url_defined(self, worker):
        subject, body = worker.build_email(
            "ORD-001", "shipped", 150000, survey_url="https://qualtrics.example/csat"
        )

        assert "https://qualtrics.example/csat" in body
        assert "enviada" in body
        assert "ORD-001" in subject

    def test_omits_csat_link_when_not_defined(self, worker):
        _, body = worker.build_email("ORD-001", "delivered", 150000, survey_url="")

        assert "qualtrics" not in body.lower()

    def test_unknown_status_uses_fallback_text(self, worker):
        _, body = worker.build_email("ORD-001", "unknown", 150000, survey_url="")

        assert "en revision" in body
