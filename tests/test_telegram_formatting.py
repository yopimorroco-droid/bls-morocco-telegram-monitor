"""Tests for Telegram HTML formatting, escaping, and API delivery."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from bls_monitor.config import Settings
from bls_monitor.models import AlertDecision, AlertKind, AvailabilitySnapshot, OperationalNotice
from bls_monitor.telegram_client import (
    TelegramNotifier,
    format_availability_message,
    format_notice_message,
)


def test_format_availability_message_escapes_html_and_marks_new_dates() -> None:
    snap = AvailabilitySnapshot(
        center="Rabat",
        visa_type="Schengen",
        visa_subtype="Tourism <VIP & Fast>",
        category="Prime Time",
        available=True,
        available_dates=[f"2026-12-{day:02d}" for day in range(1, 18)],
        slot_count=17,
        note="Check <passport> & ID",
        checked_at=datetime(2026, 11, 23, 12, 0, 0, tzinfo=timezone.utc),
    )
    decision = AlertDecision(
        should_notify=True,
        reason="new_dates_added",
        kind=AlertKind.NEW_DATES_ADDED,
        new_dates=["2026-12-02"],
        snapshot=snap,
    )

    text, markup = format_availability_message(
        decision, default_booking_url="https://morocco.blsinternational.com/"
    )

    assert "NEW DATES ADDED" in text
    assert "Tourism &lt;VIP &amp; Fast&gt;" in text
    assert "Check &lt;passport&gt; &amp; ID" in text
    assert "<code>2026-12-02</code> ✨ (new)" in text
    assert "...and 2 more date(s)" in text
    assert markup is not None
    assert markup["inline_keyboard"][0][0]["url"] == "https://morocco.blsinternational.com/"


def test_format_notice_message() -> None:
    notice = OperationalNotice(
        title="CAPTCHA Prompted",
        message="Please re-verify <session> manually.",
        center="Tangier",
        severity="warning",
        source="browser_helper",
    )
    text = format_notice_message(notice)
    assert "CAPTCHA Prompted" in text
    assert "Tangier" in text
    assert "&lt;session&gt;" in text


@pytest.mark.asyncio
async def test_telegram_notifier_sends_payload_and_retries_429() -> None:
    captured_requests: list[dict] = []
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        captured_requests.append(json.loads(request.content.decode("utf-8")))
        if call_count == 1:
            return httpx.Response(
                429,
                json={"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": 0}},
            )
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 98765}})

    settings = Settings(
        telegram_bot_token="123456:TESTTOKEN",
        telegram_chat_id="-1004293946837",
        telegram_thread_id=42,
        telegram_admin_chat_id="999999",
        dry_run=False,
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        notifier = TelegramNotifier(settings, http_client=client)
        snap = AvailabilitySnapshot(
            center="Casablanca",
            available=True,
            available_dates=["2026-12-05"],
        )
        decision = AlertDecision(
            should_notify=True,
            reason="slots_newly_opened",
            kind=AlertKind.SLOTS_OPENED,
            new_dates=["2026-12-05"],
            snapshot=snap,
        )
        res = await notifier.send_availability_alert(decision)
        assert res.ok is True
        assert res.message_id == "98765"
        assert res.dry_run is False
        assert call_count == 2
        assert captured_requests[0]["chat_id"] == "-1004293946837"
        assert captured_requests[0]["message_thread_id"] == 42
        assert captured_requests[0]["parse_mode"] == "HTML"

        # Notice should go to admin chat without channel thread_id
        notice_res = await notifier.send_notice(
            OperationalNotice(title="Session Expired", message="Re-login needed")
        )
        assert notice_res.chat_id == "999999"
        assert captured_requests[-1]["chat_id"] == "999999"
        assert "message_thread_id" not in captured_requests[-1]
