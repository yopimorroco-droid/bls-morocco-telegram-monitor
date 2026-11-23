"""Pluggable checker registry."""

from __future__ import annotations

from bls_monitor.checkers.base import BaseChecker, CheckerResult
from bls_monitor.checkers.http_json import HttpJsonChecker
from bls_monitor.checkers.mock import MockChecker
from bls_monitor.config import Settings

__all__ = ["BaseChecker", "CheckerResult", "HttpJsonChecker", "MockChecker", "build_checker"]


def build_checker(settings: Settings) -> BaseChecker | None:
    """Instantiate the configured pluggable checker, or None for webhook-only mode."""
    if settings.checker_mode == "none":
        return None
    if settings.checker_mode == "mock":
        return MockChecker()
    if settings.checker_mode == "http_json":
        if not settings.http_json_url:
            raise ValueError("HTTP_JSON_URL must be configured when CHECKER_MODE=http_json")
        return HttpJsonChecker(
            url=settings.http_json_url,
            auth_header=settings.http_json_auth_header,
            timeout_seconds=settings.http_json_timeout_seconds,
        )
    raise ValueError(f"Unsupported checker mode: {settings.checker_mode!r}")
