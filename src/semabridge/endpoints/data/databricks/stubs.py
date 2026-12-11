"""Opt-in Dev/Sandbox empty schema-only stub table scaffolding for Databricks Unity Catalog."""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

from semabridge.endpoints.data.core import PlannedStatement, to_snake_identifier
from semabridge.sir import SIRModel, SIRTable, collect_lineage
from semabridge.spi import ConfigFieldSpec
from semabridge.sql_ast import SqlDialect, qualify_table, quote_ident, render_data_type

DATABRICKS_STUB_FIELD = ConfigFieldSpec(
    name="create_stub_tables",
    label="Create empty schema-only stub tables for missing base tables (Dev / Sandbox)",
    field_type="boolean",
    default=False,
    required=False,
    help_text=(
        "Schema-first / POC mode: scaffolds empty typed Delta tables tagged semabridge_stub='true' "
        "for any missing base tables (existing real tables are never overwritten)."
    ),
)

DATABRICKS_EXTRA_TARGET_FIELDS = (
    ConfigFieldSpec(name="source_catalog", label="Source Data Catalog (Optional)", required=False, resource_kind="catalogs", placeholder="Defaults to Target Catalog"),
    ConfigFieldSpec(name="source_schema", label="Source Data Schema (Optional)", required=False, resource_kind="schemas", depends_on=("source_catalog",), placeholder="Defaults to Target Schema"),
    DATABRICKS_STUB_FIELD,
)


def normalize_databricks_namespace(catalog: str, schema: str, default_catalog: str = "main", default_schema: str = "default") -> Tuple[str, str]:
    """Normalize (catalog, schema), splitting accidental 2-part 'catalog.schema' values in ``schema``."""
    cat = str(catalog or "").strip().strip("`\" ")
    sch = str(schema or "").strip().strip("`\" ")
    if "." in sch:
        parts = [p.strip("`\" ") for p in sch.split(".") if p.strip("`\" ")]
        if len(parts) >= 2:
            sch_cat, sch_name = parts[-2], parts[-1]
            if not cat or cat.casefold() == default_catalog.casefold() or cat.casefold() == sch_cat.casefold():
                cat = sch_cat
            sch = sch_name
    return cat or default_catalog, sch or default_schema


def normalize_databricks_schema_only(schema: str) -> str:
    """Extract the bare schema segment if a caller supplied 'catalog.schema'."""
    sch = str(schema or "").strip().strip("`\" ")
    if "." in sch:
        parts = [p.strip("`\" ") for p in sch.split(".") if p.strip("`\" ")]
        if parts:
            return parts[-1]
    return sch


def databricks_location(tbl: SIRTable, catalog: str, schema: str) -> Tuple[str, str]:
    """(catalog, schema) of a base table: its recorded location only when it was read from Databricks,
    otherwise the configured source catalog/schema (a SQL Server or Snowflake location means nothing here)."""
    if (tbl.physical_platform or "").strip().lower() != "databricks":
        return normalize_databricks_namespace(catalog, schema)
    return normalize_databricks_namespace(tbl.physical_database or catalog, tbl.physical_schema or schema)


def databricks_base_table(tbl: SIRTable, catalog: str, schema: str) -> Tuple[str, str]:
    """``(table identifier, quoted FQN)`` the metric view reads for a base table (``databricks_location`` +
    snake-case name). The single naming rule shared by the compiler, stubs and ``databricks_deployed_names``
    (and so by Power Query materialization)."""
    name = to_snake_identifier(tbl.physical_table or tbl.source_name)
    return name, qualify_table(*databricks_location(tbl, catalog, schema), name, SqlDialect.DATABRICKS)


