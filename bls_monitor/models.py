"""Domain models for BLS Morocco appointment monitoring."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class MoroccoCenter(str, Enum):
    """Official BLS Spain Visa application centers in Morocco."""

    CASABLANCA = "Casablanca"
    RABAT = "Rabat"
    TANGIER = "Tangier"
    TETOUAN = "Tetouan"
    NADOR = "Nador"
    AGADIR = "Agadir"

    @classmethod
    def parse(cls, value: str | MoroccoCenter) -> MoroccoCenter:
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            raise ValueError(f"Invalid center value: {value!r}")

        cleaned = value.strip().lower()
        aliases: dict[str, MoroccoCenter] = {
            "casablanca": cls.CASABLANCA,
            "casa": cls.CASABLANCA,
            "rabat": cls.RABAT,
            "tangier": cls.TANGIER,
            "tanger": cls.TANGIER,
            "tetouan": cls.TETOUAN,
            "tétouan": cls.TETOUAN,
            "nador": cls.NADOR,
            "agadir": cls.AGADIR,
        }
        if cleaned in aliases:
            return aliases[cleaned]
        valid = ", ".join(c.value for c in cls)
        raise ValueError(f"Unknown BLS Morocco center {value!r}. Expected one of: {valid}")


ALL_MOROCCO_CENTERS: tuple[MoroccoCenter, ...] = tuple(MoroccoCenter)


class AlertKind(str, Enum):
    """Type of availability transition triggering a notification."""

    SLOTS_OPENED = "slots_opened"
    NEW_DATES_ADDED = "new_dates_added"
    SLOTS_STILL_OPEN = "slots_still_open"
    SLOTS_CLOSED = "slots_closed"


class AvailabilitySnapshot(BaseModel):
    """Normalized observation of appointment availability for one BLS stream."""

    center: MoroccoCenter
    visa_type: str = Field(default="Schengen", min_length=1, max_length=64)
    visa_subtype: str = Field(default="Tourism", min_length=1, max_length=64)
    category: str = Field(default="Normal", min_length=1, max_length=64)
    available: bool = False
    available_dates: list[str] = Field(default_factory=list)
    slot_count: int | None = Field(default=None, ge=0)
    booking_url: str | None = None
    source: str = Field(default="webhook", min_length=1, max_length=64)
    note: str | None = Field(default=None, max_length=500)
    checked_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @model_validator(mode="before")
    @classmethod
    def _infer_available_when_omitted(cls, data: Any) -> Any:
        if isinstance(data, dict) and "available" not in data:
            dates = data.get("available_dates") or []
            slot_count = data.get("slot_count")
            data = {
                **data,
                "available": bool(dates) or (isinstance(slot_count, int) and slot_count > 0),
            }
        return data

    @field_validator("center", mode="before")
    @classmethod
    def _validate_center(cls, value: Any) -> MoroccoCenter:
        return MoroccoCenter.parse(value)

    @field_validator("visa_type", "visa_subtype", "category", "source")
    @classmethod
    def _strip_strings(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be empty or whitespace")
        return cleaned

    @field_validator("available_dates")
    @classmethod
    def _normalize_dates(cls, dates: list[str]) -> list[str]:
        unique = {d.strip() for d in dates if isinstance(d, str) and d.strip()}
        return sorted(unique)

    @field_validator("checked_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def _align_closed_dates(self) -> AvailabilitySnapshot:
        if not self.available:
            self.available_dates = []
            if self.slot_count is not None:
                self.slot_count = 0
        return self

    @property
    def stream_key(self) -> str:
        """Canonical identifier for deduplicating a specific center/visa/category tuple."""
        return "|".join(
            [
                self.center.value.lower(),
                self.visa_type.lower(),
                self.visa_subtype.lower(),
                self.category.lower(),
            ]
        )


class AlertDecision(BaseModel):
    """Result of comparing an incoming snapshot against previous state."""

    should_notify: bool
    reason: str
    kind: AlertKind | None = None
    new_dates: list[str] = Field(default_factory=list)
    snapshot: AvailabilitySnapshot


class OperationalNotice(BaseModel):
    """Operational status or attention notice (e.g., CAPTCHA prompt or expired session)."""

    title: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=1000)
    center: MoroccoCenter | None = None
    severity: Literal["info", "warning", "error"] = "warning"
    source: str = Field(default="system", min_length=1, max_length=64)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @field_validator("center", mode="before")
    @classmethod
    def _validate_optional_center(cls, value: Any) -> MoroccoCenter | None:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        return MoroccoCenter.parse(value)

    @field_validator("created_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
