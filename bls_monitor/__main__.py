"""Allow running via `python -m bls_monitor`."""

from bls_monitor.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
