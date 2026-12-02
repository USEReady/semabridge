"""PBIX (.pbix) & TMSL (model.bim) Extractor -> Typed SIRModel."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from semabridge.endpoints.bi.powerbi_fabric.report_layout import parse_pbix_report_layout
from semabridge.endpoints.data.core.naming import to_snake_identifier
from semabridge.formula import FormulaToSirCompiler as DaxToSirCompiler
from semabridge.sir import (
    CrossFilterDirection,
    JoinCardinality,
    RowCalc,
    SIRColumn,
    SIRDataType,
    SIRHierarchy,
    SIRHierarchyLevel,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
    SIRVisualBinding,
    SynonymOrigin,
    TableKind,
)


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


def tmsl_dict_to_sir(
    tmsl: Mapping[str, Any],
    *,
    model_id: str = "tmsl_model",
    visual_bindings: Tuple[SIRVisualBinding, ...] = (),
    visual_aliases: Optional[Mapping[Tuple[str, str], List[str]]] = None,
) -> SIRModel:
    """Compile a TMSL model.bim dictionary into a complete typed SIRModel."""
    alias_lookup = dict(visual_aliases or {})
    model_body = tmsl.get("model") if isinstance(tmsl.get("model"), Mapping) else tmsl
    raw_tables = list((model_body or {}).get("tables") or [])
    raw_rels = list((model_body or {}).get("relationships") or [])

    prelim_tables: Dict[str, SIRTable] = {}
    raw_calc_cols: List[Tuple[str, str, str, SIRDataType]] = []
    raw_measures: List[Tuple[str, Dict[str, Any]]] = []
    hierarchies: List[SIRHierarchy] = []
    measure_name_to_id: Dict[str, str] = {}

    for rt in raw_tables:
        tname = str(rt.get("name") or "").strip()
        if not tname or tname.startswith(("DateTableTemplate_", "LocalDateTable_")):
            continue
        tid = to_snake_identifier(tname)
        partitions = rt.get("partitions") or []
        kind = TableKind.PHYSICAL
        if any(str((p.get("source") or {}).get("type") or "").lower() == "calculated" for p in partitions):
            expr_txt = " ".join(str((p.get("source") or {}).get("expression") or "") for p in partitions)
            kind = TableKind.FIELD_PARAMETER if "NAMEOF(" in expr_txt.upper() else TableKind.CALCULATED

        cols: List[SIRColumn] = []
        for rc in rt.get("columns") or []:
            cname = str(rc.get("name") or "").strip()
            if not cname or cname.startswith("RowNumber-"):
                continue
            cid = to_snake_identifier(cname)
            dtype = _norm_pbi_type(str(rc.get("dataType") or "string"))
            if str(rc.get("type") or "").lower() == "calculated" and rc.get("expression"):
                expr_val = rc["expression"]
                expr_str = "\n".join(expr_val) if isinstance(expr_val, list) else str(expr_val)
                raw_calc_cols.append((tid, cid, expr_str, dtype))
                cols.append(SIRColumn(column_id=cid, source_name=cname, data_type=dtype))
                continue

            authored_syns = tuple(str(s) for s in (rc.get("synonyms") or []) if s)
            rep_syns = tuple(alias_lookup.get((tid, cid), ()))
            origins = {s: SynonymOrigin.AUTHORED for s in authored_syns}
            for rs in rep_syns:
                origins.setdefault(rs, SynonymOrigin.REPORT_ALIAS)
            pres = SIRPresentation(
                label=cname,
                description=str(rc.get("description") or ""),
                display_folder=str(rc.get("displayFolder") or ""),
                format_string=str(rc.get("formatString") or ""),
                is_hidden=bool(rc.get("isHidden", False)),
                synonyms=SIRPresentation(label=cname, synonyms=authored_syns).merged_synonyms(rep_syns),
                synonym_origins=origins,
            )
            cols.append(
                SIRColumn(
                    column_id=cid,
                    source_name=cname,
                    data_type=dtype,
                    is_key=bool(rc.get("isKey", False)),
                    presentation=pres,
                )
            )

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
                hierarchies.append(
                    SIRHierarchy(
                        hierarchy_id=f"{tid}_{to_snake_identifier(hname)}",
                        table_id=tid,
                        label=hname,
                        levels=tuple(lvls),
                    )
                )

        for rm in rt.get("measures") or []:
            mname = str(rm.get("name") or "").strip()
            if mname:
                mid = to_snake_identifier(mname)
                if mid in measure_name_to_id.values():
                    mid = f"{tid}_{mid}"
                measure_name_to_id[mname] = mid
                raw_measures.append((tid, rm))

        prelim_tables[tid] = SIRTable(
            table_id=tid,
            source_name=tname,
            kind=kind,
            physical_table=tname,
            columns=tuple(cols),
            is_fact=bool(rt.get("measures")),
            presentation=SIRPresentation(label=tname, description=str(rt.get("description") or "")),
        )

    joins: List[SIRJoin] = []
    from_tables: set[str] = set()
    for idx, rr in enumerate(raw_rels):
        ft = to_snake_identifier(str(rr.get("fromTable") or ""))
        tt = to_snake_identifier(str(rr.get("toTable") or ""))
        fc = to_snake_identifier(str(rr.get("fromColumn") or ""))
        tc = to_snake_identifier(str(rr.get("toColumn") or ""))
        if ft in prelim_tables and tt in prelim_tables and fc and tc:
            from_tables.add(ft)
            cdir = (
                CrossFilterDirection.BOTH
                if "both" in str(rr.get("crossFilteringBehavior") or "").lower()
                else CrossFilterDirection.SINGLE
            )
            card = (
                JoinCardinality.MANY_TO_MANY
                if str(rr.get("fromCardinality") or "").lower() == "many"
                and str(rr.get("toCardinality") or "").lower() == "many"
                else JoinCardinality.MANY_TO_ONE
            )
            joins.append(
                SIRJoin(
                    join_id=to_snake_identifier(str(rr.get("name") or f"j_{ft}_{tt}_{idx}")),
                    from_table_id=ft,
                    to_table_id=tt,
                    keys=(SIRJoinKey(from_column_id=fc, to_column_id=tc),),
                    cardinality=card,
                    cross_filter=cdir,
                    is_active=bool(rr.get("isActive", True)),
                )
            )

    for tid, tbl in list(prelim_tables.items()):
        if tid in from_tables and not tbl.is_fact:
            prelim_tables[tid] = tbl.model_copy(update={"is_fact": True})

    compiler = DaxToSirCompiler(prelim_tables, tuple(joins), measure_name_to_id)
    calcs_by_tbl: Dict[str, List[RowCalc]] = {}
    for tid, cid, expr_str, dtype in raw_calc_cols:
        try:
            sexpr = compiler.compile_scalar(expr_str, tid)
            calcs_by_tbl.setdefault(tid, []).append(
                RowCalc(column_id=cid, table_id=tid, expr=sexpr, data_type=dtype, source_formula=expr_str)
            )
        except ValueError:
            pass

    final_tables = tuple(
        t.model_copy(update={"calculated_columns": tuple(calcs_by_tbl.get(t.table_id, ()))})
        for t in prelim_tables.values()
    )

    metrics: List[SIRMetric] = []
    for tid, rm in raw_measures:
        mname = str(rm["name"]).strip()
        mid = measure_name_to_id[mname]
        raw_expr = rm.get("expression")
        formula = "\n".join(raw_expr) if isinstance(raw_expr, list) else str(raw_expr or "")
        compiled = compiler.compile_measure(formula, tid)
        authored_syns = tuple(str(s) for s in (rm.get("synonyms") or []) if s)
        rep_syns = tuple(alias_lookup.get((tid, mid), ()) + alias_lookup.get(("", mid), ()))
        origins = {s: SynonymOrigin.AUTHORED for s in authored_syns}
        for rs in rep_syns:
            origins.setdefault(rs, SynonymOrigin.REPORT_ALIAS)
        pres = SIRPresentation(
            label=mname,
            description=str(rm.get("description") or ""),
            display_folder=str(rm.get("displayFolder") or ""),
            format_string=str(rm.get("formatString") or ""),
            is_hidden=bool(rm.get("isHidden", False)),
            synonyms=SIRPresentation(label=mname, synonyms=authored_syns).merged_synonyms(rep_syns),
            synonym_origins=origins,
        )
        metrics.append(
            SIRMetric(
                metric_id=mid,
                source_name=mname,
                home_table_id=tid,
                expr=compiled,
                source_formula=formula,
                presentation=pres,
            )
        )

    return SIRModel(
        model_id=to_snake_identifier(model_id),
        name=str(tmsl.get("name") or model_id),
        source_kind="powerbi",
        tables=final_tables,
        joins=tuple(joins),
        metrics=tuple(metrics),
        hierarchies=tuple(hierarchies),
        visual_bindings=visual_bindings,
    ).with_propagated_deployability()


def extract_pbix_to_sir(pbix_path: str | Path) -> SIRModel:
    """Extract a .pbix file (or .bim JSON file) into a typed SIRModel."""
    path = Path(pbix_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"Power BI file not found: {path}")

    if path.suffix.lower() in {".bim", ".json"}:
        tmsl = json.loads(path.read_text(encoding="utf-8"))
        return tmsl_dict_to_sir(tmsl, model_id=path.stem)

    visual_bindings, visual_aliases = parse_pbix_report_layout(path)
    from pbixray import PBIXRay

    model_ray = PBIXRay(str(path))
    schema_df = model_ray.schema
    tables_dict: Dict[str, Dict[str, Any]] = {}
    for _, row in schema_df.iterrows():
        tname = str(row.get("TableName") or "").strip()
        cname = str(row.get("ColumnName") or "").strip()
        dtype = str(row.get("PandasDataType") or row.get("DataType") or "string")
        if not tname or tname.startswith(("DateTableTemplate_", "LocalDateTable_")):
            continue
        tentry = tables_dict.setdefault(tname, {"name": tname, "columns": [], "measures": []})
        if cname:
            tentry["columns"].append({"name": cname, "dataType": dtype})

    try:
        for _, mrow in model_ray.dax_measures.iterrows():
            tname = str(mrow.get("TableName") or "").strip()
            mname = str(mrow.get("Name") or "").strip()
            expr = str(mrow.get("Expression") or "").strip()
            desc = str(mrow.get("Description") or "") if mrow.get("Description") else ""
            folder = str(mrow.get("DisplayFolder") or "") if mrow.get("DisplayFolder") else ""
            if tname and mname:
                tentry = tables_dict.setdefault(tname, {"name": tname, "columns": [], "measures": []})
                tentry["measures"].append(
                    {"name": mname, "expression": expr, "description": desc, "displayFolder": folder}
                )
    except Exception:
        pass

    rels_list: List[Dict[str, Any]] = []
    try:
        for idx, rrow in model_ray.relationships.iterrows():
            ft = str(rrow.get("FromTableName") or "").strip()
            fc = str(rrow.get("FromColumnName") or "").strip()
            tt = str(rrow.get("ToTableName") or "").strip()
            tc = str(rrow.get("ToColumnName") or "").strip()
            if ft and fc and tt and tc:
                rels_list.append(
                    {
                        "name": f"rel_{idx}",
                        "fromTable": ft,
                        "fromColumn": fc,
                        "toTable": tt,
                        "toColumn": tc,
                        "isActive": bool(rrow.get("IsActive", True)),
                        "crossFilteringBehavior": str(rrow.get("CrossFilteringBehavior") or "oneDirection"),
                    }
                )
    except Exception:
        pass

    synthesized_tmsl = {
        "name": path.stem,
        "model": {"tables": list(tables_dict.values()), "relationships": rels_list},
    }
    return tmsl_dict_to_sir(
        synthesized_tmsl,
        model_id=path.stem,
        visual_bindings=tuple(visual_bindings),
        visual_aliases=visual_aliases,
    )
