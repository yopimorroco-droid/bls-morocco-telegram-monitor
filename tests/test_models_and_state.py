"""Unit tests for domain models, filters, and SQLite state deduplication."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from bls_monitor.config import Settings
from bls_monitor.models import ALL_MOROCCO_CENTERS, AlertKind, AvailabilitySnapshot, MoroccoCenter
from bls_monitor.state import StateStore


def test_morocco_center_parsing_and_aliases() -> None:
    assert len(ALL_MOROCCO_CENTERS) == 6
    assert MoroccoCenter.parse("casablanca") is MoroccoCenter.CASABLANCA
    assert MoroccoCenter.parse("  Casa ") is MoroccoCenter.CASABLANCA
    assert MoroccoCenter.parse("Tanger") is MoroccoCenter.TANGIER
    assert MoroccoCenter.parse("Tétouan") is MoroccoCenter.TETOUAN
    assert MoroccoCenter.parse("NADOR") is MoroccoCenter.NADOR
    assert MoroccoCenter.parse("Agadir") is MoroccoCenter.AGADIR
    assert MoroccoCenter.parse("Rabat") is MoroccoCenter.RABAT

    with pytest.raises(ValueError):
        MoroccoCenter.parse("Marrakech")


def test_snapshot_normalization_and_inference() -> None:
    snap = AvailabilitySnapshot(
        center="tanger",
        available_dates=["2026-12-10", "2026-12-08", "2026-12-10"],
    )
    assert snap.center is MoroccoCenter.TANGIER
    assert snap.available is True
    assert snap.available_dates == ["2026-12-08", "2026-12-10"]

    closed = AvailabilitySnapshot(
        center="Rabat",
        available=False,
        available_dates=["2026-12-10"],
        slot_count=3,
    )
    assert closed.available is False
    assert closed.available_dates == []
    assert closed.slot_count == 0


def test_settings_filters() -> None:
    settings = Settings(
        enabled_centers=frozenset({MoroccoCenter.CASABLANCA, MoroccoCenter.RABAT}),
        enabled_visa_types=frozenset({"schengen"}),
        enabled_categories=frozenset({"normal"}),
    )
    matching = AvailabilitySnapshot(
        center="Casablanca", visa_type="Schengen", category="Normal", available=True
    )
    wrong_center = AvailabilitySnapshot(
        center="Agadir", visa_type="Schengen", category="Normal", available=True
    )
    wrong_category = AvailabilitySnapshot(
        center="Casablanca", visa_type="Schengen", category="Prime Time", available=True
    )
    assert settings.matches_filters(matching) is True
    assert settings.matches_filters(wrong_center) is False
    assert settings.matches_filters(wrong_category) is False


def test_cloud_port_env_defaults_host_to_all_interfaces(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WEBHOOK_HOST", raising=False)
    monkeypatch.delenv("WEBHOOK_PORT", raising=False)
    monkeypatch.setenv("PORT", "10000")

    cfg = Settings.from_env()
    assert cfg.webhook_port == 10000
    assert cfg.webhook_host == "0.0.0.0"

    monkeypatch.setenv("WEBHOOK_HOST", "127.0.0.1")
    monkeypatch.setenv("WEBHOOK_PORT", "9090")
    cfg_override = Settings.from_env()
    assert cfg_override.webhook_port == 9090
    assert cfg_override.webhook_host == "127.0.0.1"


def test_state_deduplication_and_transitions() -> None:
    store = StateStore(":memory:")
    t0 = datetime(2026, 11, 23, 10, 0, 0, tzinfo=timezone.utc)

    # 1. Initial closed state -> no alert
    s_closed = AvailabilitySnapshot(center="Casablanca", available=False, checked_at=t0)
    d0 = store.evaluate_snapshot(s_closed, cooldown_seconds=300, notify_on_closed=False, now=t0)
    assert d0.should_notify is False
    store.record_observation(s_closed, notification_sent=False, now=t0)

    # 2. Slots open -> SLOTS_OPENED alert
    t1 = t0 + timedelta(seconds=30)
    s_open = AvailabilitySnapshot(
        center="Casablanca", available=True, available_dates=["2026-12-05"], checked_at=t1
    )
    d1 = store.evaluate_snapshot(s_open, cooldown_seconds=300, notify_on_closed=False, now=t1)
    assert d1.should_notify is True
    assert d1.kind is AlertKind.SLOTS_OPENED
    assert d1.new_dates == ["2026-12-05"]

    # Simulate failed Telegram delivery first -> next evaluation must STILL notify!
    store.record_observation(s_open, notification_sent=False, now=t1)
    t1_retry = t1 + timedelta(seconds=10)
    d1_retry = store.evaluate_snapshot(s_open, cooldown_seconds=300, notify_on_closed=False, now=t1_retry)
    assert d1_retry.should_notify is True
    assert d1_retry.kind is AlertKind.SLOTS_OPENED

    # Record successful delivery
    store.record_observation(
        s_open,
        notification_sent=True,
        alert_kind=d1_retry.kind,
        telegram_message_id="101",
        now=t1_retry,
    )

    # 3. Same dates within cooldown -> suppressed
    t2 = t1_retry + timedelta(seconds=60)
    d2 = store.evaluate_snapshot(s_open, cooldown_seconds=300, notify_on_closed=False, now=t2)
    assert d2.should_notify is False
    assert d2.reason == "within_cooldown_no_new_dates"

    # 4. New date appears within cooldown -> NEW_DATES_ADDED alert immediately
    t3 = t2 + timedelta(seconds=30)
    s_more = AvailabilitySnapshot(
        center="Casablanca",
        available=True,
        available_dates=["2026-12-05", "2026-12-06"],
        checked_at=t3,
    )
    d3 = store.evaluate_snapshot(s_more, cooldown_seconds=300, notify_on_closed=False, now=t3)
    assert d3.should_notify is True
    assert d3.kind is AlertKind.NEW_DATES_ADDED
    assert d3.new_dates == ["2026-12-06"]
    store.record_observation(
        s_more, notification_sent=True, alert_kind=d3.kind, telegram_message_id="102", now=t3
    )

    # 5. Cooldown elapses with same dates -> SLOTS_STILL_OPEN
    t4 = t3 + timedelta(seconds=301)
    d4 = store.evaluate_snapshot(s_more, cooldown_seconds=300, notify_on_closed=False, now=t4)
    assert d4.should_notify is True
    assert d4.kind is AlertKind.SLOTS_STILL_OPEN

    # 6. Slots close -> notify only when notify_on_closed=True
    t5 = t4 + timedelta(seconds=10)
    s_closed_again = AvailabilitySnapshot(center="Casablanca", available=False, checked_at=t5)
    d5_off = store.evaluate_snapshot(
        s_closed_again, cooldown_seconds=300, notify_on_closed=False, now=t5
    )
    assert d5_off.should_notify is False
    d5_on = store.evaluate_snapshot(
        s_closed_again, cooldown_seconds=300, notify_on_closed=True, now=t5
    )
    assert d5_on.should_notify is True
    assert d5_on.kind is AlertKind.SLOTS_CLOSED
    store.record_observation(s_closed_again, notification_sent=False, now=t5)

    # 7. Re-opening immediately after closing -> SLOTS_OPENED regardless of cooldown
    t6 = t5 + timedelta(seconds=5)
    d6 = store.evaluate_snapshot(s_open, cooldown_seconds=300, notify_on_closed=False, now=t6)
    assert d6.should_notify is True
    assert d6.kind is AlertKind.SLOTS_OPENED

    assert len(store.list_recent_alerts()) == 2
    store.close()
