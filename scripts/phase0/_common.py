"""Shared helpers for the Phase 0 check scripts."""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")
if str(ROOT) not in sys.path:  # allow `import agent...` (tracing helpers)
    sys.path.insert(0, str(ROOT))

try:  # Windows consoles: allow non-ASCII email subjects to print
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


class Skip(Exception):
    """Raised when a check can't run because configuration is missing."""


def env(name: str, required: bool = True, default: str | None = None) -> str | None:
    value = os.getenv(name)
    value = value.strip() if value else ""
    if not value:
        if required:
            raise Skip(f"{name} is not set in .env")
        return default
    return value


def run(check, name: str) -> str:
    """Run one check and print a single result line. Returns ok | skip | fail."""
    print(f"\n=== {name} ===")
    try:
        detail = check()
        print(f"[OK]   {name}: {detail}")
        return "ok"
    except Skip as exc:
        print(f"[SKIP] {name}: {exc}")
        return "skip"
    except Exception as exc:  # report every failure, don't crash the runner
        print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")
        return "fail"


def main(check, name: str) -> None:
    status = run(check, name)
    from agent.tracing import flush

    flush()
    sys.exit(1 if status == "fail" else 0)
