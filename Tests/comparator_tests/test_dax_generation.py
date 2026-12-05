"""Tests for DAX query generation rules."""
from __future__ import annotations

from semabridge.ai.metric_execution.adapters.dax_shared import build_dax_query


def test_dax_invokes_measure_by_name_without_define():
    dax = build_dax_query("Total Amount")
    assert "DEFINE" not in dax.upper()
    assert "[Total Amount]" in dax
    assert dax.strip().startswith("EVALUATE")


def test_dax_with_dimension_uses_summarizecolumns():
    dax = build_dax_query(
        measure_name="Total Amount",
        dimensions=["DimRegion.RegionName"],
    )
    assert "SUMMARIZECOLUMNS(" in dax
    assert "'DimRegion'[RegionName]" in dax
    assert "[Total Amount]" in dax


def test_dax_with_filter_uses_calculatetable():
    dax = build_dax_query(
        measure_name="Total Amount",
        slice_filters={"DimRegion.RegionName": "East"},
    )
    assert "CALCULATETABLE(" in dax
    assert "'DimRegion'[RegionName] = \"East\"" in dax
