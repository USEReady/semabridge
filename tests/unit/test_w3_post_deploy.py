"""Post-deploy helpers surface failures instead of swallowing them."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, Mapping, Optional

from semabridge.engine.post_deploy import check_target_base_tables, run_target_post_deploy
from semabridge.sir import SIRModel, SIRTable
from semabridge.spi import RunCredentials

MODEL = SIRModel(model_id="m", name="m", tables=(SIRTable(table_id="sales", source_name="Sales"),))


class _BrokenTarget:
    def list_target_objects(self, config: Mapping[str, Any], creds: RunCredentials) -> Optional[set[str]]:
        raise RuntimeError("warehouse suspended")


class _GenieTarget:
    def run_post_deploy(self, model: SIRModel, fqn: str, cfg: Mapping[str, Any], creds: RunCredentials) -> Dict[str, Any]:
        return {"status": "created", "space_id": "sp-1"}


def test_base_table_check_failure_is_unknown_not_ready() -> None:
    res = check_target_base_tables(_BrokenTarget(), MODEL, {}, RunCredentials())
    assert res["status"] == "unknown"
    assert res["ready"] is False
    assert "warehouse suspended" in res["error"]


def test_genie_space_persist_failure_is_reported_as_warning() -> None:
    row = SimpleNamespace(target_config_json="{not json")
    res = run_target_post_deploy(_GenieTarget(), MODEL, "v", {}, RunCredentials(), project_row=row)
    assert res is not None and res["space_id"] == "sp-1"
    assert any("not saved" in w for w in res["warnings"])
    assert row.target_config_json == "{not json"

    good = SimpleNamespace(target_config_json="{}")
    run_target_post_deploy(_GenieTarget(), MODEL, "v", {}, RunCredentials(), project_row=good)
    assert '"genie_space_id": "sp-1"' in good.target_config_json
