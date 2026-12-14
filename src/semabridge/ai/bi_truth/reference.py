"""Where BI-Truth's expected answers come from.

* ``PowerBIDaxEngine``   - Power BI Desktop, DAX through the existing executor;
* ``ManualReferenceEngine`` - Power BI values a user entered for a question;
* ``BaselineReferenceEngine`` - the approved, frozen answer of a question
  (regression; Power BI parity only when the baseline came from Power BI).

A missing answer is never a mismatch: ``for_case`` returns None and the run
marks the case inconclusive.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from semabridge.ai.bi_truth.base import ReferenceEngine, TableResult

DRIVER_HINT = ("install 'pythonnet' in the SemaBridge environment (Power BI Desktop already provides the "
               "ADOMD.NET client it loads)")
MEASURES_DAX = 'EVALUATE SELECTCOLUMNS(INFO.MEASURES(), "name", [Name])'


def _driver_available() -> Tuple[bool, str]:
    for module in ("pyadomd", "clr"):
        try:
            __import__(module)
            return True, module
        except Exception:
            continue
    return False, f"no ADOMD.NET driver: {DRIVER_HINT}"


def _rows_result(rows: List[Dict[str, Any]], sliced: bool, query: str) -> TableResult:
    cols = ["dim", "value"] if sliced else ["value"]
    return TableResult(columns=cols, rows=[{c: r.get(c) for c in cols} for r in rows], query=query)


class PowerBIDaxEngine(ReferenceEngine):
    """Power BI Desktop (local Analysis Services). ``port`` picks one open
    Desktop file when several are open; without it the executor's own choice
    applies."""

    name = "Power BI Desktop"
    kind = "desktop"

    def __init__(self, port: Optional[int] = None) -> None:
        self.port = port

    def status(self) -> Tuple[bool, str]:
        from semabridge.reconciliation.dax_executor import discover_local_pbi_ports

        ok, detail = _driver_available()
        if not ok:
            return False, detail
        ports = [p["port"] for p in discover_local_pbi_ports()]
        if not ports:
            return False, "Power BI Desktop is not open (no local model found)"
        if self.port is not None and self.port not in ports:
            return False, f"Power BI Desktop port {self.port} is not open (open: {ports})"
        if self.port is None and len(ports) > 1:
            return True, f"several Power BI Desktop files are open (ports {ports}); the first is used unless one is chosen"
        return True, f"Power BI Desktop on port {self.port or ports[0]}"

    def for_case(self, case):
        """None (no Power BI answer) for a question that has no DAX, e.g. a column
        aggregation whose Power BI column name is not known."""
        dax = str(case.get("expected_dax") or "").strip()
        return self.run(dax) if dax else None

    def run(self, query: str) -> TableResult:
        from semabridge.reconciliation.dax_executor import DaxExecutionError, execute_dax

        try:
            res = execute_dax(query, backend="pbi_desktop", port=self.port)
        except DaxExecutionError as exc:
            return TableResult(error=str(exc), query=query)
        except Exception as exc:   # never let the reference crash a run
            return TableResult(error=f"{type(exc).__name__}: {exc}", query=query)
        return TableResult(columns=list(res.columns), rows=list(res.rows), query=query)


def port_matches(ports: Iterable[int], measure_labels: Iterable[str],
                 engine_for: Callable[[int], ReferenceEngine] = PowerBIDaxEngine) -> List[Dict[str, Any]]:
    """For each open Desktop port: how many of the deployed model's Power BI
    measure names that file has. Several files can be open and their database
    names are random ids, so this is how the right file is told apart."""
    wanted = {str(x).strip().casefold() for x in measure_labels if str(x or "").strip()}
    out = []
    for port in ports:
        res = engine_for(int(port)).run(MEASURES_DAX)
        if res.error:
            out.append({"port": int(port), "found": 0, "of": len(wanted), "error": res.error[:200]})
            continue
        have = {str(next(iter(r.values()), "")).strip().casefold() for r in res.rows}
        out.append({"port": int(port), "found": len(wanted & have), "of": len(wanted), "error": None})
    return out


def best_port(matches: List[Dict[str, Any]]) -> Optional[int]:
    """The port whose file has all the model's measures; None when no file (or
    more than one file) fully matches."""
    full = [m["port"] for m in matches if m.get("of") and m.get("found") == m.get("of")]
    return full[0] if len(full) == 1 else None


class ManualReferenceEngine(ReferenceEngine):
    """Power BI answers typed in by a user (one row for a total, one row per group
    for a breakdown). User-attested: shown as such, never as an extracted value."""

    name = "Values entered from Power BI"
    kind = "manual"
    runs_queries = False

    def status(self) -> Tuple[bool, str]:
        return True, "Power BI values entered by users"

    def run(self, query: str) -> TableResult:
        return TableResult(error="entered values cannot answer other queries", query=query)

    def for_case(self, case: Dict[str, Any]) -> Optional[TableResult]:
        manual = case.get("manual_reference") or {}
        rows = manual.get("rows")
        if not isinstance(rows, list) or not rows:
            return None
        return _rows_result(rows, case.get("kind") != "total", "entered from Power BI")

    def label_for(self, case: Dict[str, Any]) -> str:
        m = case.get("manual_reference") or {}
        bits = [f"entered by {m.get('entered_by')}" if m.get("entered_by") else "", str(m.get("entered_at") or "")[:10],
                f"from {m.get('note')}" if m.get("note") else ""]
        return "Power BI value " + " ".join(b for b in bits if b)


class BaselineReferenceEngine(ReferenceEngine):
    """The active approved baseline of each question (by its stable key)."""

    name = "Approved baseline"
    kind = "baseline"
    runs_queries = False
    power_bi = False                 # regression: "same as approved", even when the baseline came from Power BI

    def __init__(self, baseline_for: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]) -> None:
        self.baseline_for = baseline_for

    def status(self) -> Tuple[bool, str]:
        return True, "approved baselines"

    def run(self, query: str) -> TableResult:
        return TableResult(error="a baseline cannot answer other queries", query=query)

    def for_case(self, case: Dict[str, Any]) -> Optional[TableResult]:
        b = self.baseline_for(case)
        if not b:
            return None
        return _rows_result(list(b.get("rows") or []), bool(b.get("sliced")), f"baseline v{b.get('version')}")

    def label_for(self, case: Dict[str, Any]) -> str:
        b = self.baseline_for(case) or {}
        return f"baseline v{b.get('version')} ({b.get('source_label') or b.get('source')})"
