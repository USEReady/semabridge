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

    # F3 & F4: Without live source_values, no symbolic DuckDB value reaches expected_source_value;
    # repeated generate updates in place preserving case_id (no duplicate rows).
    no_src = generate_bi_truth_cases(
        store,
        project_id=proj["project_id"],
        actor="u1",
        source_values=None,
        registry=reg,
    )
    assert len(no_src) == 1
    assert no_src[0]["case_id"] == cases[0]["case_id"]
    assert no_src[0]["expected_source_value"] is None
    assert no_src[0]["status"] == "awaiting_source"


def test_decimal_zero_target_severity_none_none_and_error_isolation(tmp_path) -> None:
    from decimal import Decimal
    from semabridge.governance.live_results import _worst
    from semabridge.governance.parity_and_truth import evaluate_bi_truth_suite
    from semabridge.store import ControlPlaneStore

    # 1. None vs None is NOT_COMPARABLE (unproven)
    none_res = compare_values(None, None)
    assert none_res.verdict is Verdict.NOT_COMPARABLE
    assert "unproven" in none_res.reason.lower()

    # 2. Snowflake Decimal(30) vs Decimal(0) produces zero_target
    v_dec = _compute_verdict(Decimal("30"), Decimal("0"), True, True, 1, 1)
    assert v_dec["status"] == "zero_target"

    # 3. zero_target outranks diff in _worst
    assert _worst([{"status": "diff"}, {"status": "zero_target"}])["status"] == "zero_target"
    assert _worst([{"status": "empty_target"}, {"status": "zero_target"}])["status"] == "zero_target"

    # 4. Single failing query in evaluate_bi_truth_suite records ERROR and continues
    from semabridge.store.models import TruthCaseRow

    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'err_iso.db'}")
    proj = store.create_project(
        name="ErrIso", source_plugin="powerbi", target_plugin="snowflake",
        source_config={}, target_config={}, owner_id="u1",
    )
    with store.session() as sess:
        sess.add(TruthCaseRow(
            case_id="tc-1", tenant_id="default", project_id=proj["project_id"],
            metric_id="m_bad", question="Q1", expected_sql="SELECT BAD",
            expected_source_value=10.0, status="approved",
        ))
        sess.add(TruthCaseRow(
            case_id="tc-2", tenant_id="default", project_id=proj["project_id"],
            metric_id="m_ok", question="Q2", expected_sql="SELECT OK",
            expected_source_value=42.0, status="approved",
        ))

    def _exec(sql: str):
        if "BAD" in sql:
            raise RuntimeError("000904 invalid identifier")
        return [{"VAL": Decimal("42.0")}]

    ev = evaluate_bi_truth_suite(store, project_id=proj["project_id"], actor="u1", target_executor=_exec)
    assert ev["total_cases"] == 2
    assert ev["passed_cases"] == 1
    by_id = {r["case_id"]: r for r in ev["results"]}
    assert by_id["tc-1"]["verdict"] == "ERROR"
    assert by_id["tc-1"]["passed"] is False
    assert "000904" in by_id["tc-1"]["reason"]
    assert by_id["tc-2"]["verdict"] == "PASS"
    assert by_id["tc-2"]["passed"] is True

    # Stub Tables Mode annotates TARGET_EMPTY with SEMABRIDGE_STUB = TRUE explanation
    stub_proj = store.create_project(
        name="StubProj", source_plugin="powerbi", target_plugin="snowflake",
        source_config={}, target_config={"create_stub_tables": True}, owner_id="u1",
    )
    with store.session() as sess:
        sess.add(TruthCaseRow(
            case_id="tc-stub", tenant_id="default", project_id=stub_proj["project_id"],
            metric_id="m_stub", question="Qstub", expected_sql="SELECT STUB",
            expected_source_value=50.0, status="approved",
        ))
    ev_stub = evaluate_bi_truth_suite(
        store, project_id=stub_proj["project_id"], actor="u1", target_executor=lambda _sql: [{"V": None}]
    )
    assert ev_stub["results"][0]["verdict"] in ("FAIL", "NOT_COMPARABLE")
    assert ev_stub["results"][0]["stub_tables_mode"] is True
    assert "SEMABRIDGE_STUB = TRUE" in ev_stub["results"][0]["reason"]
