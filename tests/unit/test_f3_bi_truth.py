"""F3 follow-up (N3): BI-Truth values are finite, carry provenance, use the parity tolerance
preference and flag cases certified by the same user who deployed."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Tuple

import pytest
from fastapi.testclient import TestClient

from semabridge.api import create_app
from semabridge.governance.truth_suite import (
    APPROVED,
    AWAITING_SOURCE as NEEDS_SOURCE_VALUE,
    evaluate_bi_truth_suite,
    set_bi_truth_source_value,
)
from semabridge.governance.parity_and_truth import within_parity_tolerance
from semabridge.store.models import RunJobRow, TruthCaseRow


def _h(user: str) -> Dict[str, str]:
    return {"x-semabridge-user": user, "x-semabridge-tenant": "t1"}


OWNER, REVIEWER = _h("owner"), _h("reviewer")


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    for var in ("SEMABRIDGE_ENV", "SEMABRIDGE_DEPLOYMENT_PROFILE", "WEBSITE_AUTH_ENABLED"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SEMABRIDGE_DEV_AUTH", "1")
    monkeypatch.setenv("SEMABRIDGE_SWEEP_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("SEMABRIDGE_TENANT_ADMINS", "t1/owner")
    monkeypatch.setenv("SEMABRIDGE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SEMABRIDGE_MODEL_ROOTS", str(tmp_path / "models"))
    (tmp_path / "models").mkdir()
    return TestClient(create_app(database_url=f"sqlite:///{tmp_path / 'cp.db'}"), raise_server_exceptions=False)


def _project_with_case(client: TestClient) -> Tuple[str, str]:
    body = {"name": "p", "source_plugin": "powerbi", "target_plugin": "snowflake",
            "source_config": {"pbix_path": "x.pbix"}, "target_config": {"database": "DB"}}
    pid = client.post("/api/projects", json=body, headers=OWNER).json()["project_id"]
    client.post(f"/api/projects/{pid}/members", json={"user_id": "reviewer", "role": "editor"}, headers=OWNER)
    store = client.app.state.container.store
    with store.session("t1") as sess:
        sess.add(TruthCaseRow(case_id="tc-1", tenant_id="t1", project_id=pid, metric_id="m1", question="q",
                              expected_source_value=None, expected_sql="", status=NEEDS_SOURCE_VALUE))
    return pid, "tc-1"


def _deployed_by(client: TestClient, pid: str, user: str) -> None:
    with client.app.state.container.store.session("t1") as sess:
        sess.add(RunJobRow(run_id=uuid.uuid4().hex, tenant_id="t1", project_id=pid, run_kind="sync",
                           status="succeeded", triggered_by=user, created_at=datetime.now(timezone.utc)))


@pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_non_finite_source_values_are_rejected(client: TestClient, raw: str) -> None:
    pid, case = _project_with_case(client)
    resp = client.put(f"/api/governance/bi-truth/{pid}/cases/{case}", content=f'{{"expected_source_value": {raw}}}',
                      headers={**OWNER, "content-type": "application/json"})
    assert resp.status_code in (400, 422)
    store = client.app.state.container.store
    with pytest.raises(ValueError, match="finite"):
        set_bi_truth_source_value(store, project_id=pid, case_id=case, value=float("nan"), actor="owner", tenant_id="t1")


def test_entered_value_records_provenance(client: TestClient) -> None:
    pid, case = _project_with_case(client)
    resp = client.put(f"/api/governance/bi-truth/{pid}/cases/{case}", json={"expected_source_value": 100.0}, headers=REVIEWER)
    assert resp.status_code == 200
    body = resp.json()
    assert (body["status"], body["source_value_origin"], body["source_value_entered_by"]) == (APPROVED, "editor", "reviewer")


def test_tolerance_is_relative_with_an_absolute_floor() -> None:
    assert within_parity_tolerance(1_000_000.0, 1_000_050.0)  # 5e-5 relative
    assert not within_parity_tolerance(1_000_000.0, 1_000_500.0)
    assert within_parity_tolerance(1_000_000.0, 1_000_500.0, rel_tol=1e-3)
    assert within_parity_tolerance(0.0, 5e-7) and not within_parity_tolerance(0.0, 1e-3)


def test_evaluation_uses_preference_and_flags_self_certification(client: TestClient) -> None:
    pid, case = _project_with_case(client)
    store = client.app.state.container.store
    set_bi_truth_source_value(store, project_id=pid, case_id=case, value=1_000_000.0, actor="owner", tenant_id="t1")

    loose = evaluate_bi_truth_suite(store, project_id=pid, actor="owner", target_values={"m1": 1_000_500.0},
                                    rel_tolerance=1e-3, tenant_id="t1")
    strict = evaluate_bi_truth_suite(store, project_id=pid, actor="owner", target_values={"m1": 1_000_500.0}, tenant_id="t1")
    assert loose["passed_cases"] == 1 and strict["passed_cases"] == 0

    # Single-user local mode: no recorded deployer, so nothing is flagged.
    assert strict["self_certified_cases"] == 0 and strict["deployed_by"] == ""
    _deployed_by(client, pid, "owner")
    flagged = evaluate_bi_truth_suite(store, project_id=pid, actor="owner", target_values={"m1": 1_000_000.0}, tenant_id="t1")
    assert flagged["deployed_by"] == "owner" and flagged["self_certified_cases"] == 1
    assert flagged["results"][0]["self_certified"] is True

    set_bi_truth_source_value(store, project_id=pid, case_id=case, value=1_000_000.0, actor="reviewer", tenant_id="t1")
    independent = evaluate_bi_truth_suite(store, project_id=pid, actor="owner", target_values={"m1": 1_000_000.0}, tenant_id="t1")
    assert independent["self_certified_cases"] == 0


@pytest.mark.parametrize("bad", [-0.1, 1.0, 5, "x", True])
def test_invalid_parity_tolerance_preference_is_rejected(client: TestClient, bad: object) -> None:
    resp = client.put("/api/settings/preferences", json={"default_parity_tolerance": bad}, headers=OWNER)
    assert resp.status_code == 400, resp.text
