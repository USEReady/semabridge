#!/usr/bin/env python3
"""Fail CI when a test is skipped for an undocumented reason.

Parses the ``-rs`` short summary of a pytest log, prints skip counts per reason and exits 1
if any reason does not match ALLOWED_REASON_PATTERNS. Every allowed pattern must say why the
skip is legitimate in CI.

    python Scripts/verify_ci_skips.py pytest-output.log
"""

from __future__ import annotations

import re
import sys
from collections import defaultdict
from pathlib import Path

ALLOWED_REASON_PATTERNS: tuple[str, ...] = (
    # Live tests against real Fabric / Snowflake / Databricks need credentials CI does not hold.
    r"SEMABRIDGE_LIVE_TESTS",
    r"needs a real external service",
    # Wall-clock timing tests only run in the nightly slow lane.
    r"SEMABRIDGE_SLOW_TESTS",
    r"wall-clock timing test",
    r"got empty parameter set",
    # Customer Power BI files are not in the repository; run locally with SEMABRIDGE_GOLDEN_PBIX_DIR.
    r"SEMABRIDGE_GOLDEN_PBIX_DIR",
    r"\.pbix not available",
    r"Sample \.pbix fixture not present",
    # Databricks writer: one-to-many case only renders when the planner places the measure there.
    r"planner did not compose this measure \(placement rules\)",
)

_SKIP_LINE = re.compile(r"^SKIPPED\s+\[\d+\]\s+(?P<loc>[^:]+(?::\d+)?):\s*(?P<reason>.*)$")
_SKIP_COUNT = re.compile(r"^SKIPPED\s+\[(?P<n>\d+)\]")


def collect_skips(text: str) -> dict[str, list[str]]:
    skips: dict[str, list[str]] = defaultdict(list)
    for raw in text.splitlines():
        line = raw.strip()
        match = _SKIP_LINE.match(line)
        if not match:
            continue
        count = int(_SKIP_COUNT.match(line).group("n"))  # type: ignore[union-attr]
        reason = match.group("reason").strip() or "No reason provided"
        skips[reason].extend([match.group("loc").strip()] * count)
    return skips


def is_allowed(reason: str) -> bool:
    return any(re.search(pat, reason, re.IGNORECASE) for pat in ALLOWED_REASON_PATTERNS)


def verify(log_path: Path) -> int:
    if not log_path.exists():
        print(f"ERROR: pytest log not found: {log_path}", file=sys.stderr)
        return 1
    skips = collect_skips(log_path.read_text(encoding="utf-8", errors="replace"))
    print(f"Skipped tests: {sum(len(v) for v in skips.values())} ({len(skips)} distinct reasons)")
    disallowed = {r: locs for r, locs in skips.items() if not is_allowed(r)}
    for reason, locs in sorted(skips.items(), key=lambda kv: -len(kv[1])):
        tag = "ALLOWED" if reason not in disallowed else "DISALLOWED"
        print(f"  [{tag}] ({len(locs)}) {reason}")
    if disallowed:
        print("\nUndocumented skip reasons (add a documented pattern or fix the test):", file=sys.stderr)
        for reason, locs in disallowed.items():
            print(f"  '{reason}': {', '.join(sorted(set(locs))[:5])}", file=sys.stderr)
        return 1
    print("All skips are documented.")
    return 0


def main() -> int:
    return verify(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("pytest-output.log"))


if __name__ == "__main__":
    sys.exit(main())
