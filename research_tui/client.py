"""HTTP-klient mot Research-tjänsterna och Elasticsearch (skrivskyddad, med enkel cache)."""
from __future__ import annotations

import json
import time
from typing import Any

import httpx

from .config import Config

CACHE_TTL = 120  # sekunder
READ_TIMEOUT = 60  # sekunder; tunga sökningar (t.ex. historik i Elasticsearch) kan ta tid
TIMEOUT = httpx.Timeout(30, read=READ_TIMEOUT)  # anslutning, skrivning och pool: 30 s


class ApiError(Exception):
    """Fel från API:t, med ett meddelande som går att visa för användaren."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status  # HTTP-status när tjänsten svarade, annars None


class ResearchClient:
    def __init__(self, config: Config, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.config = config
        # Inloggningen skickas bara till den tjänst den är inställd för.
        self._auth = {
            name: httpx.BasicAuth(s.user, s.password) if s.has_auth else None
            for name, s in config.services.items()
        }
        self._http = httpx.AsyncClient(timeout=TIMEOUT, transport=transport)
        self._cache: dict[tuple, tuple[float, Any]] = {}

    @property
    def has_auth(self) -> bool:
        return self.config.has_auth

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get(self, service: str, path: str, **params: Any) -> Any:
        """GET mot en tjänst. Tomma parametrar utelämnas. Svar cachas en stund."""
        clean = {k: v for k, v in params.items() if v is not None and v != ""}
        key = (service, path, tuple(sorted((k, str(v)) for k, v in clean.items())))
        return await self._cached(key, service, path, "GET", params=clean)

    async def search(self, index: str, body: dict) -> dict:
        """Sökning i Elasticsearch (tjänsten logs). Enda POST-anropet i programmet: _search läser bara."""
        path = f"/{index}/_search"
        key = ("logs", path, json.dumps(body, sort_keys=True))
        return await self._cached(key, "logs", path, "POST", json=body, params={"ignore_unavailable": "true"})

    async def _cached(self, key: tuple, service: str, path: str, method: str, **kwargs: Any) -> Any:
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_TTL:
            return hit[1]

        if service not in self.config.services:
            raise ApiError(f"Tjänsten {service} är inte inställd i inställningsfilen.")
        url = f"{self.config.services[service].url}{path}"
        try:
            resp = await self._http.request(method, url, auth=self._auth[service], **kwargs)
        except httpx.ReadTimeout as exc:
            raise ApiError(f"{service}{path} svarade inte inom {READ_TIMEOUT} s") from exc
        except httpx.HTTPError as exc:
            raise ApiError(f"Kunde inte nå {service}: {exc.__class__.__name__}") from exc

        if resp.status_code in (401, 403):
            hint = (
                "Fel användarnamn/lösenord."
                if self._auth[service]
                else "Lägg in user och password i inställningsfilen."
            )
            raise ApiError(f"{service}{path} kräver inloggning (HTTP {resp.status_code}). {hint}", resp.status_code)
        if resp.status_code == 404:
            raise ApiError(f"Hittades inte: {service}{path}", 404)
        if resp.status_code >= 400:
            raise ApiError(f"{service}{path} svarade HTTP {resp.status_code}{_es_reason(resp)}", resp.status_code)
        try:
            data = resp.json()
        except ValueError as exc:
            raise ApiError(f"{service}{path} gav inte JSON") from exc

        self._cache[key] = (time.monotonic(), data)
        return data


def _es_reason(resp: httpx.Response) -> str:
    """Elasticsearch förklarar fel i error.root_cause[0].reason; andra tjänster ger inget."""
    try:
        err = resp.json().get("error")
        reason = err.get("root_cause", [{}])[0].get("reason") or err.get("reason")
    except (ValueError, AttributeError, IndexError):
        return ""
    return f": {reason}" if reason else ""
