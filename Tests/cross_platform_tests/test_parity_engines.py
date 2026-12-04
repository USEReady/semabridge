"""Unit tests for Step 1 ParityEngineAdapter contracts and implementations."""
import pytest
from unittest.mock import MagicMock, patch

from semabridge.sync.parity_engines import (
    get_engine_adapter,
    SnowflakeParityEngine,
    DatabricksParityEngine,
    FabricParityEngine,
    EngineResult,
    ParityResult,
)


def test_get_engine_adapter_returns_correct_adapters():
    sf = get_engine_adapter("snowflake")
    assert isinstance(sf, SnowflakeParityEngine)
    assert sf.platform == "snowflake"

    db = get_engine_adapter("databricks")
    assert isinstance(db, DatabricksParityEngine)
    assert db.platform == "databricks"

    spark = get_engine_adapter("SPARK")
    assert isinstance(spark, DatabricksParityEngine)

    fab = get_engine_adapter("fabric")
    assert isinstance(fab, FabricParityEngine)
    assert fab.platform == "fabric"


def test_get_engine_adapter_unknown_platform_returns_none():
    assert get_engine_adapter("oracle") is None
    assert get_engine_adapter("postgres") is None
    assert get_engine_adapter("") is None
    assert get_engine_adapter(None) is None


def test_snowflake_parity_engine_compile():
    adapter = SnowflakeParityEngine()
    # Unfiltered
    q1 = adapter.compile("SEM_DB.SEM_SCH.SALES_VIEW", "Total_Revenue")
    assert q1 == "SELECT * FROM SEMANTIC_VIEW(SEM_DB.SEM_SCH.SALES_VIEW METRICS Total_Revenue);"

    # Filtered
    q2 = adapter.compile("SEM_DB.SEM_SCH.SALES_VIEW", "Total_Revenue", filters={"REGION.NAME": "EMEA"})
    assert "SEMANTIC_VIEW" in q2
    assert "WHERE" in q2


def test_databricks_parity_engine_compile():
    adapter = DatabricksParityEngine()
    # Unfiltered
    q1 = adapter.compile("cat.sch.sales_view", "Total_Revenue")
    assert q1 == "SELECT MEASURE(`Total_Revenue`) FROM `cat`.`sch`.`sales_view`;"

    # Filtered
    q2 = adapter.compile("cat.sch.sales_view", "Total_Revenue", filters={"Region": "EMEA"})
    assert "SELECT MEASURE(`Total_Revenue`)" in q2
    assert "WHERE" in q2


def test_fabric_parity_engine_compile():
    adapter = FabricParityEngine()
    q = adapter.compile("ignored_view", "Total_Revenue")
    assert "DEFINE" not in q
    assert 'EVALUATE ROW("Value", [Total_Revenue])' in q

    # Filtered
    q2 = adapter.compile("ignored_view", "Total_Revenue", filters={"Region": "EMEA"})
    assert "CALCULATETABLE" in q2
    assert "DEFINE" not in q2


def test_fabric_parity_engine_is_configured():
    adapter = FabricParityEngine()
    ok, reason = adapter.is_configured("empty_project", config={"tenant_id": "test"})
    assert not ok
    assert "missing required fields" in reason


def test_unconfigured_engine_returns_not_configured():
    adapter = SnowflakeParityEngine()
    with patch("semabridge.ai.project_connection.resolve_project_warehouse_config", return_value=None):
        res = adapter.run(project_id="unconfigured_proj", view="view", metric="metric")
        assert res.status == "NOT_CONFIGURED"
        assert "NOT_CONFIGURED" in res.error
        assert res.value is None


def test_parity_engine_runs_via_get_executor():
    adapter = DatabricksParityEngine()
    mock_executor = MagicMock()
    mock_qres = MagicMock(error=None, columns=["MEASURE(Headcount)"], rows=[[42.0]])
    mock_executor.execute.return_value = mock_qres
    mock_executor.__enter__.return_value = mock_executor

    with patch("semabridge.ai.project_connection.resolve_project_warehouse_config", return_value={"host": "test"}), \
         patch("semabridge.sync.parity_engines.databricks.get_executor", return_value=mock_executor):
        res = adapter.run(
            project_id="test_pid",
            view="cat.sch.view",
            metric="Headcount",
        )
        assert res.status == "SUCCESS"
        assert res.raw_value == 42.0
        assert str(res.value) == "42.0000"
        assert mock_executor.execute.call_count == 2


