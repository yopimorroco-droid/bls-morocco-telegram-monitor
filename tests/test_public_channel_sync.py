"""Tests for public Telegram channel (t.me/s/) parsing and automatic redesigned sync."""

from __future__ import annotations

import json

import httpx
import pytest

from bls_monitor.config import Settings
from bls_monitor.public_channel_sync import (
    normalize_public_channel,
    parse_public_channel_html,
    sync_public_channel,
)
from bls_monitor.state import StateStore
from bls_monitor.telegram_client import TelegramNotifier

SAMPLE_HTML_V1 = """
<html><body>
<div class="tgme_widget_message_wrap">
  <div class="tgme_widget_message text_not_supported_wrap" data-post="bls_source_ma/101">
    <div class="tgme_widget_message_bubble">
      <div class="tgme_widget_message_text" dir="auto">Old post Casablanca 2026-12-01</div>
      <a class="tgme_widget_message_date"><time datetime="2026-11-22T10:00:00+00:00"></time></a>
    </div>
  </div>
</div>
<div class="tgme_widget_message_wrap">
  <div class="tgme_widget_message text_not_supported_wrap" data-post="bls_source_ma/102">
    <div class="tgme_widget_message_bubble">
      <div class="tgme_widget_message_reply">
        <div class="tgme_widget_message_text">Quoted reply should be ignored</div>
      </div>
      <div class="tgme_widget_message_text" dir="auto">🚨 <b>Rabat</b> Schengen Tourisme ouvert!<br/>Dates: 2026-12-05, 2026-12-06<br/>@other_channel https://t.me/other_channel</div>
      <a class="tgme_widget_message_date"><time datetime="2026-11-23T04:00:00+00:00"></time></a>
    </div>
  </div>
</div>
</body></html>
"""

SAMPLE_HTML_V2 = SAMPLE_HTML_V1.replace(
    "</body>",
    """
<div class="tgme_widget_message_wrap">
  <div class="tgme_widget_message text_not_supported_wrap" data-post="bls_source_ma/103">
    <div class="tgme_widget_message_bubble">
      <div class="tgme_widget_message_text" dir="auto">Tanger Prime Time disponible 2026-12-08</div>
      <a class="tgme_widget_message_date"><time datetime="2026-11-23T04:05:00+00:00"></time></a>
    </div>
  </div>
</div>
<div class="tgme_widget_message_wrap">
  <div class="tgme_widget_message text_not_supported_wrap" data-post="bls_source_ma/104">
    <div class="tgme_widget_message_bubble">
      <div class="tgme_widget_message_text" dir="auto">Agadir Normal disponible 2026-12-09</div>
      <a class="tgme_widget_message_date"><time datetime="2026-11-23T04:10:00+00:00"></time></a>
    </div>
  </div>
</div>
</body>""",
)


def test_normalize_public_channel() -> None:
    assert normalize_public_channel("@bls_source_ma") == "bls_source_ma"
    assert normalize_public_channel("bls_source_ma") == "bls_source_ma"
    assert normalize_public_channel("https://t.me/bls_source_ma") == "bls_source_ma"
    assert normalize_public_channel("https://t.me/s/bls_source_ma/102") == "bls_source_ma"

    with pytest.raises(ValueError):
        normalize_public_channel("-1004293946837")
    with pytest.raises(ValueError):
        normalize_public_channel("https://t.me/+AbCdEfGhIjK")
    with pytest.raises(ValueError):
        normalize_public_channel("https://web.telegram.org/a/#-1004293946837")


def test_parse_public_channel_html_extracts_clean_posts() -> None:
    posts = parse_public_channel_html(SAMPLE_HTML_V1)
    assert len(posts) == 2
    assert posts[0].post_id == 101
    assert posts[1].post_id == 102
    assert "Quoted reply should be ignored" not in posts[1].text
    assert "Rabat Schengen Tourisme ouvert!" in posts[1].text
    assert "Dates: 2026-12-05, 2026-12-06" in posts[1].text
    assert posts[1].posted_at is not None


