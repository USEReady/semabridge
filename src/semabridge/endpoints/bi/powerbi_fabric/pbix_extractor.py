"""PBIX (.pbix) & TMSL (model.bim) Extractor -> Typed SIRModel.

Every construct that cannot be represented faithfully is recorded in the returned
``PowerBIExtraction.issues`` (and logged) instead of being dropped or faked.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from semabridge.endpoints.bi.powerbi_fabric.extraction_issues import IssueLog, PowerBIExtraction, with_extraction_issues
from semabridge.endpoints.bi.powerbi_fabric.m_source import (
    DATABRICKS,
    SNOWFLAKE,
    PhysicalLocation,
    m_transform_steps,
    parse_m_source_location,
    partition_m_expressions,
    physical_column_names,
    with_physical_columns as _with_physical_columns,
)
from semabridge.endpoints.bi.powerbi_fabric.pbip_reader import read_pbip_as_tmsl
from semabridge.endpoints.bi.powerbi_fabric.pbix_reader import read_pbix_as_tmsl
from semabridge.endpoints.bi.powerbi_fabric.report_layout import parse_pbix_report_layout
from semabridge.endpoints.bi.powerbi_fabric.tmsl_relationships import build_joins
from semabridge.endpoints.bi.powerbi_fabric.tmsl_semantics import (
    SynonymKey,
    exclude_calculation_group,
    extract_security_policies,
    linguistic_synonyms,
    reclassify_dropped_calc_expr,
    record_perspectives,
)
from semabridge.endpoints.data.core.naming import to_snake_identifier
from semabridge.formula import FormulaToSirCompiler as DaxToSirCompiler
from semabridge.sir import (
    RowCalc,
    SIRColumn,
    SIRDataType,
    SIRHierarchy,
    SIRHierarchyLevel,
    SIRJoin,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
    SIRVisualBinding,
    SynonymOrigin,
    TableKind,
)

PBIP_SUFFIXES = frozenset({".pbip", ".semanticmodel"})
_SKIPPED_TABLE_PREFIXES = ("DateTableTemplate_", "LocalDateTable_")
_CalcColumn = Tuple[str, str, str, str, SIRDataType]  # table_id, column_id, column name, formula, type


def _norm_pbi_type(raw: str) -> SIRDataType:
    key = str(raw or "").strip().lower()
    if key in {"int64", "int32", "int16", "int8", "uint64", "whole number", "integer"}:
        return SIRDataType.INTEGER
    if "decimal" in key or key in {"currency", "fixed decimal number", "numeric"}:
        return SIRDataType.DECIMAL
    if "float" in key or key in {"double", "single", "real"}:
        return SIRDataType.FLOAT
    if key in {"boolean", "bool", "true/false"}:
        return SIRDataType.BOOLEAN
    if "date" in key and "time" not in key:
        return SIRDataType.DATE
    if "datetime" in key or "timestamp" in key:
        return SIRDataType.DATETIME
    return SIRDataType.STRING


def _formula(raw: Any) -> str:
    return "\n".join(str(p) for p in raw) if isinstance(raw, list) else str(raw or "")


def derive_name_synonyms(label: str) -> Tuple[str, ...]:
    """Deterministically derive label, UPPER_SNAKE, and lowercase space-separated synonyms."""
    clean = str(label or "").strip()
    if not clean:
        return ()
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", clean)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
    words = [w for w in re.split(r"[^A-Za-z0-9]+", spaced) if w]
    if not words:
        return (clean,)
    upper_snake = "_".join(w.upper() for w in words)
    lower_space = " ".join(w.lower() for w in words)
    out: List[str] = []
    for cand in (clean, upper_snake, lower_space):
        if cand not in out:
            out.append(cand)
    return tuple(out)


def _presentation(
    raw: Mapping[str, Any], label: str, authored: Tuple[str, ...], report_aliases: Tuple[str, ...]
) -> SIRPresentation:
    derived = derive_name_synonyms(label)
    origins = {s: SynonymOrigin.AUTHORED for s in authored}
    for alias in (*report_aliases, *derived):
        origins.setdefault(alias, SynonymOrigin.REPORT_ALIAS)
    return SIRPresentation(
        label=label,
        description=str(raw.get("description") or ""),
        display_folder=str(raw.get("displayFolder") or ""),
        format_string=str(raw.get("formatString") or ""),
        is_hidden=bool(raw.get("isHidden", False)),
        synonyms=SIRPresentation(label=label, synonyms=authored).merged_synonyms((*report_aliases, *derived)),
        synonym_origins=origins,
    )


def _authored(raw: Mapping[str, Any], linguistic: Mapping[SynonymKey, List[str]], key: SynonymKey) -> Tuple[str, ...]:
    ordered = [str(s) for s in (raw.get("synonyms") or []) if s]
    ordered += [t for t in linguistic.get(key, ()) if t not in ordered]
    return tuple(ordered)


def _table_kind(partitions: List[Mapping[str, Any]]) -> TableKind:
    sources = [p.get("source") or {} for p in partitions]
    if not any(str(s.get("type") or "").lower() == "calculated" for s in sources):
        return TableKind.PHYSICAL
    expr_txt = " ".join(str(s.get("expression") or "") for s in sources)
    return TableKind.FIELD_PARAMETER if "NAMEOF(" in expr_txt.upper() else TableKind.CALCULATED


def _partition_location(partitions: List[Mapping[str, Any]]) -> Optional[PhysicalLocation]:
    """The single physical object all partitions read from, or None when unknown/ambiguous."""
    locations = set()
    for part in partitions:
        source = part.get("source") or {}
        stype = str(source.get("type") or "").lower()
        if stype == "entity" and source.get("entityName"):
            locations.add(PhysicalLocation(None, source.get("schemaName") or None, str(source["entityName"]), "fabric_entity"))
        elif stype in {"m", "query", ""} and source.get("expression"):
            locations.add(parse_m_source_location(_formula(source["expression"])))
        else:
            return None
    return locations.pop() if len(locations) == 1 else None


def _record_location(tid: str, tname: str, location: Optional[PhysicalLocation], log: IssueLog) -> None:
    """A location on a non-warehouse platform is kept with its provenance (targets only use a location read
    from their own platform), and surfaced so users know the target's configured database/schema apply."""
    if location is None or location.platform in {SNOWFLAKE, DATABRICKS}:
        return
    qualified = ".".join(p for p in (location.database, location.schema, location.table) if p)
    log.add("table", tid, tname, "source_location_not_portable",
            f"Source object {qualified} lives on {location.platform}, not on a deployable warehouse; the target "
            "configuration's database/schema are used instead.", disposition="excluded_by_design")