def test_databricks_empty_view_with_zero_aggregate_is_no_value_not_zero():
    """COUNT over an empty Databricks view returns 0; empty-view probe must mark it NO_VALUE, while populated 0 is SUCCESS."""
    from types import SimpleNamespace
    from decimal import Decimal
    from unittest.mock import MagicMock, patch
    from semabridge.sync.parity_engines.databricks import DatabricksParityEngine

    eng = DatabricksParityEngine()

    def _run_with_probe(probe_rows):
        fake_exec = MagicMock()
        fake_exec.__enter__ = MagicMock(return_value=fake_exec)
        fake_exec.__exit__ = MagicMock(return_value=False)
        fake_exec.execute.side_effect = [
            SimpleNamespace(executed=True, error=None, rows=[{"m": 0}], columns=["m"]),
            SimpleNamespace(executed=True, error=None, rows=probe_rows, columns=["1"]),
        ]
        with patch.object(eng, "is_configured", return_value=(True, "")), \
             patch("semabridge.ai.project_connection.check_deployed_view_exists", return_value=(True, "")), \
             patch("semabridge.sync.parity_engines.databricks.get_executor", return_value=fake_exec):
            return eng.run("proj-ai_databricks", "cat.sch.mv", "CASE_COUNT")

    empty_res = _run_with_probe([])
    assert empty_res.status == "NO_VALUE"
    assert empty_res.value is None
    assert "holds no rows" in (empty_res.error or "")

    populated_zero_res = _run_with_probe([{"1": 1}])
    assert populated_zero_res.status == "SUCCESS"
    assert populated_zero_res.value == Decimal("0.0000")


def test_cross_platform_verdict_label_and_counts_on_mismatch():
    """FAIL verdict label states diverging pairs separately from compared/not_configured counts."""
    from decimal import Decimal
    from unittest.mock import MagicMock, patch
    from semabridge.sync.parity_engines.base import EngineResult
    from semabridge.sync.cross_platform import check_cross_platform_parity

    sf_res = EngineResult(platform="snowflake", query_text="Q1", status="SUCCESS", value=Decimal("10000.0000"), raw_value=10000)
    db_res = EngineResult(platform="databricks", query_text="Q2", status="SUCCESS", value=Decimal("9900.0000"), raw_value=9900)
    fb_res = EngineResult(platform="fabric", query_text="", status="NOT_CONFIGURED", error="No project deployed to fabric.")

    fake_sf = MagicMock(run=MagicMock(return_value=sf_res))
    fake_db = MagicMock(run=MagicMock(return_value=db_res))
    fake_fb = MagicMock(run=MagicMock(return_value=fb_res))

    def _adapter(name, mode="live"):
        return {"snowflake": fake_sf, "databricks": fake_db, "fabric": fake_fb}[name]

    with patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=_adapter), \
         patch("semabridge.sync.cross_platform._resolve_engine_targets", return_value={
             "logical_model_id": "ai",
             "logical_model_name": "AI Sample",
             "cross_project": True,
             "cross_model": False,
             "cross_project_note": "",
             "engines": {
                 "snowflake": {"project_id": "p1", "view": "v1", "ambiguous_reason": ""},
                 "databricks": {"project_id": "p2", "view": "v2", "ambiguous_reason": ""},
                 "fabric": {"project_id": "", "view": "", "ambiguous_reason": "No project deployed to fabric."},
             },
         }):
        out = check_cross_platform_parity(project_id="p1", metric_name="CASE_COUNT", engines=["snowflake", "databricks", "fabric"], mode="live")

    assert out["verdict"] == "FAIL"
    assert out["verdict_label"] == "FAIL (1 diverging pair)"
    assert out["compared_count"] == 2
    assert out["not_configured_count"] == 1
    assert out["diverging_count"] == 1