@pytest.mark.asyncio
async def test_sync_public_channel_deduplicates_and_redesigns() -> None:
    sent_messages: list[dict] = []
    current_html = SAMPLE_HTML_V1

    def preview_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://t.me/s/blsmaroc2026":
            return httpx.Response(200, text="<html><body></body></html>")
        assert str(request.url) == "https://t.me/s/bls_source_ma"
        return httpx.Response(200, text=current_html)

    def tg_handler(request: httpx.Request) -> httpx.Response:
        sent_messages.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(sent_messages)}})

    settings = Settings(
        telegram_bot_token="12345:TEST",
        telegram_chat_id="-1004397672785",
        source_public_channel="https://t.me/bls_source_ma",
        first_run_forward_latest=1,
        channel_title="Alert Rendez-vous BLS Maroc",
        channel_handle="@blsmaroc2026",
        dry_run=False,
    )
    state = StateStore(":memory:")

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(preview_handler)) as preview_client,
        httpx.AsyncClient(transport=httpx.MockTransport(tg_handler)) as tg_client,
    ):
        notifier = TelegramNotifier(settings, http_client=tg_client)

        # 1. First run: only forwards latest 1 post (post #102), NOT #101
        r1 = await sync_public_channel(settings, state, notifier, http_client=preview_client)
        assert r1.first_run is True
        assert r1.posts_found == 2
        assert r1.posts_forwarded == 1
        assert r1.last_post_id == 102
        assert len(sent_messages) == 1
        assert sent_messages[0]["chat_id"] == "-1004397672785"
        assert "Rabat" in sent_messages[0]["text"]
        assert "@blsmaroc2026" in sent_messages[0]["text"]
        assert "@other_channel" not in sent_messages[0]["text"]

        # 2. Re-run with same feed -> 0 forwarded
        r2 = await sync_public_channel(settings, state, notifier, http_client=preview_client)
        assert r2.first_run is False
        assert r2.posts_forwarded == 0
        assert len(sent_messages) == 1

        # 3. Two new posts appear (#103, #104) -> forwards both in chronological order
        current_html = SAMPLE_HTML_V2
        r3 = await sync_public_channel(settings, state, notifier, http_client=preview_client)
        assert r3.posts_forwarded == 2
        assert r3.last_post_id == 104
        assert len(sent_messages) == 3
        assert "Tangier" in sent_messages[1]["text"]
        assert "Agadir" in sent_messages[2]["text"]

        # 4. Self-loop protection refuses syncing own channel
        with pytest.raises(ValueError, match="infinite loop"):
            await sync_public_channel(
                settings,
                state,
                notifier,
                channel_override="@blsmaroc2026",
                http_client=preview_client,
            )

    state.close()


