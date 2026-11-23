"""Authorized HTTP JSON feed checker with anti-bot/challenge detection backoff."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from bls_monitor.checkers.base import BaseChecker, CheckerResult
from bls_monitor.models import AvailabilitySnapshot, OperationalNotice

logger = logging.getLogger(__name__)

_CHALLENGE_MARKERS = (
    "captcha",
    "recaptcha",
    "hcaptcha",
    "turnstile",
    "just a moment",
    "cf-browser-verification",
    "verify you are human",
    "access denied",
)


class HttpJsonChecker(BaseChecker):
    """Polls an authorized JSON endpoint that emits BLS Morocco availability items.

    If the target responds with HTTP 403/429/503 or a CAPTCHA/anti-bot page, this checker
    does NOT attempt to bypass it—it emits an OperationalNotice and requests a backoff.
    """

    name = "http_json"

    def __init__(
        self,
        url: str,
        *,
        auth_header: str | None = None,
        timeout_seconds: int = 15,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if not url:
            raise ValueError("HTTP_JSON_URL must be set when using HttpJsonChecker")
        self._url = url
        self._auth_header = auth_header
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=float(timeout_seconds))

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def check(self) -> CheckerResult:
        headers = {
            "Accept": "application/json",
            "User-Agent": "bls-morocco-telegram-monitor/0.1",
        }
        if self._auth_header:
            headers["Authorization"] = self._auth_header

        try:
            response = await self._client.get(self._url, headers=headers)
        except httpx.HTTPError as exc:
            logger.warning("HttpJsonChecker request error: %s", exc)
            return CheckerResult(
                notices=[
                    OperationalNotice(
                        title="Feed Connection Error",
                        message=f"Could not reach configured JSON feed: {exc}",
                        severity="warning",
                        source=self.name,
                    )
                ],
                backoff_seconds=120,
            )

        body_preview = response.text[:4000].lower()
        content_type = (response.headers.get("content-type") or "").lower()
        looks_gated = (
            response.status_code in {401, 403, 429, 503}
            or ("text/html" in content_type and any(m in body_preview for m in _CHALLENGE_MARKERS))
        )

        if looks_gated:
            logger.warning(
                "HttpJsonChecker detected gated/challenge response (HTTP %s); backing off.",
                response.status_code,
            )
            return CheckerResult(
                notices=[
                    OperationalNotice(
                        title="Manual Action Needed / Access Gated",
                        message=(
                            f"Configured endpoint returned HTTP {response.status_code} or a verification "
                            "challenge. Automated polling has backed off—please check credentials or "
                            "update availability manually."
                        ),
                        severity="warning",
                        source=self.name,
                    )
                ],
                backoff_seconds=300,
            )

        if response.status_code >= 400:
            return CheckerResult(
                notices=[
                    OperationalNotice(
                        title="Feed HTTP Error",
                        message=f"Configured JSON feed returned HTTP {response.status_code}.",
                        severity="error",
                        source=self.name,
                    )
                ],
                backoff_seconds=120,
            )

        try:
            payload = response.json()
        except ValueError:
            return CheckerResult(
                notices=[
                    OperationalNotice(
                        title="Invalid JSON Feed Response",
                        message="Configured endpoint did not return valid JSON.",
                        severity="error",
                        source=self.name,
                    )
                ],
                backoff_seconds=120,
            )

        raw_items = self._extract_items(payload)
        snapshots: list[AvailabilitySnapshot] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            item_with_source = {"source": self.name, **item}
            snapshots.append(AvailabilitySnapshot.model_validate(item_with_source))

        return CheckerResult(snapshots=snapshots)

    @staticmethod
    def _extract_items(payload: Any) -> list[Any]:
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            for key in ("items", "snapshots", "centers", "results", "data"):
                value = payload.get(key)
                if isinstance(value, list):
                    return value
            if "center" in payload:
                return [payload]
        raise ValueError("JSON feed must be a list of slot objects or an object containing 'items'")