def test_classify_executed_value_missing_required_dimensions_returns_no_value():
    """A zero or numeric value produced without required dimensions must be NO_VALUE, not SUCCESS."""
    from decimal import Decimal
    from semabridge.sync.parity_engines.base import classify_executed_value

    res = classify_executed_value(
        platform="fabric",
        query_text="EVALUATE ROW(\"m\", [Sample Metric])",
        rows=[{"m": 0}],
        raw_value=0,
        norm_value=Decimal("0.0000"),
        execution_ms=10.0,
        columns=["m"],
        missing_required_dimensions=["FACT_TABLE.DIM_A"],
    )
    assert res.status == "NO_VALUE"
    assert res.value is None
    assert res.raw_value is None
    assert "FACT_TABLE.DIM_A" in (res.error or "")


def test_resolve_missing_required_dimensions_reads_model_definition():
    """Required dimensions are derived from the model definition and satisfied by matching filters."""
    from unittest.mock import patch
    from semabridge.sync.parity_engines.base import resolve_missing_required_dimensions

    fake_metrics = {
        "metrics": [
            {
                "name": "SAMPLE_METRIC",
                "logical_name": "Sample Metric",
                "sql_expression": 'SUM(x) OVER (PARTITION BY EXCLUDING FACT_TABLE."DIM_A")',
                "description": "",
            }
        ]
    }
    with patch(
        "semabridge.api.routers.reconciliation_router.get_project_reconciliation_metrics",
        return_value=fake_metrics,
    ):
        assert resolve_missing_required_dimensions("proj-demo", "SAMPLE_METRIC", None) == ["FACT_TABLE.DIM_A"]
        assert resolve_missing_required_dimensions("proj-demo", "SAMPLE_METRIC", {"FACT_TABLE.DIM_A": "v1"}) == []
        assert resolve_missing_required_dimensions("proj-demo", "SAMPLE_METRIC", {"DIM_A": "v1"}) == []


def test_snowflake_and_fabric_engines_return_no_value_when_required_dimension_missing():
    """Both Snowflake and Fabric return NO_VALUE cleanly when a required dimension is absent."""
    from unittest.mock import patch
    from semabridge.sync.parity_engines.snowflake import SnowflakeParityEngine
    from semabridge.sync.parity_engines.fabric import FabricParityEngine

    sf_eng = SnowflakeParityEngine()
    with patch.object(sf_eng, "is_configured", return_value=(True, "")), \
         patch("semabridge.sync.parity_engines.snowflake.resolve_missing_required_dimensions", return_value=["FACT_TABLE.DIM_A"]):
        sf_res = sf_eng.run("proj-demo", "db.sch.mv", "SAMPLE_METRIC")

    assert sf_res.status == "NO_VALUE"
    assert sf_res.value is None
    assert "FACT_TABLE.DIM_A" in (sf_res.error or "")

    fb_eng = FabricParityEngine()
    with patch.object(fb_eng, "is_configured", return_value=(True, "")), \
         patch.object(fb_eng, "_resolve_names", return_value=("Sample Metric", None)), \
         patch("semabridge.sync.parity_engines.fabric.resolve_missing_required_dimensions", return_value=["FACT_TABLE.DIM_A"]):
        fb_res = fb_eng.run("proj-demo", "db.sch.mv", "SAMPLE_METRIC")

    assert fb_res.status == "NO_VALUE"
    assert fb_res.value is None
    assert "FACT_TABLE.DIM_A" in (fb_res.error or "")


