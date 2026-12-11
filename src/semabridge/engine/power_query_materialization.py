"""Where a target reads a table whose Power Query transform was materialized in the warehouse.

A table flagged ``power_query_transform_not_migrated`` may be unblocked by the user in three ways (project
target config): materialized from user-reviewed SQL by the Power Query Studio
(``materialized_power_query_sql[table].executed``), marked as already materialized
(``materialized_power_query_tables``), or all flagged tables trusted (``trust_materialized_power_query``).

In every case the table is read from ONE pinned object: ``materialized_location_model`` points the SIR table
at ``<table_id>_pq`` in the target's own namespace (database/catalog and schema from target config), and
the target plugin's own naming (``deployed_names(..).physical_tables``) turns that into the exact FQN the
compiler reads and the Studio's DDL creates. Each unblocked table gets a visible DropLedger entry
(``power_query_materialized``) naming the object and the provenance, since it is not verified against
Power BI.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Mapping, Optional, Tuple

from semabridge.engine.relationship_semantics import POWER_QUERY_TRANSFORM
from semabridge.sir import SIRExtractionIssue, SIRModel
from semabridge.spi import EndpointRole, deployed_names_of
from semabridge.sql_ast import SqlDialect

logger = logging.getLogger(__name__)

POWER_QUERY_MATERIALIZED = "power_query_materialized"
MATERIALIZED_SUFFIX = "_pq"

FqnResolver = Callable[[SIRModel, str], str]


@dataclass(frozen=True)
class PowerQueryOptIn:
    """User opt-ins read from the project target config (keys written only by the Power Query Studio)."""

    marked: FrozenSet[str]
    executed: FrozenSet[str]
    trust_all: bool

    @classmethod
    def from_config(cls, target_cfg: Optional[Mapping[str, Any]]) -> "PowerQueryOptIn":
        cfg = target_cfg or {}
        raw = cfg.get("materialized_power_query_tables") or []
        marked = frozenset(str(t).strip().lower() for t in raw if str(t).strip()) if isinstance(raw, (list, tuple)) else frozenset()
        saved = cfg.get("materialized_power_query_sql") or {}
        executed = frozenset(
            str(tid).strip().lower()
            for tid, entry in (saved.items() if isinstance(saved, Mapping) else ())
            if isinstance(entry, Mapping) and entry.get("executed")
        )
        return cls(marked=marked, executed=executed, trust_all=bool(cfg.get("trust_materialized_power_query")))

    def covers(self, table_id: str) -> bool:
        return self.trust_all or table_id.lower() in self.marked

    def provenance(self, table_id: str) -> str:
        key = table_id.lower()
        if key in self.marked and key in self.executed:
            return "built by the Power Query Studio from user-reviewed SQL"
        if key in self.marked:
            return "marked by the user as already materialized (user-asserted)"
        return "trusted by the project's trust_materialized_power_query setting (user-asserted)"


def flagged_tables(model: SIRModel) -> Dict[str, str]:
    """``{table_id: steps detail}`` for tables whose Power Query transform is not migrated."""
    return {
        i.object_id: i.reason_detail
        for i in model.extraction_issues
        if i.object_type == "table" and i.reason_code == POWER_QUERY_TRANSFORM
    }


def materialized_location_model(model: SIRModel, table_ids: FrozenSet[str]) -> SIRModel:
    """Point each listed table at its pinned materialized object (target namespace, ``<table_id>_pq``)."""
    if not table_ids:
        return model
    tables = tuple(
        t.model_copy(
            update={
                "physical_database": None,
                "physical_schema": None,
                "physical_table": f"{t.table_id}{MATERIALIZED_SUFFIX}",
                "physical_platform": None,
            }
        )
        if t.table_id.lower() in table_ids
        else t
        for t in model.tables
    )
    return model.model_copy(update={"tables": tables})


def apply_power_query_materializations(
    model: SIRModel, target_cfg: Optional[Mapping[str, Any]], resolve_fqn: Optional[FqnResolver]
) -> SIRModel:
    """Read opted-in flagged tables from their materialized object and record a ledger entry for each.

    The table's ``power_query_transform_not_migrated`` issue is replaced by a ``power_query_materialized``
    entry, so relationship demotion no longer blocks its metrics (and only for these tables)."""
    opt_in = PowerQueryOptIn.from_config(target_cfg)
    chosen = frozenset(tid.lower() for tid in flagged_tables(model) if opt_in.covers(tid))
    if not chosen:
        return model
    relocated = materialized_location_model(model, chosen)
    names = {t.table_id: t.source_name for t in model.tables}
    issues = []
    for issue in relocated.extraction_issues:
        tid = issue.object_id
        if issue.object_type != "table" or issue.reason_code != POWER_QUERY_TRANSFORM or tid.lower() not in chosen:
            issues.append(issue)
            continue
        fqn = (resolve_fqn(relocated, tid) if resolve_fqn else "") or f"{tid}{MATERIALIZED_SUFFIX}"
        logger.info("Table '%s' reads materialized Power Query object %s", tid, fqn)
        issues.append(
            SIRExtractionIssue(
                object_type="table",
                object_id=tid,
                source_name=names.get(tid, issue.source_name),
                disposition="unresolved",
                reason_code=POWER_QUERY_MATERIALIZED,
                reason_detail=(
                    f"Metrics over {names.get(tid, tid)} read materialized {fqn}, {opt_in.provenance(tid)}; "
                    f"not verified against Power BI. Original transform: {issue.reason_detail}"
                ),
                raw_formula=issue.raw_formula,
            )
        )
    return relocated.model_copy(update={"extraction_issues": tuple(issues)})


def materialized_object(plugin: Any, model: SIRModel, target_cfg: Mapping[str, Any], table_id: str) -> Tuple[str, SqlDialect]:
    """``(FQN, dialect)`` of the object the target compiler reads for a materialized table.

    This is the plugin's own naming (``deployed_names``) applied to ``materialized_location_model``, so the
    Studio's DDL creates exactly the object the compiled view reads. Raises ValueError for non-data targets,
    for tables the target would not read, and when the pinned name collides with another deployed object."""
    relocated = materialized_location_model(model, frozenset({table_id.lower()}))
    names = deployed_names_of(plugin, relocated, target_cfg)
    if names is None:
        raise ValueError("The target endpoint does not read warehouse tables, so there is nothing to materialize.")
    fqn = names.physical_tables.get(table_id, "")
    if not fqn:
        raise ValueError(f"No deployed metric reads table '{table_id}' on this target, so it has no materialization location.")
    others = {v.lower() for k, v in names.physical_tables.items() if k != table_id} | {names.view_fqn.lower()}
    if fqn.lower() in others:
        raise ValueError(f"The materialization location {fqn} is already used by another deployed object.")
    return fqn, SqlDialect(names.sql_dialect)


def plugin_fqn_resolver(plugin: Any, target_cfg: Mapping[str, Any]) -> Optional[FqnResolver]:
    """The target plugin's own base-table naming, or None for endpoints that read no warehouse tables."""
    if getattr(plugin, "role", None) != EndpointRole.DATA:
        return None

    def resolve(model: SIRModel, table_id: str) -> str:
        names = deployed_names_of(plugin, model, target_cfg)
        return names.physical_tables.get(table_id, "") if names else ""

    return resolve
