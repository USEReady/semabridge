"""Advisories, calc-column demotion, native-window verification, AI approval flow, live parity."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from semabridge.ai_lifter import CallableLLMClient, apply_ai_resolutions_to_sir
from semabridge.formula.compiler import DaxToSirCompiler
from semabridge.governance.ai_resolve import (
    approve_ai_resolved_metric,
    resolve_unresolved_metrics_with_ai,
    update_ai_resolved_metric,
)
from semabridge.governance.live_results import _compute_verdict, _fetch_side, _grouped_verdicts, _pick_value
from semabridge.sir import (
    AggOp,
    ColumnRef,
    DropLedger,
    JoinCardinality,
    MeasureAgg,
    MetricRef,
    RelatedColumnRef,
    RowCalc,
    ScalarFunc,
    ScalarFuncName,
    ScalarBinaryOperator,
    ScalarOp,
    Literal,
    SIRColumn,
    SIRDataType,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
    TimeShift,
    TimeWindowKind,
    UnresolvedExpr,
)
from semabridge.spi import EndpointRole, RunCredentials
from semabridge.store import ControlPlaneStore
from semabridge.verifier import demote_failing_calculated_columns, verify_model_symbolically

T = SIRDataType


def _col(cid: str, dtype: SIRDataType = T.STRING, hidden: bool = False) -> SIRColumn:
    return SIRColumn(column_id=cid, source_name=cid, data_type=dtype, presentation=SIRPresentation(is_hidden=hidden))


def _sum(table: str, col: str) -> MeasureAgg:
    return MeasureAgg(op=AggOp.SUM, table_id=table, expr=ColumnRef(table_id=table, column_id=col))


JOIN = SIRJoin(
    join_id="sales_product",
    from_table_id="sales",
    to_table_id="product",
    keys=(SIRJoinKey(from_column_id="product_id", to_column_id="product_id"),),
    cardinality=JoinCardinality.MANY_TO_ONE,
)


def _tables(product_calcs: tuple = (), sales_calcs: tuple = (), color_hidden: bool = False) -> tuple:
    product = SIRTable(
        table_id="product",
        source_name="Product",
        columns=(_col("product_id", T.INTEGER), _col("color", hidden=color_hidden), _col("price", T.FLOAT)),
        calculated_columns=product_calcs,
    )
    sales = SIRTable(
        table_id="sales",
        source_name="Sales",
        is_fact=True,
        columns=(_col("product_id", T.INTEGER), _col("amount", T.FLOAT), _col("order_date", T.DATE), _col("label")),
        calculated_columns=sales_calcs,
    )
    return sales, product


def _compiled_model(formulas: Dict[str, str], color_hidden: bool = False) -> SIRModel:
    sales, product = _tables(color_hidden=color_hidden)
    compiler = DaxToSirCompiler({"sales": sales, "product": product}, (JOIN,), {"Total": "total", "Red": "red"})
    metrics = tuple(
        SIRMetric(metric_id=mid, source_name=mid, home_table_id="sales", expr=compiler.compile_measure(f, "sales"))
        for mid, f in formulas.items()
    )
    return SIRModel(model_id="w2", name="w2", tables=(sales, product), joins=(JOIN,), metrics=metrics)


# ---------------------------------------------------------------- advisories


def test_calculate_filter_on_dimension_column_adds_non_blocking_advisory() -> None:
    model = _compiled_model(
        {
            "total": "SUM(Sales[amount])",
            "red": 'CALCULATE([Total], Product[color] = "Red")',
            "red_x2": "[Red] * 2",
            "broken": "SUM(Sales[nope])",
        }
    )
    ledger = DropLedger.from_model(model)
    flagged = {(a.object_id, a.column) for a in ledger.advisories}
    assert flagged == {("red", "product.color"), ("red_x2", "product.color")}
    assert all(a.code == "calculate_filter_vs_slicer" and "unless the report slices" in a.detail for a in ledger.advisories)
    assert {e.object_id for e in ledger.entries} == {"broken"}
    assert ledger.model_dump(mode="json")["advisories"][0]["code"] == "calculate_filter_vs_slicer"


def test_no_advisory_when_filter_column_is_not_a_dimension() -> None:
    model = _compiled_model({"red": 'CALCULATE(SUM(Sales[amount]), Product[color] = "Red")'}, color_hidden=True)
    assert DropLedger.from_model(model).advisories == ()


# ---------------------------------------------------------------- calc-column demotion


def _calc_model() -> SIRModel:
    good = RowCalc(
        column_id="amount_x2",
        table_id="sales",
        expr=ScalarOp(op=ScalarBinaryOperator.MUL, left=ColumnRef(table_id="sales", column_id="amount"), right=Literal(value=2, data_type=T.INTEGER)),
        data_type=T.FLOAT,
    )
    bad = RowCalc(
        column_id="bad_year",
        table_id="product",
        expr=ScalarFunc(func=ScalarFuncName.YEAR, args=(ColumnRef(table_id="product", column_id="price"),)),
        data_type=T.INTEGER,
        source_formula="YEAR(Product[price])",
    )
    sales, product = _tables(product_calcs=(bad,), sales_calcs=(good,))
    related_bad = MeasureAgg(
        op=AggOp.SUM,
        table_id="sales",
        expr=RelatedColumnRef(join_path=("sales_product",), target_table_id="product", target_column_id="bad_year"),
    )
    metrics = (
        SIRMetric(metric_id="good", source_name="Good", home_table_id="sales", expr=_sum("sales", "amount_x2")),
        SIRMetric(metric_id="direct", source_name="Direct", home_table_id="product", expr=_sum("product", "bad_year")),
        SIRMetric(metric_id="via_related", source_name="Via Related", home_table_id="sales", expr=related_bad),
        SIRMetric(metric_id="via_metric", source_name="Via Metric", home_table_id="sales", expr=MetricRef(metric_id="direct")),
    )
    return SIRModel(model_id="calc", name="calc", tables=(sales, product), joins=(JOIN,), metrics=metrics)


def test_failing_calc_column_is_removed_visibly_and_dependents_demoted() -> None:
    model = _calc_model()
    before = verify_model_symbolically(model)
    assert not before.passed, "a failing calculated column must fail verification (no NULL stand-in)"
    failed = {r.metric_id for r in before.metric_results if not r.passed}
    assert {"calc_col:product.bad_year", "direct", "via_related", "via_metric"} <= failed

    cleaned, entries = demote_failing_calculated_columns(model)
    assert [(e.object_type, e.object_id, e.reason_code) for e in entries] == [
        ("calculated_column", "product.bad_year", "calc_column_unverifiable")
    ]
    product = cleaned.table_map()["product"]
    assert product.calculated_columns == () and product.get_column("bad_year") is None
    by_id = cleaned.metric_map()
    assert by_id["good"].is_deployable
    for mid in ("direct", "via_related", "via_metric"):
        assert isinstance(by_id[mid].expr, UnresolvedExpr), mid
    assert by_id["direct"].expr.reason_code == "depends_on_unverifiable_calc_column"
    ledger = DropLedger.from_model(cleaned, extra=entries)
    assert {"product.bad_year", "direct", "via_related", "via_metric"} <= {e.object_id for e in ledger.entries}
    assert verify_model_symbolically(cleaned).passed


def test_no_failing_calc_columns_returns_model_unchanged() -> None:
    model = _compiled_model({"total": "SUM(Sales[amount])"})
    assert demote_failing_calculated_columns(model) == (model, [])


# ---------------------------------------------------------------- native windows


def _window_model(window: TimeWindowKind, date_col: str = "order_date", nested: bool = False) -> SIRModel:
    sales, product = _tables()
    shift = TimeShift(
        metric=_sum("sales", "amount"), window=window, date_column=ColumnRef(table_id="sales", column_id=date_col), offset=0
    )
    metrics = [SIRMetric(metric_id="win", source_name="Win", home_table_id="sales", expr=shift)]
    if nested:
        metrics.append(SIRMetric(metric_id="nested", source_name="Nested", home_table_id="sales", expr=MetricRef(metric_id="win")))
    return SIRModel(model_id="nw", name="nw", tables=(sales, product), joins=(JOIN,), metrics=tuple(metrics))


def test_top_level_ytd_is_verified_as_native_window_without_base_value() -> None:
    for window in (TimeWindowKind.YTD, TimeWindowKind.QTD, TimeWindowKind.MTD):
        result = {r.metric_id: r for r in verify_model_symbolically(_window_model(window)).metric_results}["win"]
        assert result.passed and result.native_window, window
        assert result.scalar_value is None
        assert "to-date window measure" in result.note and "SUM" in result.rendered_sql


def test_other_timeshifts_still_fail_verification() -> None:
    prior = {r.metric_id: r for r in verify_model_symbolically(_window_model(TimeWindowKind.PRIOR_YEAR)).metric_results}
    assert not prior["win"].passed and not prior["win"].native_window
    nested = {r.metric_id: r for r in verify_model_symbolically(_window_model(TimeWindowKind.YTD, nested=True)).metric_results}
    assert nested["win"].native_window and not nested["nested"].passed
    not_date = {r.metric_id: r for r in verify_model_symbolically(_window_model(TimeWindowKind.YTD, "label")).metric_results}
    assert not not_date["win"].passed and not not_date["win"].native_window


# ---------------------------------------------------------------- AI approval flow


def _unresolved_model() -> SIRModel:
    sales, product = _tables()
    expr = UnresolvedExpr(source_dialect="dax", raw_formula="CUSTOM(Sales[amount])", reason_code="unsupported_fn")
    return SIRModel(
        model_id="ai",
        name="ai",
        tables=(sales, product),
        joins=(JOIN,),
        metrics=(SIRMetric(metric_id="m", source_name="M", home_table_id="sales", expr=expr),),
    )


LIFTED = _sum("sales", "amount").model_dump(mode="json")


def test_apply_ai_resolutions_honours_approval_and_records_invalid_entries() -> None:
    model = _unresolved_model()
    assert not apply_ai_resolutions_to_sir(model, {"m": {"expr": LIFTED, "approved": False}}).metric_map()["m"].is_deployable
    assert apply_ai_resolutions_to_sir(model, {"m": {"expr": LIFTED, "approved": True}}).metric_map()["m"].is_deployable
    assert apply_ai_resolutions_to_sir(model, {"m": LIFTED}).metric_map()["m"].is_deployable, "legacy entries count as approved"
    broken = apply_ai_resolutions_to_sir(model, {"m": {"kind": "measure_agg", "op": "nope"}}).metric_map()["m"].expr
    assert isinstance(broken, UnresolvedExpr) and "Stored AI resolution rejected" in broken.reason_detail


class _Plugin:
    role = EndpointRole.DATA

    def __init__(self, model: SIRModel) -> None:
        self._model = model

    def extract_to_sir(self, cfg: Mapping[str, Any], creds: RunCredentials) -> SIRModel:
        assert cfg["_tenant_id"] == "default"
        return self._model


class _Registry:
    def __init__(self, model: SIRModel) -> None:
        self._plugin = _Plugin(model)

    def get(self, _name: str) -> _Plugin:
        return self._plugin


class _Settings:
    def resolve_account_credentials(self, _account: str, _tenant: str) -> tuple:
        return {}, RunCredentials()

    def watch_dir_paths(self, _tenant: str) -> List[str]:
        return []

    def resolve_default_ai_provider(self, _tenant: str) -> Optional[Dict[str, Any]]:
        return None


class _Engine:
    def __init__(self) -> None:
        self.runs: List[str] = []

    def run_inline(self, **kw: Any) -> Dict[str, Any]:
        assert kw["owner"]  # AI re-runs are created already running for a named owner
        self.runs.append(f"r{len(self.runs)}")
        return {"status": "succeeded"}


def _saved(store: ControlPlaneStore, pid: str) -> Dict[str, Any]:
    return store._project_dict(store.require_role(pid, "local_admin"))["target_config"]["ai_resolved_metrics"]


def test_ai_resolutions_need_approval_and_human_edits_are_approved(tmp_path: Path) -> None:
    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'w2.db'}")
    pid = store.create_project(
        name="ai", source_plugin="fake_src", target_plugin="snowflake", source_config={}, target_config={}
    )["project_id"]
    deps = {"store": store, "settings": _Settings(), "registry": _Registry(_unresolved_model()), "engine": _Engine()}
    client = CallableLLMClient(provider_name="fake", fn=lambda _s, _u: json.dumps(LIFTED))

    out = resolve_unresolved_metrics_with_ai(**deps, project_id=pid, llm_client=client)
    assert out["resolved_count"] == 1 and out["pending_approval"] == ["m"]
    assert _saved(store, pid)["m"] == {"expr": LIFTED, "approved": False}

    approved = approve_ai_resolved_metric(store, project_id=pid, metric_id="m", tenant_id="default", actor="local_admin")
    assert approved["approved"] is True and _saved(store, pid)["m"]["approved"] is True
    assert any(ev["action"] == "ai.resolve.approved" for ev in store.list_audit_events(pid))

    edited = update_ai_resolved_metric(**deps, project_id=pid, metric_id="m", expr_json=LIFTED)
    assert edited["approved"] is True and _saved(store, pid)["m"] == {"expr": LIFTED, "approved": True}


# ---------------------------------------------------------------- live parity


class _GroupedPlugin:
    def __init__(self, rows: List[Dict[str, Any]]) -> None:
        self.rows = rows
        self.queries: List[str] = []

    def build_metric_query(self, view_ref: str, metric_ids: List[str], dimensions: tuple = (), where_sql: Any = None) -> str:
        return f"{view_ref}|{','.join(metric_ids)}|{','.join(dimensions)}"

    def execute_query(self, sql: str, cfg: Mapping[str, Any], creds: RunCredentials) -> List[Dict[str, Any]]:
        self.queries.append(sql)
        return self.rows


def test_both_blank_is_not_a_match_and_grouped_verdict_is_worst_member() -> None:
    assert _compute_verdict(None, None, True, True)["status"] == "empty_both"
    assert _compute_verdict(None, 5.0, True, True)["status"] == "empty_source"
    assert _pick_value({"Product[Color]": "Red"}, "'Product'[Color]") == "Red"
    assert _pick_value({"PRODUCT.COLOR": "Red"}, "product.color") == "Red"

    src = _GroupedPlugin([{"Product[Color]": "Red", "[red]": 10.0}, {"Product[Color]": "Blue", "[red]": 10.0}])
    tgt = _GroupedPlugin([{"product_color": "Red", "red": 10.0}])
    spec = [("red", "red", "red")]
    creds = RunCredentials()
    _, src_vals, _, _, _, _, _ = _fetch_side(src, "", spec, {}, creds, ("src:w2", "h1"), True, "'Product'[Color]")
    _, tgt_vals, _, _, _, _, _ = _fetch_side(tgt, "v", spec, {}, creds, ("w2", "h1"), True, "product_color")
    assert tgt.queries == ["v|red|product_color"]
    grouped = _grouped_verdicts(src_vals, tgt_vals, ["red"])
    statuses = {g["member"]: g["status"] for g in grouped["groups"]["red"]}
    assert statuses == {"Red": "match", "Blue": "empty_target"}
    assert grouped["verdicts"]["red"]["status"] == "empty_target"


# ---------------------------------------------------------------- coordinator additions


def test_extraction_issues_and_rls_are_visible_ledger_losses() -> None:
    from semabridge.sir import SIRExtractionIssue, SIRSecurityPolicy

    issue = SIRExtractionIssue(
        object_type="perspective",
        object_id="p1",
        source_name="Sales View",
        disposition="excluded_by_design",
        reason_code="perspective_not_migrated",
        reason_detail="Perspectives have no target equivalent.",
    )
    rls = SIRSecurityPolicy(
        role_name="EMEA",
        table_id="product",
        predicate=ScalarOp(op=ScalarBinaryOperator.EQ, left=ColumnRef(table_id="product", column_id="color"), right=Literal(value="Red")),
    )
    model = _compiled_model({"total": "SUM(Sales[amount])"}).model_copy(
        update={"extraction_issues": (issue,), "security_policies": (rls,)}
    )
    entries = {(e.object_type, e.reason_code) for e in DropLedger.from_model(model).entries}
    assert entries == {("perspective", "perspective_not_migrated"), ("security_policy", "rls_not_migrated")}


def test_totalytd_filter_argument_is_kept_not_dropped() -> None:
    model = _compiled_model({"ytd_red": 'TOTALYTD(SUM(Sales[amount]), Sales[order_date], Sales[label] = "x", "6/30")'})
    expr = model.metric_map()["ytd_red"].expr
    assert isinstance(expr, TimeShift) and expr.fiscal_year_end_month == 6
    assert expr.metric.kind == "context_modifier" and len(expr.metric.add_filters) == 1
    ambiguous = _compiled_model({"bad": 'TOTALYTD(SUM(Sales[amount]), Sales[order_date], "June")'}).metric_map()["bad"]
    assert isinstance(ambiguous.expr, UnresolvedExpr)


def test_native_window_accepts_datetime_date_column() -> None:
    sales, product = _tables()
    sales = sales.model_copy(update={"columns": (*sales.columns, _col("order_ts", T.DATETIME))})
    shift = TimeShift(
        metric=_sum("sales", "amount"), window=TimeWindowKind.YTD, date_column=ColumnRef(table_id="sales", column_id="order_ts"), offset=0
    )
    model = SIRModel(
        model_id="dt", name="dt", tables=(sales, product), joins=(JOIN,),
        metrics=(SIRMetric(metric_id="win", source_name="Win", home_table_id="sales", expr=shift),),
    )
    result = verify_model_symbolically(model).metric_results[0]
    assert result.passed and result.native_window
