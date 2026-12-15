"""Databricks SQL dataset generator from Power BI prototypeQuery, relationships, and filters."""

import re
from collections import deque
from typing import Any

from load_pbix_databricks import q, sb_column_name, sb_table_name

AGG_MAP = {0: "SUM", 1: "AVG", 2: "COUNT_DISTINCT", 3: "MIN", 4: "MAX", 5: "COUNT"}


def _slug(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]", "_", text or "").strip("_").lower() or "item"


def _find_join_path(joined: set[str], target: str, rels: list[dict]) -> list[tuple[str, str, str, str]]:
    """BFS shortest relationship path from `joined` to `target`."""
    adj: dict[str, list[tuple[str, str, str]]] = {}
    for r in rels:
        ft, fc, tt, tc = r["from_t"], r["from_c"], r["to_t"], r["to_c"]
        adj.setdefault(ft, []).append((tt, fc, tc))
        adj.setdefault(tt, []).append((ft, tc, fc))

    q_bfs: deque[tuple[str, list[tuple[str, str, str, str]]]] = deque()
    visited = set(joined)
    for start in sorted(joined):
        q_bfs.append((start, []))

    while q_bfs:
        curr, path = q_bfs.popleft()
        for nxt, curr_col, nxt_col in adj.get(curr, []):
            if nxt in visited:
                continue
            new_path = path + [(nxt, nxt_col, curr, curr_col)]
            if nxt == target:
                return new_path
            visited.add(nxt)
            q_bfs.append((nxt, new_path))
    return []


def _lit_to_sql(val: Any) -> str:
    """Convert a Power BI Literal.Value string into a Databricks SQL literal."""
    if val is None:
        return "NULL"
    s = str(val).strip()
    if s.lower() in ("true", "false"):
        return s.upper()
    if s.endswith(("L", "l")) and s[:-1].lstrip("-").isdigit():
        return s[:-1]
    if s.endswith(("D", "d", "M", "m")):
        try:
            float(s[:-1])
            return s[:-1]
        except ValueError:
            pass
    if s.startswith("datetime'") and s.endswith("'"):
        return f"TIMESTAMP '{s[9:-1]}'"
    if s.startswith("'") and s.endswith("'"):
        return "'" + s[1:-1].replace("'", "''") + "'"
    try:
        float(s)
        return s
    except ValueError:
        return "'" + s.replace("'", "''") + "'"


def _col_ref_from_expr(expr: dict, src_to_entity: dict) -> tuple[str | None, str | None]:
    col_node = expr.get("Column") or {}
    src = col_node.get("Expression", {}).get("SourceRef", {}).get("Source")
    prop = col_node.get("Property")
    ent = src_to_entity.get(src)
    if ent and prop:
        return ent, f"{q(sb_table_name(ent))}.{q(sb_column_name(prop))}"
    return None, None


def _parse_where_cond(cond: dict, src_to_entity: dict, entities_out: list[str]) -> str | None:
    """Recursively translate a Power BI Where Condition into Databricks SQL."""
    if not isinstance(cond, dict):
        return None
    if "And" in cond:
        l = _parse_where_cond(cond["And"].get("Left", {}), src_to_entity, entities_out)
        r = _parse_where_cond(cond["And"].get("Right", {}), src_to_entity, entities_out)
        return f"({l} AND {r})" if (l and r) else (l or r)
    if "Or" in cond:
        l = _parse_where_cond(cond["Or"].get("Left", {}), src_to_entity, entities_out)
        r = _parse_where_cond(cond["Or"].get("Right", {}), src_to_entity, entities_out)
        return f"({l} OR {r})" if (l and r) else (l or r)
    if "Not" in cond:
        inner = _parse_where_cond(cond["Not"].get("Expression", {}), src_to_entity, entities_out)
        return f"NOT ({inner})" if inner else None
    if "In" in cond:
        in_node = cond["In"]
        exprs = in_node.get("Expressions") or []
        vals_rows = in_node.get("Values") or []
        if len(exprs) == 1 and vals_rows:
            ent, col_sql = _col_ref_from_expr(exprs[0], src_to_entity)
            if col_sql:
                if ent and ent not in entities_out:
                    entities_out.append(ent)
                lits = [_lit_to_sql(r[0]["Literal"].get("Value")) for r in vals_rows if r and isinstance(r[0], dict) and "Literal" in r[0]]
                if lits:
                    return f"{col_sql} IN ({', '.join(lits)})"
    if "Comparison" in cond:
        cmp_node = cond["Comparison"]
        op = {0: "=", 1: ">", 2: ">=", 3: "<", 4: "<="}.get(cmp_node.get("ComparisonKind", 0), "=")
        ent, col_sql = _col_ref_from_expr(cmp_node.get("Left") or {}, src_to_entity)
        lit = (cmp_node.get("Right") or {}).get("Literal", {}).get("Value")
        if col_sql and lit is not None:
            if ent and ent not in entities_out:
                entities_out.append(ent)
            return f"{col_sql} {op} {_lit_to_sql(lit)}"
    if "Contains" in cond:
        cnt = cond["Contains"]
        ent, col_sql = _col_ref_from_expr(cnt.get("Left") or {}, src_to_entity)
        lit = (cnt.get("Right") or {}).get("Literal", {}).get("Value")
        if col_sql and isinstance(lit, str):
            if ent and ent not in entities_out:
                entities_out.append(ent)
            return f"{col_sql} LIKE '%{lit.strip(chr(39)).replace(chr(39), chr(39)*2)}%'"
    return None


