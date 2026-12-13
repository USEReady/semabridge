"""TMSL relationships -> SIR joins, normalised so a join always runs many (from) -> one (to)."""

from __future__ import annotations

from typing import Any, List, Mapping

from semabridge.endpoints.bi.powerbi_fabric.extraction_issues import IssueLog
from semabridge.endpoints.data.core.naming import to_snake_identifier
from semabridge.sir import CrossFilterDirection, JoinCardinality, SIRJoin, SIRJoinKey, SIRTable

_CARDINALITY = {
    ("many", "many"): JoinCardinality.MANY_TO_MANY,
    ("one", "one"): JoinCardinality.ONE_TO_ONE,
    ("many", "one"): JoinCardinality.MANY_TO_ONE,
}


def _is_auto_date_table(name: str) -> bool:
    low = name.strip().lower()
    return low.startswith("localdatetable_") or low.startswith("datetabletemplate_")


def _ends(rel: Mapping[str, Any]) -> tuple[str, str, str, str, JoinCardinality]:
    """(from table, from column, to table, to column, cardinality) with a one->many edge flipped to many->one."""
    from_side = str(rel.get("fromCardinality") or "many").lower()
    to_side = str(rel.get("toCardinality") or "one").lower()
    ends = tuple(str(rel.get(k) or "") for k in ("fromTable", "fromColumn", "toTable", "toColumn"))
    if (from_side, to_side) == ("one", "many"):
        return ends[2], ends[3], ends[0], ends[1], JoinCardinality.MANY_TO_ONE
    return ends[0], ends[1], ends[2], ends[3], _CARDINALITY.get((from_side, to_side), JoinCardinality.MANY_TO_ONE)


def build_joins(raw_rels: List[Mapping[str, Any]], tables: Mapping[str, SIRTable], log: IssueLog) -> List[SIRJoin]:
    joins: List[SIRJoin] = []
    used_ids: set[str] = set()
    for idx, rr in enumerate(raw_rels):
        from_t, from_c, to_t, to_c, cardinality = _ends(rr)
        if _is_auto_date_table(from_t) or _is_auto_date_table(to_t):
            continue
        ft, fc, tt, tc = (to_snake_identifier(v) for v in (from_t, from_c, to_t, to_c))
        label = f"{rr.get('fromTable')}[{rr.get('fromColumn')}] -> {rr.get('toTable')}[{rr.get('toColumn')}]"
        join_id = to_snake_identifier(str(rr.get("name") or f"j_{ft}_{tt}_{idx}"))
        if join_id in used_ids:
            join_id = f"{join_id}_{idx}"
        missing = [name for name, t, c in ((from_t, ft, fc), (to_t, tt, tc)) if t not in tables or tables[t].get_column(c) is None]
        if missing:
            log.add("relationship", join_id, label, "relationship_endpoint_missing",
                    f"Endpoint table/column not in the extracted model: {', '.join(missing)}.")
            continue
        used_ids.add(join_id)
        joins.append(
            SIRJoin(
                join_id=join_id,
                from_table_id=ft,
                to_table_id=tt,
                keys=(SIRJoinKey(from_column_id=fc, to_column_id=tc),),
                cardinality=cardinality,
                cross_filter=(
                    CrossFilterDirection.BOTH
                    if "both" in str(rr.get("crossFilteringBehavior") or "").lower()
                    else CrossFilterDirection.SINGLE
                ),
                is_active=bool(rr.get("isActive", True)),
            )
        )
    return joins
