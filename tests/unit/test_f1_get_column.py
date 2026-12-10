"""F1: SIRTable.get_column resolves column_id, then source_name, then presentation label (case-insensitive)."""

from __future__ import annotations

from semabridge.sir import SIRColumn, SIRDataType, SIRPresentation, SIRTable


def _table() -> SIRTable:
    return SIRTable(
        table_id="sales",
        source_name="Sales",
        columns=(
            # BI column "Amount" renamed to its physical source AMT_USD, BI name kept as label.
            SIRColumn(column_id="amount_usd", source_name="AMT_USD", data_type=SIRDataType.FLOAT, presentation=SIRPresentation(label="Amount")),
            # A different column whose id is "amount": must win over the label match above.
            SIRColumn(column_id="amount", source_name="AMT_RAW", data_type=SIRDataType.FLOAT, presentation=SIRPresentation(label="Raw")),
            SIRColumn(column_id="qty", source_name="QTY", data_type=SIRDataType.INTEGER, presentation=SIRPresentation(label="Quantity")),
        ),
    )


def test_lookup_by_id_source_name_and_label() -> None:
    tbl = _table()
    assert tbl.get_column("QTY").column_id == "qty"
    assert tbl.get_column("amt_usd").column_id == "amount_usd"
    assert tbl.get_column("quantity").column_id == "qty"
    assert tbl.get_column("missing") is None


def test_column_id_wins_over_a_label_match_on_another_column() -> None:
    assert _table().get_column("Amount").column_id == "amount"
    assert _table().get_column("raw").column_id == "amount"