def _resolve_select_item(item: dict, src_to_entity: dict, rels: list, catalog: str, schema: str):
    """Parse one prototypeQuery.Select entry into SQL expression + metadata."""
    alias = _slug(item.get("Name", "col"))
    if "Column" in item:
        ent, col_ref = _col_ref_from_expr(item, src_to_entity)
        if ent and col_ref:
            prop = item["Column"].get("Property")
            t_sf, c_sf = sb_table_name(ent), sb_column_name(prop)
            return {
                "kind": "column", "entity": ent, "table_sf": t_sf, "col_sf": c_sf,
                "alias": alias, "sql": f"{col_ref} AS {q(alias)}", "field_ref": col_ref,
            }
    if "Aggregation" in item:
        agg_node = item["Aggregation"]
        fn = AGG_MAP.get(agg_node.get("Function", 0), "SUM")
        col_node = agg_node.get("Expression", {}).get("Column", {})
        src = col_node.get("Expression", {}).get("SourceRef", {}).get("Source")
        prop = col_node.get("Property")
        ent = src_to_entity.get(src)
        if ent and prop:
            t_sf, c_sf = sb_table_name(ent), sb_column_name(prop)
            expr = f"COUNT(DISTINCT {q(t_sf)}.{q(c_sf)})" if fn == "COUNT_DISTINCT" else f"{fn}({q(t_sf)}.{q(c_sf)})"
            return {
                "kind": "agg", "entity": ent, "table_sf": t_sf, "col_sf": c_sf,
                "alias": alias, "sql": f"{expr} AS {q(alias)}", "field_ref": expr,
            }
    if "Measure" in item:
        m_node = item["Measure"]
        src = m_node.get("Expression", {}).get("SourceRef", {}).get("Source")
        prop = m_node.get("Property")
        return {
            "kind": "measure", "entity": src_to_entity.get(src), "measure_name": prop,
            "alias": alias, "sql": f"COUNT(*) AS {q(alias)} /* TODO: DAX measure [{prop}] */", "field_ref": "COUNT(*)",
        }
    return None


def _expr_to_order_sql(expr: dict, src_to_entity: dict, parsed: list[dict]) -> str | None:
    if "Column" in expr:
        _, col_ref = _col_ref_from_expr(expr, src_to_entity)
        return col_ref
    if "Aggregation" in expr:
        agg = expr["Aggregation"]
        fn = AGG_MAP.get(agg.get("Function", 0), "SUM")
        _, col_ref = _col_ref_from_expr(agg.get("Expression") or {}, src_to_entity)
        if col_ref:
            return f"COUNT(DISTINCT {col_ref})" if fn == "COUNT_DISTINCT" else f"{fn}({col_ref})"
    if "Measure" in expr:
        prop = expr["Measure"].get("Property")
        match = next((p for p in parsed if p.get("kind") == "measure" and p.get("measure_name") == prop), None)
        if match:
            return q(match["alias"])
    return None