def _record_transforms(tid: str, tname: str, expressions: List[str], log: IssueLog) -> None:
    """Power Query steps that filter, add or rewrite rows/values are not migrated: the target reads the
    physical table as-is, so every number over this table may differ until they are re-implemented."""
    steps: List[str] = []
    for expr in expressions:
        steps += [s for s in m_transform_steps(expr) if s not in steps]
    if steps:
        # Reason code is the engine's POWER_QUERY_TRANSFORM: metrics reading this table are demoted per target.
        log.add("table", tid, tname, "power_query_transform_not_migrated",
                f"Power Query step(s) {', '.join(steps)} change rows or values of '{tname}' but are not migrated; "
                "the target reads the source table unchanged, so metrics over it are not deployed. "
                "Re-implement the steps in a warehouse view.",
                raw_formula="\n".join(expressions))


def _hierarchies(rt: Mapping[str, Any], tid: str) -> List[SIRHierarchy]:
    out: List[SIRHierarchy] = []
    for rh in rt.get("hierarchies") or []:
        hname = str(rh.get("name") or "Hierarchy")
        lvls = [
            SIRHierarchyLevel(
                level_id=to_snake_identifier(str(lv.get("name") or lv.get("column"))),
                column_id=to_snake_identifier(str(lv.get("column") or lv.get("name"))),
                label=str(lv.get("name") or ""),
            )
            for lv in (rh.get("levels") or [])
            if lv.get("column") or lv.get("name")
        ]
        if lvls:
            out.append(SIRHierarchy(hierarchy_id=f"{tid}_{to_snake_identifier(hname)}", table_id=tid, label=hname, levels=tuple(lvls)))
    return out


