from unittest.mock import MagicMock, patch

from semabridge.reconciliation.evidence_pack import build_evidence_pdf, build_evidence_xlsx
from semabridge.sync.cross_platform import check_cross_platform_parity
from semabridge.sync.parity_engines.base import EngineResult


def test_item2_partial_verdict_folded_and_exported_without_pass():
    r_sf = EngineResult(platform="snowflake", query_text="SELECT 1", status="SUCCESS", value=100.0, raw_value=100.0)
    r_fab = EngineResult(platform="fabric", query_text="EVALUATE {100}", status="SUCCESS", value=100.0, raw_value=100.0)
    r_dbx = EngineResult(platform="databricks", query_text="", status="NOT_CONFIGURED", error="Not configured")

    adapters = {
        "snowflake": MagicMock(run=MagicMock(return_value=r_sf)),
        "fabric": MagicMock(run=MagicMock(return_value=r_fab)),
        "databricks": MagicMock(run=MagicMock(return_value=r_dbx)),
    }
    resolution = {
        "engines": {
            "snowflake": {"project_id": "p1", "view": "DB.SCH.V", "logical_model_id": "m1", "logical_model_name": "M"},
            "fabric": {"project_id": "p1", "view": "WS/DS", "logical_model_id": "m1", "logical_model_name": "M"},
            "databricks": {"project_id": "p1", "view": "", "logical_model_id": "m1", "logical_model_name": "M"},
        },
        "logical_model_id": "m1",
        "logical_model_name": "M",
        "cross_project": False,
        "cross_model": False,
        "cross_project_note": "",
        "warnings": [],
    }
    with (
        patch("semabridge.sync.cross_platform._resolve_engine_targets", return_value=resolution),
        patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=lambda eng, mode="live": adapters[eng]),
    ):
        res = check_cross_platform_parity(
            project_id="p1",
            metric_name="METRIC_X",
            engines=["snowflake", "fabric", "databricks"],
            mode="live",
        )

    assert res["verdict"] == "PARTIAL_PASS"
    assert res["verdict_label"] == "PARTIAL PASS (2/3 engines)"
    assert res["partial"] is True
    assert res["parity_passed"] is False

    import re
    pdf_text = build_evidence_pdf([res], project_id="p1").decode("latin-1")
    assert "PARTIAL PASS" in pdf_text
    assert re.search(r"(?<!PARTIAL )\bPASS\b", pdf_text) is None

    xlsx_bytes = build_evidence_xlsx([res], project_id="p1")
    assert len(xlsx_bytes) > 0
    assert len(build_evidence_xlsx([], project_id="p1")) > 0
