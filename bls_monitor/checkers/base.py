"""Abstract base interface for pluggable availability checkers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from bls_monitor.models import AvailabilitySnapshot, OperationalNotice


@dataclass
class CheckerResult:
    """Output returned by one checker cycle."""

    snapshots: list[AvailabilitySnapshot] = field(default_factory=list)
    notices: list[OperationalNotice] = field(default_factory=list)
    backoff_seconds: int | None = None


class BaseChecker(ABC):
    """Contract for any pluggable BLS availability source.

    Implementations must only access authorized endpoints or user-provided data feeds.
    Do not implement automated CAPTCHA solving or anti-bot bypass logic.
    """

    name: str = "base"

    @abstractmethod
    async def check(self) -> CheckerResult:
        """Collect availability snapshots and optional operational notices."""

    async def aclose(self) -> None:
        """Release any underlying resources."""
        return None
