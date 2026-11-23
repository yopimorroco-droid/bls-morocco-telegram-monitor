"""Command-line interface for BLS Morocco Telegram Appointment Monitor."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Sequence

import uvicorn

from bls_monitor.checkers import build_checker
from bls_monitor.config import CheckerMode, Settings
from bls_monitor.models import AlertDecision, AlertKind, AvailabilitySnapshot, MoroccoCenter
from bls_monitor.monitor import MonitorService
from bls_monitor.public_channel_sync import sync_public_channel
from bls_monitor.server import create_app
from bls_monitor.state import StateStore
from bls_monitor.telegram_client import TelegramAPIError, TelegramNotifier


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bls-monitor",
        description="BLS Morocco Telegram appointment notification service.",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Optional path to a .env configuration file (default: auto-discover .env).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    serve_cmd = sub.add_parser("serve", help="Run the HTTP webhook server and optional checker loop.")
    serve_cmd.add_argument("--host", default=None, help="Bind host (overrides WEBHOOK_HOST).")
    serve_cmd.add_argument("--port", type=int, default=None, help="Bind port (overrides WEBHOOK_PORT).")
    serve_cmd.add_argument("--dry-run", action="store_true", help="Force DRY_RUN=true.")

    test_cmd = sub.add_parser("test-alert", help="Send a sample appointment notification to Telegram.")
    test_cmd.add_argument("--center", default="Casablanca", help="BLS Morocco center name.")
    test_cmd.add_argument("--dry-run", action="store_true", help="Print formatted alert without sending.")

    verify_cmd = sub.add_parser("verify-bot", help="Verify TELEGRAM_BOT_TOKEN via Telegram getMe.")
    verify_cmd.add_argument("--dry-run", action="store_true", help="Skip live API call.")

    check_cmd = sub.add_parser("check-once", help="Run the pluggable checker once and exit.")
    check_cmd.add_argument(
        "--mode",
        choices=["mock", "http_json"],
        default=None,
        help="Override CHECKER_MODE for this run.",
    )
    check_cmd.add_argument("--dry-run", action="store_true", help="Force DRY_RUN=true.")

    push_cmd = sub.add_parser(
        "push-slot",
        help="Push an availability observation from the CLI through deduplication and Telegram.",
    )
    push_cmd.add_argument("--center", required=True, help="Center (Casablanca, Rabat, Tangier, Tetouan, Nador, Agadir).")
    push_cmd.add_argument("--visa-type", default="Schengen", help="Visa type (default: Schengen).")
    push_cmd.add_argument("--visa-subtype", default="Tourism", help="Visa subtype (default: Tourism).")
    push_cmd.add_argument("--category", default="Normal", help="Category (e.g. Normal, Prime Time).")
    push_cmd.add_argument(
        "--dates",
        default="",
        help="Comma-separated available dates (e.g. 2026-12-05,2026-12-06). Leave empty with --closed.",
    )
    push_cmd.add_argument("--closed", action="store_true", help="Mark this stream as unavailable/closed.")
    push_cmd.add_argument("--slot-count", type=int, default=None, help="Optional open slot count.")
    push_cmd.add_argument("--note", default=None, help="Optional extra note for the alert.")
    push_cmd.add_argument("--dry-run", action="store_true", help="Force DRY_RUN=true.")

    sync_cmd = sub.add_parser(
        "sync-channel",
        help="Check a public Telegram channel (t.me/s/<username>) and forward new posts with custom branding.",
    )
    sync_cmd.add_argument(
        "--channel",
        default=None,
        help="Public channel @username or t.me/username link (overrides SOURCE_PUBLIC_CHANNEL).",
    )
    sync_cmd.add_argument(
        "--max-posts",
        type=int,
        default=15,
        help="Maximum new posts to forward per run (default: 15).",
    )
    sync_cmd.add_argument("--dry-run", action="store_true", help="Force DRY_RUN=true.")

    return parser


async def _cmd_test_alert(settings: Settings, center: str) -> int:
    parsed_center = MoroccoCenter.parse(center)
    now = datetime.now(timezone.utc)
    dates = [
        (now + timedelta(days=5)).date().isoformat(),
        (now + timedelta(days=6)).date().isoformat(),
    ]
    sample = AvailabilitySnapshot(
        center=parsed_center,
        visa_type="Schengen",
        visa_subtype="Tourism",
        category="Normal",
        available=True,
        available_dates=dates,
        slot_count=4,
        source="cli_test",
        note="Test notification from bls-monitor CLI",
        checked_at=now,
    )
    decision = AlertDecision(
        should_notify=True,
        reason="cli_test",
        kind=AlertKind.SLOTS_OPENED,
        new_dates=dates,
        snapshot=sample,
    )
    notifier = TelegramNotifier(settings)
    try:
        res = await notifier.send_availability_alert(decision)
    finally:
        await notifier.aclose()

    print(json.dumps({"ok": res.ok, "chat_id": res.chat_id, "message_id": res.message_id, "dry_run": res.dry_run}, indent=2))
    if res.dry_run:
        print("\n--- Rendered Telegram Message ---\n")
        print(res.rendered_text)
    return 0


async def _cmd_verify_bot(settings: Settings) -> int:
    notifier = TelegramNotifier(settings)
    try:
        info = await notifier.get_me()
    finally:
        await notifier.aclose()
    print(json.dumps(info, indent=2))
    return 0


async def _cmd_check_once(settings: Settings) -> int:
    checker = build_checker(settings)
    if checker is None:
        print("CHECKER_MODE is 'none'. Pass --mode mock or configure CHECKER_MODE in .env.")
        return 1

    state = StateStore(settings.state_db_path)
    notifier = TelegramNotifier(settings)
    service = MonitorService(settings, state, notifier, checker)
    try:
        summary = await service.run_checker_once()
    finally:
        await service.aclose()

    print(
        json.dumps(
            {
                "checker": summary.checker_name,
                "snapshots_processed": summary.snapshots_processed,
                "alerts_sent": summary.alerts_sent,
                "notices_sent": summary.notices_sent,
                "errors": summary.errors,
            },
            indent=2,
        )
    )
    return 0 if not summary.errors else 1


async def _cmd_push_slot(settings: Settings, args: argparse.Namespace) -> int:
    dates = [d.strip() for d in args.dates.split(",") if d.strip()]
    available = not args.closed
    if available and not dates and args.slot_count is None:
        # Still valid: marks open with generic portal prompt
        pass

    snapshot = AvailabilitySnapshot(
        center=MoroccoCenter.parse(args.center),
        visa_type=args.visa_type,
        visa_subtype=args.visa_subtype,
        category=args.category,
        available=available,
        available_dates=dates if available else [],
        slot_count=args.slot_count,
        source="cli_push",
        note=args.note,
    )
    state = StateStore(settings.state_db_path)
    notifier = TelegramNotifier(settings)
    service = MonitorService(settings, state, notifier, checker=None)
    try:
        result = await service.process_snapshot(snapshot)
    finally:
        await service.aclose()

    print(
        json.dumps(
            {
                "stream_key": result.stream_key,
                "center": result.center,
                "available": result.available,
                "filtered": result.filtered,
                "notified": result.notified,
                "reason": result.reason,
                "kind": result.kind.value if result.kind else None,
                "message_id": result.message_id,
                "dry_run": result.dry_run,
                "error": result.error,
            },
            indent=2,
        )
    )
    return 0 if not result.error else 1


async def _cmd_sync_channel(settings: Settings, channel: str | None, max_posts: int) -> int:
    state = StateStore(settings.state_db_path)
    notifier = TelegramNotifier(settings)
    try:
        summary = await sync_public_channel(
            settings,
            state,
            notifier,
            channel_override=channel,
            max_per_run=max(1, max_posts),
        )
    finally:
        await notifier.aclose()
        state.close()

    print(
        json.dumps(
            {
                "channel": summary.channel,
                "posts_found": summary.posts_found,
                "posts_forwarded": summary.posts_forwarded,
                "posts_skipped_duplicate": summary.posts_skipped_duplicate,
                "last_post_id": summary.last_post_id,
                "first_run": summary.first_run,
                "errors": summary.errors,
            },
            indent=2,
        )
    )
    return 0 if not summary.errors else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    settings = Settings.from_env(args.env_file)

    if getattr(args, "dry_run", False):
        settings = replace(settings, dry_run=True)

    _configure_logging(settings.log_level)

    try:
        if args.command == "serve":
            host = args.host or settings.webhook_host
            port = args.port or settings.webhook_port
            app = create_app(settings)
            uvicorn.run(app, host=host, port=port, log_level=settings.log_level.lower())
            return 0
        if args.command == "test-alert":
            return asyncio.run(_cmd_test_alert(settings, args.center))
        if args.command == "verify-bot":
            return asyncio.run(_cmd_verify_bot(settings))
        if args.command == "check-once":
            if args.mode:
                mode: CheckerMode = args.mode
                settings = replace(settings, checker_mode=mode)
            return asyncio.run(_cmd_check_once(settings))
        if args.command == "push-slot":
            return asyncio.run(_cmd_push_slot(settings, args))
        if args.command == "sync-channel":
            return asyncio.run(_cmd_sync_channel(settings, args.channel, args.max_posts))
    except (ValueError, TelegramAPIError) as exc:
        logging.getLogger(__name__).error("%s", exc)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
