from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from semabridge.ai.semantic_sql_governance import inspect_and_guard_generated_sql
from semabridge.reconciliation.evidence_pack import build_evidence_pdf
from semabridge.reconciliation.golden_dataset_service import reconcile_golden_dataset_end_to_end


def test_1_5_current_date_rewrite_contract():
    m_base = SimpleNamespace(name="TOTAL_SALES", sql_expression="SUM(CASE WHEN IS_YTD THEN AMT END)", description="")
    m_sply = SimpleNamespace(name="TOTAL_SALES_SPLY", sql_expression="SUM(CASE WHEN IS_YTD_SPLY_YEAR THEN AMT END)", description="")

    # 1. Non-SEMANTIC_VIEW / missing SPLY variant -> refused, never silently executed with wall-clock CURRENT_DATE
    refused = inspect_and_guard_generated_sql(
        sql="SELECT SUM(Amount) FROM Sales WHERE OrderDate >= CURRENT_DATE - 30",
        prompt="last 30 days sales",
        all_metrics=[m_base],
        semantic_view_name="DB.SCH.SV_SALES",
    )
    assert refused.allowed is False
    assert "CURRENT_DATE" in refused.refusal_reason

    # 2. Unambiguous target_sv + base_m + sply_m -> rewritten to governed SEMANTIC_VIEW period metrics
    rewritten = inspect_and_guard_generated_sql(
        sql="SELECT * FROM SEMANTIC_VIEW(DB.SCH.SV_SALES METRICS TOTAL_SALES DIMENSIONS CALENDAR.YEAR) WHERE CALENDAR.DATE >= CURRENT_DATE",
        prompt="sales yoy",
        all_metrics=[m_base, m_sply],
        semantic_view_name="DB.SCH.SV_SALES",
    )
    assert rewritten.allowed is True
    assert rewritten.rewritten_sql is not None
    assert "CURRENT_DATE" not in rewritten.rewritten_sql.upper()
    assert "TOTAL_SALES_SPLY" in rewritten.rewritten_sql


def test_2_2_golden_dataset_staleness_flag(monkeypatch):
    monkeypatch.setenv("SEMABRIDGE_MOCK_PARITY", "1")
    mock_snap = SimpleNamespace(deployed_at=datetime(2026, 12, 1, tzinfo=timezone.utc))
    mock_db = MagicMock()
    mock_db.query.return_value.filter.return_value.order_by.return_value.first.return_value = mock_snap
    mock_repo = MagicMock()
    mock_repo._session.return_value.__enter__.return_value = mock_db

    with (
        patch("semabridge.reconciliation.golden_dataset_service.is_mock_parity_enabled", return_value=True),
        patch("semabridge.reconciliation.golden_dataset_service.execute_warehouse_target_for_golden_dataset", return_value=([{"REGION": "East", "TOTAL_REVENUE": 100.0}], "SELECT 1", None)),
        patch("semabridge.repository.model_repository.ModelRepository", return_value=mock_repo),
    ):
        res = reconcile_golden_dataset_end_to_end(
            project_id="proj-synth",
            metric_name="TOTAL_REVENUE",
            dimension_keys=["Region"],
            golden_rows=[{"Region": "East", "TOTAL_REVENUE": 100.0}],
            target_view="SV_SALES",
            upload_timestamp="2025-01-01T00:00:00Z",
        )
    assert res["is_stale"] is True
    assert "older than" in (res["staleness_warning"] or "")


def test_4_2_evidence_pdf_renders_empty_notice_and_rows():
    empty_pdf = build_evidence_pdf([], project_id="proj-empty").decode("latin-1")
    assert "No reconciliation runs recorded" in empty_pdf

    populated_pdf = build_evidence_pdf(
        [{"metric_name": "METRIC_A", "status": "PASS", "dax_row_count": 5, "sql_row_count": 5, "max_percentage_delta": 0.0}],
        project_id="proj-pop",
    ).decode("latin-1")
    assert "METRIC_A" in populated_pdf
    assert "PASS" in populated_pdf


def test_4_1_all_orm_tables_have_migration_coverage():
    import glob
    import re

    orm_tables = set()
    for p in glob.glob("src/semabridge/repository/orm/*.py"):
        orm_tables.update(re.findall(r'__tablename__\s*=\s*"([^"]+)"', open(p, encoding="utf-8").read()))
    all_mig = "\n".join(
        open(p, encoding="utf-8").read()
        for p in glob.glob("src/semabridge/migrations/schema_versions/*.py")
        + glob.glob("src/semabridge/migrations/versions/*.py")
    )
    missing = sorted(t for t in orm_tables if f'"{t}"' not in all_mig and f"'{t}'" not in all_mig)
    assert missing == []
