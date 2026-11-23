"""SQLite-backed state tracking and deduplication for appointment streams."""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bls_monitor.models import AlertDecision, AlertKind, AvailabilitySnapshot


@dataclass(frozen=True)
class StoredStreamState:
    """Persisted last-known state for a single BLS center/visa/category stream."""

    stream_key: str
    center: str
    visa_type: str
    visa_subtype: str
    category: str
    available: bool
    available_dates: list[str]
    slot_count: int | None
    booking_url: str | None
    source: str
    note: str | None
    last_checked_at: datetime
    notified_for_current_opening: bool
    last_notified_at: datetime | None
    last_notified_dates: list[str]


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class StateStore:
    """Thread-safe SQLite store for availability state, cooldowns, and alert history."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        self._lock = threading.Lock()

        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)

        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            if self._db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS stream_state (
                    stream_key TEXT PRIMARY KEY,
                    center TEXT NOT NULL,
                    visa_type TEXT NOT NULL,
                    visa_subtype TEXT NOT NULL,
                    category TEXT NOT NULL,
                    available INTEGER NOT NULL,
                    available_dates_json TEXT NOT NULL,
                    slot_count INTEGER,
                    booking_url TEXT,
                    source TEXT NOT NULL,
                    note TEXT,
                    last_checked_at TEXT NOT NULL,
                    notified_for_current_opening INTEGER NOT NULL DEFAULT 0,
                    last_notified_at TEXT,
                    last_notified_dates_json TEXT NOT NULL DEFAULT '[]'
                );

                CREATE TABLE IF NOT EXISTS alert_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    stream_key TEXT NOT NULL,
                    center TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    dates_json TEXT NOT NULL,
                    sent_at TEXT NOT NULL,
                    telegram_message_id TEXT,
                    dry_run INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS public_channel_cursor (
                    channel_username TEXT PRIMARY KEY,
                    last_post_id INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS forwarded_post_hashes (
                    content_hash TEXT PRIMARY KEY,
                    channel_username TEXT NOT NULL,
                    forwarded_at TEXT NOT NULL
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            if self._db_path != ":memory:":
                try:
                    self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                except sqlite3.Error:
                    pass
            self._conn.close()

    def was_hash_forwarded_recently(
        self,
        content_hash: str,
        *,
        window_seconds: int,
        now: datetime | None = None,
    ) -> bool:
        """Return True if an identical normalized message was forwarded within window_seconds."""
        if window_seconds <= 0:
            return False
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        with self._lock:
            row = self._conn.execute(
                "SELECT forwarded_at FROM forwarded_post_hashes WHERE content_hash = ?",
                (content_hash,),
            ).fetchone()
        if row is None:
            return False
        prev_time = _parse_iso_utc(row["forwarded_at"])
        if prev_time is None:
            return False
        return (current - prev_time).total_seconds() < window_seconds

    def record_forwarded_hash(
        self,
        content_hash: str,
        channel_username: str,
        *,
        now: datetime | None = None,
    ) -> None:
        """Record a forwarded post hash to prevent duplicate reposts."""
        ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO forwarded_post_hashes (content_hash, channel_username, forwarded_at)
                VALUES (?, ?, ?)
                ON CONFLICT(content_hash) DO UPDATE SET
                    channel_username = excluded.channel_username,
                    forwarded_at = excluded.forwarded_at
                """,
                (content_hash, channel_username.strip().lower(), ts),
            )
            self._conn.commit()

    def get_public_channel_cursor(self, channel_username: str) -> int | None:
        """Return the highest processed post ID for a public Telegram channel, or None."""
        key = channel_username.strip().lower()
        with self._lock:
            row = self._conn.execute(
                "SELECT last_post_id FROM public_channel_cursor WHERE channel_username = ?",
                (key,),
            ).fetchone()
        return int(row["last_post_id"]) if row is not None else None

    def set_public_channel_cursor(
        self,
        channel_username: str,
        last_post_id: int,
        *,
        now: datetime | None = None,
    ) -> None:
        """Persist the latest processed post ID for a public Telegram channel."""
        key = channel_username.strip().lower()
        ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO public_channel_cursor (channel_username, last_post_id, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(channel_username) DO UPDATE SET
                    last_post_id = excluded.last_post_id,
                    updated_at = excluded.updated_at
                """,
                (key, int(last_post_id), ts),
            )
            self._conn.commit()

    def get_stream(self, stream_key: str) -> StoredStreamState | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM stream_state WHERE stream_key = ?",
                (stream_key,),
            ).fetchone()
        if row is None:
            return None
        return self._row_to_state(row)

    def list_streams(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM stream_state ORDER BY center ASC, visa_type ASC, category ASC"
            ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            state = self._row_to_state(row)
            results.append(
                {
                    "stream_key": state.stream_key,
                    "center": state.center,
                    "visa_type": state.visa_type,
                    "visa_subtype": state.visa_subtype,
                    "category": state.category,
                    "available": state.available,
                    "available_dates": state.available_dates,
                    "slot_count": state.slot_count,
                    "booking_url": state.booking_url,
                    "source": state.source,
                    "note": state.note,
                    "last_checked_at": state.last_checked_at.isoformat(),
                    "last_notified_at": (
                        state.last_notified_at.isoformat() if state.last_notified_at else None
                    ),
                }
            )
        return results

    def list_recent_alerts(self, limit: int = 25) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM alert_history ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "stream_key": row["stream_key"],
                "center": row["center"],
                "kind": row["kind"],
                "dates": json.loads(row["dates_json"]),
                "sent_at": row["sent_at"],
                "telegram_message_id": row["telegram_message_id"],
                "dry_run": bool(row["dry_run"]),
            }
            for row in rows
        ]

    def evaluate_snapshot(
        self,
        snapshot: AvailabilitySnapshot,
        *,
        cooldown_seconds: int,
        notify_on_closed: bool,
        now: datetime | None = None,
    ) -> AlertDecision:
        """Determine whether an incoming snapshot warrants sending a Telegram alert."""
        current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        prev = self.get_stream(snapshot.stream_key)

        if snapshot.available:
            if prev is None or not prev.available or not prev.notified_for_current_opening:
                return AlertDecision(
                    should_notify=True,
                    reason="slots_newly_opened",
                    kind=AlertKind.SLOTS_OPENED,
                    new_dates=list(snapshot.available_dates),
                    snapshot=snapshot,
                )

            prev_dates = set(prev.last_notified_dates)
            unseen_dates = [d for d in snapshot.available_dates if d not in prev_dates]
            if unseen_dates:
                return AlertDecision(
                    should_notify=True,
                    reason="new_dates_added",
                    kind=AlertKind.NEW_DATES_ADDED,
                    new_dates=unseen_dates,
                    snapshot=snapshot,
                )

            if prev.last_notified_at is None:
                return AlertDecision(
                    should_notify=True,
                    reason="missing_previous_notification_timestamp",
                    kind=AlertKind.SLOTS_OPENED,
                    new_dates=list(snapshot.available_dates),
                    snapshot=snapshot,
                )

            elapsed = (current_time - prev.last_notified_at).total_seconds()
            if elapsed >= cooldown_seconds:
                return AlertDecision(
                    should_notify=True,
                    reason="cooldown_elapsed",
                    kind=AlertKind.SLOTS_STILL_OPEN,
                    new_dates=[],
                    snapshot=snapshot,
                )

            return AlertDecision(
                should_notify=False,
                reason="within_cooldown_no_new_dates",
                kind=None,
                new_dates=[],
                snapshot=snapshot,
            )

        # Snapshot reports unavailable / closed
        if prev is not None and prev.available:
            if notify_on_closed:
                return AlertDecision(
                    should_notify=True,
                    reason="slots_closed",
                    kind=AlertKind.SLOTS_CLOSED,
                    new_dates=[],
                    snapshot=snapshot,
                )
            return AlertDecision(
                should_notify=False,
                reason="slots_closed_notifications_disabled",
                kind=None,
                new_dates=[],
                snapshot=snapshot,
            )

        return AlertDecision(
            should_notify=False,
            reason="no_slots_available",
            kind=None,
            new_dates=[],
            snapshot=snapshot,
        )

    def record_observation(
        self,
        snapshot: AvailabilitySnapshot,
        *,
        notification_sent: bool = False,
        alert_kind: AlertKind | None = None,
        telegram_message_id: str | None = None,
        dry_run: bool = False,
        now: datetime | None = None,
    ) -> None:
        """Persist latest observed state and, if sent, update notification metadata and history."""
        current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        with self._lock:
            prev_row = self._conn.execute(
                "SELECT * FROM stream_state WHERE stream_key = ?",
                (snapshot.stream_key,),
            ).fetchone()
            prev = self._row_to_state(prev_row) if prev_row is not None else None

            if not snapshot.available:
                notified_flag = 0
                last_notified_at = (
                    current_time.isoformat()
                    if notification_sent
                    else (prev.last_notified_at.isoformat() if prev and prev.last_notified_at else None)
                )
                last_notified_dates_json = "[]"
            elif notification_sent:
                notified_flag = 1
                last_notified_at = current_time.isoformat()
                last_notified_dates_json = json.dumps(snapshot.available_dates)
            else:
                notified_flag = (
                    1 if (prev is not None and prev.available and prev.notified_for_current_opening) else 0
                )
                last_notified_at = (
                    prev.last_notified_at.isoformat() if prev and prev.last_notified_at else None
                )
                last_notified_dates_json = json.dumps(prev.last_notified_dates if prev else [])

            self._conn.execute(
                """
                INSERT INTO stream_state (
                    stream_key, center, visa_type, visa_subtype, category,
                    available, available_dates_json, slot_count, booking_url,
                    source, note, last_checked_at,
                    notified_for_current_opening, last_notified_at, last_notified_dates_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(stream_key) DO UPDATE SET
                    center = excluded.center,
                    visa_type = excluded.visa_type,
                    visa_subtype = excluded.visa_subtype,
                    category = excluded.category,
                    available = excluded.available,
                    available_dates_json = excluded.available_dates_json,
                    slot_count = excluded.slot_count,
                    booking_url = excluded.booking_url,
                    source = excluded.source,
                    note = excluded.note,
                    last_checked_at = excluded.last_checked_at,
                    notified_for_current_opening = excluded.notified_for_current_opening,
                    last_notified_at = excluded.last_notified_at,
                    last_notified_dates_json = excluded.last_notified_dates_json
                """,
                (
                    snapshot.stream_key,
                    snapshot.center.value,
                    snapshot.visa_type,
                    snapshot.visa_subtype,
                    snapshot.category,
                    1 if snapshot.available else 0,
                    json.dumps(snapshot.available_dates),
                    snapshot.slot_count,
                    snapshot.booking_url,
                    snapshot.source,
                    snapshot.note,
                    snapshot.checked_at.isoformat(),
                    notified_flag,
                    last_notified_at,
                    last_notified_dates_json,
                ),
            )

            if notification_sent and alert_kind is not None:
                self._conn.execute(
                    """
                    INSERT INTO alert_history (
                        stream_key, center, kind, dates_json, sent_at, telegram_message_id, dry_run
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        snapshot.stream_key,
                        snapshot.center.value,
                        alert_kind.value,
                        json.dumps(snapshot.available_dates),
                        current_time.isoformat(),
                        telegram_message_id,
                        1 if dry_run else 0,
                    ),
                )

            self._conn.commit()

    @staticmethod
    def _row_to_state(row: sqlite3.Row) -> StoredStreamState:
        return StoredStreamState(
            stream_key=row["stream_key"],
            center=row["center"],
            visa_type=row["visa_type"],
            visa_subtype=row["visa_subtype"],
            category=row["category"],
            available=bool(row["available"]),
            available_dates=json.loads(row["available_dates_json"]),
            slot_count=row["slot_count"],
            booking_url=row["booking_url"],
            source=row["source"],
            note=row["note"],
            last_checked_at=_parse_iso_utc(row["last_checked_at"]) or datetime.now(timezone.utc),
            notified_for_current_opening=bool(row["notified_for_current_opening"]),
            last_notified_at=_parse_iso_utc(row["last_notified_at"]),
            last_notified_dates=json.loads(row["last_notified_dates_json"]),
        )
