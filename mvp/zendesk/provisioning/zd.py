"""Mini-cliente HTTP para la API de Zendesk.

Encapsula lo mínimo necesario para los scripts de provisioning:

- Basic auth con username "{ZENDESK_EMAIL}/token" y ZENDESK_API_TOKEN
  como password (esquema oficial de Zendesk para API tokens).
- Base URL https://{ZENDESK_SUBDOMAIN}.zendesk.com.
- Timeout de 10 segundos en TODAS las llamadas (nunca llamadas sin timeout).
- Manejo de 429: honra el header Retry-After con clamp a 60 segundos y
  reintenta un número acotado de veces.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any

import requests

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_RETRY_AFTER_SECONDS = 60.0
DEFAULT_MAX_RETRIES = 3


class ZendeskAPIError(RuntimeError):
    """Error de la API de Zendesk (status >= 400 tras agotar reintentos)."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(f"Zendesk API respondio {status_code}: {message}")
        self.status_code = status_code
        self.message = message


class ZendeskClient:
    """Cliente minimo de la API REST de Zendesk."""

    def __init__(
        self,
        subdomain: str | None = None,
        email: str | None = None,
        api_token: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        session: requests.Session | None = None,
    ) -> None:
        self.subdomain = subdomain or _require_env("ZENDESK_SUBDOMAIN")
        self.email = email or _require_env("ZENDESK_EMAIL")
        self.api_token = api_token or _require_env("ZENDESK_API_TOKEN")
        self.timeout = timeout
        self.max_retries = max_retries
        self.base_url = f"https://{self.subdomain}.zendesk.com"

        self.session = session or requests.Session()
        # Auth de Zendesk con API token: username "email/token", password el token.
        self.session.auth = (f"{self.email}/token", self.api_token)
        self.session.headers.update({"Accept": "application/json"})

    # ------------------------------------------------------------------
    # Nucleo de requests con reintentos ante 429
    # ------------------------------------------------------------------
    def request(
        self,
        method: str,
        path: str,
        json: Any | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Ejecuta una llamada y devuelve el JSON parseado ({} si no hay body).

        Ante 429 espera Retry-After (clamp a 60s) y reintenta hasta
        ``max_retries`` veces. Ante cualquier otro >= 400 lanza
        ZendeskAPIError de inmediato (los scripts deciden si es esperable,
        por ejemplo un 404 al pedir el signing secret).
        """
        url = self.base_url + path
        response: requests.Response | None = None

        for attempt in range(self.max_retries + 1):
            response = self.session.request(
                method,
                url,
                json=json,
                params=params,
                timeout=self.timeout,
            )

            if response.status_code != 429:
                break

            wait = _retry_after_seconds(response)
            logger.warning(
                "429 de Zendesk en %s %s; esperando %.0fs (intento %d/%d)",
                method,
                path,
                wait,
                attempt + 1,
                self.max_retries,
            )
            if attempt < self.max_retries:
                time.sleep(wait)

        assert response is not None  # max_retries >= 0 garantiza al menos 1 llamada

        if response.status_code >= 400:
            raise ZendeskAPIError(response.status_code, response.text)

        if not response.content:
            return {}
        return response.json()

    # ------------------------------------------------------------------
    # Atajos por verbo
    # ------------------------------------------------------------------
    def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.request("GET", path, params=params)

    def post(self, path: str, json: Any) -> dict[str, Any]:
        return self.request("POST", path, json=json)

    def put(self, path: str, json: Any) -> dict[str, Any]:
        return self.request("PUT", path, json=json)

    def patch(self, path: str, json: Any) -> dict[str, Any]:
        return self.request("PATCH", path, json=json)


def _retry_after_seconds(response: requests.Response) -> float:
    """Lee Retry-After (segundos) con default razonable y clamp a 60s."""
    raw = response.headers.get("Retry-After", "")
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        seconds = 10.0
    return max(1.0, min(seconds, MAX_RETRY_AFTER_SECONDS))


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(
            f"Falta la variable de entorno {name}. "
            "Requeridas: ZENDESK_SUBDOMAIN, ZENDESK_EMAIL, ZENDESK_API_TOKEN."
        )
    return value
