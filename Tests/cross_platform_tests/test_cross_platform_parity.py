"""Unit tests for Step 2 check_cross_platform_parity rewiring."""
from decimal import Decimal
import pytest
from unittest.mock import MagicMock, patch

from semabridge.sync.cross_platform import check_cross_platform_parity
from semabridge.sync.parity_engines.base import EngineResult


def test_cross_platform_parity_empty_request_returns_not_comparable():
    res = check_cross_platform_parity()
    assert res["parity_passed"] is False
    assert res["verdict"] == "NOT_COMPARABLE"
    assert res["status"] == "not compared"
    assert res["compared_count"] == 0


def test_cross_platform_parity_two_matching_engines_passes():
    sf_res = EngineResult(
        platform="snowflake",
        query_text="SELECT * FROM SEMANTIC_VIEW(...) METRICS Revenue;",
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        columns=["Revenue"],
        rows=[[100.0]],
    )
    db_res = EngineResult(
        platform="databricks",
        query_text="SELECT MEASURE(`Revenue`) FROM ...;",
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        columns=["MEASURE(Revenue)"],
        rows=[[100.0]],
    )

    mock_sf_adapter = MagicMock()
    mock_sf_adapter.run.return_value = sf_res
    mock_db_adapter = MagicMock()
    mock_db_adapter.run.return_value = db_res

    def mock_get_adapter(plat, **kwargs):
        if plat == "snowflake":
            return mock_sf_adapter
        elif plat == "databricks":
            return mock_db_adapter
        return None

    with patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=mock_get_adapter):
        res = check_cross_platform_parity(
            metric_name="Revenue",
            project_id="test_proj",
            engines=["snowflake", "databricks"],
        )
        assert res["parity_passed"] is True
        assert res["verdict"] == "PASS"
        assert res["status"] == "passed"
        assert res["compared_count"] == 2
        assert res["snowflake"]["success"] is True
        assert res["databricks"]["success"] is True
        assert len(res["results"]) == 2


def test_cross_platform_parity_differing_values_fails():
    sf_res = EngineResult(
        platform="snowflake",
        query_text="...",
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        columns=["Revenue"],
        rows=[[100.0]],
    )
    db_res = EngineResult(
        platform="databricks",
        query_text="...",
        status="SUCCESS",
        value=Decimal("90.0000"),
        raw_value=90.0,
        columns=["Revenue"],
        rows=[[90.0]],
    )

    mock_sf_adapter = MagicMock()
    mock_sf_adapter.run.return_value = sf_res
    mock_db_adapter = MagicMock()
    mock_db_adapter.run.return_value = db_res

    def mock_get_adapter(plat, **kwargs):
        if plat == "snowflake":
            return mock_sf_adapter
        elif plat == "databricks":
            return mock_db_adapter
        return None

    with patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=mock_get_adapter):
        res = check_cross_platform_parity(
            metric_name="Revenue",
            project_id="test_proj",
            engines=["snowflake", "databricks"],
            tolerance_pct=0.01,
        )
        assert res["parity_passed"] is False
        assert res["verdict"] == "FAIL"
        assert res["status"] == "failed"
        assert len(res["diverging_pairs"]) > 0


def test_cross_platform_parity_tolerance_override_passes():
    sf_res = EngineResult(
        platform="snowflake",
        query_text="...",
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        rows=[[100.0]],
    )
    db_res = EngineResult(
        platform="databricks",
        query_text="...",
        status="SUCCESS",
        value=Decimal("98.0000"),
        raw_value=98.0,
        rows=[[98.0]],
    )

    mock_sf_adapter = MagicMock()
    mock_sf_adapter.run.return_value = sf_res
    mock_db_adapter = MagicMock()
    mock_db_adapter.run.return_value = db_res

    def mock_get_adapter(plat, **kwargs):
        if plat == "snowflake":
            return mock_sf_adapter
        elif plat == "databricks":
            return mock_db_adapter
        return None

    with patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=mock_get_adapter):
        # 2% difference, but tolerance set to 5% -> PASS
        res = check_cross_platform_parity(
            metric_name="Revenue",
            project_id="test_proj",
            engines=["snowflake", "databricks"],
            tolerance_pct=5.0,
        )
        assert res["parity_passed"] is True
        assert res["verdict"] == "PASS"


def test_cross_platform_parity_fewer_than_two_engines_not_comparable():
    sf_res = EngineResult(
        platform="snowflake",
        query_text="...",
        status="NOT_CONFIGURED",
        error="NOT_CONFIGURED: Missing warehouse credentials",
    )
    db_res = EngineResult(
        platform="databricks",
        query_text="...",
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        rows=[[100.0]],
    )

    mock_sf_adapter = MagicMock()
    mock_sf_adapter.run.return_value = sf_res
    mock_db_adapter = MagicMock()
    mock_db_adapter.run.return_value = db_res

    def mock_get_adapter(plat, **kwargs):
        if plat == "snowflake":
            return mock_sf_adapter
        elif plat == "databricks":
            return mock_db_adapter
        return None

    with patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=mock_get_adapter):
        res = check_cross_platform_parity(
            metric_name="Revenue",
            project_id="test_proj",
            engines=["snowflake", "databricks"],
        )
        assert res["parity_passed"] is False
        assert res["verdict"] == "NOT_COMPARABLE"
        assert res["compared_count"] == 1
        assert "NOT_CONFIGURED" in res["error"]


