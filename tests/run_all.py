"""Run every check in this directory.

Usage::

    python tests/run_all.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent


def run(label: str, argv: list[str]) -> bool:
    print(f"\n{'=' * 60}\n{label}\n{'=' * 60}")
    result = subprocess.run(argv, cwd=REPO_ROOT)
    ok = result.returncode == 0
    print(f"-> {label}: {'PASS' if ok else 'FAIL'}")
    return ok


def main() -> int:
    checks = [
        ("Night 0 replay (in process)", [sys.executable, "tests/replay_night0.py", "--in-process"]),
        ("Own night scenarios", [sys.executable, "tests/test_night_scenarios.py"]),
    ]
    results = [(label, run(label, argv)) for label, argv in checks]
    passed = sum(1 for _, ok in results if ok)
    print(f"\n{passed}/{len(results)} check groups passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
