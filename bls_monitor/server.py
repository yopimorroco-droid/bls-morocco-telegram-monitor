"""FastAPI HTTP webhook and status server for BLS Morocco Telegram Monitor."""

from __future__ import annotations

import asyncio
import hmac
import html
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from bls_monitor import __version__
from bls_monitor.checkers import build_checker
from bls_monitor.config import Settings
from bls_monitor.models import (
    AlertDecision,
    AlertKind,
    AvailabilitySnapshot,
    MoroccoCenter,
    OperationalNotice,
)
from bls_monitor.monitor import MonitorService
from bls_monitor.public_channel_sync import sync_public_channel
from bls_monitor.publish_ui import PUBLISH_HTML
from bls_monitor.reformatter import format_redesigned_channel_post
from bls_monitor.state import StateStore
from bls_monitor.telegram_client import TelegramAPIError, TelegramNotifier

logger = logging.getLogger(__name__)


class BatchAvailabilityPayload(BaseModel):
    """Batch webhook request body containing multiple availability snapshots."""

    items: list[AvailabilitySnapshot] = Field(min_length=1, max_length=200)


def _verify_webhook_secret(
    expected_secret: str | None,
    x_webhook_secret: str | None,
    authorization: str | None,
) -> None:
    if not expected_secret:
        return

    provided = x_webhook_secret
    if not provided and authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()

    if not provided or not hmac.compare_digest(provided, expected_secret):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing webhook secret",
        )


