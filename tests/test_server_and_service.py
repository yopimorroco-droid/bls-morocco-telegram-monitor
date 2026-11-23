"""Integration tests for FastAPI webhook server and MonitorService."""

from __future__ import annotations

import httpx
import pytest

from bls_monitor.config import Settings
from bls_monitor.models import MoroccoCenter
from bls_monitor.monitor import MonitorService
from bls_monitor.server import create_app
from bls_monitor.state import StateStore
from bls_monitor.telegram_client import TelegramNotifier


@pytest.mark.asyncio
async def test_webhook_auth_ingestion_dedup_and_status() -> None:
    settings = Settings(
        telegram_bot_token="dry-run",
        telegram_chat_id="-1004293946837",
        dry_run=True,
        enabled_centers=frozenset({MoroccoCenter.CASABLANCA, MoroccoCenter.RABAT}),
        cooldown_seconds=300,
        webhook_secret="super-secret-123",
    )
    state = StateStore(":memory:")
    notifier = TelegramNotifier(settings)
    service = MonitorService(settings, state, notifier, checker=None)
    app = create_app(settings, service=service, enable_background_poller=False)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Root, publish UI & health checks are public
        root = await client.get("/")
        assert root.status_code == 200
        assert root.json()["status"] == "ok"

        publish_ui = await client.get("/publish")
        assert publish_ui.status_code == 200
        assert "BLS Morocco" in publish_ui.text

        health = await client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        # 2. Missing secret -> 401
        unauth = await client.post(
            "/webhook/availability",
            json={"center": "Casablanca", "available": True, "available_dates": ["2026-12-05"]},
        )
        assert unauth.status_code == 401

        # 3. Valid X-Webhook-Secret -> notifies once
        headers = {"X-Webhook-Secret": "super-secret-123"}
        first = await client.post(
            "/webhook/availability",
            headers=headers,
            json={
                "center": "Casablanca",
                "visa_type": "Schengen",
                "visa_subtype": "Tourism",
                "category": "Normal",
                "available": True,
                "available_dates": ["2026-12-05"],
                "slot_count": 3,
            },
        )
        assert first.status_code == 200
        body1 = first.json()
        assert body1["processed"] == 1
        assert body1["notified"] == 1
        assert body1["results"][0]["kind"] == "slots_opened"

        # 4. Duplicate push within cooldown -> suppressed
        second = await client.post(
            "/webhook/availability",
            headers={"Authorization": "Bearer super-secret-123"},
            json={
                "center": "Casablanca",
                "visa_type": "Schengen",
                "visa_subtype": "Tourism",
                "category": "Normal",
                "available": True,
                "available_dates": ["2026-12-05"],
                "slot_count": 3,
            },
        )
        assert second.status_code == 200
        body2 = second.json()
        assert body2["notified"] == 0
        assert body2["results"][0]["reason"] == "within_cooldown_no_new_dates"

        # 5. Batch with one filtered center (Agadir) and one new center (Rabat)
        batch = await client.post(
            "/webhook/availability",
            headers=headers,
            json={
                "items": [
                    {"center": "Agadir", "available": True, "available_dates": ["2026-12-09"]},
                    {"center": "Rabat", "available": True, "available_dates": ["2026-12-10"]},
                ]
            },
        )
        assert batch.status_code == 200
        batch_body = batch.json()
        assert batch_body["processed"] == 2
        assert batch_body["notified"] == 1
        assert batch_body["results"][0]["filtered"] is True
        assert batch_body["results"][1]["notified"] is True

        # 6. Operational notice & test endpoint
        notice_resp = await client.post(
            "/webhook/notice",
            headers=headers,
            json={
                "title": "CAPTCHA Verification Needed",
                "message": "Please solve CAPTCHA in browser.",
                "center": "Casablanca",
            },
        )
        assert notice_resp.status_code == 200
        assert notice_resp.json()["ok"] is True

        test_resp = await client.post("/webhook/test?center=Tetouan", headers=headers)
        assert test_resp.status_code == 200
        assert "Tetouan" in test_resp.json()["preview"]

        # 7. Status endpoint shows recorded streams and alert history
        status_resp = await client.get("/status")
        assert status_resp.status_code == 200
        status_data = status_resp.json()
        assert len(status_data["streams"]) == 2
        assert len(status_data["recent_alerts"]) == 2

    await service.aclose()


@pytest.mark.asyncio
async def test_vercel_entrypoint_serves_health(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setenv("STATE_DB_PATH", str(tmp_path / "vercel_state.db"))

    import importlib
    import api.index as vercel_entry

    vercel_entry = importlib.reload(vercel_entry)
    transport = httpx.ASGITransport(app=vercel_entry.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        resp = await client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"
    await vercel_entry.app.state.monitor.aclose()
