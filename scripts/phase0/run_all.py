"""Run every Phase 0 check and print a summary.

Usage:
    python scripts/phase0/run_all.py               # all checks (Gmail opens a browser, runs last)
    python scripts/phase0/run_all.py --skip gmail  # skip some checks
"""

import argparse
import importlib
import sys

from _common import run

CHECKS = {
    "secret": "check_secret",
    "jev": "check_jev",
    "openai": "check_openai",
    "telegram": "check_telegram",
    "whatsapp": "check_whatsapp",
    "smtp": "check_smtp",
    "gmail": "check_gmail",
}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip", nargs="*", default=[], choices=list(CHECKS))
    args = parser.parse_args()

    results = {}
    for key, module_name in CHECKS.items():
        if key in args.skip:
            results[key] = "skipped"
            continue
        module = importlib.import_module(module_name)
        results[key] = run(module.check, module.NAME)

    from agent.tracing import flush

    flush()  # send pending LangSmith traces
    print("\n=== Summary ===")
    for key, status in results.items():
        print(f"  {key:<9} {status.upper()}")
    sys.exit(1 if "fail" in results.values() else 0)


if __name__ == "__main__":
    main()