def _build_dataset_sql(
    pq: dict,
    rels: list,
    table_cols: dict,
    catalog: str,
    schema: str,
    extra_filters: list[dict] | None = None,
):
    """Build Databricks SQL from prototypeQuery + report/page/visual filters (BFS joins, Where, OrderBy, TopN)."""
    src_to_entity = {f["Name"]: f["Entity"] for f in (pq.get("From") or []) if f.get("Name") and f.get("Entity")}
    if not src_to_entity:
        return None, [], []

    parsed, unresolved_measures = [], []
    for sel in pq.get("Select") or []:
        res = _resolve_select_item(sel, src_to_entity, rels, catalog, schema)
        if res:
            parsed.append(res)
            if res["kind"] == "measure":
                unresolved_measures.append(res["measure_name"])
    if not parsed:
        return None, [], []

    entities = list(dict.fromkeys(r["entity"] for r in parsed if r.get("entity"))) or list(dict.fromkeys(src_to_entity.values()))
    where_clauses: list[str] = []
    limit_val: int | None = None
    topn_orders: list[str] = []

    for w in pq.get("Where") or []:
        cond_sql = _parse_where_cond(w.get("Condition") or {}, src_to_entity, entities)
        if cond_sql:
            where_clauses.append(cond_sql)

    for ef in extra_filters or []:
        ef_src = {f["Name"]: f["Entity"] for f in (ef.get("From") or []) if f.get("Name") and f.get("Entity")}
        merged_src = {**src_to_entity, **ef_src}
        for w in ef.get("Where") or []:
            cond = w.get("Condition") or {}
            if "TopN" in cond:
                tn = cond["TopN"]
                if isinstance(tn.get("Count"), int) and tn["Count"] > 0:
                    limit_val = tn["Count"] if limit_val is None else min(limit_val, tn["Count"])
                for ob in tn.get("OrderBy") or []:
                    o_expr = _expr_to_order_sql(ob.get("Expression") or {}, merged_src, parsed)
                    if o_expr:
                        topn_orders.append(f"{o_expr} {'DESC' if ob.get('Direction', 2) == 2 else 'ASC'}")
            else:
                cond_sql = _parse_where_cond(cond, merged_src, entities)
                if cond_sql and cond_sql not in where_clauses:
                    where_clauses.append(cond_sql)

    base_ent = entities[0]
    base_sf = sb_table_name(base_ent)
    from_sql = f"FROM {q(catalog)}.{q(schema)}.{q(base_sf)} AS {q(base_sf)}"
    joined = {base_ent}

    for ent in entities[1:]:
        if ent in joined:
            continue
        path = _find_join_path(joined, ent, rels)
        if path:
            for nxt, nxt_col, prev, prev_col in path:
                if nxt in joined:
                    continue
                nxt_sf, prev_sf = sb_table_name(nxt), sb_table_name(prev)
                from_sql += f"\nLEFT JOIN {q(catalog)}.{q(schema)}.{q(nxt_sf)} AS {q(nxt_sf)}\n  ON {q(nxt_sf)}.{q(sb_column_name(nxt_col))} = {q(prev_sf)}.{q(sb_column_name(prev_col))}"
                joined.add(nxt)
        else:
            ent_sf, ent_cols = sb_table_name(ent), table_cols.get(ent, set())
            for j_ent in joined:
                shared = sorted(ent_cols & table_cols.get(j_ent, set()))
                if shared:
                    key_col = next((c for c in shared if c.endswith(("_ID", "_KEY", "_TYPE")) or c in ("ROOT", "COL_DATE", "ID")), shared[0])
                    from_sql += f"\nLEFT JOIN {q(catalog)}.{q(schema)}.{q(ent_sf)} AS {q(ent_sf)}\n  ON {q(ent_sf)}.{q(key_col)} = {q(sb_table_name(j_ent))}.{q(key_col)}"
                    joined.add(ent)
                    break

    parsed = [p for p in parsed if not p.get("entity") or p["entity"] in joined or p["kind"] == "measure"]
    if not parsed:
        return None, [], []

    order_clauses = list(topn_orders)
    for ob in pq.get("OrderBy") or []:
        o_expr = _expr_to_order_sql(ob.get("Expression") or {}, src_to_entity, parsed)
        if o_expr:
            clause = f"{o_expr} {'DESC' if ob.get('Direction', 1) == 2 else 'ASC'}"
            if clause not in order_clauses:
                order_clauses.append(clause)

    select_sql = ",\n  ".join(p["sql"] for p in parsed)
    where_sql = f"\nWHERE {' AND '.join(where_clauses)}" if where_clauses else ""
    has_agg = any(p["kind"] in ("agg", "measure") for p in parsed)
    group_cols = [p["field_ref"] for p in parsed if p["kind"] == "column"]
    group_sql = f"\nGROUP BY {', '.join(group_cols)}" if (has_agg and group_cols) else ""
    order_sql = f"\nORDER BY {', '.join(order_clauses)}" if order_clauses else ""
    limit_sql = f"\nLIMIT {limit_val}" if limit_val else ""

    return f"SELECT\n  {select_sql}\n{from_sql}{where_sql}{group_sql}{order_sql}{limit_sql}", parsed, unresolved_measures
