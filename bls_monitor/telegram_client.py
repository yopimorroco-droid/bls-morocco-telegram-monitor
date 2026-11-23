"""Telegram Bot API client and HTML alert formatting."""

from __future__ import annotations

import asyncio
import html
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from bls_monitor.config import Settings
from bls_monitor.models import AlertDecision, AlertKind, OperationalNotice

logger = logging.getLogger(__name__)

MAX_DATES_DISPLAYED = 15


class TelegramAPIError(RuntimeError):
    """Raised when Telegram Bot API returns an error or network failure."""


@dataclass(frozen=True)
class TelegramSendResult:
    """Outcome of attempting to deliver a Telegram message."""

    ok: bool
    message_id: str | None
    chat_id: str
    dry_run: bool
    rendered_text: str


def _morocco_tz() -> timezone | ZoneInfo:
    try:
        return ZoneInfo("Africa/Casablanca")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=1))


def format_morocco_time(dt: datetime) -> str:
    """Format a UTC timestamp in Morocco local time."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local_dt = dt.astimezone(_morocco_tz())
    return local_dt.strftime("%Y-%m-%d %H:%M:%S (Morocco)")


def format_availability_message(
    decision: AlertDecision,
    *,
    default_booking_url: str,
) -> tuple[str, dict[str, Any] | None]:
    """Render an HTML Telegram notification and optional inline button."""
    snap = decision.snapshot
    kind = decision.kind or AlertKind.SLOTS_OPENED

    headers: dict[AlertKind, str] = {
        AlertKind.SLOTS_OPENED: "🟢 <b>BLS MOROCCO — APPOINTMENTS AVAILABLE</b>",
        AlertKind.NEW_DATES_ADDED: "🆕 <b>BLS MOROCCO — NEW DATES ADDED</b>",
        AlertKind.SLOTS_STILL_OPEN: "🔔 <b>BLS MOROCCO — SLOTS STILL AVAILABLE</b>",
        AlertKind.SLOTS_CLOSED: "🔴 <b>BLS MOROCCO — APPOINTMENTS CLOSED</b>",
    }

    lines: list[str] = [
        headers[kind],
        "",
        f"📍 <b>Center:</b> {html.escape(snap.center.value)}",
        f"🛂 <b>Visa:</b> {html.escape(snap.visa_type)} — {html.escape(snap.visa_subtype)}",
        f"🏷️ <b>Category:</b> {html.escape(snap.category)}",
    ]

    if snap.available and snap.slot_count is not None:
        lines.append(f"🔢 <b>Open Slots:</b> {snap.slot_count}")

    if snap.available and snap.available_dates:
        new_date_set = set(decision.new_dates)
        lines.append("")
        lines.append("📅 <b>Available Dates:</b>")
        displayed = snap.available_dates[:MAX_DATES_DISPLAYED]
        for date_str in displayed:
            escaped_date = html.escape(date_str)
            if kind == AlertKind.NEW_DATES_ADDED and date_str in new_date_set:
                lines.append(f"  • <code>{escaped_date}</code> ✨ (new)")
            else:
                lines.append(f"  • <code>{escaped_date}</code>")
        remaining = len(snap.available_dates) - len(displayed)
        if remaining > 0:
            lines.append(f"  <i>...and {remaining} more date(s)</i>")
    elif snap.available:
        lines.append("📅 <b>Available Dates:</b> Open (check portal calendar)")

    if snap.note:
        lines.append("")
        lines.append(f"📝 <b>Note:</b> {html.escape(snap.note)}")

    booking_url = (snap.booking_url or default_booking_url or "").strip()
    lines.append("")
    lines.append(f"🕒 <b>Checked:</b> {html.escape(format_morocco_time(snap.checked_at))}")
    if booking_url:
        lines.append(f"🔗 <b>Portal:</b> {html.escape(booking_url)}")

    reply_markup: dict[str, Any] | None = None
    if booking_url.startswith(("https://", "http://")):
        reply_markup = {
            "inline_keyboard": [
                [{"text": "📅 Open Official BLS Portal", "url": booking_url}]
            ]
        }

    return "\n".join(lines), reply_markup


def format_notice_message(notice: OperationalNotice) -> str:
    """Render an operational notice (e.g., CAPTCHA or session expiration warning)."""
    icons = {"info": "ℹ️", "warning": "⚠️", "error": "🚨"}
    icon = icons.get(notice.severity, "⚠️")
    lines = [
        f"{icon} <b>BLS MONITOR — {html.escape(notice.title)}</b>",
        "",
    ]
    if notice.center is not None:
        lines.append(f"📍 <b>Center:</b> {html.escape(notice.center.value)}")
    lines.append(html.escape(notice.message))
    lines.append("")
    lines.append(f"🔧 <b>Source:</b> {html.escape(notice.source)}")
    lines.append(f"🕒 <b>Time:</b> {html.escape(format_morocco_time(notice.created_at))}")
    return "\n".join(lines)


class TelegramNotifier:
    """Async client for delivering alerts through the official Telegram Bot API."""

    def __init__(
        self,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
        api_base_url: str = "https://api.telegram.org",
    ) -> None:
        self._settings = settings
        self._api_base_url = api_base_url.rstrip("/")
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=15.0)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _endpoint(self, method: str) -> str:
        return f"{self._api_base_url}/bot{self._settings.telegram_bot_token}/{method}"

    async def get_me(self) -> dict[str, Any]:
        """Verify bot credentials via Telegram getMe."""
        if self._settings.dry_run:
            return {"ok": True, "dry_run": True, "username": "dry_run_bot"}
        self._settings.validate_for_live_telegram()
        response = await self._client.get(self._endpoint("getMe"))
        data = response.json()
        if response.status_code >= 400 or not data.get("ok"):
            raise TelegramAPIError(f"Telegram getMe failed: {data.get('description', response.status_code)}")
        return data["result"]

    async def send_availability_alert(self, decision: AlertDecision) -> TelegramSendResult:
        """Format and send an availability notification to the target Telegram channel/group."""
        text, reply_markup = format_availability_message(
            decision,
            default_booking_url=self._settings.booking_portal_url,
        )
        return await self._send_html(
            chat_id=self._settings.telegram_chat_id,
            text=text,
            reply_markup=reply_markup,
            thread_id=self._settings.telegram_thread_id,
        )

    async def send_notice(self, notice: OperationalNotice) -> TelegramSendResult:
        """Send an operational notice to the admin chat (or main chat if admin chat is unset)."""
        text = format_notice_message(notice)
        target_chat = self._settings.telegram_admin_chat_id or self._settings.telegram_chat_id
        thread_id = None if self._settings.telegram_admin_chat_id else self._settings.telegram_thread_id
        return await self._send_html(
            chat_id=target_chat,
            text=text,
            reply_markup=None,
            thread_id=thread_id,
        )

    async def send_html_message(
        self,
        text: str,
        *,
        chat_id: str | None = None,
        reply_markup: dict[str, Any] | None = None,
        thread_id: int | None = None,
    ) -> TelegramSendResult:
        """Send a pre-formatted HTML message to the target channel or a specific chat."""
        target = chat_id or self._settings.telegram_chat_id
        resolved_thread = self._settings.telegram_thread_id if chat_id is None else thread_id
        return await self._send_html(
            chat_id=target,
            text=text,
            reply_markup=reply_markup,
            thread_id=resolved_thread,
        )

    async def _send_html(
        self,
        *,
        chat_id: str,
        text: str,
        reply_markup: dict[str, Any] | None,
        thread_id: int | None,
    ) -> TelegramSendResult:
        if self._settings.dry_run:
            logger.info("[DRY_RUN] Would send Telegram message to %s:\n%s", chat_id or "<unset>", text)
            return TelegramSendResult(
                ok=True,
                message_id="dry-run",
                chat_id=chat_id or "dry-run",
                dry_run=True,
                rendered_text=text,
            )

        self._settings.validate_for_live_telegram()
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if thread_id is not None:
            payload["message_thread_id"] = thread_id
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup

        url = self._endpoint("sendMessage")
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            try:
                response = await self._client.post(url, json=payload)
            except httpx.HTTPError as exc:
                if attempt == max_attempts:
                    raise TelegramAPIError(f"Network error calling Telegram API: {exc}") from exc
                await asyncio.sleep(min(2 * attempt, 5))
                continue

            try:
                data = response.json()
            except ValueError as exc:
                raise TelegramAPIError(
                    f"Non-JSON response from Telegram API (HTTP {response.status_code})"
                ) from exc

            if response.status_code == 429 and attempt < max_attempts:
                retry_after = int(data.get("parameters", {}).get("retry_after", 3))
                wait_seconds = min(max(retry_after, 1), 30)
                logger.warning("Telegram rate-limited (429); retrying in %ss", wait_seconds)
                await asyncio.sleep(wait_seconds)
                continue

            if response.status_code >= 400 or not data.get("ok"):
                description = data.get("description", f"HTTP {response.status_code}")
                raise TelegramAPIError(f"Telegram sendMessage failed: {description}")

            message_id = str(data.get("result", {}).get("message_id", "")) or None
            return TelegramSendResult(
                ok=True,
                message_id=message_id,
                chat_id=chat_id,
                dry_run=False,
                rendered_text=text,
            )

        raise TelegramAPIError("Telegram sendMessage failed after maximum retries")