@pytest.mark.asyncio
async def test_sync_blocks_duplicate_text_and_survives_cache_loss() -> None:
    sent_messages: list[dict] = []

    duplicate_source_html = """
    <html><body>
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="bls_source_ma/201">
        <div class="tgme_widget_message_text">Casablanca Normal ouvert 2026-12-15 @promo1</div>
        <a class="tgme_widget_message_date"><time datetime="2026-11-23T05:00:00+00:00"></time></a>
      </div>
    </div>
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="bls_source_ma/202">
        <div class="tgme_widget_message_text">Casablanca Normal ouvert 2026-12-15 @promo2</div>
        <a class="tgme_widget_message_date"><time datetime="2026-11-23T05:00:05+00:00"></time></a>
      </div>
    </div>
    </body></html>
    """
    target_html = "<html><body></body></html>"

    def preview_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://t.me/s/blsmaroc2026":
            return httpx.Response(200, text=target_html)
        return httpx.Response(200, text=duplicate_source_html)

    def tg_handler(request: httpx.Request) -> httpx.Response:
        sent_messages.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(sent_messages)}})

    settings = Settings(
        telegram_bot_token="12345:TEST",
        telegram_chat_id="-1004397672785",
        source_public_channel="@bls_source_ma",
        first_run_forward_latest=2,
        public_sync_dedup_seconds=30,
        channel_title="Alert Rendez-vous BLS Maroc",
        channel_handle="@blsmaroc2026",
        dry_run=False,
    )
    state = StateStore(":memory:")

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(preview_handler)) as preview_client,
        httpx.AsyncClient(transport=httpx.MockTransport(tg_handler)) as tg_client,
    ):
        notifier = TelegramNotifier(settings, http_client=tg_client)

        # 1. Source posted exact same alert 5 seconds apart (#201 and #202) -> only 1 sent!
        res1 = await sync_public_channel(settings, state, notifier, http_client=preview_client)
        assert res1.posts_forwarded == 1
        assert res1.posts_skipped_duplicate == 1
        assert len(sent_messages) == 1

        # 2. Simulate total GitHub cache loss (fresh empty DB), while target already has post #201
        target_html = """
        <html><body>
        <div class="tgme_widget_message_wrap">
          <div class="tgme_widget_message" data-post="blsmaroc2026/10">
            <div class="tgme_widget_message_text">🚨 Alert Rendez-vous BLS Maroc 🚨<br/>Détails :<br/>Casablanca Normal ouvert 2026-12-15<br/>Heure : 2026-11-23 05:00:00 (Morocco)</div>
          </div>
        </div>
        </body></html>
        """
        fresh_state = StateStore(":memory:")
        res2 = await sync_public_channel(
            Settings(
                telegram_bot_token="12345:TEST",
                telegram_chat_id="-1004397672785",
                source_public_channel="@bls_source_ma",
                first_run_forward_latest=1,
                public_sync_dedup_seconds=30,
                channel_title="Alert Rendez-vous BLS Maroc",
                channel_handle="@blsmaroc2026",
                dry_run=False,
            ),
            fresh_state,
            notifier,
            http_client=preview_client,
        )
        # #202 has a slightly different second (05:00:05) -> fresh_state hadn't seen #201; check exact timestamp match on #201 directly:
        assert res2.posts_found == 2

        # Exact match check: target already has #201's exact text AND timestamp -> must skip #201
        duplicate_source_html = """
        <html><body>
        <div class="tgme_widget_message_wrap">
          <div class="tgme_widget_message" data-post="bls_source_ma/201">
            <div class="tgme_widget_message_text">Casablanca Normal ouvert 2026-12-15</div>
            <a class="tgme_widget_message_date"><time datetime="2026-11-23T05:00:00+00:00"></time></a>
          </div>
        </div>
        </body></html>
        """
        fresh_state2 = StateStore(":memory:")
        before_count = len(sent_messages)
        res3 = await sync_public_channel(settings, fresh_state2, notifier, http_client=preview_client)
        assert res3.posts_forwarded == 0
        assert res3.posts_skipped_duplicate == 1
        assert len(sent_messages) == before_count

        # 3. Brand-new opening 5 minutes later with the EXACT SAME text -> MUST forward!
        duplicate_source_html = """
        <html><body>
        <div class="tgme_widget_message_wrap">
          <div class="tgme_widget_message" data-post="bls_source_ma/201">
            <div class="tgme_widget_message_text">Casablanca Normal ouvert 2026-12-15</div>
            <a class="tgme_widget_message_date"><time datetime="2026-11-23T05:00:00+00:00"></time></a>
          </div>
        </div>
        <div class="tgme_widget_message_wrap">
          <div class="tgme_widget_message" data-post="bls_source_ma/205">
            <div class="tgme_widget_message_text">Casablanca Normal ouvert 2026-12-15</div>
            <a class="tgme_widget_message_date"><time datetime="2026-11-23T05:05:00+00:00"></time></a>
          </div>
        </div>
        </body></html>
        """
        res4 = await sync_public_channel(settings, state, notifier, http_client=preview_client)
        assert res4.posts_forwarded == 1
        assert res4.last_post_id == 205
        assert len(sent_messages) == before_count + 1

        fresh_state.close()
        fresh_state2.close()

    state.close()
