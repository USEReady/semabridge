"""Genie Space create/update retries (transient errors only) and the retry on an unchanged sync."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import patch

import httpx

from semabridge.endpoints.data.databricks.genie import build_genie_serialized_space, ensure_genie_space_on_deploy
from semabridge.engine.pipeline import SyncEngine
from semabridge.engine.post_deploy import post_deploy_needs_retry
from semabridge.spi import RunCredentials
from semabridge.store import ControlPlaneStore, RunJobRow

from test_databricks_genie import _sample_model

_GENIE = "semabridge.endpoints.data.databricks.genie"
_CFG = {"host": "adb-123.azuredatabricks.net", "warehouse_id": "wh1"}
_CREDS = RunCredentials(access_token="dapi-test")


def _resp(status: int, payload: Dict[str, Any], headers: Dict[str, str] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        status_code=status, content=json.dumps(payload).encode(), text=json.dumps(payload),
        json=lambda: payload, headers=headers or {},
    )


def _sequence(*items: Any):
    """Side effect returning (or raising) each item in turn."""
    queue: List[Any] = list(items)

    def _next(*_a: Any, **_k: Any) -> Any:
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return _next


def test_instruction_tells_genie_not_to_add_its_own_filters() -> None:
    payload = build_genie_serialized_space(_sample_model(), "main.analytics.mv", _CFG)
    text = payload["instructions"]["text_instructions"][0]["content"][0]
    assert "Do not add filters the question does not ask for" in text
    assert "latest date" in text


def test_transient_error_is_retried_then_succeeds() -> None:
    cfg = {**_CFG, "genie_space_id": "sp-1"}
    sleeps: List[float] = []
    with (
        patch(f"{_GENIE}.httpx.get", return_value=_resp(200, {"space_id": "sp-1"})),
        patch(f"{_GENIE}.httpx.patch", side_effect=_sequence(_resp(503, {"error": "busy"}), _resp(200, {"space_id": "sp-1"}))) as p,
        patch(f"{_GENIE}_http._sleep", side_effect=sleeps.append),
    ):
        out = ensure_genie_space_on_deploy(_sample_model(), "main.analytics.mv", cfg, _CREDS)
    assert out["status"] == "updated" and out["attempts"] == 2
    assert p.call_count == 2 and sleeps == [1.0]
    assert any("attempt 2 of 3" in w for w in out["warnings"])


def test_payload_error_is_not_retried() -> None:
    cfg = {**_CFG, "genie_space_id": "sp-1"}
    with (
        patch(f"{_GENIE}.httpx.get", return_value=_resp(200, {"space_id": "sp-1"})),
        patch(f"{_GENIE}.httpx.patch", return_value=_resp(400, {"message": "bad serialized_space"})) as p,
        patch(f"{_GENIE}_http._sleep") as sl,
    ):
        out = ensure_genie_space_on_deploy(_sample_model(), "main.analytics.mv", cfg, _CREDS)
    assert out["status"] == "failed" and out["attempts"] == 1
    assert p.call_count == 1 and sl.call_count == 0
    assert "bad serialized_space" in out["error"]


def test_gives_up_after_three_attempts() -> None:
    cfg = {**_CFG, "genie_space_id": "sp-1"}
    sleeps: List[float] = []
    with (
        patch(f"{_GENIE}.httpx.get", return_value=_resp(200, {"space_id": "sp-1"})),
        patch(f"{_GENIE}.httpx.patch", return_value=_resp(500, {"error": "boom"})) as p,
        patch(f"{_GENIE}_http._sleep", side_effect=sleeps.append),
    ):
        out = ensure_genie_space_on_deploy(_sample_model(), "main.analytics.mv", cfg, _CREDS)
    assert out["status"] == "failed" and out["attempts"] == 3
    assert p.call_count == 3 and sleeps == [1.0, 2.0]
    assert "500" in out["error"] and "gave up after 3 attempts" in out["error"]


def test_retry_after_header_is_used_and_capped() -> None:
    cfg = {**_CFG, "genie_space_id": "sp-1"}
    sleeps: List[float] = []
    responses = _sequence(
        _resp(429, {}, {"Retry-After": "4"}), _resp(429, {}, {"Retry-After": "120"}), _resp(200, {"space_id": "sp-1"})
    )
    with (
        patch(f"{_GENIE}.httpx.get", return_value=_resp(200, {"space_id": "sp-1"})),
        patch(f"{_GENIE}.httpx.patch", side_effect=responses),
        patch(f"{_GENIE}_http._sleep", side_effect=sleeps.append),
    ):
        out = ensure_genie_space_on_deploy(_sample_model(), "main.analytics.mv", cfg, _CREDS)
    assert out["status"] == "updated" and sleeps == [4.0, 10.0]


def test_timed_out_create_is_not_duplicated_on_retry() -> None:
    """The create timed out but Databricks made the space: the retry finds it by its marker and updates it."""
    model = _sample_model()
    owned = {"space_id": "sp-made", "title": "Sales Demo", "description": "synced [semabridge:project=sales_demo]"}
    listings = _sequence(_resp(200, {"spaces": []}), _resp(200, {"spaces": [owned]}))
    with (
        patch(f"{_GENIE}.httpx.get", side_effect=listings),
        patch(f"{_GENIE}.httpx.post", side_effect=httpx.ReadTimeout("timed out")) as post,
        patch(f"{_GENIE}.httpx.patch", return_value=_resp(200, {"space_id": "sp-made"})) as patch_call,
        patch(f"{_GENIE}_http._sleep"),
    ):
        out = ensure_genie_space_on_deploy(model, "main.analytics.mv", _CFG, _CREDS)
    assert post.call_count == 1 and patch_call.call_count == 1
    assert out["status"] == "updated" and out["space_id"] == "sp-made" and out["attempts"] == 2


# --- unchanged sync: should the post-deploy (Genie) step run again? ---------------------------------


def _engine_with_runs(tmp_path: Path, summaries: List[Dict[str, Any] | None]) -> tuple[SyncEngine, str]:
    """Sync runs, oldest first, with the given summaries."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'genie_retry.db'}")
    pid = store.create_project(
        name="P", source_plugin="powerbi", target_plugin="databricks", source_config={}, target_config={}
    )["project_id"]
    eng = SyncEngine(store=store)
    for summary in summaries:
        job = eng.enqueue_run(project_id=pid, run_kind="sync")
        with store.session("default") as sess:
            row = sess.get(RunJobRow, job["run_id"])
            row.status = "succeeded"
            row.summary_json = json.dumps(summary) if summary is not None else ""
    return eng, pid


def test_unchanged_sync_retries_only_when_last_post_deploy_failed(tmp_path: Path) -> None:
    eng, pid = _engine_with_runs(tmp_path / "a", [])
    assert post_deploy_needs_retry(eng.store, pid, "default") is True  # nothing recorded yet

    eng, pid = _engine_with_runs(tmp_path / "b", [{"post_deploy": {"status": "created"}}])
    assert post_deploy_needs_retry(eng.store, pid, "default") is False

    eng, pid = _engine_with_runs(tmp_path / "c", [{"post_deploy": {"status": "created"}}, {"post_deploy": {"status": "failed"}}])
    assert post_deploy_needs_retry(eng.store, pid, "default") is True

    # A later unchanged sync without a post-deploy result does not hide the last real result.
    eng, pid = _engine_with_runs(tmp_path / "d", [{"post_deploy": {"status": "failed"}}, {"deploy_status": "skipped_unchanged"}])
    assert post_deploy_needs_retry(eng.store, pid, "default") is True
