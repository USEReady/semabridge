"""Unit tests for live Source BI (Fabric DAX) vs Target Warehouse parity comparison."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

from semabridge.endpoints.bi.powerbi_fabric.plugin import FabricEndpointPlugin
from semabridge.governance.live_results import _compute_verdict
from semabridge.spi import RunCredentials


def _mock_resp(status_code: int, payload: dict) -> SimpleNamespace:
    return SimpleNamespace(
        status_code=status_code,
        text=json.dumps(payload),
        json=lambda: payload,
    )


def test_fabric_execute_query_parses_dax_rows_and_strips_brackets() -> None:
    plugin = FabricEndpointPlugin()
    cfg = {"workspace_id": "ws-1", "dataset_id": "ds-1"}
    creds = RunCredentials(access_token="pbi-test-token")
    pbi_payload = {
        "results": [
            {
                "tables": [
                    {
                        "rows": [
                            {"[Revenue Won]": 125000.5, "[Opportunity Count]": 42},
                        ]
                    }
                ]
            }
        ]
    }
    with patch("semabridge.endpoints.bi.powerbi_fabric.plugin.httpx.post", return_value=_mock_resp(200, pbi_payload)):
        rows = plugin.execute_query('EVALUATE ROW("Revenue Won", [Revenue Won])', cfg, creds)
    assert rows == [{"Revenue Won": 125000.5, "Opportunity Count": 42}]
    assert plugin.execute_query('EVALUATE ROW("A", [A])', {}, creds) is None


def test_compute_verdict_handles_match_diff_empty_and_unverified() -> None:
    assert _compute_verdict(100.0, 100.005, True, True)["status"] == "match"
    diff = _compute_verdict(100.0, 125.0, True, True)
    assert diff["status"] == "diff"
    assert diff["delta"] == 25.0
    assert diff["pct_diff"] == 25.0
    assert _compute_verdict(100.0, None, True, True)["status"] == "empty_target"
    assert _compute_verdict(100.0, 100.0, False, True)["status"] == "unverified"

