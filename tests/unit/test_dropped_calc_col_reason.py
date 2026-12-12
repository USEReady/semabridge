"""Unit test for Gap 4: measures referencing dropped calculated columns inherit the calc-column reason."""

from __future__ import annotations

from semabridge.endpoints.bi.powerbi_fabric.pbix_extractor import tmsl_dict_to_sir_with_issues
from semabridge.sir import UnresolvedExpr
from semabridge.verifier.calc_columns import DEPENDS_ON_UNVERIFIABLE_CALC_COLUMN


def test_measure_referencing_dropped_calc_column_records_calc_reason() -> None:
    tmsl = {
        "name": "Generic Model",
        "model": {
            "tables": [
                {
                    "name": "FactTbl",
                    "columns": [
                        {"name": "RowKey", "dataType": "int64"},
                        {
                            "name": "BadCalc",
                            "type": "calculated",
                            "dataType": "int64",
                            "expression": "CALCULATE(MAX(FactTbl[RowKey]))",
                        },
                    ],
                    "measures": [
                        {
                            "name": "Metric On Calc",
                            "expression": "SUM(FactTbl[BadCalc])",
                        }
                    ],
                }
            ],
            "relationships": [],
        },
    }
    extraction = tmsl_dict_to_sir_with_issues(tmsl, model_id="generic_model")
    m = extraction.model.metric_map()["metric_on_calc"]
    assert isinstance(m.expr, UnresolvedExpr)
    assert m.expr.reason_code == DEPENDS_ON_UNVERIFIABLE_CALC_COLUMN
    assert "BadCalc" in (m.expr.reason_detail or "")
    assert "DaxCall" in (m.expr.reason_detail or "")