def test_resolve_missing_required_dimensions_detects_dax_time_intelligence_and_selectedvalue():
    """Time-intelligence, SELECTEDVALUE, and transitive measure references require context at aggregate grain."""
    from unittest.mock import patch
    from semabridge.sync.parity_engines.base import resolve_missing_required_dimensions

    fake_metrics = {
        "metrics": [
            {
                "name": "BASE_METRIC",
                "logical_name": "Base Metric",
                "dax_expression": "SUM('Fact'[Val])",
                "sql_expression": "SUM(FACT.VAL)",
                "description": "",
            },
            {
                "name": "PRIOR_PERIOD_METRIC",
                "logical_name": "Prior Period Metric",
                "dax_expression": "CALCULATE([Base Metric], SAMEPERIODLASTYEAR('Cal'[Date]))",
                "sql_expression": "",
                "description": "",
            },
            {
                "name": "VARIANCE_METRIC",
                "logical_name": "Variance Metric",
                "dax_expression": "[Base Metric] - [Prior Period Metric]",
                "sql_expression": "",
                "description": "",
            },
            {
                "name": "SELECTED_METRIC",
                "logical_name": "Selected Metric",
                "dax_expression": "SELECTEDVALUE('DimTable'[DimCol], 0)",
                "sql_expression": "",
                "description": "",
            },
        ]
    }
    with patch(
        "semabridge.api.routers.reconciliation_router.get_project_reconciliation_metrics",
        return_value=fake_metrics,
    ):
        assert resolve_missing_required_dimensions("proj-demo", "BASE_METRIC", None) == []
        missing_prior = resolve_missing_required_dimensions("proj-demo", "PRIOR_PERIOD_METRIC", None)
        assert len(missing_prior) == 1 and "Cal.Date" in missing_prior[0]
        # Any filter on the date table satisfies date context
        assert resolve_missing_required_dimensions("proj-demo", "PRIOR_PERIOD_METRIC", {"CAL.MONTH": "April"}) == []
        # Transitive reference from VARIANCE_METRIC -> PRIOR_PERIOD_METRIC
        missing_var = resolve_missing_required_dimensions("proj-demo", "VARIANCE_METRIC", None)
        assert len(missing_var) == 1 and "Cal.Date" in missing_var[0]
        # SELECTEDVALUE requires exact column
        assert resolve_missing_required_dimensions("proj-demo", "SELECTED_METRIC", None) == ["DimTable.DimCol"]
        assert resolve_missing_required_dimensions("proj-demo", "SELECTED_METRIC", {"DIMTABLE.DIMCOL": "X"}) == []


def test_is_comparable_against_source_relies_only_on_is_synthesized():
    """is_comparable_against_source excludes only metrics explicitly stamped is_synthesized=True."""
    from semabridge.ai.metric_execution.service import is_comparable_against_source

    ok_synth, _ = is_comparable_against_source({
        "name": "SUM_OF_COL_A",
        "label": "Sum of Col A",
        "is_synthesized": True,
        "dax_expression": "SUM('Dim'[Col A])",
    })
    assert ok_synth is False

    ok_false_prefix, _ = is_comparable_against_source({
        "name": "SUM_OF_COL_C",
        "label": "SUM_OF_COL_C",
        "is_synthesized": False,
        "dax_expression": "SUM('Dim'[Col C])",
    })
    assert ok_false_prefix is True

    ok_none_prefix, _ = is_comparable_against_source({
        "name": "AVG_OF_COL_B",
        "label": "AVG_OF_COL_B",
        "is_synthesized": None,
        "dax_expression": "AVERAGE('Dim'[Col B])",
    })
    assert ok_none_prefix is True

    ok_real, _ = is_comparable_against_source({
        "name": "COUNT_OF_ITEMS",
        "label": "Count of Items",
        "is_synthesized": False,
        "dax_expression": "COUNTROWS('Fact')",
    })
    assert ok_real is True


def test_undeployed_project_drift_returns_not_checked(monkeypatch):
    """Undeployed projects must return NOT_CHECKED (baseline_source=None) instead of falling back to snapshot."""
    from types import SimpleNamespace
    from semabridge.governance import drift_service
    from semabridge.ontology.store import ontology_store

    monkeypatch.setattr(drift_service, "_project_has_active_deployment", lambda pid: False)
    monkeypatch.setattr(
        drift_service,
        "get_deploy_baseline",
        lambda pid, sv, platform="snowflake": {"baseline_source": "snapshot", "metrics": {"M1": "SUM(X)"}},
    )
    monkeypatch.setattr(
        ontology_store,
        "domains_for",
        lambda pid: [SimpleNamespace(domain="Test", semantic_view_name="DB.SCH.VIEW", metrics=[SimpleNamespace(name="M1")])],
    )
    res = drift_service.run_drift_check(project_id="proj-undeployed", mode="live")
    assert res["status"] == "NOT_CHECKED"
    assert res["baseline_source"] is None
    assert res["drift_detected"] == 0
    assert res["events"] == []


