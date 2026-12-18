"""Unit tests for Databricks AI/BI Genie Space pre-check & post-deploy provisioning."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

from semabridge.endpoints.data.databricks.genie import (
    _extract_warehouse_id,
    build_genie_serialized_space,
    ensure_genie_space_on_deploy,
    precheck_genie_space,
)
from semabridge.endpoints.data.databricks.plugin import DatabricksEndpointPlugin
from semabridge.sir import (
    AggOp,
    ColumnRef,
    MeasureAgg,
    SIRColumn,
    SIRDataType,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
)
from semabridge.spi import RunCredentials


def _sample_model() -> SIRModel:
    return SIRModel(
        model_id="sales_demo",
        name="Sales Demo",
        tables=[
            SIRTable(
                table_id="sales",
                source_name="Sales",
                is_fact=True,
                columns=[
                    SIRColumn(column_id="amount", source_name="Amount", data_type=SIRDataType.DECIMAL),
                ],
            )
        ],
        metrics=[
            SIRMetric(
                metric_id="total_sales",
                source_name="Total Sales",
                home_table_id="sales",
                expr=MeasureAgg(op=AggOp.SUM, table_id="sales", expr=ColumnRef(table_id="sales", column_id="amount")),
                presentation=SIRPresentation(
                    label="Total Sales",
                    description="Gross revenue across all orders",
                    synonyms=["revenue", "turnover"],
                ),
            )
        ],
    )


def _mock_resp(status_code: int, payload: dict) -> SimpleNamespace:
    def _raise_for_status():
        if status_code >= 400:
            raise RuntimeError(f"HTTP {status_code}")

    return SimpleNamespace(
        status_code=status_code,
        content=json.dumps(payload).encode("utf-8"),
        text=json.dumps(payload),
        json=lambda: payload,
        raise_for_status=_raise_for_status,
    )


def test_extract_warehouse_id_handles_http_path_and_raw_id() -> None:
    assert _extract_warehouse_id({"warehouse_id": "/sql/1.0/warehouses/abc123def"}) == "abc123def"
    assert _extract_warehouse_id({"warehouse_id": "xyz987"}) == "xyz987"
    assert _extract_warehouse_id({"http_path": "/sql/1.0/warehouses/from_http"}) == "from_http"
    assert _extract_warehouse_id({}) == ""


def test_build_genie_serialized_space_binds_metric_view_and_sir_context() -> None:
    model = _sample_model()
    payload = build_genie_serialized_space(model, "`main`.`analytics`.`sales_demo_metric_view`", {})
    assert payload["version"] == 2
    assert payload["data_sources"]["tables"] == [{"identifier": "main.analytics.sales_demo_metric_view"}]
    instructions = "\n".join(payload["instructions"]["text_instructions"][0]["content"])
    assert "Total Sales" in instructions
    assert "revenue, turnover" in instructions
    assert payload["config"]["sample_questions"][0]["question"] == ["What is the total Total Sales?"]


def test_precheck_fails_cleanly_when_warehouse_or_auth_missing() -> None:
    res = precheck_genie_space(_sample_model(), "main.analytics.mv", {}, RunCredentials())
    assert res["enabled"] is True
    assert res["ready"] is False
    assert len(res["errors"]) >= 2


def test_precheck_detects_create_vs_update_and_permission_denied() -> None:
    model = _sample_model()
    cfg = {"host": "adb-123.azuredatabricks.net", "warehouse_id": "/sql/1.0/warehouses/wh1"}
    creds = RunCredentials(access_token="dapi-test-token")

    with patch("semabridge.endpoints.data.databricks.genie.httpx.get", return_value=_mock_resp(200, {"spaces": []})):
        res_create = precheck_genie_space(model, "main.analytics.mv", cfg, creds)
    assert res_create["ready"] is True
    assert res_create["action"] == "create"

    with patch(
        "semabridge.endpoints.data.databricks.genie.httpx.get",
        return_value=_mock_resp(200, {"spaces": [{"space_id": "sp-99", "title": "Sales Demo", "description": f"semabridge:project={model.model_id}"}]}),
    ):
        res_update = precheck_genie_space(model, "main.analytics.mv", cfg, creds)
    assert res_update["ready"] is True
    assert res_update["action"] == "update"
    assert res_update["existing_space_id"] == "sp-99"

    with patch("semabridge.endpoints.data.databricks.genie.httpx.get", return_value=_mock_resp(403, {"message": "denied"})):
        res_denied = precheck_genie_space(model, "main.analytics.mv", cfg, creds)
    assert res_denied["ready"] is False
    assert any("403" in e for e in res_denied["errors"])


def test_ensure_genie_space_create_update_and_failure_isolation() -> None:
    model = _sample_model()
    cfg = {"host": "adb-123.azuredatabricks.net", "warehouse_id": "wh1"}
    creds = RunCredentials(access_token="dapi-test-token")

    with (
        patch("semabridge.endpoints.data.databricks.genie.httpx.get", return_value=_mock_resp(200, {"spaces": []})),
        patch("semabridge.endpoints.data.databricks.genie.httpx.post", return_value=_mock_resp(200, {"space_id": "sp-new"})),
    ):
        created = ensure_genie_space_on_deploy(model, "main.analytics.mv", cfg, creds)
    assert created["status"] == "created"
    assert created["space_id"] == "sp-new"
    assert created["url"] == "https://adb-123.azuredatabricks.net/genie/rooms/sp-new"

    cfg_upd = {**cfg, "genie_space_id": "sp-existing"}
    with (
        patch("semabridge.endpoints.data.databricks.genie.httpx.get", return_value=_mock_resp(200, {"space_id": "sp-existing"})),
        patch("semabridge.endpoints.data.databricks.genie.httpx.patch", return_value=_mock_resp(200, {"space_id": "sp-existing"})),
    ):
        updated = ensure_genie_space_on_deploy(model, "main.analytics.mv", cfg_upd, creds)
    assert updated["status"] == "updated"
    assert updated["space_id"] == "sp-existing"

    with (
        patch("semabridge.endpoints.data.databricks.genie.httpx.get", return_value=_mock_resp(200, {"space_id": "sp-existing"})),
        patch("semabridge.endpoints.data.databricks.genie.httpx.patch", return_value=_mock_resp(500, {"error": "boom"})),
        patch("semabridge.endpoints.data.databricks.genie_http._sleep"),
    ):
        failed = ensure_genie_space_on_deploy(model, "main.analytics.mv", cfg_upd, creds)
    assert failed["status"] == "failed"
    assert "500" in failed["error"]


def test_plugin_hooks_are_opt_in_by_default() -> None:
    plugin = DatabricksEndpointPlugin()
    model = _sample_model()
    assert plugin.precheck_post_deploy(model, "main.analytics.mv", {}, RunCredentials()) is None
    assert plugin.run_post_deploy(model, "main.analytics.mv", {}, RunCredentials()) is None
    field_names = {f.name for f in plugin.config_schema().target_fields}
    assert "create_genie_space" in field_names
    assert "genie_space_title" in field_names


def test_serialized_space_follows_genie_schema_v2_ids_and_ordering() -> None:
    """Databricks rejects (HTTP 400) element ids that are not 32 lowercase hex chars and unsorted arrays."""
    base = _sample_model()
    extra = [
        base.metrics[0].model_copy(update={"metric_id": f"m{i}", "source_name": name, "presentation": SIRPresentation(label=name)})
        for i, name in enumerate(["Zeta Units", "Alpha Units", "Mid Units"])
    ]
    model = base.model_copy(update={"metrics": [*base.metrics, *extra]})
    payload = build_genie_serialized_space(model, "main.analytics.mv", {"project_id": "proj-1"})

    ids = [q["id"] for q in payload["config"]["sample_questions"]]
    ids.append(payload["instructions"]["text_instructions"][0]["id"])
    assert all(len(i) == 32 and all(c in "0123456789abcdef" for c in i) for i in ids)
    questions = payload["config"]["sample_questions"]
    assert [q["id"] for q in questions] == sorted(q["id"] for q in questions)
    assert len(questions) == 4
    assert len(payload["instructions"]["text_instructions"][0]["content"]) == 1
    assert build_genie_serialized_space(model, "main.analytics.mv", {"project_id": "proj-1"}) == payload


def test_failed_create_reports_databricks_error_message() -> None:
    model = _sample_model()
    cfg = {"host": "adb-123.azuredatabricks.net", "warehouse_id": "wh1"}
    body = {"error_code": "INVALID_PARAMETER_VALUE", "message": "Invalid serialized_space: element id must be 32 hex"}
    with (
        patch("semabridge.endpoints.data.databricks.genie.httpx.get", return_value=_mock_resp(200, {"spaces": []})),
        patch("semabridge.endpoints.data.databricks.genie.httpx.post", return_value=_mock_resp(400, body)),
    ):
        failed = ensure_genie_space_on_deploy(model, "main.analytics.mv", cfg, RunCredentials(access_token="dapi-test"))
    assert failed["status"] == "failed"
    assert "400" in failed["error"] and "element id must be 32 hex" in failed["error"]
