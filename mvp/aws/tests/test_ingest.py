"""Tests del IngestFunction: firma HMAC, anti-replay, validacion y encolado. Sin red."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from conftest import (
    CANONICAL_PAYLOAD,
    TEST_SECRET,
    FakeLambdaContext,
    make_webhook_event,
    sign_payload,
)


def _body() -> str:
    return json.dumps(CANONICAL_PAYLOAD)


class TestSignature:
    def test_valid_signature_returns_202_and_queues(self, ingest):
        event = make_webhook_event(_body())

        response = ingest.handler(event, FakeLambdaContext())

        assert response["statusCode"] == 202
        assert json.loads(response["body"]) == {"queued": True}
        ingest._sqs_client.send_message.assert_called_once()
        kwargs = ingest._sqs_client.send_message.call_args.kwargs
        assert kwargs["MessageBody"] == _body()
        attributes = kwargs["MessageAttributes"]
        assert attributes["ticket_id"]["StringValue"] == "12345"
        assert attributes["order_id"]["StringValue"] == "ORD-001"

    def test_invalid_signature_returns_401_and_does_not_queue(self, ingest):
        event = make_webhook_event(_body(), signature="Zm9yamFkYS1maXJtYS1pbnZhbGlkYQ==")

        response = ingest.handler(event, FakeLambdaContext())

        assert response["statusCode"] == 401
        ingest._sqs_client.send_message.assert_not_called()

    def test_tampered_body_invalidates_signature(self, ingest):
        # Firma calculada sobre un body distinto al que llega (manipulacion).
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        tampered = json.dumps({**CANONICAL_PAYLOAD, "order_id": "ORD-999"})
        event = make_webhook_event(
            tampered, timestamp=timestamp, signature=sign_payload(timestamp, _body())
        )

        response = ingest.handler(event, FakeLambdaContext())

        assert response["statusCode"] == 401
        ingest._sqs_client.send_message.assert_not_called()

    def test_base64_encoded_body_is_verified_against_raw_bytes(self, ingest):
        # API Gateway puede entregar el body en base64: la firma se calcula
        # sobre los bytes crudos, no sobre el base64.
        event = make_webhook_event(_body(), base64_encode=True)

        response = ingest.handler(event, FakeLambdaContext())

        assert response["statusCode"] == 202
        assert ingest._sqs_client.send_message.call_args.kwargs["MessageBody"] == _body()

    def test_event_file_has_valid_signature(self, ingest):
        # El evento de ejemplo (sam local invoke) trae una firma valida para
        # su timestamp embebido (el anti-replay exige regenerarlo: README).
        event_path = Path(__file__).resolve().parents[1] / "events" / "zendesk_solved.json"
        event = json.loads(event_path.read_text(encoding="utf-8"))
        headers = event["headers"]

        assert ingest.verify_signature(
            TEST_SECRET,
            headers["x-zendesk-webhook-signature-timestamp"],
            ingest.extract_raw_body(event),
            headers["x-zendesk-webhook-signature"],
        )


class TestReplay:
    def test_stale_timestamp_rejected_with_valid_signature(self, ingest):
        stale = (datetime.now(timezone.utc) - timedelta(seconds=600)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        event = make_webhook_event(_body(), timestamp=stale)  # firma valida para ese ts

        response = ingest.handler(event, FakeLambdaContext())

        assert response["statusCode"] == 401
        assert "timestamp" in json.loads(response["body"])["error"]
        ingest._sqs_client.send_message.assert_not_called()

    def test_future_timestamp_rejected(self, ingest):
        future = (datetime.now(timezone.utc) + timedelta(seconds=600)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        event = make_webhook_event(_body(), timestamp=future)

        response = ingest.handler(event, FakeLambdaContext())

        assert response["statusCode"] == 401
        ingest._sqs_client.send_message.assert_not_called()

    def test_unparseable_timestamp_rejected(self, ingest):
        event = make_webhook_event(_body(), timestamp="no-es-una-fecha")

        response = ingest.handler(event, FakeLambdaContext())

        assert response["statusCode"] == 401
        ingest._sqs_client.send_message.assert_not_called()


class TestPayloadValidation:
    def test_body_not_json_returns_400(self, ingest):
        event = make_webhook_event("esto no es json {{{")

        response = ingest.handler(event, FakeLambdaContext())

        assert response["statusCode"] == 400
        ingest._sqs_client.send_message.assert_not_called()

    def test_missing_required_keys_returns_400(self, ingest):
        incomplete = json.dumps({"ticket_id": "12345", "status": "solved"})
        event = make_webhook_event(incomplete)

        response = ingest.handler(event, FakeLambdaContext())

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert sorted(body["missing"]) == ["customer_email", "order_id"]
        ingest._sqs_client.send_message.assert_not_called()

    def test_json_array_returns_400(self, ingest):
        event = make_webhook_event(json.dumps([1, 2, 3]))

        response = ingest.handler(event, FakeLambdaContext())

        assert response["statusCode"] == 400
        ingest._sqs_client.send_message.assert_not_called()
