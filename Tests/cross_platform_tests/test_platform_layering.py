"""Platform-layering ratchet tests.

Walks ``src/semabridge`` outside the permitted platform-specific directories
(``sql_builders``, ``window_builders``, ``executors``, ``parity_engines``,
``governance/drift/adapters``, ``core/engine/deployment``, ``connectors``,
``sources``) and checks for platform names (``snowflake``, ``databricks``,
``fabric``, ``power bi``) in code identifiers and non-docstring string literals.

Acts as a strict ratchet against ``platform_layering_baseline.json``:
- Fails if any NEW file outside the allowlist introduces platform references.
- Fails if any existing file's platform-reference count increases above baseline.
"""
from __future__ import annotations

import io
import json
import re
import tokenize
from pathlib import Path
from typing import Dict, List, Tuple

ALLOW_SUBPATHS = (
    "sql_builders",
    "window_builders",
    "executors",
    "parity_engines",
    "governance/drift/adapters",
    "core/engine/deployment",
    "connectors",
    "sources",
)
PLATFORM_RE = re.compile(r"\b(snowflake|databricks|fabric|power\s*bi)\b", re.I)
BASELINE_PATH = Path(__file__).resolve().parent / "platform_layering_baseline.json"


def is_allowed_platform_path(rel_posix: str) -> bool:
    return any(f"/{sub}/" in f"/{rel_posix}" or rel_posix.endswith(f"/{sub}") for sub in ALLOW_SUBPATHS)


def scan_platform_references(src_root: Path) -> Dict[str, List[Tuple[int, str, str]]]:
    """Return {relative_posix_path: [(line, matched_platform, token_preview), ...]} outside allowlist."""
    hits_by_file: Dict[str, List[Tuple[int, str, str]]] = {}
    for p in sorted(src_root.rglob("*.py")):
        rel = p.relative_to(src_root.parent.parent).as_posix()
        if is_allowed_platform_path(rel):
            continue
        src = p.read_text(encoding="utf-8", errors="replace")
        file_hits: List[Tuple[int, str, str]] = []
        try:
            tokens = list(tokenize.generate_tokens(io.StringIO(src).readline))
            prev_type = None
            for tok in tokens:
                if tok.type == tokenize.COMMENT:
                    continue
                if tok.type == tokenize.STRING and prev_type in (
                    tokenize.INDENT,
                    tokenize.DEDENT,
                    tokenize.NEWLINE,
                    tokenize.NL,
                    None,
                    tokenize.ENCODING,
                ):
                    prev_type = tok.type
                    continue
                if tok.type in (tokenize.NAME, tokenize.STRING):
                    m = PLATFORM_RE.search(tok.string)
                    if m:
                        file_hits.append((tok.start[0], m.group(0), tok.string[:60]))
                prev_type = tok.type
        except tokenize.TokenError:
            pass
        if file_hits:
            hits_by_file[rel] = file_hits
    return hits_by_file


def test_platform_layering_ratchet():
    """Fail if any new file or increased count of platform references appears outside the allowlist."""
    src_root = Path(__file__).resolve().parents[2] / "src" / "semabridge"
    baseline: Dict[str, int] = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    current = {rel: len(hits) for rel, hits in scan_platform_references(src_root).items()}

    new_files = sorted(f for f in current if f not in baseline)
    regressions = sorted(
        (f, baseline[f], current[f])
        for f in current
        if f in baseline and current[f] > baseline[f]
    )

    assert not new_files, f"New file(s) outside allowlist contain platform names: {new_files}"
    assert not regressions, (
        "Platform-name hit count increased in file(s) outside allowlist: "
        + ", ".join(f"{f}: {old}->{new}" for f, old, new in regressions)
    )
