"""Mock availability checker for local testing and demonstrations."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bls_monitor.checkers.base import BaseChecker, CheckerResult
from bls_monitor.models import ALL_MOROCCO_CENTERS, AvailabilitySnapshot, MoroccoCenter


class MockChecker(BaseChecker):
    """Simulates periodic appointment openings across all 6 Morocco centers."""

    name = "mock"

    def __init__(self) -> None:
        self._tick = 0

    async def check(self) -> CheckerResult:
        self._tick += 1
        now = datetime.now(timezone.utc)
        active_center: MoroccoCenter = ALL_MOROCCO_CENTERS[(self._tick - 1) % len(ALL_MOROCCO_CENTERS)]
        base_day = (now + timedelta(days=7)).date()

        snapshots: list[AvailabilitySnapshot] = []
        for center in ALL_MOROCCO_CENTERS:
            is_open = center == active_center
            dates = (
                [
                    (base_day + timedelta(days=1)).isoformat(),
                    (base_day + timedelta(days=3)).isoformat(),
                ]
                if is_open
                else []
            )
            snapshots.append(
                AvailabilitySnapshot(
                    center=center,
                    visa_type="Schengen",
                    visa_subtype="Tourism",
                    category="Normal",
                    available=is_open,
                    available_dates=dates,
                    slot_count=len(dates) * 2 if is_open else 0,
                    source=self.name,
                    note="Simulated slot opening from MockChecker" if is_open else None,
                    checked_at=now,
                )
            )
        return CheckerResult(snapshots=snapshots)