def _resolve_calculated_columns(
    tables: Dict[str, SIRTable],
    joins: List[SIRJoin],
    measure_ids: Mapping[str, str],
    calc_cols: List[_CalcColumn],
    log: IssueLog,
) -> Tuple[Dict[str, SIRTable], Dict[Tuple[str, str], str]]:
    """Compile calculated columns; untranslatable ones are removed from the table (never kept as physical)."""
    pending = list(calc_cols)
    dropped: Dict[Tuple[str, str], str] = {}
    while True:
        compiler = DaxToSirCompiler(tables, tuple(joins), measure_ids)
        compiled: Dict[str, List[RowCalc]] = {}
        failed: List[Tuple[_CalcColumn, str]] = []
        for entry in pending:
            tid, cid, _, formula, dtype = entry
            try:
                expr = compiler.compile_scalar(formula, tid)
            except ValueError as exc:
                failed.append((entry, str(exc)))
                continue
            compiled.setdefault(tid, []).append(
                RowCalc(column_id=cid, table_id=tid, expr=expr, data_type=dtype, source_formula=formula)
            )
        if not failed:
            resolved = {
                tid: t.model_copy(update={"calculated_columns": tuple(compiled.get(tid, ()))}) for tid, t in tables.items()
            }
            return resolved, dropped
        for (tid, cid, cname, formula, _), reason in failed:
            log.add("calculated_column", f"{tid}.{cid}", f"{tables[tid].source_name}[{cname}]",
                    "calculated_column_untranslatable", reason, raw_formula=formula)
            dropped[(tables[tid].source_name.casefold(), cname.casefold())] = reason
            dropped[(tid, cid)] = reason
            tbl = tables[tid]
            tables[tid] = tbl.model_copy(update={"columns": tuple(c for c in tbl.columns if c.column_id != cid)})
        failed_entries = {entry for entry, _ in failed}
        pending = [entry for entry in pending if entry not in failed_entries]


def tmsl_dict_to_sir_with_issues(
    tmsl: Mapping[str, Any],
    *,
    model_id: str = "tmsl_model",
    visual_bindings: Tuple[SIRVisualBinding, ...] = (),
    visual_aliases: Optional[Mapping[Tuple[str, str], List[str]]] = None,
    log: Optional[IssueLog] = None,
) -> PowerBIExtraction:
    """Compile a TMSL model.bim dictionary into a typed SIRModel plus its extraction issues."""
    log = log if log is not None else IssueLog()
    alias_lookup = dict(visual_aliases or {})
    model_body: Mapping[str, Any] = tmsl.get("model") if isinstance(tmsl.get("model"), Mapping) else tmsl
    linguistic = linguistic_synonyms(model_body, log)

    tables: Dict[str, SIRTable] = {}
    calc_cols: List[_CalcColumn] = []
    raw_measures: List[Tuple[str, Mapping[str, Any]]] = []
    hierarchies: List[SIRHierarchy] = []
    measure_ids: Dict[str, str] = {}
    physical_cols: Dict[str, Dict[str, str]] = {}

    for rt in model_body.get("tables") or []:
        tname = str(rt.get("name") or "").strip()
        if not tname or tname.startswith(_SKIPPED_TABLE_PREFIXES) or exclude_calculation_group(rt, log):
            continue
        tid = to_snake_identifier(tname)
        cols: List[SIRColumn] = []
        for rc in rt.get("columns") or []:
            cname = str(rc.get("name") or "").strip()
            if not cname or cname.startswith("RowNumber-"):
                continue
            cid = to_snake_identifier(cname)
            dtype = _norm_pbi_type(str(rc.get("dataType") or "string"))
            if str(rc.get("type") or "").lower() == "calculated" and rc.get("expression"):
                calc_cols.append((tid, cid, cname, _formula(rc["expression"]), dtype))
            authored = _authored(rc, linguistic, (tname.casefold(), cname.casefold()))
            pres = _presentation(rc, cname, authored, tuple(alias_lookup.get((tid, cid), ())))
            cols.append(
                SIRColumn(column_id=cid, source_name=cname, data_type=dtype, is_key=bool(rc.get("isKey", False)), presentation=pres)
            )
        hierarchies.extend(_hierarchies(rt, tid))
        for rm in rt.get("measures") or []:
            mname = str(rm.get("name") or "").strip()
            if mname:
                mid = to_snake_identifier(mname)
                measure_ids[mname] = f"{tid}_{mid}" if mid in measure_ids.values() else mid
                raw_measures.append((tid, rm))

        partitions = list(rt.get("partitions") or [])
        kind = _table_kind(partitions)
        location = _partition_location(partitions) if kind == TableKind.PHYSICAL else None
        if kind == TableKind.PHYSICAL:
            m_exprs = partition_m_expressions(partitions)
            _record_location(tid, tname, location, log)
            _record_transforms(tid, tname, m_exprs, log)
            physical_cols[tid] = physical_column_names(rt.get("columns") or [], m_exprs)
        table_synonyms = _authored(rt, linguistic, (tname.casefold(), ""))
        tables[tid] = SIRTable(
            table_id=tid,
            source_name=tname,
            kind=kind,
            physical_database=location.database if location else None,
            physical_schema=location.schema if location else None,
            physical_table=location.table if location else None,
            physical_platform=location.platform if location else None,
            columns=tuple(cols),
            is_fact=bool(rt.get("measures")),
            presentation=SIRPresentation(
                label=tname,
                description=str(rt.get("description") or ""),
                synonyms=table_synonyms,
                synonym_origins={s: SynonymOrigin.AUTHORED for s in table_synonyms},
            ),
        )

    joins = build_joins(list(model_body.get("relationships") or []), tables, log)
    tables, dropped_calc = _resolve_calculated_columns(tables, joins, measure_ids, calc_cols, log)
    surviving = [
        j for j in joins
        if tables[j.from_table_id].get_column(j.keys[0].from_column_id) and tables[j.to_table_id].get_column(j.keys[0].to_column_id)
    ]
    for dropped in (j for j in joins if j not in surviving):
        log.add("relationship", dropped.join_id, f"{dropped.from_table_id} -> {dropped.to_table_id}",
                "relationship_endpoint_missing", "A key column was an untranslatable calculated column.")
    for join in surviving:
        if not tables[join.from_table_id].is_fact:
            tables[join.from_table_id] = tables[join.from_table_id].model_copy(update={"is_fact": True})

    compiler = DaxToSirCompiler(tables, tuple(surviving), measure_ids)
    metrics: List[SIRMetric] = []
    for tid, rm in raw_measures:
        mname = str(rm["name"]).strip()
        mid = measure_ids[mname]
        formula = _formula(rm.get("expression"))
        authored = _authored(rm, linguistic, (tables[tid].source_name.casefold(), mname.casefold()))
        aliases = tuple(alias_lookup.get((tid, mid), ())) + tuple(alias_lookup.get(("", mid), ()))
        expr = reclassify_dropped_calc_expr(compiler.compile_measure(formula, tid), dropped_calc)
        metrics.append(
            SIRMetric(
                metric_id=mid,
                source_name=mname,
                home_table_id=tid,
                expr=expr,
                source_formula=formula,
                presentation=_presentation(rm, mname, authored, aliases),
            )
        )

    policies = extract_security_policies(model_body, compiler, set(tables), log)
    record_perspectives(model_body, log)
    model = SIRModel(
        model_id=to_snake_identifier(model_id),
        name=str(tmsl.get("name") or model_id),
        source_kind="powerbi",
        tables=tuple(_with_physical_columns(tables, physical_cols).values()),
        joins=tuple(surviving),
        metrics=tuple(metrics),
        hierarchies=tuple(hierarchies),
        security_policies=policies,
        visual_bindings=visual_bindings,
    ).with_propagated_deployability()
    issues = log.freeze()
    return PowerBIExtraction(model=with_extraction_issues(model, issues), issues=issues)