def build_databricks_stub_statements(
    physical_tables: Sequence[SIRTable],
    catalog: str,
    schema: str,
    start_step: int = 1,
) -> List[PlannedStatement]:
    """Generate CREATE TABLE IF NOT EXISTS stub statements tagged semabridge_stub='true'."""
    stmts: List[PlannedStatement] = []
    step = start_step
    for tbl in physical_tables:
        raw_tname, raw_fqn = databricks_base_table(tbl, catalog, schema)
        seen_cols: set[str] = set()
        col_defs: List[str] = []
        for col in tbl.columns:
            cname = to_snake_identifier(col.source_name)
            if cname.lower() in seen_cols:
                continue
            seen_cols.add(cname.lower())
            dtype = render_data_type(col.data_type, SqlDialect.DATABRICKS)
            col_defs.append(f"{quote_ident(cname, SqlDialect.DATABRICKS)} {dtype}")
        if not col_defs:
            col_defs = ["`_stub_id` BIGINT"]
        ddl = (
            f"CREATE TABLE IF NOT EXISTS {raw_fqn} ({', '.join(col_defs)}) "
            f"USING DELTA TBLPROPERTIES ('semabridge_stub' = 'true')"
        )
        stmts.append(PlannedStatement(step, "stage", f"stub_{raw_tname}", ddl))
        step += 1
    return stmts


def build_databricks_bridge_view_sql(
    tbl: SIRTable,
    bridge_fqn: str,
    raw_fqn: str,
    raw_renderer: object,
) -> str:
    """Build CREATE OR REPLACE VIEW ..._enriched SQL with deduplicated base & calculated columns."""
    calc_names: set[str] = set()
    ccols: List[str] = []
    for rc in tbl.calculated_columns:
        rc_name = to_snake_identifier(rc.column_id)
        if rc_name.lower() in calc_names:
            continue
        calc_names.add(rc_name.lower())
        ccols.append(f"{raw_renderer.render_scalar(rc.expr)} AS {quote_ident(rc_name, SqlDialect.DATABRICKS)}")

    seen_base: set[str] = set(calc_names)
    bcols: List[str] = []
    for c in tbl.columns:
        cname = to_snake_identifier(c.source_name)
        if cname.lower() in seen_base:
            continue
        seen_base.add(cname.lower())
        bcols.append(quote_ident(cname, SqlDialect.DATABRICKS))

    return f"CREATE OR REPLACE VIEW {bridge_fqn} AS SELECT {', '.join([*bcols, *ccols])} FROM {raw_fqn}"


def select_databricks_fact_table(model: SIRModel, physical_tables: Sequence[SIRTable]) -> Optional[SIRTable]:
    """Pick the primary fact table with the most metric column references and outgoing joins."""
    if not physical_tables:
        return None
    metric_hits: Dict[str, int] = {t.table_id: 0 for t in physical_tables}
    for m in model.metrics:
        if not m.is_deployable:
            continue
        if m.home_table_id in metric_hits:
            metric_hits[m.home_table_id] += 1
        _, _, ref_tbls, _ = collect_lineage(m.expr)
        for tid in ref_tbls:
            if tid in metric_hits:
                metric_hits[tid] += 2
    out_joins: Dict[str, int] = {t.table_id: 0 for t in physical_tables}
    for j in model.joins:
        if j.is_active and j.from_table_id in out_joins:
            out_joins[j.from_table_id] += 1
    return max(
        physical_tables,
        key=lambda t: (metric_hits[t.table_id], out_joins[t.table_id], 1 if t.is_fact else 0),
    )


def build_databricks_table_aliases(
    physical_tables: Sequence[SIRTable],
    fact_table: SIRTable,
) -> Dict[str, str]:
    """Assign 'source' to fact_table and prefix any join alias colliding with a fact column."""
    fact_cols = {to_snake_identifier(c.source_name).lower() for c in fact_table.columns} | {
        to_snake_identifier(rc.column_id).lower() for rc in fact_table.calculated_columns
    }
    aliases: Dict[str, str] = {}
    for t in physical_tables:
        if t.table_id == fact_table.table_id:
            aliases[t.table_id] = "source"
        else:
            alias = to_snake_identifier(t.table_id)
            aliases[t.table_id] = f"dim_{alias}" if (alias.lower() in fact_cols or alias.lower() == "source") else alias
    return aliases

