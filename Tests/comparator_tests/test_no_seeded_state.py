"""Static checks ensuring no frontend comparator or cross-platform file has seeded state."""
from __future__ import annotations

import re
from pathlib import Path

FRONTEND_ROOT = Path(__file__).resolve().parents[2] / "frontend" / "src"

TARGET_FILES = [
    FRONTEND_ROOT / "pages" / "MetricComparatorPage.jsx",
    FRONTEND_ROOT / "pages" / "ComparatorPage.jsx",
    FRONTEND_ROOT / "pages" / "GovernanceSuitePage.jsx",
    FRONTEND_ROOT / "components" / "comparator" / "AccessPolicyTab.jsx",
    FRONTEND_ROOT / "components" / "comparator" / "DeploymentContextCard.jsx",
    FRONTEND_ROOT / "components" / "comparator" / "EvidenceActionBar.jsx",
    FRONTEND_ROOT / "components" / "comparator" / "GoldenDatasetTab.jsx",
    FRONTEND_ROOT / "components" / "comparator" / "MetricParityTab.jsx",
    FRONTEND_ROOT / "components" / "comparator" / "QualityLinterTab.jsx",
    FRONTEND_ROOT / "components" / "comparator" / "SliceParityTab.jsx",
    FRONTEND_ROOT / "components" / "comparator" / "TimeWindowParityTab.jsx",
]


def test_all_target_frontend_files_exist():
    for path in TARGET_FILES:
        assert path.exists(), f"Missing target frontend file: {path}"


def test_no_seeded_sql_or_placeholder_queries_in_state():
    """CrossPlatformView and comparator tabs must not seed SQL boxes or auto-select metrics."""
    gov_page = (FRONTEND_ROOT / "pages" / "GovernanceSuitePage.jsx").read_text(encoding="utf-8")
    # Must not auto-select first metric and seed sfSql/dbSql on load
    assert "handleMetricSelect(first.name, list)" not in gov_page, (
        "GovernanceSuitePage.jsx auto-selects the first metric and seeds SQL before user action"
    )
    assert "setDbSql(queryDb)" not in gov_page, (
        "GovernanceSuitePage.jsx copies Snowflake SQL into Databricks SQL box automatically"
    )

    for path in TARGET_FILES:
        text = path.read_text(encoding="utf-8")
        # Check useState(...) initializers for seeded SQL or numeric results
        for match in re.finditer(r"useState\(([^)]+)\)", text):
            init = match.group(1).strip()
            assert not re.search(r"SELECT\s+", init, re.IGNORECASE), (
                f"{path.name} seeds a SQL query in useState({init})"
            )
            assert not re.search(r"EVALUATE\s+", init, re.IGNORECASE), (
                f"{path.name} seeds a DAX query in useState({init})"
            )
            assert "PASS" not in init and "FAIL" not in init, (
                f"{path.name} seeds a verdict status in useState({init})"
            )


def test_metric_comparator_does_not_render_history_as_current_result():
    """MetricComparatorPage must not fall back to history[0] when currentResult is null."""
    mc_page = (FRONTEND_ROOT / "pages" / "MetricComparatorPage.jsx").read_text(encoding="utf-8")
    assert "currentResult || history[0]" not in mc_page, (
        "MetricComparatorPage.jsx falls back to history[0] as currentResult before a run"
    )


def test_comparator_tabs_do_not_default_missing_values_to_zero():
    """GoldenDatasetTab and SliceParityTab must render dashes, never 0 or 0.0000%, for missing values."""
    golden = (FRONTEND_ROOT / "components" / "comparator" / "GoldenDatasetTab.jsx").read_text(encoding="utf-8")
    assert "?? '0.0000'" not in golden, "GoldenDatasetTab.jsx defaults missing absolute_delta to '0.0000'"
    assert ": '0.0000%'" not in golden, "GoldenDatasetTab.jsx defaults missing percentage_delta to '0.0000%'"

    slice_tab = (FRONTEND_ROOT / "components" / "comparator" / "SliceParityTab.jsx").read_text(encoding="utf-8")
    assert "s.source_value ?? 0" not in slice_tab, "SliceParityTab.jsx coerces missing source_value to 0"
    assert "s.target_value ?? 0" not in slice_tab, "SliceParityTab.jsx coerces missing target_value to 0"
    assert ": '0.0000%'" not in slice_tab, "SliceParityTab.jsx defaults missing deltaPct to '0.0000%'"
