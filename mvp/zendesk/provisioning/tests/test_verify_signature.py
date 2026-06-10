"""Tests de la firma HMAC de webhooks de Zendesk (sin red)."""

import base64
import hashlib
import hmac

from verify_signature import (
    ZENDESK_TEST_SIGNING_SECRET,
    compute_signature,
    is_valid_signature,
    main,
)

TIMESTAMP = "2026-06-09T12:00:00Z"
BODY = (
    '{"ticket_id":"123","customer_email":"cliente@mail.com",'
    '"order_id":"ORD-001","status":"solved","subject":"Donde esta mi pedido"}'
)


def _reference_signature(secret: str, timestamp: str, body: str) -> str:
    """Implementacion de referencia, independiente del modulo bajo prueba."""
    digest = hmac.new(
        secret.encode("utf-8"),
        (timestamp + body).encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


def test_compute_signature_matches_reference_formula():
    expected = _reference_signature(ZENDESK_TEST_SIGNING_SECRET, TIMESTAMP, BODY)
    assert compute_signature(ZENDESK_TEST_SIGNING_SECRET, TIMESTAMP, BODY) == expected


def test_valid_signature_with_documented_test_secret():
    signature = compute_signature(ZENDESK_TEST_SIGNING_SECRET, TIMESTAMP, BODY)
    assert is_valid_signature(ZENDESK_TEST_SIGNING_SECRET, signature, TIMESTAMP, BODY)


def test_invalid_signature_is_rejected():
    assert not is_valid_signature(
        ZENDESK_TEST_SIGNING_SECRET, "ZmlybWEtZmFsc2E=", TIMESTAMP, BODY
    )


def test_tampered_body_invalidates_signature():
    signature = compute_signature(ZENDESK_TEST_SIGNING_SECRET, TIMESTAMP, BODY)
    tampered = BODY.replace("ORD-001", "ORD-999")
    assert not is_valid_signature(
        ZENDESK_TEST_SIGNING_SECRET, signature, TIMESTAMP, tampered
    )


def test_tampered_timestamp_invalidates_signature():
    signature = compute_signature(ZENDESK_TEST_SIGNING_SECRET, TIMESTAMP, BODY)
    assert not is_valid_signature(
        ZENDESK_TEST_SIGNING_SECRET, signature, "2026-06-09T12:00:01Z", BODY
    )


def test_body_accepts_bytes_and_str_equivalently():
    as_str = compute_signature(ZENDESK_TEST_SIGNING_SECRET, TIMESTAMP, BODY)
    as_bytes = compute_signature(
        ZENDESK_TEST_SIGNING_SECRET, TIMESTAMP, BODY.encode("utf-8")
    )
    assert as_str == as_bytes


def test_cli_verifies_valid_signature(capsys):
    signature = compute_signature(ZENDESK_TEST_SIGNING_SECRET, TIMESTAMP, BODY)
    exit_code = main(
        ["--timestamp", TIMESTAMP, "--body", BODY, "--signature", signature]
    )
    assert exit_code == 0
    assert "VALIDA" in capsys.readouterr().out


def test_cli_rejects_invalid_signature(capsys):
    exit_code = main(
        ["--timestamp", TIMESTAMP, "--body", BODY, "--signature", "bm9wZQ=="]
    )
    assert exit_code == 1
    assert "INVALIDA" in capsys.readouterr().err
