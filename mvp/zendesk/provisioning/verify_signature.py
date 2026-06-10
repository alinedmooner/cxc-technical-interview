"""Verificacion de la firma de webhooks de Zendesk (HMAC-SHA256).

Formula oficial de Zendesk:

    signature = base64( HMAC-SHA256( key=signing_secret,
                                     msg=timestamp + raw_body ) )

Donde:
- ``signing_secret`` es el secret del webhook tal cual lo entrega Zendesk
  (se usa como string, SIN decodificar base64).
- ``timestamp`` llega en el header ``X-Zendesk-Webhook-Signature-Timestamp``.
- ``raw_body`` es el cuerpo crudo del request, byte a byte (no re-serializar
  el JSON: cualquier cambio de espacios u orden de claves rompe la firma).
- La firma llega en el header ``X-Zendesk-Webhook-Signature``.

Secret de prueba documentado por Zendesk (sirve para validar la
implementacion del endpoint con el boton "Test webhook"):

    dGhpc19zZWNyZXRfaXNfZm9yX3Rlc3Rpbmdfb25seQ==

Usable como modulo (``from verify_signature import is_valid_signature``)
o como CLI; ver ``python verify_signature.py --help``.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import sys

# Secret que Zendesk usa para los webhooks de prueba ("Test webhook").
ZENDESK_TEST_SIGNING_SECRET = "dGhpc19zZWNyZXRfaXNfZm9yX3Rlc3Rpbmdfb25seQ=="

SIGNATURE_HEADER = "X-Zendesk-Webhook-Signature"
TIMESTAMP_HEADER = "X-Zendesk-Webhook-Signature-Timestamp"


def compute_signature(secret: str, timestamp: str, body: bytes | str) -> str:
    """Calcula la firma esperada para un body crudo y su timestamp."""
    if isinstance(body, str):
        body = body.encode("utf-8")
    message = timestamp.encode("utf-8") + body
    digest = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def is_valid_signature(
    secret: str,
    signature: str,
    timestamp: str,
    body: bytes | str,
) -> bool:
    """Compara en tiempo constante la firma recibida contra la esperada."""
    expected = compute_signature(secret, timestamp, body)
    return hmac.compare_digest(expected.encode("utf-8"), signature.encode("utf-8"))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Calcula o verifica la firma HMAC-SHA256 de un webhook de Zendesk. "
            "Sin --signature imprime la firma esperada; con --signature "
            "verifica y sale con codigo 0 (valida) o 1 (invalida)."
        )
    )
    parser.add_argument(
        "--secret",
        default=ZENDESK_TEST_SIGNING_SECRET,
        help="Signing secret del webhook (default: secret de prueba de Zendesk).",
    )
    parser.add_argument(
        "--timestamp",
        required=True,
        help=f"Valor del header {TIMESTAMP_HEADER}.",
    )
    body_group = parser.add_mutually_exclusive_group(required=True)
    body_group.add_argument("--body", help="Body crudo del request como string.")
    body_group.add_argument(
        "--body-file",
        help="Archivo con el body crudo (se lee en binario; '-' para stdin).",
    )
    parser.add_argument(
        "--signature",
        help=f"Valor del header {SIGNATURE_HEADER} a verificar (opcional).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    if args.body_file:
        if args.body_file == "-":
            body: bytes | str = sys.stdin.buffer.read()
        else:
            with open(args.body_file, "rb") as handle:
                body = handle.read()
    else:
        body = args.body

    expected = compute_signature(args.secret, args.timestamp, body)

    if args.signature is None:
        print(expected)
        return 0

    if is_valid_signature(args.secret, args.signature, args.timestamp, body):
        print("VALIDA: la firma coincide.")
        return 0

    print("INVALIDA: la firma NO coincide.", file=sys.stderr)
    print(f"  esperada: {expected}", file=sys.stderr)
    print(f"  recibida: {args.signature}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
