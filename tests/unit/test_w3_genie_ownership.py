"""Genie Space matching: configured id first, title only with this project's ownership marker."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import patch

from semabridge.endpoints.data.databricks.genie import ensure_genie_space_on_deploy, precheck_genie_space
from semabridge.sir import SIRModel, SIRTable
from semabridge.spi import RunCredentials

CFG = {"host": "adb-1.azuredatabricks.net", "warehouse_id": "wh1", "project_id": "proj-7"}
CREDS = RunCredentials(access_token="dapi-x")
MARKER = "semabridge:project=proj-7"
GENIE = "semabridge.endpoints.data.databricks.genie.httpx"


def _model() -> SIRModel:
    return SIRModel(model_id="m", name="Sales Demo", tables=(SIRTable(table_id="t", source_name="T"),))


def _resp(status: int, payload: Dict[str, Any]) -> SimpleNamespace:
    def _raise() -> None:
        if status >= 400:
            raise RuntimeError(f"HTTP {status}")

    body = json.dumps(payload)
    return SimpleNamespace(status_code=status, content=body.encode(), text=body, json=lambda: payload, raise_for_status=_raise)


def test_title_match_without_marker_is_never_patched() -> None:
    listing = _resp(200, {"spaces": [{"space_id": "sp-other", "title": "Sales Demo", "description": "someone else's"}]})
    with patch(f"{GENIE}.get", return_value=listing), patch(f"{GENIE}.post", return_value=_resp(200, {"space_id": "sp-new"})) as post, patch(f"{GENIE}.patch") as patch_call:
        res = ensure_genie_space_on_deploy(_model(), "main.gold.mv", CFG, CREDS)
    assert res["status"] == "created" and res["space_id"] == "sp-new"
    patch_call.assert_not_called()
    assert MARKER in post.call_args.kwargs["json"]["description"]
    assert any("not owned by this project" in w for w in res["warnings"])


def test_title_match_with_marker_is_updated() -> None:
    listing = _resp(200, {"spaces": [{"space_id": "sp-mine", "title": "Sales Demo", "description": f"synced [{MARKER}]"}]})
    with patch(f"{GENIE}.get", return_value=listing), patch(f"{GENIE}.patch", return_value=_resp(200, {"space_id": "sp-mine"})) as patch_call:
        res = ensure_genie_space_on_deploy(_model(), "main.gold.mv", CFG, CREDS)
    assert res["status"] == "updated"
    assert patch_call.call_args.args[0].endswith("/genie/spaces/sp-mine")


def test_configured_space_id_is_looked_up_by_id_and_missing_id_fails() -> None:
    cfg = {**CFG, "genie_space_id": "sp-cfg"}
    with patch(f"{GENIE}.get", return_value=_resp(200, {"space_id": "sp-cfg"})) as get:
        ok = precheck_genie_space(_model(), "main.gold.mv", cfg, CREDS)
    assert ok["ready"] and ok["action"] == "update" and ok["existing_space_id"] == "sp-cfg"
    assert get.call_args.args[0].endswith("/genie/spaces/sp-cfg")

    with patch(f"{GENIE}.get", return_value=_resp(404, {"error": "missing"})):
        pre = precheck_genie_space(_model(), "main.gold.mv", cfg, CREDS)
    assert pre["ready"] is False
    assert any("sp-cfg" in e and "not found" in e for e in pre["errors"])

    with patch(f"{GENIE}.get", return_value=_resp(404, {})), patch(f"{GENIE}.patch") as patch_call, patch(f"{GENIE}.post") as post:
        dep = ensure_genie_space_on_deploy(_model(), "main.gold.mv", cfg, CREDS)
    assert dep["status"] == "failed" and "not found" in dep["error"]
    patch_call.assert_not_called()
    post.assert_not_called()


def test_truncated_listing_warns() -> None:
    pages: List[SimpleNamespace] = [_resp(200, {"spaces": [], "next_page_token": f"t{i}"}) for i in range(10)]
    with patch(f"{GENIE}.get", side_effect=pages):
        res = precheck_genie_space(_model(), "main.gold.mv", CFG, CREDS)
    assert res["action"] == "create"
    assert any("truncated" in w for w in res["warnings"])
