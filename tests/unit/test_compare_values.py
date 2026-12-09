"""Unit tests for the single comparison engine (governance/compare_values.py)."""

from __future__ import annotations

import math

from semabridge.governance.compare_values import Verdict, compare_values
from semabridge.governance.live_results import _compute_verdict, _rows_to_values_with_counts


def test_compare_values_edge_case_table() -> None:
    cases = [
        ("NaN vs 100", float("nan"), 100, None, None, Verdict.NOT_COMPARABLE),
        ("Infinity vs 100", float("inf"), 100, None, None, Verdict.NOT_COMPARABLE),
        ("True vs 1.0", True, 1.0, None, None, Verdict.FAIL),
        ("0.0001 vs 0.0002", 0.0001, 0.0002, None, None, Verdict.PASS),
        ("0.0 vs 0.005", 0.0, 0.005, None, None, Verdict.PASS),
        ('"OPEN" vs "open "', "OPEN", "open ", None, None, Verdict.PASS),
        ("100 vs 100 (12 vs 9 rows)", 100, 100, 12, 9, Verdict.ROWS_DIFFER),
    ]
    for label, exp, act, erc, arc, want in cases:
        res = compare_values(exp, act, expected_row_count=erc, actual_row_count=arc)
        print(f"{label} -> {res.verdict.value} | used_absolute_rule={res.used_absolute_rule} | reason={res.reason}")
        assert res.verdict is want, f"{label}: got {res.verdict}, reason={res.reason}"
        assert res.reason

    # Null on one side names which side
    null_exp = compare_values(None, 5.0)
    assert null_exp.verdict is Verdict.FAIL and "expected" in null_exp.reason.lower()
    null_act = compare_values(5.0, None)
    assert null_act.verdict is Verdict.FAIL and "actual" in null_act.reason.lower()

    # Near-zero floor flags used_absolute_rule
    near_zero = compare_values(0.0, 0.005)
    assert near_zero.used_absolute_rule is True


def test_live_results_preserves_row_counts_and_uses_compare_values() -> None:
    specs = [("m1", "M1", "M1")]
    vals_a, rc_a = _rows_to_values_with_counts([{"M1": 100}] * 12, specs, None)
    vals_b, rc_b = _rows_to_values_with_counts([{"M1": 100}] * 9, specs, None)
    assert rc_a["m1"]["__total__"] == 12
    assert rc_b["m1"]["__total__"] == 9
    verdict = _compute_verdict(
        vals_a["m1"]["__total__"],
        vals_b["m1"]["__total__"],
        True,
        True,
        rc_a["m1"]["__total__"],
        rc_b["m1"]["__total__"],
    )
    assert verdict["status"] == "rows_differ"
    assert verdict["verdict"] == "ROWS_DIFFER"
    assert "row counts differ" in verdict["reason"]


def test_bi_truth_zero_cases_and_live_executor(tmp_path) -> None:
    from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin
    from semabridge.governance.parity_and_truth import evaluate_bi_truth_suite, generate_bi_truth_cases
    from semabridge.sir import ColumnRef, MeasureAgg, SIRColumn, SIRDataType, SIRMetric, SIRModel, SIRTable
    from semabridge.sir.types import AggOp
    from semabridge.spi import EndpointRegistry
    from semabridge.store import ControlPlaneStore

    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'truth.db'}")
    proj = store.create_project(
        name="Truth Model",
        source_plugin="powerbi_fabric",
        target_plugin="snowflake",
        source_config={},
        target_config={},
        owner_id="u1",
    )
    empty_res = evaluate_bi_truth_suite(store, project_id=proj["project_id"], actor="u1")
    assert empty_res["total_cases"] == 0
    assert empty_res["accuracy_pct"] is None
    assert empty_res["status"] == "no_cases"

    tbl = SIRTable(
        table_id="fact",
        source_name="FACT",
        is_fact=True,
        columns=(SIRColumn(column_id="amt", source_name="AMT", data_type=SIRDataType.FLOAT),),
    )
    m1 = SIRMetric(
        metric_id="m_sum",
        source_name="M Sum",
        home_table_id="fact",
        expr=MeasureAgg(op=AggOp.SUM, table_id="fact", expr=ColumnRef(table_id="fact", column_id="amt")),
    )
    sir = SIRModel(model_id="m", name="Truth Model", source_kind="powerbi_fabric", tables=(tbl,), metrics=(m1,))
    store.save_snapshot(
        project_id=proj["project_id"],
        model=sir,
        model_hash="h1",
        drop_ledger={"entries": []},
        artifacts={"semantic_view.sql": "SELECT 1"},
        actor="u1",
    )
    reg = EndpointRegistry()
    reg.register(SnowflakeEndpointPlugin())
    cases = generate_bi_truth_cases(
        store,
        project_id=proj["project_id"],
        actor="u1",
        source_values={"m_sum": 250.0},
        registry=reg,
    )
    assert cases[0]["expected_source_value"] == 250.0

    # Target executor returns a differing value -> fails honestly (not DuckDB-vs-DuckDB)
    ev = evaluate_bi_truth_suite(
        store,
        project_id=proj["project_id"],
        actor="u1",
        target_executor=lambda _sql: [{"M_SUM": 200.0}],
    )
    assert ev["total_cases"] == 1
    assert ev["passed_cases"] == 0
    assert ev["accuracy_pct"] == 0.0
    assert ev["results"][0]["verdict"] == "FAIL"
