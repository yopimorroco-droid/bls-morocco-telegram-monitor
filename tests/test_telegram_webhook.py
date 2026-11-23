"""Tests for forwarded BLS message reformatting and /webhook/telegram endpoint."""

from __future__ import annotations

import json

import httpx
import pytest

from bls_monitor.config import Settings
from bls_monitor.models import MoroccoCenter
from bls_monitor.monitor import MonitorService
from bls_monitor.reformatter import format_redesigned_channel_post, parse_bls_message
from bls_monitor.server import create_app
from bls_monitor.state import StateStore
from bls_monitor.telegram_client import TelegramNotifier


def test_parse_and_redesign_strips_third_party_promos() -> None:
    raw = (
        "🚨 RDV Disponible à Casa et Tanger !\n"
        "Visa Schengen Tourisme — Prime Time\n"
        "Dates: 2026-12-05, 06/12/2026\n"
        "Rejoignez @other_channel https://t.me/other_channel"
    )
    parsed = parse_bls_message(raw)
    assert parsed.centers == [MoroccoCenter.CASABLANCA, MoroccoCenter.TANGIER]
    assert parsed.visa_type == "Schengen"
    assert parsed.visa_subtype == "Tourisme"
    assert parsed.category == "Prime Time"
    assert parsed.dates == ["2026-12-05", "06/12/2026"]
    assert parsed.is_closed is False
    assert "@other_channel" not in parsed.cleaned_text
    assert "t.me/other_channel" not in parsed.cleaned_text

    html_text, markup = format_redesigned_channel_post(
        raw,
        channel_title="Alert Rendez-vous BLS Maroc",
        channel_handle="@blsmaroc2026",
        booking_url="https://morocco.blsinternational.com/",
    )
    assert "Alert Rendez-vous BLS Maroc" in html_text
    assert "RENDEZ-VOUS DISPONIBLES" in html_text
    assert "Casablanca, Tangier" in html_text
    assert "@blsmaroc2026" in html_text
    assert "@other_channel" not in html_text
    assert markup is not None
    assert markup["inline_keyboard"][0][0]["url"] == "https://morocco.blsinternational.com/"


def test_parse_closed_arabic_and_french() -> None:
    parsed = parse_bls_message("الرباط — Aucun rendez-vous disponible (fermé)")
    assert parsed.centers == [MoroccoCenter.RABAT]
    assert parsed.is_closed is True


@pytest.mark.asyncio
async def test_telegram_webhook_security_forwards_and_source_channel() -> None:
    sent_messages: list[dict] = []

    def tg_handler(request: httpx.Request) -> httpx.Response:
        sent_messages.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(sent_messages)}})

    settings = Settings(
        telegram_bot_token="12345:TEST",
        telegram_chat_id="-1004397672785",
        telegram_admin_chat_id="555000111",
        allowed_forwarder_ids=frozenset({"555000111"}),
        source_channel_ids=frozenset({"-100999888777"}),
        telegram_webhook_secret="tg_secret_ok",
        channel_title="Alert Rendez-vous BLS Maroc",
        channel_handle="@blsmaroc2026",
        dry_run=False,
    )
    state = StateStore(":memory:")

    async with httpx.AsyncClient(transport=httpx.MockTransport(tg_handler)) as tg_client:
        notifier = TelegramNotifier(settings, http_client=tg_client)
        service = MonitorService(settings, state, notifier)
        app = create_app(settings, service=service, enable_background_poller=False)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            # 1. Invalid secret token -> 401
            bad_secret = await client.post(
                "/webhook/telegram",
                headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
                json={"update_id": 1},
            )
            assert bad_secret.status_code == 401

            headers = {"X-Telegram-Bot-Api-Secret-Token": "tg_secret_ok"}

            # 2. /id command replies privately and does NOT post to channel
            cmd_resp = await client.post(
                "/webhook/telegram",
                headers=headers,
                json={
                    "update_id": 2,
                    "message": {
                        "chat": {"id": 555000111, "type": "private"},
                        "from": {"id": 555000111},
                        "text": "/id",
                    },
                },
            )
            assert cmd_resp.status_code == 200
            assert cmd_resp.json()["action"] == "replied_command"
            assert len(sent_messages) == 1
            assert sent_messages[0]["chat_id"] == "555000111"
            assert "555000111" in sent_messages[0]["text"]

            # 3. Unauthorized random user -> ignored, nothing sent
            stranger = await client.post(
                "/webhook/telegram",
                headers=headers,
                json={
                    "update_id": 3,
                    "message": {
                        "chat": {"id": 99999999, "type": "private"},
                        "from": {"id": 99999999},
                        "text": "Spam Casablanca",
                    },
                },
            )
            assert stranger.status_code == 200
            assert stranger.json()["action"] == "ignored_unauthorized_sender"
            assert len(sent_messages) == 1

            # 4. Authorized admin forwards an alert -> posts redesigned alert to channel + confirms privately
            fwd = await client.post(
                "/webhook/telegram",
                headers=headers,
                json={
                    "update_id": 4,
                    "message": {
                        "chat": {"id": 555000111, "type": "private"},
                        "from": {"id": 555000111},
                        "text": "Rabat Normal Schengen disponible 2026-12-10 @oldpromo",
                    },
                },
            )
            assert fwd.status_code == 200
            assert fwd.json()["action"] == "published_forward"
            assert len(sent_messages) == 3
            channel_msg = sent_messages[1]
            confirm_msg = sent_messages[2]
            assert channel_msg["chat_id"] == "-1004397672785"
            assert "Rabat" in channel_msg["text"]
            assert "@blsmaroc2026" in channel_msg["text"]
            assert "@oldpromo" not in channel_msg["text"]
            assert confirm_msg["chat_id"] == "555000111"

            # 5. Self channel post -> ignored to prevent infinite loop
            self_post = await client.post(
                "/webhook/telegram",
                headers=headers,
                json={
                    "update_id": 5,
                    "channel_post": {
                        "chat": {"id": -1004397672785, "username": "blsmaroc2026"},
                        "text": "Own channel post",
                    },
                },
            )
            assert self_post.json()["action"] == "ignored_self_channel"
            assert len(sent_messages) == 3

            # 6. Authorized source channel post -> auto-reposted with custom branding
            src_post = await client.post(
                "/webhook/telegram",
                headers=headers,
                json={
                    "update_id": 6,
                    "channel_post": {
                        "chat": {"id": -100999888777, "title": "Partner Source"},
                        "text": "Agadir Schengen Tourisme ouvert 2026-12-12",
                    },
                },
            )
            assert src_post.json()["action"] == "reposted_channel_post"
            assert len(sent_messages) == 4
            assert sent_messages[3]["chat_id"] == "-1004397672785"
            assert "Agadir" in sent_messages[3]["text"]
            assert "@blsmaroc2026" in sent_messages[3]["text"]

            # 7. Unauthorized source channel -> ignored
            unauth_src = await client.post(
                "/webhook/telegram",
                headers=headers,
                json={
                    "update_id": 7,
                    "channel_post": {
                        "chat": {"id": -100111222333, "title": "Unknown"},
                        "text": "Nador open",
                    },
                },
            )
            assert unauth_src.json()["action"] == "ignored_unauthorized_source_channel"
            assert len(sent_messages) == 4

    state.close()