def test_cross_platform_parity_three_way_success():
    sf_res = EngineResult(
        platform="snowflake",
        query_text="SELECT * FROM SEMANTIC_VIEW(...) METRICS Revenue;",
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        columns=["Revenue"],
        rows=[[100.0]],
    )
    db_res = EngineResult(
        platform="databricks",
        query_text="SELECT MEASURE(`Revenue`) FROM ...;",
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        columns=["Revenue"],
        rows=[[100.0]],
    )
    fab_res = EngineResult(
        platform="fabric",
        query_text='EVALUATE ROW("Value", [Revenue])',
        status="SUCCESS",
        value=Decimal("100.0000"),
        raw_value=100.0,
        columns=["Revenue"],
        rows=[[100.0]],
    )

    adapters = {
        "snowflake": MagicMock(run=MagicMock(return_value=sf_res)),
        "databricks": MagicMock(run=MagicMock(return_value=db_res)),
        "fabric": MagicMock(run=MagicMock(return_value=fab_res)),
    }

    with patch("semabridge.sync.parity_engines.get_engine_adapter", side_effect=lambda plat, **kwargs: adapters.get(plat)):
        res = check_cross_platform_parity(
            metric_name="Revenue",
            project_id="test_proj",
            engines=["snowflake", "databricks", "fabric"],
        )
        assert res["parity_passed"] is True
        assert res["verdict"] == "PASS"
        assert res["compared_count"] == 3
        assert res["fabric"]["success"] is True
        assert res["snowflake"]["success"] is True
        assert res["databricks"]["success"] is True


def test_mock_parity_engine_execution():
    from semabridge.sync.parity_engines import get_engine_adapter
    mock_engine = get_engine_adapter("snowflake", mode="mock")
    assert mock_engine is not None

    res = mock_engine.run(
        project_id="proj_test",
        view="cat.sch.view",
        metric="CustomMetric",
        config={"fixtures": {"CustomMetric": {"value": 50.0}}},
    )
    assert res.status == "SUCCESS"
    assert res.raw_value == 50.0
    assert str(res.value) == "50.0000"


def test_cross_platform_user_wise_isolation():
    """Verify user-wise auth, project ownership, and history isolation across users."""
    from fastapi import HTTPException
    from fastapi.testclient import TestClient
    from semabridge.api.main import app
    from semabridge.repository.orm.session_factory import db_manager
    from semabridge.repository.orm.ai_models import MetricComparisonRunRow

    client = TestClient(app)
    current_user = {"uid": None, "admin": False}
    project_owners = {"proj-user-a": "101", "proj-user-b": "102"}

    def _fake_require_uid(_request):
        if current_user["uid"] is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        return current_user["uid"]

    def _fake_assert_access(project_id, uid, **_kwargs):
        if current_user["admin"]:
            return
        if project_owners.get(project_id) != str(uid):
            raise HTTPException(status_code=403, detail="Forbidden")

    def _fake_is_admin(uid):
        return bool(current_user["admin"]) and uid is not None

    with (
        patch("semabridge.api.services.project_ownership_service.require_request_user_id", side_effect=_fake_require_uid),
        patch("semabridge.api.services.project_ownership_service.assert_project_access", side_effect=_fake_assert_access),
        patch("semabridge.api.services.project_ownership_service._is_admin_user", side_effect=_fake_is_admin),
    ):
        # 1. Unauthenticated requests rejected
        assert client.post("/api/cross-platform/compile", json={"project_id": "proj-user-a", "metric_name": "M1"}).status_code == 401
        assert client.post("/api/cross-platform/parity-check", json={"project_id": "proj-user-a", "metric_name": "M1", "mode": "mock"}).status_code == 401
        assert client.get("/api/cross-platform/history?project_id=proj-user-a").status_code == 401

        # 2. User A (101) runs mock parity on proj-user-a
        current_user["uid"] = "101"
        r_comp_a = client.post("/api/cross-platform/compile", json={"project_id": "proj-user-a", "metric_name": "M1"})
        assert r_comp_a.status_code == 200
        r_run_a = client.post("/api/cross-platform/parity-check", json={"project_id": "proj-user-a", "metric_name": "M1", "mode": "mock"})
        assert r_run_a.status_code == 200
        run_a_id = r_run_a.json().get("run_id")
        assert r_run_a.json().get("owner_id") == "101"

        # 3. User B (102) runs mock parity on proj-user-b, and is blocked on proj-user-a
        current_user["uid"] = "102"
        assert client.post("/api/cross-platform/compile", json={"project_id": "proj-user-a", "metric_name": "M1"}).status_code == 403
        assert client.post("/api/cross-platform/parity-check", json={"project_id": "proj-user-a", "metric_name": "M1", "mode": "mock"}).status_code == 403
        assert client.get("/api/cross-platform/history?project_id=proj-user-a").status_code == 403

        r_run_b = client.post("/api/cross-platform/parity-check", json={"project_id": "proj-user-b", "metric_name": "M2", "mode": "mock"})
        assert r_run_b.status_code == 200
        run_b_id = r_run_b.json().get("run_id")

        # 4. User B listing history without project_id sees only User B's runs, never User A's
        r_hist_b = client.get("/api/cross-platform/history")
        assert r_hist_b.status_code == 200
        ids_b = {r["run_id"] for r in r_hist_b.json()["runs"]}
        assert run_b_id in ids_b
        assert run_a_id not in ids_b

        # 5. Admin sees both
        current_user["uid"] = "1"
        current_user["admin"] = True
        r_hist_admin = client.get("/api/cross-platform/history")
        assert r_hist_admin.status_code == 200
        ids_admin = {r["run_id"] for r in r_hist_admin.json()["runs"]}
        assert run_a_id in ids_admin
        assert run_b_id in ids_admin

    # Clean up test rows
    with db_manager.get_session_factory()() as session:
        session.query(MetricComparisonRunRow).filter(
            MetricComparisonRunRow.id.in_([run_a_id, run_b_id])
        ).delete(synchronize_session=False)
        session.commit()


