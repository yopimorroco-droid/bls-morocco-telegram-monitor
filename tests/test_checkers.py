"""Tests for pluggable availability checkers."""

from __future__ import annotations

import httpx
import pytest

from bls_monitor.checkers.http_json import HttpJsonChecker
from bls_monitor.checkers.mock import MockChecker
from bls_monitor.models import ALL_MOROCCO_CENTERS, MoroccoCenter


@pytest.mark.asyncio
async def test_mock_checker_rotates_all_six_centers() -> None:
    checker = MockChecker()
    opened_centers: list[MoroccoCenter] = []
    for _ in range(len(ALL_MOROCCO_CENTERS)):
        res = await checker.check()
        assert len(res.snapshots) == 6
        open_snaps = [s for s in res.snapshots if s.available]
        assert len(open_snaps) == 1
        opened_centers.append(open_snaps[0].center)
    assert set(opened_centers) == set(ALL_MOROCCO_CENTERS)


@pytest.mark.asyncio
async def test_http_json_checker_parses_authorized_feed() -> None:
    payload = {
        "items": [
            {
                "center": "Nador",
                "visa_type": "Schengen",
                "visa_subtype": "Tourism",
                "category": "Normal",
                "available": True,
                "available_dates": ["2026-12-12"],
                "slot_count": 2,
            },
            {
                "center": "Agadir",
                "available": False,
            },
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer secret-feed-token"
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        checker = HttpJsonChecker(
            "https://feed.example.internal/bls-slots.json",
            auth_header="Bearer secret-feed-token",
            http_client=client,
        )
        res = await checker.check()
        assert res.backoff_seconds is None
        assert res.notices == []
        assert len(res.snapshots) == 2
        assert res.snapshots[0].center is MoroccoCenter.NADOR
        assert res.snapshots[0].available is True
        assert res.snapshots[1].center is MoroccoCenter.AGADIR
        assert res.snapshots[1].available is False


@pytest.mark.asyncio
async def test_http_json_checker_backs_off_on_captcha_or_403() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="<html><body>Just a moment... Verify you are human (Turnstile)</body></html>",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        checker = HttpJsonChecker("https://gated.example.com/slots", http_client=client)
        res = await checker.check()
        assert res.snapshots == []
        assert len(res.notices) == 1
        assert res.notices[0].severity == "warning"
        assert res.backoff_seconds == 300
