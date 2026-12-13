"""Unit tests for LetBinding multi-reference helper extraction (Snowflake only)."""

from __future__ import annotations

from typing import Any, Mapping

from semabridge.engine.let_lowering import lower_let_bindings
from semabridge.engine.model_build import build_comparable_model
from semabridge.sir import (
    ColumnRef,
    LetBinding,
    LetVar,
    LocalVarRef,
    MeasureAgg,
    MetricOp,
    MetricRef,
    SIRColumn,
    SIRDataType,
    SIRMetric,
    SIRModel,
    SIRTable,
)
from semabridge.sir.types import AggOp, MetricBinaryOperator
from semabridge.spi import RunCredentials


class _FakePlugin:
    def __init__(self, model: SIRModel) -> None:
        self._model = model

    def extract_to_sir(self, config: Mapping[str, Any], creds: RunCredentials) -> SIRModel:
        return self._model


def _model_with_let_bindings() -> SIRModel:
    tbl = SIRTable(
        table_id="tbl_sales",
        source_name="TblSales",
        is_fact=True,
        columns=(
            SIRColumn(column_id="id", source_name="ID", data_type=SIRDataType.INTEGER, is_key=True),
            SIRColumn(column_id="val", source_name="VAL", data_type=SIRDataType.DECIMAL),
        ),
    )
    sum_expr = MeasureAgg(op=AggOp.SUM, table_id="tbl_sales", expr=ColumnRef(table_id="tbl_sales", column_id="val"))
    cnt_expr = MeasureAgg(op=AggOp.COUNT, table_id="tbl_sales", expr=ColumnRef(table_id="tbl_sales", column_id="id"))
    m = SIRMetric(
        metric_id="m_calc",
        source_name="Calc Metric",
        home_table_id="tbl_sales",
        expr=LetBinding(
            bindings=(
                LetVar(name="shared_var", expr=sum_expr),
                LetVar(name="once_var", expr=cnt_expr),
            ),
            body=MetricOp(
                op=MetricBinaryOperator.ADD,
                left=MetricOp(
                    op=MetricBinaryOperator.ADD,
                    left=LocalVarRef(name="shared_var"),
                    right=LocalVarRef(name="shared_var"),
                ),
                right=LocalVarRef(name="once_var"),
            ),
        ),
    )
    return SIRModel(model_id="mdl_let", name="Let Model", tables=(tbl,), metrics=(m,))


def test_lower_let_bindings_extracts_only_multi_referenced_vars() -> None:
    lowered = lower_let_bindings(_model_with_let_bindings())
    mmap = lowered.metric_map()
    assert "_let_m_calc_shared_var" in mmap
    assert mmap["_let_m_calc_shared_var"].presentation.is_hidden is True
    assert "_let_m_calc_once_var" not in mmap
    rewritten = mmap["m_calc"].expr
    assert isinstance(rewritten, LetBinding)
    assert [b.name for b in rewritten.bindings] == ["once_var"]
    assert isinstance(rewritten.body, MetricOp)
    assert isinstance(rewritten.body.left, MetricOp)
    assert isinstance(rewritten.body.left.left, MetricRef)
    assert rewritten.body.left.left.metric_id == "_let_m_calc_shared_var"


def test_build_comparable_model_gates_let_lowering_to_snowflake() -> None:
    plugin = _FakePlugin(_model_with_let_bindings())

    sf_model, _ = build_comparable_model(
        {"target_plugin": "snowflake", "target_config": {}},
        plugin,
        {},
        RunCredentials(),
    )
    assert "_let_m_calc_shared_var" in sf_model.metric_map()

    dbx_model, _ = build_comparable_model(
        {"target_plugin": "databricks", "target_config": {}},
        plugin,
        {},
        RunCredentials(),
    )
    assert "_let_m_calc_shared_var" not in dbx_model.metric_map()