def test_closing_balance_non_additive_emits_advisory():
    """FILTER(ALL(col), col = MAX(col)) records closing_balance_non_additive_semantics advisory."""
    from semabridge.converter.dax_ast_parser import ADVISORY_CATEGORY_CLOSING_BALANCE_NON_ADDITIVE
    from semabridge.converter.dax_translator import DAXTranslator

    translator = DAXTranslator()
    res = translator.translate(
        "CALCULATE(COUNT([RowId]), FILTER(ALL('Calendar'[PeriodNo]), 'Calendar'[PeriodNo] = MAX('Calendar'[PeriodNo])))",
        table_alias="FACT",
        dataset_name="Fact",
    )
    assert ADVISORY_CATEGORY_CLOSING_BALANCE_NON_ADDITIVE in (res.advisory_categories or [])


def test_classify_executed_value_returns_no_value_for_placeholder():
    """Deployed NULL placeholder metrics return NO_VALUE rather than SUCCESS-with-None."""
    from semabridge.sync.parity_engines.base import classify_executed_value

    res = classify_executed_value(
        platform="SNOWFLAKE",
        query_text="SELECT * FROM SEMANTIC_VIEW(...)",
        rows=[{"M1": None}],
        raw_value=None,
        norm_value=None,
        execution_ms=12.0,
        columns=["M1"],
        placeholder_reason="Target metric 'M1' is a deployed NULL placeholder (not applicable: depends on non-additive metric).",
    )
    assert res.status == "NO_VALUE"
    assert res.value is None
    assert "NULL placeholder" in (res.error or "")


def test_all_config_ontologies_parse_with_zero_errors():
    """Every ontology YAML in Config/ontologies/ must parse cleanly with zero load errors."""
    from pathlib import Path
    from semabridge.ontology.federated_loader import FederatedOntologyLoader

    ont_dir = Path(__file__).resolve().parents[2] / "Config" / "ontologies"
    files = sorted(ont_dir.glob("*.ontology.yaml"))
    assert len(files) > 0
    errors = []
    for p in files:
        try:
            FederatedOntologyLoader.parse_yaml_string(p.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append((p.name, str(exc)))
    assert errors == []


def test_ontology_health_returns_503_on_load_errors(monkeypatch):
    """GET /api/ontology/projects/health must not return 200 when ontology files failed to load."""
    from semabridge.api.routers import domain_ontology_router
    from semabridge.ontology.store import ontology_store

    monkeypatch.setattr(
        ontology_store,
        "load_errors",
        [{"file": "broken.ontology.yaml", "error": "Unknown key 'bad_field'"}],
    )
    resp = domain_ontology_router.get_projects_ontology_health(project_ids="proj-hr")
    assert getattr(resp, "status_code", 200) == 503


def test_validate_project_view_names_owning_project():
    """validate_project_view rejects a view belonging to another project and names its owner."""
    from datetime import datetime, timezone
    import pytest
    from semabridge.repository.model_repository import ModelRepository
    from semabridge.repository.orm.models import Project, SnapshotRow

    repo = ModelRepository()

    with repo._session() as session:
        session.add(Project(project_id="proj-a", name="A", adapter="databricks"))
        session.add(Project(project_id="proj-b", name="B", adapter="snowflake", database="SEMABRIDGE", schema="LIFE_EXPECTANCY"))
        session.add(
            SnapshotRow(
                snapshot_id="snap-1",
                project_id="proj-b",
                timestamp=datetime.now(timezone.utc),
                version_tag="v1",
                status="success",
                view_name="SEMABRIDGE.LIFE_EXPECTANCY.LIFE_EXPECTANCY_V202009_SEMANTIC",
            )
        )
        session.commit()

    with pytest.raises(ValueError, match="belongs to project\\(s\\): proj-b"):
        repo.validate_project_view("proj-a", "SEMABRIDGE.LIFE_EXPECTANCY.LIFE_EXPECTANCY_V202009_SEMANTIC")


def test_classify_executed_value_reads_stored_decline_reason(monkeypatch):
    """classify_executed_value returns NO_VALUE from stored ontology decline reason without warehouse calls."""
    from types import SimpleNamespace
    from semabridge.ontology.store import ontology_store
    from semabridge.sync.parity_engines.base import classify_executed_value

    fake_metric = SimpleNamespace(
        name="BAD_METRIC",
        advisory_categories=["translation_declined"],
        advisory_notes=["declined: COUNTBLANK on a text or untyped column"],
        is_placeholder=True,
        sync_failure_reason="declined: COUNTBLANK on a text or untyped column",
    )
    fake_domain = SimpleNamespace(metrics=[fake_metric])
    monkeypatch.setattr(ontology_store, "domains_for", lambda pid: [fake_domain] if pid == "proj-test" else [])

    res = classify_executed_value(
        platform="databricks",
        query_text="SELECT BAD_METRIC FROM v",
        rows=[[None]],
        raw_value=None,
        norm_value=None,
        execution_ms=12.0,
        columns=["BAD_METRIC"],
        project_id="proj-test",
        metric_name="BAD_METRIC",
    )
    assert res.status == "NO_VALUE"
    assert "COUNTBLANK on a text or untyped column" in (res.error or "")


def test_drift_service_has_no_direct_platform_emitter_import():
    """drift_service must delegate DDL rendering through drift adapters, never import emitters directly."""
    from pathlib import Path

    src = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "semabridge"
        / "governance"
        / "drift_service.py"
    ).read_text(encoding="utf-8")
    assert "SnowflakeEmitter" not in src
    assert "DatabricksPublisher" not in src


