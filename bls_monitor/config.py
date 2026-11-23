"""Environment-driven configuration for BLS Morocco Telegram Monitor."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

from bls_monitor.models import ALL_MOROCCO_CENTERS, AvailabilitySnapshot, MoroccoCenter

CheckerMode = Literal["none", "mock", "http_json"]


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(raw: str | None, default: int, *, minimum: int | None = None, maximum: int | None = None) -> int:
    if raw is None or raw.strip() == "":
        value = default
    else:
        value = int(raw.strip())
    if minimum is not None and value < minimum:
        raise ValueError(f"Expected integer >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ValueError(f"Expected integer <= {maximum}, got {value}")
    return value


def _parse_optional_int(raw: str | None) -> int | None:
    if raw is None or raw.strip() == "":
        return None
    return int(raw.strip())


def _parse_csv_lower(raw: str | None) -> frozenset[str]:
    if not raw or not raw.strip():
        return frozenset()
    return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())


def _parse_csv_raw(raw: str | None) -> frozenset[str]:
    if not raw or not raw.strip():
        return frozenset()
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def _parse_centers(raw: str | None) -> frozenset[MoroccoCenter]:
    if not raw or not raw.strip():
        return frozenset(ALL_MOROCCO_CENTERS)
    return frozenset(MoroccoCenter.parse(part) for part in raw.split(",") if part.strip())


@dataclass(frozen=True)
class Settings:
    """Application settings loaded from environment variables or a .env file."""

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_thread_id: int | None = None
    telegram_admin_chat_id: str | None = None
    dry_run: bool = True

    enabled_centers: frozenset[MoroccoCenter] = frozenset(ALL_MOROCCO_CENTERS)
    enabled_visa_types: frozenset[str] = frozenset()
    enabled_categories: frozenset[str] = frozenset()

    cooldown_seconds: int = 300
    notify_on_closed: bool = False
    booking_portal_url: str = "https://morocco.blsinternational.com/"

    checker_mode: CheckerMode = "none"
    poll_interval_seconds: int = 60
    http_json_url: str | None = None
    http_json_auth_header: str | None = None
    http_json_timeout_seconds: int = 15

    webhook_host: str = "127.0.0.1"
    webhook_port: int = 8080
    webhook_secret: str | None = None

    telegram_webhook_secret: str | None = None
    allowed_forwarder_ids: frozenset[str] = frozenset()
    source_channel_ids: frozenset[str] = frozenset()
    source_public_channel: str | None = None
    first_run_forward_latest: int = 1
    public_sync_dedup_seconds: int = 900
    channel_title: str = "Alert Rendez-vous BLS Maroc"
    channel_handle: str = "@blsmaroc2026"

    state_db_path: Path = Path("data/state.db")
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env_file: str | Path | None = None) -> Settings:
        if env_file is not None:
            load_dotenv(dotenv_path=env_file, override=False)
        else:
            load_dotenv(override=False)

        checker_mode_raw = (os.getenv("CHECKER_MODE") or "none").strip().lower()
        if checker_mode_raw not in {"none", "mock", "http_json"}:
            raise ValueError(
                f"Invalid CHECKER_MODE={checker_mode_raw!r}. Must be one of: none, mock, http_json"
            )
        checker_mode: CheckerMode = checker_mode_raw  # type: ignore[assignment]

        admin_chat = (os.getenv("TELEGRAM_ADMIN_CHAT_ID") or "").strip() or None
        webhook_secret = (os.getenv("WEBHOOK_SECRET") or "").strip() or None
        tg_webhook_secret = (os.getenv("TELEGRAM_WEBHOOK_SECRET") or "").strip() or None
        allowed_forwarders = _parse_csv_raw(os.getenv("ALLOWED_FORWARDER_IDS"))
        if admin_chat:
            allowed_forwarders = frozenset({*allowed_forwarders, admin_chat})
        source_channels = _parse_csv_raw(os.getenv("SOURCE_CHANNEL_IDS"))
        source_public_channel = (os.getenv("SOURCE_PUBLIC_CHANNEL") or "").strip() or None
        http_json_url = (os.getenv("HTTP_JSON_URL") or "").strip() or None
        http_json_auth = (os.getenv("HTTP_JSON_AUTH_HEADER") or "").strip() or None

        return cls(
            telegram_bot_token=(os.getenv("TELEGRAM_BOT_TOKEN") or "").strip(),
            telegram_chat_id=(os.getenv("TELEGRAM_CHAT_ID") or "").strip(),
            telegram_thread_id=_parse_optional_int(os.getenv("TELEGRAM_THREAD_ID")),
            telegram_admin_chat_id=admin_chat,
            dry_run=_parse_bool(os.getenv("DRY_RUN"), default=True),
            enabled_centers=_parse_centers(os.getenv("ENABLED_CENTERS")),
            enabled_visa_types=_parse_csv_lower(os.getenv("ENABLED_VISA_TYPES")),
            enabled_categories=_parse_csv_lower(os.getenv("ENABLED_CATEGORIES")),
            cooldown_seconds=_parse_int(os.getenv("COOLDOWN_SECONDS"), 300, minimum=0),
            notify_on_closed=_parse_bool(os.getenv("NOTIFY_ON_CLOSED"), default=False),
            booking_portal_url=(
                os.getenv("BOOKING_PORTAL_URL") or "https://morocco.blsinternational.com/"
            ).strip(),
            checker_mode=checker_mode,
            poll_interval_seconds=_parse_int(os.getenv("POLL_INTERVAL_SECONDS"), 60, minimum=5),
            http_json_url=http_json_url,
            http_json_auth_header=http_json_auth,
            http_json_timeout_seconds=_parse_int(
                os.getenv("HTTP_JSON_TIMEOUT_SECONDS"), 15, minimum=1, maximum=120
            ),
            webhook_host=(
                os.getenv("WEBHOOK_HOST") or ("0.0.0.0" if os.getenv("PORT") else "127.0.0.1")
            ).strip(),
            webhook_port=_parse_int(
                os.getenv("WEBHOOK_PORT") or os.getenv("PORT"),
                8080,
                minimum=1,
                maximum=65535,
            ),
            webhook_secret=webhook_secret,
            telegram_webhook_secret=tg_webhook_secret,
            allowed_forwarder_ids=allowed_forwarders,
            source_channel_ids=source_channels,
            source_public_channel=source_public_channel,
            first_run_forward_latest=_parse_int(
                os.getenv("FIRST_RUN_FORWARD_LATEST"), 1, minimum=0, maximum=10
            ),
            public_sync_dedup_seconds=_parse_int(
                os.getenv("PUBLIC_SYNC_DEDUP_SECONDS"), 900, minimum=0
            ),
            channel_title=(os.getenv("CHANNEL_TITLE") or "Alert Rendez-vous BLS Maroc").strip(),
            channel_handle=(os.getenv("CHANNEL_HANDLE") or "@blsmaroc2026").strip(),
            state_db_path=Path((os.getenv("STATE_DB_PATH") or "data/state.db").strip()),
            log_level=(os.getenv("LOG_LEVEL") or "INFO").strip().upper(),
        )

    def matches_filters(self, snapshot: AvailabilitySnapshot) -> bool:
        """Check whether a snapshot matches configured center/visa/category filters."""
        if snapshot.center not in self.enabled_centers:
            return False
        if self.enabled_visa_types and snapshot.visa_type.lower() not in self.enabled_visa_types:
            return False
        if self.enabled_categories and snapshot.category.lower() not in self.enabled_categories:
            return False
        return True

    def validate_for_live_telegram(self) -> None:
        """Ensure required Telegram credentials are present when DRY_RUN is false."""
        if self.dry_run:
            return
        if not self.telegram_bot_token or "replace-with-your-bot-token" in self.telegram_bot_token:
            raise ValueError("TELEGRAM_BOT_TOKEN must be configured when DRY_RUN=false")
        if not self.telegram_chat_id:
            raise ValueError("TELEGRAM_CHAT_ID must be configured when DRY_RUN=false")
