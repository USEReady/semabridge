"""Platform-layering audit tests.

Walks ``src/semabridge`` outside the four permitted platform-specific
directories (``sql_builders``, ``window_builders``, ``executors``,
``parity_engines``) and checks for platform names (``snowflake``,
``databricks``, ``fabric``, ``power bi``) in code tokens and non-docstring
string literals.
"""
from __future__ import annotations

import io
import re
import tokenize
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

PERMITTED_DIRS = frozenset({"sql_builders", "window_builders", "executors", "parity_engines"})
PLATFORM_RE = re.compile(r"\b(snowflake|databricks|fabric|power\s*bi)\b", re.I)


def scan_platform_references(src_root: Path) -> Dict[str, List[Tuple[int, str, str]]]:
    """Return {relative_path: [(line, matched_platform, token_preview), ...]} outside permitted dirs."""
    hits_by_file: Dict[str, List[Tuple[int, str, str]]] = {}
    for p in sorted(src_root.rglob("*.py")):
        if any(part in PERMITTED_DIRS for part in p.parts):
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
            rel = str(p.relative_to(src_root.parent.parent)).replace("\\", "/")
            hits_by_file[rel] = file_hits
    return hits_by_file


@pytest.mark.xfail(
    strict=False,
    reason="Baseline layering audit: 225 files outside the 4 permitted dirs currently reference platform names.",
)
def test_no_platform_names_outside_permitted_directories():
    """HLD layering rule: no platform names in code outside sql_builders/window_builders/executors/parity_engines."""
    src_root = Path(__file__).resolve().parents[2] / "src" / "semabridge"
    hits = scan_platform_references(src_root)
    summary = ", ".join(f"{k} ({len(v)})" for k, v in list(hits.items())[:10])
    assert hits == {}, f"Found platform references in {len(hits)} files: {summary}"