def test_bi_truth_marks_stored_placeholder_as_not_comparable(monkeypatch):
    """BI Truth run_truth_suite must mark a stored NULL placeholder as NOT_COMPARABLE, not FAIL/PASS."""
    from types import SimpleNamespace
    from semabridge.ai import bi_truth_service
    from semabridge.ontology.store import ontology_store

    fake_metric = SimpleNamespace(
        name="ACTIVES_YOY_VAR",
        logical_name="ACTIVES_YOY_VAR",
        label="ACTIVES_YOY_VAR",
        concept=None,
        dax_expression="",
        sql_expression="",
        advisory_categories=["translation_declined"],
        advisory_notes=["not applicable: depends on non-additive metric"],
        is_placeholder=True,
        sync_failure_reason="not applicable: depends on non-additive metric",
    )
    monkeypatch.setattr(
        ontology_store,
        "domains_for",
        lambda pid: [SimpleNamespace(id="dom-hr", domain="hr", semantic_view_name="DB.SCH.V", concepts=[], metrics=[fake_metric])] if pid == "proj-hr_t" else [],
    )
    monkeypatch.setattr(
        "semabridge.ai.project_connection.resolve_project_warehouse_config",
        lambda *a, **kw: SimpleNamespace(account="test", user="test"),
    )

    fake_case = {
        "id": "case-1",
        "project_id": "proj-hr_t",
        "status": "approved",
        "metric_name": "ACTIVES_YOY_VAR",
        "question": "What is ACTIVES_YOY_VAR?",
        "expected_sql": "SELECT ACTIVES_YOY_VAR FROM v",
        "expected_dax": "EVALUATE ROW(\"ACTIVES_YOY_VAR\", [ACTIVES_YOY_VAR])",
        "expected_value": 100.0,
        "view_name": "DB.SCH.V",
    }
    monkeypatch.setattr(bi_truth_service, "_load_suite", lambda *a, **kw: {"cases": [fake_case]})

    monkeypatch.setattr(
        "semabridge.repository.model_repository.ModelRepository.validate_project_view",
        lambda self, pid, v: v,
    )
    monkeypatch.setattr(
        bi_truth_service,
        "_save_run_history",
        lambda *a, **kw: None,
    ) if hasattr(bi_truth_service, "_save_run_history") else None

    out = bi_truth_service.run_truth_suite(
        project_id="proj-hr_t",
        view="DB.SCH.V",
        live_parity=True,
        sql_executor=lambda sql: [{"ACTIVES_YOY_VAR": None}],
        dax_executor=lambda dax: [{"ACTIVES_YOY_VAR": 100.0}],
    )
    results = out.get("results") or []
    assert len(results) == 1
    assert results[0]["verdict"] == "NOT_COMPARABLE"
    assert results[0]["comparison_details"].get("rule_applied") == "deployed_null_placeholder"


