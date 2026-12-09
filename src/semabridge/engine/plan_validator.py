"""Static Compiled-DDL & Metric View YAML Validator for Step 5 Dry-Run Pre-Check."""

from __future__ import annotations

import re
from typing import Any, Dict, List

import yaml

_ALIAS_REF_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\.\s*`?[A-Za-z_][A-Za-z0-9_]*`?")
_SQL_KEYWORDS = {"case", "when", "then", "else", "end", "and", "or", "not", "null", "cast", "as", "from", "select", "distinct"}


def _validate_fqn(fqn: str, label: str, errors: List[Dict[str, str]]) -> None:
    parts = [p.strip('"` ') for p in str(fqn or "").split(".") if p.strip('"` ')]
    if len(parts) > 3:
        errors.append(
            {
                "code": "INVALID_FQN",
                "detail": f"{label} has {len(parts)} path parts ('{fqn}'); expected 3-part catalog.schema.table.",
            }
        )


def _check_view_duplicate_cols(sql: str, label: str, errors: List[Dict[str, str]]) -> None:
    m = re.search(r"\bAS\s+SELECT\s+(.+?)\s+FROM\s+", sql, flags=re.IGNORECASE | re.DOTALL)
    if not m:
        return
    select_body = m.group(1)
    # Split top-level comma-separated expressions
    parts: List[str] = []
    depth = 0
    buf: List[str] = []
    for ch in select_body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf).strip())

    seen: set[str] = set()
    for expr in parts:
        as_match = re.search(r"\bAS\s+[`\"]?([A-Za-z_][A-Za-z0-9_]*)[`\"]?\s*$", expr, flags=re.IGNORECASE)
        col_name = as_match.group(1) if as_match else expr.split(".")[-1].strip('`" ')
        ckey = col_name.lower()
        if not ckey or not re.match(r"^[a-z_][a-z0-9_]*$", ckey):
            continue
        if ckey in seen:
            errors.append(
                {
                    "code": "DUPLICATE_VIEW_COLUMN",
                    "detail": f"Compiled view '{label}' emits duplicate column '{col_name}'.",
                }
            )
        seen.add(ckey)


def validate_compiled_plan(compiled: Any) -> Dict[str, Any]:
    """Run static DDL & Metric View YAML checks on a compiled DeploymentPlan before Step 6."""
    errors: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []
    checks_run = 0

    statements = getattr(compiled, "statements", None) or []
    artifacts = getattr(compiled, "artifacts", None) or (compiled if isinstance(compiled, dict) else {})

    for stmt in statements:
        sql = getattr(stmt, "sql", "") or ""
        name = getattr(stmt, "object_name", "statement") or "statement"
        if "CREATE OR REPLACE VIEW" in sql.upper() and "WITH METRICS" not in sql.upper():
            checks_run += 1
            _check_view_duplicate_cols(sql, name, errors)

    mv_yaml = artifacts.get("metric_view.yaml") if isinstance(artifacts, dict) else None
    if mv_yaml:
        checks_run += 3
        try:
            doc = yaml.safe_load(str(mv_yaml)) or {}
        except Exception as exc:
            errors.append({"code": "INVALID_YAML", "detail": f"Metric View YAML failed to parse: {exc}"})
            doc = {}

        if isinstance(doc, dict):
            _validate_fqn(str(doc.get("source") or ""), "Metric View source", errors)
            allowed_aliases = {"source"}
            for j in doc.get("joins") or []:
                jname = str(j.get("name") or "").strip()
                if jname:
                    allowed_aliases.add(jname.lower())
                _validate_fqn(str(j.get("source") or ""), f"Join '{jname}'", errors)

            seen_names: set[str] = set()
            join_names = allowed_aliases - {"source"}
            for section, items in (("dimension", doc.get("dimensions") or []), ("measure", doc.get("measures") or [])):
                for item in items:
                    iname = str(item.get("name") or "").strip()
                    ikey = iname.lower()
                    if ikey in seen_names:
                        errors.append(
                            {
                                "code": "DUPLICATE_METRIC_VIEW_NAME",
                                "detail": f"Duplicate {section} name '{iname}' in Databricks Metric View YAML.",
                            }
                        )
                    seen_names.add(ikey)

                    expr_str = str(item.get("expr") or "")
                    if section == "dimension" and expr_str.lower().startswith("source."):
                        src_col = expr_str.split(".", 1)[1].strip('`" ').lower()
                        if src_col in join_names:
                            errors.append(
                                {
                                    "code": "JOIN_ALIAS_COLUMN_COLLISION",
                                    "detail": f"Join alias '{src_col}' collides with source column 'source.{src_col}' in Databricks Metric View.",
                                }
                            )
                    if section == "measure" and re.search(r"\bMEASURE\s*\(", expr_str, flags=re.IGNORECASE):
                        errors.append(
                            {
                                "code": "INVALID_YAML_MEASURE_REF",
                                "detail": f"Measure '{iname}' uses MEASURE(...) inside YAML definition; Databricks requires inlined SQL.",
                            }
                        )
                    for match in _ALIAS_REF_RE.finditer(expr_str):
                        alias = match.group(1).lower()
                        if alias in _SQL_KEYWORDS or alias.isdigit():
                            continue
                        if alias not in allowed_aliases:
                            errors.append(
                                {
                                    "code": "UNRESOLVED_TABLE_ALIAS",
                                    "detail": (
                                        f"{section.title()} '{iname}' references table alias '{match.group(1)}' "
                                        f"which is not in Metric View source or joins ({', '.join(sorted(allowed_aliases))})."
                                    ),
                                }
                            )
                            break

    return {
        "passed": len(errors) == 0,
        "checks_run": max(1, checks_run),
        "errors": errors,
        "warnings": warnings,
    }