def tmsl_dict_to_sir(
    tmsl: Mapping[str, Any],
    *,
    model_id: str = "tmsl_model",
    visual_bindings: Tuple[SIRVisualBinding, ...] = (),
    visual_aliases: Optional[Mapping[Tuple[str, str], List[str]]] = None,
) -> SIRModel:
    """Compile a TMSL model.bim dictionary into a typed SIRModel (issues ride on model.extraction_issues)."""
    return tmsl_dict_to_sir_with_issues(
        tmsl, model_id=model_id, visual_bindings=visual_bindings, visual_aliases=visual_aliases
    ).model


def extract_pbix(pbix_path: str | Path) -> PowerBIExtraction:
    """Extract a .pbix, .bim/.json TMSL file or PBIP project/.SemanticModel folder into SIR plus issues."""
    path = Path(pbix_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"Power BI file not found: {path}")
    if path.suffix.lower() in {".bim", ".json"}:
        return tmsl_dict_to_sir_with_issues(json.loads(path.read_text(encoding="utf-8")), model_id=path.stem)
    if path.suffix.lower() in PBIP_SUFFIXES:
        log = IssueLog()
        tmsl = read_pbip_as_tmsl(path, log)
        return tmsl_dict_to_sir_with_issues(tmsl, model_id=str(tmsl.get("name") or path.stem), log=log)
    visual_bindings, visual_aliases = parse_pbix_report_layout(path)
    log = IssueLog()
    return tmsl_dict_to_sir_with_issues(
        read_pbix_as_tmsl(path, log),
        model_id=path.stem,
        visual_bindings=tuple(visual_bindings),
        visual_aliases=visual_aliases,
        log=log,
    )


def extract_pbix_to_sir(pbix_path: str | Path) -> SIRModel:
    """Extract a .pbix file (or .bim JSON file) into a typed SIRModel."""
    return extract_pbix(pbix_path).model
