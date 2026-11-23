"""Core orchestration service connecting checkers, deduplication state, and Telegram alerts."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from bls_monitor.checkers.base import BaseChecker
from bls_monitor.config import Settings
from bls_monitor.models import AlertKind, AvailabilitySnapshot, OperationalNotice
from bls_monitor.state import StateStore
from bls_monitor.telegram_client import TelegramAPIError, TelegramNotifier, TelegramSendResult

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProcessResult:
    """Outcome of processing a single availability snapshot."""

    stream_key: str
    center: str
    available: bool
    filtered: bool
    notified: bool
    reason: str
    kind: AlertKind | None = None
    message_id: str | None = None
    dry_run: bool = False
    error: str | None = None


@dataclass
class CheckerRunSummary:
    """Outcome of a single pluggable checker poll cycle."""

    checker_name: str
    snapshots_processed: int = 0
    alerts_sent: int = 0
    notices_sent: int = 0
    backoff_seconds: int | None = None
    results: list[ProcessResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class MonitorService:
    """Coordinates filtering, deduplication, persistence, and Telegram notifications."""

    def __init__(
        self,
        settings: Settings,
        state: StateStore,
        notifier: TelegramNotifier,
        checker: BaseChecker | None = None,
    ) -> None:
        self.settings = settings
        self.state = state
        self.notifier = notifier
        self.checker = checker

    async def process_snapshot(
        self,
        snapshot: AvailabilitySnapshot,
        *,
        now: datetime | None = None,
    ) -> ProcessResult:
        """Filter, evaluate, notify if warranted, and persist an availability snapshot."""
        current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

        if not self.settings.matches_filters(snapshot):
            return ProcessResult(
                stream_key=snapshot.stream_key,
                center=snapshot.center.value,
                available=snapshot.available,
                filtered=True,
                notified=False,
                reason="filtered_out",
            )

        decision = self.state.evaluate_snapshot(
            snapshot,
            cooldown_seconds=self.settings.cooldown_seconds,
            notify_on_closed=self.settings.notify_on_closed,
            now=current_time,
        )

        if not decision.should_notify:
            self.state.record_observation(
                snapshot,
                notification_sent=False,
                now=current_time,
            )
            return ProcessResult(
                stream_key=snapshot.stream_key,
                center=snapshot.center.value,
                available=snapshot.available,
                filtered=False,
                notified=False,
                reason=decision.reason,
                kind=decision.kind,
            )

        try:
            send_result = await self.notifier.send_availability_alert(decision)
        except TelegramAPIError as exc:
            logger.error("Failed to send Telegram alert for %s: %s", snapshot.stream_key, exc)
            self.state.record_observation(
                snapshot,
                notification_sent=False,
                now=current_time,
            )
            return ProcessResult(
                stream_key=snapshot.stream_key,
                center=snapshot.center.value,
                available=snapshot.available,
                filtered=False,
                notified=False,
                reason="telegram_delivery_failed",
                kind=decision.kind,
                error=str(exc),
            )

        self.state.record_observation(
            snapshot,
            notification_sent=True,
            alert_kind=decision.kind,
            telegram_message_id=send_result.message_id,
            dry_run=send_result.dry_run,
            now=current_time,
        )
        return ProcessResult(
            stream_key=snapshot.stream_key,
            center=snapshot.center.value,
            available=snapshot.available,
            filtered=False,
            notified=True,
            reason=decision.reason,
            kind=decision.kind,
            message_id=send_result.message_id,
            dry_run=send_result.dry_run,
        )

    async def process_batch(
        self,
        snapshots: list[AvailabilitySnapshot],
        *,
        now: datetime | None = None,
    ) -> list[ProcessResult]:
        """Process multiple snapshots sequentially while preserving state ordering."""
        results: list[ProcessResult] = []
        for snap in snapshots:
            results.append(await self.process_snapshot(snap, now=now))
        return results

    async def send_notice(self, notice: OperationalNotice) -> TelegramSendResult:
        """Deliver an operational notice (e.g., CAPTCHA prompt or session expiration)."""
        return await self.notifier.send_notice(notice)

    async def run_checker_once(self) -> CheckerRunSummary:
        """Execute one cycle of the configured pluggable checker."""
        if self.checker is None:
            return CheckerRunSummary(checker_name="none")

        summary = CheckerRunSummary(checker_name=self.checker.name)
        try:
            check_result = await self.checker.check()
        except Exception as exc:  # noqa: BLE001
            logger.exception("Unhandled error in checker '%s'", self.checker.name)
            summary.errors.append(str(exc))
            summary.backoff_seconds = max(self.settings.poll_interval_seconds, 120)
            return summary

        summary.backoff_seconds = check_result.backoff_seconds

        for notice in check_result.notices:
            try:
                await self.send_notice(notice)
                summary.notices_sent += 1
            except TelegramAPIError as exc:
                logger.error("Failed to send operational notice: %s", exc)
                summary.errors.append(str(exc))

        for snap in check_result.snapshots:
            res = await self.process_snapshot(snap)
            summary.results.append(res)
            summary.snapshots_processed += 1
            if res.notified:
                summary.alerts_sent += 1
            if res.error:
                summary.errors.append(res.error)

        return summary

    async def poll_loop(self, stop_event: asyncio.Event) -> None:
        """Background loop that polls the configured pluggable checker until stopped."""
        if self.checker is None:
            return

        logger.info(
            "Starting pluggable checker '%s' (interval=%ss)",
            self.checker.name,
            self.settings.poll_interval_seconds,
        )
        while not stop_event.is_set():
            summary = await self.run_checker_once()
            delay = summary.backoff_seconds or self.settings.poll_interval_seconds
            logger.info(
                "Checker '%s' finished: snapshots=%d alerts=%d notices=%d next_in=%ss",
                summary.checker_name,
                summary.snapshots_processed,
                summary.alerts_sent,
                summary.notices_sent,
                delay,
            )
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=float(delay))
            except asyncio.TimeoutError:
                continue
        logger.info("Stopped pluggable checker '%s'", self.checker.name)

    async def aclose(self) -> None:
        """Close owned clients and database connections."""
        if self.checker is not None:
            await self.checker.aclose()
        await self.notifier.aclose()
        self.state.close()
