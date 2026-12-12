"""TMSL semantic-layer constructs beyond tables/measures: calculation groups, RLS roles,
perspectives and linguistic-schema synonyms."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Mapping, Tuple

from semabridge.endpoints.bi.powerbi_fabric.extraction_issues import IssueLog
from semabridge.endpoints.data.core.naming import to_snake_identifier
from semabridge.formula import FormulaToSirCompiler
from semabridge.sir import SIRSecurityPolicy

SynonymKey = Tuple[str, str]
_NON_AUTHORED_TERM_STATES = frozenset({"suggested", "generated", "deleted"})
_DEFAULT_METADATA_PERMISSIONS = frozenset({"", "1", "default"})


def _formula_text(raw: Any) -> str:
    return "\n".join(str(part) for part in raw) if isinstance(raw, list) else str(raw or "")


def exclude_calculation_group(raw_table: Mapping[str, Any], log: IssueLog) -> bool:
    """Record a calculation-group table and its items as excluded; True when the table is one."""
    group = raw_table.get("calculationGroup")
    if not isinstance(group, Mapping):
        return False
    tname = str(raw_table.get("name") or "").strip()
    tid = to_snake_identifier(tname)
    detail = "Calculation groups rewrite measures at query time and have no SQL semantic-view equivalent."
    log.add("table", tid, tname, "calculation_group_unsupported", detail, disposition="excluded_by_design")
    for item in group.get("calculationItems") or []:
        iname = str(item.get("name") or "").strip()
        log.add(
            "calculation_item",
            f"{tid}.{to_snake_identifier(iname)}",
            f"{tname}[{iname}]",
            "calculation_group_unsupported",
            detail,
            disposition="excluded_by_design",
            raw_formula=_formula_text(item.get("expression")),
        )
    return True


def extract_security_policies(
    model_body: Mapping[str, Any],
    compiler: FormulaToSirCompiler,
    known_table_ids: set[str],
    log: IssueLog,
) -> Tuple[SIRSecurityPolicy, ...]:
    """Lower each role's table filter DAX into a portable SIR row-level security predicate."""
    policies: List[SIRSecurityPolicy] = []
    for role in model_body.get("roles") or []:
        rname = str(role.get("name") or "").strip()
        for perm in role.get("tablePermissions") or []:
            tname = str(perm.get("name") or "").strip()
            tid = to_snake_identifier(tname)
            object_id = f"{to_snake_identifier(rname)}.{tid}"
            label = f"{rname} on {tname}"
            formula = _formula_text(perm.get("filterExpression")).strip()
            if not formula:
                ols = str(perm.get("metadataPermission") or "").strip().lower() not in _DEFAULT_METADATA_PERMISSIONS
                if ols or perm.get("columnPermissions"):
                    log.add("security_role", object_id, label, "object_level_security_unsupported",
                            "Object-level (table/column visibility) security is not migrated.")
                continue
            if tid not in known_table_ids:
                log.add("security_role", object_id, label, "rls_table_not_extracted",
                        f"Role filters table '{tname}', which is not part of the extracted model.", raw_formula=formula)
                continue
            try:
                predicate = compiler.compile_scalar(formula, tid)
            except ValueError as exc:
                log.add("security_role", object_id, label, "rls_filter_untranslatable", str(exc), raw_formula=formula)
                continue
            policies.append(
                SIRSecurityPolicy(
                    role_name=rname, table_id=tid, predicate=predicate, description=str(role.get("description") or "")
                )
            )
    return tuple(policies)


def record_perspectives(model_body: Mapping[str, Any], log: IssueLog) -> None:
    """SIR has no perspective entity yet; surface every perspective as excluded so users see it."""
    for persp in model_body.get("perspectives") or []:
        pname = str(persp.get("name") or "").strip()
        tables = ", ".join(str(t.get("name") or "") for t in persp.get("tables") or [] if isinstance(t, Mapping))
        detail = "Perspectives (curated field subsets) are not migrated" + (f"; covered tables: {tables}." if tables else ".")
        log.add("perspective", to_snake_identifier(pname), pname, "perspective_unsupported", detail,
                disposition="excluded_by_design")


def _linguistic_content(culture: Mapping[str, Any], log: IssueLog) -> Mapping[str, Any]:
    meta = culture.get("linguisticMetadata")
    if not isinstance(meta, Mapping):
        return {}
    content = meta.get("content")
    if isinstance(content, Mapping):
        return content
    if str(meta.get("contentType") or "json").lower() != "json" or not isinstance(content, str):
        log.add("model", "linguistic_metadata", str(culture.get("name") or ""), "linguistic_metadata_unsupported_format",
                "Only JSON linguistic schemas are read; synonyms in this culture were not extracted.",
                disposition="excluded_by_design")
        return {}
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        log.add("model", "linguistic_metadata", str(culture.get("name") or ""), "linguistic_metadata_invalid_json", str(exc))
        return {}
    return parsed if isinstance(parsed, Mapping) else {}


def _authored_terms(entity: Mapping[str, Any]) -> List[str]:
    terms: List[str] = []
    for term_entry in entity.get("Terms") or []:
        if not isinstance(term_entry, Mapping):
            continue
        for term, attrs in term_entry.items():
            state = str((attrs or {}).get("State") or "") if isinstance(attrs, Mapping) else ""
            if term.strip() and state.lower() not in _NON_AUTHORED_TERM_STATES:
                terms.append(term.strip())
    return terms


def linguistic_synonyms(model_body: Mapping[str, Any], log: IssueLog) -> Dict[SynonymKey, List[str]]:
    """Authored Q&A terms keyed by (casefolded table name, casefolded column/measure name or '')."""
    synonyms: Dict[SynonymKey, List[str]] = {}
    for culture in model_body.get("cultures") or []:
        if not isinstance(culture, Mapping):
            continue
        entities = _linguistic_content(culture, log).get("Entities") or {}
        for entity in entities.values() if isinstance(entities, Mapping) else ():
            binding = ((entity or {}).get("Definition") or {}).get("Binding") or {}
            table = str(binding.get("ConceptualEntity") or "").strip()
            if not table:
                continue
            key = (table.casefold(), str(binding.get("ConceptualProperty") or "").strip().casefold())
            for term in _authored_terms(entity):
                bucket = synonyms.setdefault(key, [])
                if term not in bucket:
                    bucket.append(term)
    return synonyms


def reclassify_dropped_calc_expr(expr: Any, dropped_calc: Mapping[tuple[str, str], str]) -> Any:
    """Replace unknown_column errors on dropped calculated columns with depends_on_unverifiable_calc_column."""
    import re
    from semabridge.endpoints.data.core.naming import to_snake_identifier
    from semabridge.sir import UnresolvedExpr
    from semabridge.verifier.calc_columns import DEPENDS_ON_UNVERIFIABLE_CALC_COLUMN

    if not (isinstance(expr, UnresolvedExpr) and expr.reason_code == "unknown_column"):
        return expr
    m_col = re.search(r"Unknown column '([^']+)'\[([^\]]+)\]", expr.reason_detail or "")
    if not m_col:
        return expr
    tref, cref = m_col.group(1), m_col.group(2)
    calc_reason = dropped_calc.get((tref.casefold(), cref.casefold())) or dropped_calc.get(
        (to_snake_identifier(tref), to_snake_identifier(cref))
    )
    if not calc_reason:
        return expr
    return expr.model_copy(
        update={
            "reason_code": DEPENDS_ON_UNVERIFIABLE_CALC_COLUMN,
            "reason_detail": f"Depends on untranslatable calculated column '{tref}'[{cref}]: {calc_reason}",
        }
    )