def test_databricks_publisher_declines_semi_additive_metric():
    """DatabricksPublisher must decline non_additive_dimension metrics instead of emitting unrestricted SQL."""
    from types import SimpleNamespace
    from semabridge.connectors.databricks_publisher import (
        DatabricksPublisher,
        TRANSLATION_TYPE_DAX_SKIPPED,
    )

    pub = DatabricksPublisher.__new__(DatabricksPublisher)
    pub._dbx_behavior = SimpleNamespace(
        hybrid_metric_execution_enabled=False,
        strict_precompute_for_complex=True,
    )
    pub._measure_translator = SimpleNamespace(classify_dax_measure_tier=lambda expr: "tier1")

    metric = SimpleNamespace(
        unique_name="EMPCOUNT",
        expression="CALCULATE(COUNT(Employee[EmpID]), FILTER(ALL(Date), Date[Date] = MAX(Date[Date])))",
        sql_expression="COUNT(EMPLOYEE.EMPID)",
        non_additive_dimension="PERIODNUMBER",
        advisory_categories=["non_additive_semantic_gap"],
        advisory_notes=["Snowflake NON ADDITIVE BY diverges from DAX FILTER(ALL(...))"],
        sync_failure_reason=None,
    )
    sql_expr, t_type = pub._resolve_measure_sql(metric, dataset=SimpleNamespace(columns=[]), sml_model=None)
    assert sql_expr is None
    assert t_type == TRANSLATION_TYPE_DAX_SKIPPED
    assert "translation_declined" in metric.advisory_categories
    assert metric.sync_failure_reason and "semi-additive" in metric.sync_failure_reason


def test_cross_platform_partial_verdict_is_not_pass(monkeypatch):
    """When 2 of 3 engines return identical values and 1 returns NO_VALUE, verdict must be PARTIAL_PASS, not PASS."""
    from semabridge.sync import cross_platform
    from semabridge.sync.parity_engines.base import EngineResult

    monkeypatch.setattr(
        cross_platform,
        "_resolve_engine_targets",
        lambda **kwargs: {
            "logical_model_id": "m1",
            "logical_model_name": "M1",
            "cross_project": False,
            "cross_model": False,
            "cross_project_note": "",
            "engines": {
                "snowflake": {"project_id": "p1", "view": "V1", "platform": "SNOWFLAKE", "config": {}},
                "fabric": {"project_id": "p2", "view": "V2", "platform": "FABRIC", "config": {}},
                "databricks": {"project_id": "p3", "view": "V3", "platform": "DATABRICKS", "config": {}},
            },
        },
    )

    class _FakeAdapter:
        def __init__(self, plat):
            self.platform = plat

        def run(self, **kwargs):
            if self.platform == "databricks":
                return EngineResult(platform="databricks", query_text="SELECT 1", status="NO_VALUE", value=None, error="empty view")
            return EngineResult(platform=self.platform, query_text="SELECT 1", status="SUCCESS", value=100.0, raw_value=100.0)

    monkeypatch.setattr("semabridge.sync.parity_engines.get_engine_adapter", lambda plat, mode="live": _FakeAdapter(plat))
    res = cross_platform.check_cross_platform_parity(
        metric_name="M1",
        engines=["snowflake", "fabric", "databricks"],
        mode="live",
    )
    assert res["verdict"] == "PARTIAL_PASS"
    assert res["verdict_label"] == "PARTIAL PASS (2/3 engines)"
