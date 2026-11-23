"""Vercel serverless FastAPI entrypoint for BLS Morocco Telegram Monitor."""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Ensure repository root is importable in serverless environments
_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# Vercel's deployment filesystem is read-only; SQLite must live in /tmp
os.environ.setdefault("STATE_DB_PATH", "/tmp/state.db")

from bls_monitor.server import create_app  # noqa: E402

app = create_app(enable_background_poller=False)