def create_app(
    settings: Settings | None = None,
    *,
    service: MonitorService | None = None,
    enable_background_poller: bool = True,
) -> FastAPI:
    """Build and wire the FastAPI webhook application."""
    cfg = settings or Settings.from_env()
    owns_service = service is None

    if service is None:
        state = StateStore(cfg.state_db_path)
        notifier = TelegramNotifier(cfg)
        checker = build_checker(cfg)
        monitor_service = MonitorService(cfg, state, notifier, checker)
    else:
        monitor_service = service

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        stop_event = asyncio.Event()
        poller_task: asyncio.Task[None] | None = None
        if enable_background_poller and monitor_service.checker is not None:
            poller_task = asyncio.create_task(monitor_service.poll_loop(stop_event))
        try:
            yield
        finally:
            stop_event.set()
            if poller_task is not None:
                poller_task.cancel()
                try:
                    await poller_task
                except asyncio.CancelledError:
                    pass
            if owns_service:
                await monitor_service.aclose()

    app = FastAPI(
        title="BLS Morocco Telegram Appointment Monitor",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.monitor = monitor_service

    def require_secret(
        x_webhook_secret: str | None = Header(default=None),
        authorization: str | None = Header(default=None),
    ) -> None:
        _verify_webhook_secret(cfg.webhook_secret, x_webhook_secret, authorization)

    @app.get("/")
    async def root() -> dict[str, Any]:
        return {
            "service": "bls-morocco-telegram-monitor",
            "status": "ok",
            "version": __version__,
            "endpoints": {
                "publish_ui": "/publish",
                "health": "/health",
                "status": "/status",
                "availability_webhook": "/webhook/availability",
                "notice_webhook": "/webhook/notice",
                "telegram_webhook": "/webhook/telegram",
                "sync_channel": "/webhook/sync-channel",
            },
        }

    @app.get("/publish", response_class=HTMLResponse)
    async def publish_page() -> HTMLResponse:
        return HTMLResponse(content=PUBLISH_HTML)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "dry_run": cfg.dry_run,
            "checker_mode": cfg.checker_mode,
            "enabled_centers": sorted(c.value for c in cfg.enabled_centers),
        }

    @app.get("/status")
    async def get_status(
        recent_alerts: int = Query(default=20, ge=1, le=200),
    ) -> dict[str, Any]:
        return {
            "enabled_centers": sorted(c.value for c in cfg.enabled_centers),
            "streams": monitor_service.state.list_streams(),
            "recent_alerts": monitor_service.state.list_recent_alerts(limit=recent_alerts),
        }

    @app.post("/webhook/availability", dependencies=[Depends(require_secret)])
    async def ingest_availability(
        payload: AvailabilitySnapshot | BatchAvailabilityPayload,
    ) -> dict[str, Any]:
        snapshots = payload.items if isinstance(payload, BatchAvailabilityPayload) else [payload]
        results = await monitor_service.process_batch(snapshots)
        notified_count = sum(1 for r in results if r.notified)
        error_count = sum(1 for r in results if r.error)
        return {
            "processed": len(results),
            "notified": notified_count,
            "errors": error_count,
            "results": [asdict(r) for r in results],
        }

    @app.post("/webhook/notice", dependencies=[Depends(require_secret)])
    async def ingest_notice(notice: OperationalNotice) -> dict[str, Any]:
        try:
            res = await monitor_service.send_notice(notice)
        except TelegramAPIError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Telegram delivery failed: {exc}",
            ) from exc
        return {
            "ok": res.ok,
            "chat_id": res.chat_id,
            "message_id": res.message_id,
            "dry_run": res.dry_run,
        }

    @app.post("/webhook/test", dependencies=[Depends(require_secret)])
    async def send_test_alert(
        center: str = Query(default="Casablanca"),
    ) -> dict[str, Any]:
        try:
            parsed_center = MoroccoCenter.parse(center)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        now = datetime.now(timezone.utc)
        sample_dates = [
            (now + timedelta(days=5)).date().isoformat(),
            (now + timedelta(days=7)).date().isoformat(),
        ]
        sample = AvailabilitySnapshot(
            center=parsed_center,
            visa_type="Schengen",
            visa_subtype="Tourism",
            category="Normal",
            available=True,
            available_dates=sample_dates,
            slot_count=4,
            source="test_endpoint",
            note="Sample alert generated via /webhook/test",
            checked_at=now,
        )
        decision = AlertDecision(
            should_notify=True,
            reason="manual_test",
            kind=AlertKind.SLOTS_OPENED,
            new_dates=sample_dates,
            snapshot=sample,
        )
        try:
            res = await monitor_service.notifier.send_availability_alert(decision)
        except TelegramAPIError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Telegram delivery failed: {exc}",
            ) from exc
        return {
            "ok": res.ok,
            "chat_id": res.chat_id,
            "message_id": res.message_id,
            "dry_run": res.dry_run,
            "preview": res.rendered_text,
        }

    @app.post("/webhook/sync-channel", dependencies=[Depends(require_secret)])
    async def trigger_public_channel_sync(
        channel: str | None = Query(default=None),
        max_posts: int = Query(default=15, ge=1, le=30),
    ) -> dict[str, Any]:
        try:
            summary = await sync_public_channel(
                cfg,
                monitor_service.state,
                monitor_service.notifier,
                channel_override=channel,
                max_per_run=max_posts,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        return asdict(summary)

    @app.post("/webhook/telegram")
    async def telegram_bot_webhook(
        request: Request,
        x_telegram_bot_api_secret_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """Receive Telegram Bot API updates to redesign and publish authorized forwards/posts."""
        if cfg.telegram_webhook_secret:
            if not x_telegram_bot_api_secret_token or not hmac.compare_digest(
                x_telegram_bot_api_secret_token, cfg.telegram_webhook_secret
            ):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid Telegram webhook secret token",
                )

        try:
            update = await request.json()
        except ValueError:
            return {"ok": True, "action": "ignored_invalid_json"}

        if not isinstance(update, dict):
            return {"ok": True, "action": "ignored_non_object"}

        # 1. Authorized source channel posts (bot added as Admin on SOURCE_CHANNEL_IDS)
        channel_post = update.get("channel_post")
        if isinstance(channel_post, dict):
            source_chat = channel_post.get("chat") or {}
            source_id = str(source_chat.get("id", "")).strip()
            source_username = str(source_chat.get("username", "")).strip()
            source_handle = f"@{source_username}" if source_username else ""

            target_chat = cfg.telegram_chat_id.strip()
            if source_id and (
                source_id == target_chat
                or (source_handle and source_handle.lower() == target_chat.lower())
            ):
                return {"ok": True, "action": "ignored_self_channel"}

            allowed_sources_lower = {s.lower() for s in cfg.source_channel_ids}
            is_allowed_source = (
                source_id.lower() in allowed_sources_lower
                or (bool(source_handle) and source_handle.lower() in allowed_sources_lower)
            )
            if not is_allowed_source:
                return {"ok": True, "action": "ignored_unauthorized_source_channel"}

            raw_text = (channel_post.get("text") or channel_post.get("caption") or "").strip()
            if not raw_text:
                return {"ok": True, "action": "ignored_empty_post"}

            rendered, markup = format_redesigned_channel_post(
                raw_text,
                channel_title=cfg.channel_title,
                channel_handle=cfg.channel_handle,
                booking_url=cfg.booking_portal_url,
            )
            try:
                res = await monitor_service.notifier.send_html_message(
                    rendered, reply_markup=markup
                )
            except TelegramAPIError as exc:
                logger.error("Failed to repost channel_post from %s: %s", source_id, exc)
                return {"ok": False, "action": "repost_failed", "error": str(exc)}

            return {
                "ok": True,
                "action": "reposted_channel_post",
                "message_id": res.message_id,
                "dry_run": res.dry_run,
            }

        # 2. Direct messages / forwards sent to the bot by an authorized admin
        message = update.get("message")
        if not isinstance(message, dict):
            return {"ok": True, "action": "ignored_update_type"}

        chat = message.get("chat") or {}
        from_user = message.get("from") or {}
        chat_id = str(chat.get("id", "")).strip()
        user_id = str(from_user.get("id", "")).strip()
        raw_text = (message.get("text") or message.get("caption") or "").strip()

        if not chat_id:
            return {"ok": True, "action": "ignored_missing_chat"}

        is_authorized = (
            (bool(chat_id) and chat_id in cfg.allowed_forwarder_ids)
            or (bool(user_id) and user_id in cfg.allowed_forwarder_ids)
        )

        # Built-in helper commands (/start, /id, /help)
        lower_cmd = raw_text.split()[0].lower() if raw_text else ""
        if lower_cmd in {"/start", "/id", "/help"} or lower_cmd.startswith(("/start@", "/id@", "/help@")):
            status_line = (
                "✅ Vous êtes autorisé à publier dans le canal."
                if is_authorized
                else "⚠️ Ajoutez votre ID dans <code>TELEGRAM_ADMIN_CHAT_ID</code> sur Vercel puis cliquez Redeploy."
            )
            reply_text = (
                f"👋 <b>{html.escape(cfg.channel_title)}</b>\n\n"
                f"🆔 <b>Votre ID Telegram :</b> <code>{html.escape(user_id or chat_id)}</code>\n"
                f"📢 <b>Canal cible :</b> {html.escape(cfg.channel_handle or cfg.telegram_chat_id)}\n\n"
                f"{status_line}\n\n"
                "Transférez simplement un message d'alerte BLS ici pour le reformater et le publier automatiquement !"
            )
            try:
                await monitor_service.notifier.send_html_message(reply_text, chat_id=chat_id)
            except TelegramAPIError as exc:
                logger.warning("Failed sending /id reply to %s: %s", chat_id, exc)
            return {"ok": True, "action": "replied_command", "authorized": is_authorized}

        if not is_authorized:
            if not cfg.allowed_forwarder_ids:
                setup_msg = (
                    "⚠️ <b>Configuration requise</b>\n\n"
                    f"Ajoutez <code>TELEGRAM_ADMIN_CHAT_ID={html.escape(user_id or chat_id)}</code> "
                    "dans Vercel -> Environment Variables puis cliquez <b>Redeploy</b>."
                )
                try:
                    await monitor_service.notifier.send_html_message(setup_msg, chat_id=chat_id)
                except TelegramAPIError:
                    pass
                return {"ok": True, "action": "setup_required_no_admin_configured"}
            return {"ok": True, "action": "ignored_unauthorized_sender"}

        if not raw_text:
            try:
                await monitor_service.notifier.send_html_message(
                    "⚠️ Ce message ne contient pas de texte à publier.", chat_id=chat_id
                )
            except TelegramAPIError:
                pass
            return {"ok": True, "action": "ignored_empty_message"}

        rendered, markup = format_redesigned_channel_post(
            raw_text,
            channel_title=cfg.channel_title,
            channel_handle=cfg.channel_handle,
            booking_url=cfg.booking_portal_url,
        )
        try:
            res = await monitor_service.notifier.send_html_message(rendered, reply_markup=markup)
        except TelegramAPIError as exc:
            logger.error("Failed publishing forwarded alert to channel: %s", exc)
            try:
                await monitor_service.notifier.send_html_message(
                    f"❌ Erreur lors de la publication : {html.escape(str(exc))}",
                    chat_id=chat_id,
                )
            except TelegramAPIError:
                pass
            return {"ok": False, "action": "publish_failed", "error": str(exc)}

        try:
            await monitor_service.notifier.send_html_message(
                f"✅ Publié avec votre design dans <b>{html.escape(cfg.channel_handle or cfg.telegram_chat_id)}</b> !",
                chat_id=chat_id,
            )
        except TelegramAPIError:
            pass

        return {
            "ok": True,
            "action": "published_forward",
            "message_id": res.message_id,
            "dry_run": res.dry_run,
        }

    return app
