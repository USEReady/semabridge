"""Semantic Model & Domain Ontology CI/CD Linter.

Automates semantic quality gates for CI/CD pipelines and pre-commit checks:
- Enforces data stewardship and documentation completeness on metrics & concepts
- Enforces naming conventions and separator-normalized collision detection
- Detects circular joins and self-referencing hierarchies across relationships
- Lints every domain independently so duplicate metrics in secondary domains are never skipped
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from pydantic import BaseModel, Field

from semabridge.ontology.models import DomainOntology, FederatedEnterpriseOntology

logger = logging.getLogger("semabridge.governance.linter")


RULE_CODES: Dict[str, str] = {
    "RULE_MISSING_DESCRIPTION": "QL-001",
    "RULE_EMPTY_EXPRESSION": "QL-002",
    "RULE_METRIC_COLLISION": "QL-003",
    "RULE_UNRESOLVED_REFERENCE": "QL-004",
    "RULE_MISSING_STEWARD": "QL-005",
    "RULE_CIRCULAR_JOIN": "QL-006",
    "RULE_NAMING_CONVENTION": "QL-007",
    "RULE_HARDCODED_LITERAL": "QL-008",
    "RULE_RELATIONSHIP_DIRECTION": "QL-009",
    "RULE_DATE_TABLE_NOT_MARKED": "QL-010",
    "RULE_METRIC_NAMING_CONVENTION": "QL-011",
    "RULE_ATTRIBUTE_COLLISION": "QL-012",
}

# Explicit rule classification: 'defect' rules always weight the health score even at 0%;
# 'enrichment' rules (e.g. optional stewardship metadata) are excluded when unconfigured (0 passes).
RULE_CATEGORIES: Dict[str, str] = {
    "RULE_MISSING_DESCRIPTION": "defect",
    "RULE_EMPTY_EXPRESSION": "defect",
    "RULE_METRIC_COLLISION": "defect",
    "RULE_UNRESOLVED_REFERENCE": "defect",
    "RULE_MISSING_STEWARD": "enrichment",
    "RULE_CIRCULAR_JOIN": "defect",
    "RULE_NAMING_CONVENTION": "defect",
    "RULE_HARDCODED_LITERAL": "defect",
    "RULE_RELATIONSHIP_DIRECTION": "defect",
    "RULE_DATE_TABLE_NOT_MARKED": "defect",
    "RULE_METRIC_NAMING_CONVENTION": "defect",
    "RULE_ATTRIBUTE_COLLISION": "info",
}
ENRICHMENT_RULE_CODES: Set[str] = {
    RULE_CODES.get(rule_id, rule_id)
    for rule_id, cat in RULE_CATEGORIES.items()
    if cat == "enrichment"
}
INFO_RULE_CODES: Set[str] = {
    RULE_CODES.get(rule_id, rule_id)
    for rule_id, cat in RULE_CATEGORIES.items()
    if cat == "info"
}


class LintIssue(BaseModel):
    rule_id: str
    rule_code: str = ""
    severity: str  # 'ERROR', 'WARNING', 'INFO', 'PASS'
    object_type: str  # 'METRIC', 'CONCEPT', 'ATTRIBUTE', 'RELATIONSHIP', 'DIMENSION', 'MODEL'
    object_name: str
    domain: Optional[str] = None
    message: str
    remediation: str
    suggested_fix: str = ""
    affected_objects: List[str] = Field(default_factory=list)

    def __init__(self, **data: Any):
        super().__init__(**data)
        if not self.suggested_fix:
            self.suggested_fix = self.remediation
        if not self.remediation:
            self.remediation = self.suggested_fix
        if not self.rule_code:
            self.rule_code = RULE_CODES.get(self.rule_id, self.rule_id)


class LintReport(BaseModel):
    passed: bool
    total_checks: int = 0
    passed_count: int = 0
    warning_count: int = 0
    error_count: int = 0
    info_count: int = 0
    total_issues: int = 0
    lint_score: float = 100.0
    status: str = "ALL CHECKS PASSED"
    scope: str = "federated"
    scoped_domains: List[str] = Field(default_factory=list)
    issues: List[LintIssue] = Field(default_factory=list)
    passed_checks: List[LintIssue] = Field(default_factory=list)
    rule_breakdown: List[Dict[str, Any]] = Field(default_factory=list)
    summary: str
    metrics_checked: int = 0
    concepts_checked: int = 0
    generated_metrics_excluded: int = 0


# Concept/attribute identifiers: snake_case in either warehouse case (order_line / ORDER_LINE).
_SNAKE_IDENT_RE = re.compile(r"^(?:[a-z][a-z0-9_]*|[A-Z][A-Z0-9_]*)$")

# Metric identifiers: warehouse UPPER_SNAKE_CASE (COUNT_OF_BU), standard lower_snake_case (count_of_bu), or PascalCase (CountOfBU).
_METRIC_IDENT_RE = re.compile(r"^(?:[a-z][a-z0-9_]*|[A-Z][A-Z0-9_]*|[A-Z][a-zA-Z0-9]*)$")


def _governed_identifier(obj: Any) -> str:
    """Identifier a concept/attribute is deployed under.

    BI-derived objects keep their human display name in ``name`` and carry the generated
    warehouse identifier in ``logical_name``; that identifier is what naming governs (the same way
    a metric's display ``label`` is never checked). Hand-written objects without one are checked on ``name``.
    """
    return str(getattr(obj, "logical_name", None) or getattr(obj, "name", None) or "").strip()


def _norm_metric_name(name: str) -> str:
    """Normalize whitespace, underscores, and hyphens while preserving symbols such as '%'."""
    return re.sub(r"[\s_\-]+", "", str(name or "").strip().casefold())


def _norm_formula_text(expr: Optional[str]) -> str:
    """Normalize SQL formula whitespace and casing for collision comparison."""
    txt = re.sub(r"\s+", " ", str(expr or "").strip()).casefold()
    return re.sub(r"\s*([(),+\-*/=<>])\s*", r"\1", txt)


class SemanticLinter:
    """Evaluates semantic models and domain ontologies against enterprise governance standards."""

    DEFAULT_SYSTEMIC_THRESHOLD = 0.4

    def __init__(
        self,
        require_steward: bool = True,
        require_description: bool = True,
        enforce_snake_case_metrics: bool = True,
        steward_severity: Optional[str] = None,
        enforce_snake_case_concepts: Optional[bool] = None,
        systemic_threshold: Optional[float] = None,
    ):
        self.require_steward = require_steward
        self.require_description = require_description
        self.enforce_snake_case_metrics = enforce_snake_case_metrics
        # Concept/attribute naming follows the metric naming switch unless set explicitly.
        self.enforce_snake_case_concepts = (
            enforce_snake_case_metrics if enforce_snake_case_concepts is None else bool(enforce_snake_case_concepts)
        )
        if systemic_threshold is None:
            import os
            env_thresh = os.getenv("SEMABRIDGE_LINT_SYSTEMIC_THRESHOLD", "").strip()
            if env_thresh:
                try:
                    systemic_threshold = float(env_thresh)
                except ValueError:
                    systemic_threshold = self.DEFAULT_SYSTEMIC_THRESHOLD
            else:
                systemic_threshold = self.DEFAULT_SYSTEMIC_THRESHOLD
        self.systemic_threshold = max(0.01, min(1.0, float(systemic_threshold)))
        if steward_severity is not None and str(steward_severity).strip():
            sev = str(steward_severity).strip().upper()
            self.steward_severity = sev if sev in ("ERROR", "WARNING", "OFF") else ("ERROR" if require_steward else "OFF")
        else:
            self.steward_severity = "ERROR" if require_steward else "OFF"

    def lint_ontology(
        self,
        ontology: FederatedEnterpriseOntology,
        allowed_domains: Optional[List[str]] = None,
    ) -> LintReport:
        """Run all governance rules over every scoped domain and relationship in the ontology."""
        issues: List[LintIssue] = []
        allowed_cf = {d.casefold() for d in (allowed_domains or []) if d}

        def _domain_allowed(dom_name: Optional[str], dom_id: Optional[str] = None) -> bool:
            if not allowed_cf:
                return True
            names = {n.casefold() for n in (dom_name, dom_id) if n}
            return bool(names & allowed_cf)

        passed_checks: List[LintIssue] = []

        # 1. Rule: Existing Metric Collisions + Separator-Normalized Collisions (E7, E8)
        reported_collision_keys: Set[str] = set()
        for col in ontology.collisions:
            if allowed_cf:
                matching_count = sum(1 for d in (col.conflicting_domains or []) if d.casefold() in allowed_cf)
                if matching_count < 2:
                    continue
            reported_collision_keys.add(_norm_metric_name(col.item_name))
            issues.append(
                LintIssue(
                    rule_id="RULE_METRIC_COLLISION",
                    severity=col.severity,
                    object_type=col.item_type.upper(),
                    object_name=col.item_name,
                    domain=", ".join(col.conflicting_domains),
                    message=col.message,
                    remediation="Align definitions across domains or designate a single owner.",
                )
            )

        domain_list: List[DomainOntology] = (
            [d for d in ontology.domains.values() if _domain_allowed(d.domain, getattr(d, "id", None))]
            if ontology.domains
            else []
        )

        # Group all metric definitions across distinct-project domains by separator-normalized identifier
        if domain_list:
            dom_proj_key: Dict[str, str] = {}
            for dom in domain_list:
                sp = str(getattr(dom, "source_project_id", None) or "").strip()
                dom_proj_key[dom.domain] = sp.casefold() if sp else f"dom:{dom.domain.casefold()}"

            by_norm: Dict[str, List[Tuple[str, Any]]] = {}
            for dom in domain_list:
                for m in dom.metrics:
                    nk = _norm_metric_name(m.name)
                    if nk:
                        by_norm.setdefault(nk, []).append((dom.domain, m))

            for nk, entries in sorted(by_norm.items()):
                if len(entries) < 2 or nk in reported_collision_keys:
                    continue
                # Collapse identical metric names across same-project duplicate domains, while preserving distinct spellings (E8)
                bucketed: Dict[Tuple[str, str], Tuple[str, Any]] = {}
                for d_name, m_obj in entries:
                    bkey = (dom_proj_key.get(d_name, d_name.casefold()), m_obj.name.casefold())
                    bucketed.setdefault(bkey, (d_name, m_obj))
                eff_entries = list(bucketed.values())
                if len(eff_entries) < 2:
                    continue

                distinct_names = {m.name for _, m in eff_entries}
                distinct_domains: List[str] = []
                for d_name, _ in eff_entries:
                    if d_name not in distinct_domains:
                        distinct_domains.append(d_name)
                norm_exprs = {
                    _norm_formula_text(m.sql_expression)
                    for _, m in eff_entries
                    if (m.sql_expression or "").strip()
                }
                has_diff_formula = len(norm_exprs) > 1
                # Flag normalized name variations (e.g. 'Dup Metric' vs 'DUP_METRIC') or cross-domain conflicts
                if len(distinct_names) > 1 or len(distinct_domains) > 1:
                    reported_collision_keys.add(nk)
                    rep_name = eff_entries[0][1].name
                    diff_note = ""
                    if has_diff_formula:
                        diff_parts = [f"{d}: {(m.sql_expression or '').strip()!r}" for d, m in eff_entries]
                        diff_note = f" Conflicting formulas: {'; '.join(diff_parts)}."
                    issues.append(
                        LintIssue(
                            rule_id="RULE_METRIC_COLLISION",
                            severity="ERROR" if has_diff_formula else "WARNING",
                            object_type="METRIC",
                            object_name=rep_name,
                            domain=", ".join(distinct_domains),
                            message=(
                                f"Normalized metric name collision across {sorted(distinct_names)} "
                                f"in domain(s) {', '.join(distinct_domains)}.{diff_note}"
                            ),
                            remediation="Standardize to a single canonical name or disambiguate formulas.",
                        )
                    )

        # Record PASS checks for non-colliding metrics so QL-003 has a true object denominator
        scoped_metrics_for_collision = (
            [(dom.domain, m) for dom in domain_list for m in dom.metrics]
            if domain_list
            else ([] if allowed_cf else [(m.domain, m) for m in ontology.metrics.values()])
        )
        for dom_name, m in scoped_metrics_for_collision:
            nk = _norm_metric_name(m.name)
            if nk and nk not in reported_collision_keys:
                passed_checks.append(
                    LintIssue(
                        rule_id="RULE_METRIC_COLLISION",
                        severity="PASS",
                        object_type="METRIC",
                        object_name=m.name,
                        domain=dom_name or m.domain,
                        message=f"Metric '{m.name}' has no cross-domain name or formula collision.",
                        remediation="",
                    )
                )

        # 1c. Rule: Cross-Concept Attribute Name Collision (INFO)
        #     Normal dimensional modelling often shares attribute names (e.g. Date, Month, Country)
        #     across concepts; flag as INFO so callers know which names require concept qualification.
        attr_by_norm: Dict[str, List[Tuple[str, str, str]]] = {}
        scoped_concepts_for_attrs = (
            [(dom.domain, c) for dom in domain_list for c in dom.concepts]
            if domain_list
            else ([] if allowed_cf else [(c.domain, c) for c in ontology.concepts.values()])
        )
        for dom_name, c in scoped_concepts_for_attrs:
            c_name = str(getattr(c, "name", "") or "").strip()
            if not c_name:
                continue
            for a in getattr(c, "attributes", []) or []:
                a_name = str(getattr(a, "name", "") or "").strip()
                nk = _norm_metric_name(a_name)
                if nk:
                    attr_by_norm.setdefault(nk, []).append((dom_name or getattr(c, "domain", "") or "", c_name, a_name))

        reported_attr_keys: Set[str] = set()
        for nk, entries in sorted(attr_by_norm.items()):
            distinct_concepts: List[str] = []
            distinct_domains: List[str] = []
            seen_c: Set[str] = set()
            for d_name, c_name, _ in entries:
                if c_name.casefold() not in seen_c:
                    seen_c.add(c_name.casefold())
                    distinct_concepts.append(c_name)
                if d_name and d_name not in distinct_domains:
                    distinct_domains.append(d_name)
            if len(distinct_concepts) > 1:
                reported_attr_keys.add(nk)
                rep_attr_name = entries[0][2]
                issues.append(
                    LintIssue(
                        rule_id="RULE_ATTRIBUTE_COLLISION",
                        severity="INFO",
                        object_type="ATTRIBUTE",
                        object_name=rep_attr_name,
                        domain=", ".join(distinct_domains) if distinct_domains else None,
                        message=(
                            f"Attribute '{rep_attr_name}' appears in {len(distinct_concepts)} concepts: "
                            f"{', '.join(distinct_concepts)}. Always qualify by concept."
                        ),
                        remediation="Use concept-qualified references (CONCEPT.ATTRIBUTE) when slicing or filtering.",
                        affected_objects=distinct_concepts,
                    )
                )

        for dom_name, c in scoped_concepts_for_attrs:
            c_name = str(getattr(c, "name", "") or "").strip()
            for a in getattr(c, "attributes", []) or []:
                a_name = str(getattr(a, "name", "") or "").strip()
                nk = _norm_metric_name(a_name)
                if nk and nk not in reported_attr_keys:
                    passed_checks.append(
                        LintIssue(
                            rule_id="RULE_ATTRIBUTE_COLLISION",
                            severity="PASS",
                            object_type="ATTRIBUTE",
                            object_name=f"{c_name}.{a_name}" if c_name else a_name,
                            domain=dom_name or getattr(c, "domain", "") or None,
                            message=f"Attribute '{a_name}' is unique to concept '{c_name}'.",
                            remediation="",
                        )
                    )

        # 2. Rule: Unresolved References (E13, E14) — attributed to the domain that declares
        #    them, scoped like every other rule, and de-duplicated (the same relationship can be
        #    loaded by several domains of one project).
        unresolved: Dict[str, List[str]] = {}
        if domain_list:
            known_concepts = {str(k).casefold() for k in (ontology.concepts or {}).keys()}
            known_metrics = {str(k).casefold() for k in (ontology.metrics or {}).keys()}
            for m in (ontology.metrics or {}).values():
                if getattr(m, "logical_name", None):
                    known_metrics.add(str(m.logical_name).casefold())
                if getattr(m, "label", None):
                    known_metrics.add(str(m.label).casefold())
                if getattr(m, "synonyms", None):
                    known_metrics.update(str(s).casefold() for s in m.synonyms if s)
            for dom in domain_list:
                for c in dom.concepts:
                    if c.name:
                        known_concepts.add(str(c.name).casefold())
                    if getattr(c, "logical_name", None):
                        known_concepts.add(str(c.logical_name).casefold())
                for m in dom.metrics:
                    if m.name:
                        known_metrics.add(str(m.name).casefold())
                    if getattr(m, "logical_name", None):
                        known_metrics.add(str(m.logical_name).casefold())
                    if getattr(m, "label", None):
                        known_metrics.add(str(m.label).casefold())
                    if getattr(m, "synonyms", None):
                        known_metrics.update(str(s).casefold() for s in m.synonyms if s)

            def _norm_metric(k: Any) -> str:
                return re.sub(r"[\s_\-]+", "", str(k or "").casefold())

            known_metrics_norm = {_norm_metric(k) for k in known_metrics}

            for dom in domain_list:
                for rel in dom.relationships or []:
                    rel_label = rel.name or f"{rel.from_concept}->{rel.to_concept}"
                    for side, concept in (("source", rel.from_concept), ("target", rel.to_concept)):
                        if concept and str(concept).casefold() not in known_concepts:
                            msg = f"Relationship '{rel_label}' references unknown {side} concept: '{concept}'"
                            doms = unresolved.setdefault(msg, [])
                            if dom.domain not in doms:
                                doms.append(dom.domain)
                for m in dom.metrics:
                    for dep in getattr(m, "derives_from", None) or []:
                        if (
                            dep
                            and str(dep).casefold() not in known_metrics
                            and _norm_metric(dep) not in known_metrics_norm
                        ):
                            msg = f"Metric '{m.name}' derives_from unknown metric: '{dep}'"
                            doms = unresolved.setdefault(msg, [])
                            if dom.domain not in doms:
                                doms.append(dom.domain)
        elif not allowed_cf:
            for unres in ontology.unresolved_references:
                unresolved.setdefault(str(unres), [])

        for unres, doms in unresolved.items():
            obj_match = re.search(r"'([^']+)'", unres)
            obj_name = obj_match.group(1) if obj_match else "Relationship"
            issues.append(
                LintIssue(
                    rule_id="RULE_UNRESOLVED_REFERENCE",
                    severity="ERROR",
                    object_type="METRIC" if unres.startswith("Metric ") else "RELATIONSHIP",
                    object_name=obj_name,
                    domain=", ".join(doms) or None,
                    message=unres,
                    remediation="Ensure concepts referenced in joins are defined in an ingested domain YAML.",
                )
            )
        if not unresolved:
            passed_checks.append(
                LintIssue(
                    rule_id="RULE_UNRESOLVED_REFERENCE",
                    severity="PASS",
                    object_type="MODEL",
                    object_name="MODEL",
                    domain=None,
                    message="All relationship concept references and derived metric dependencies resolved.",
                    remediation="",
                )
            )

        # 3. Rule: Concepts & Metrics across EVERY domain (E1-E6, E9)
        if domain_list:
            all_concepts = [(dom.domain, c) for dom in domain_list for c in dom.concepts]
            raw_metrics = [(dom.domain, m) for dom in domain_list for m in dom.metrics]
        elif allowed_cf:
            all_concepts = []
            raw_metrics = []
        else:
            all_concepts = [(c.domain, c) for c in ontology.concepts.values()]
            raw_metrics = [(m.domain, m) for m in ontology.metrics.values()]

        from semabridge.ai.metric_execution.service import is_comparable_against_source
        all_metrics = []
        generated_metrics = []
        for dom_name, m in raw_metrics:
            if is_comparable_against_source(m)[0]:
                all_metrics.append((dom_name, m))
            else:
                generated_metrics.append((dom_name, m))

        def _emit_aggregated_or_individual(
            rule_id: str,
            rule_issues: List[LintIssue],
            rule_passed: List[LintIssue],
            summary_prefix: str,
            remediation_text: str,
        ) -> None:
            total_for_rule = len(rule_issues) + len(rule_passed)
            passed_checks.extend(rule_passed)
            if total_for_rule == 0:
                return
            share = len(rule_issues) / total_for_rule
            if len(rule_issues) > 1 and share >= self.systemic_threshold:
                affected = [i.object_name for i in rule_issues]
                preview = ", ".join(affected[:10])
                extra = f", +{len(affected) - 10} more" if len(affected) > 10 else ""
                sev = (
                    "ERROR" if any(i.severity == "ERROR" for i in rule_issues)
                    else ("WARNING" if any(i.severity == "WARNING" for i in rule_issues) else "INFO")
                )
                issues.append(
                    LintIssue(
                        rule_id=rule_id,
                        severity=sev,
                        object_type="MODEL",
                        object_name="MODEL",
                        domain=None,
                        message=(
                            f"{summary_prefix}: {len(rule_issues)} of {total_for_rule} "
                            f"({round(share * 100, 1)}%) objects ({preview}{extra})."
                        ),
                        remediation=remediation_text,
                        affected_objects=affected,
                    )
                )
            else:
                issues.extend(rule_issues)

        # 3a. Data Stewardship Checks (RULE_MISSING_STEWARD)
        steward_issues: List[LintIssue] = []
        steward_passed: List[LintIssue] = []

        if self.steward_severity != "OFF":
            for dom_name, c in all_concepts:
                if not getattr(c, "data_steward", None):
                    steward_issues.append(
                        LintIssue(
                            rule_id="RULE_MISSING_STEWARD",
                            severity=self.steward_severity,
                            object_type="CONCEPT",
                            object_name=c.name,
                            domain=dom_name or c.domain,
                            message=f"Concept '{c.name}' has no data steward assigned.",
                            remediation="Add 'data_steward: \"user@enterprise.com\"' to the concept definition.",
                        )
                    )
                else:
                    steward_passed.append(
                        LintIssue(
                            rule_id="RULE_MISSING_STEWARD",
                            severity="PASS",
                            object_type="CONCEPT",
                            object_name=c.name,
                            domain=dom_name or c.domain,
                            message=f"Concept '{c.name}' has a data steward assigned.",
                            remediation="",
                        )
                    )

            for dom_name, m in all_metrics:
                eff_domain = dom_name or m.domain
                if not m.data_steward:
                    steward_issues.append(
                        LintIssue(
                            rule_id="RULE_MISSING_STEWARD",
                            severity=self.steward_severity,
                            object_type="METRIC",
                            object_name=m.name,
                            domain=eff_domain,
                            message=f"Metric '{m.name}' has no data steward assigned.",
                            remediation="Add 'data_steward: \"user@enterprise.com\"' to the metric definition.",
                        )
                    )
                else:
                    steward_passed.append(
                        LintIssue(
                            rule_id="RULE_MISSING_STEWARD",
                            severity="PASS",
                            object_type="METRIC",
                            object_name=m.name,
                            domain=eff_domain,
                            message=f"Metric '{m.name}' has a data steward assigned.",
                            remediation="",
                        )
                    )

            _emit_aggregated_or_individual(
                rule_id="RULE_MISSING_STEWARD",
                rule_issues=steward_issues,
                rule_passed=steward_passed,
                summary_prefix="Model-level data stewardship unassigned",
                remediation_text="Assign a default data steward in model configuration or project settings to cover unassigned metrics and concepts.",
            )

        # 3b. Concept & Attribute Naming Checks (RULE_NAMING_CONVENTION)
        if self.enforce_snake_case_concepts:
            concept_naming_issues: List[LintIssue] = []
            concept_naming_passed: List[LintIssue] = []
            for dom_name, c in all_concepts:
                c_ident = _governed_identifier(c)
                if c_ident and not _SNAKE_IDENT_RE.match(c_ident):
                    concept_naming_issues.append(
                        LintIssue(
                            rule_id="RULE_NAMING_CONVENTION",
                            severity="WARNING",
                            object_type="CONCEPT",
                            object_name=c.name,
                            domain=dom_name or c.domain,
                            message=f"Concept '{c.name}' deployed identifier '{c_ident}' is not snake_case or UPPER_SNAKE_CASE.",
                            remediation="Rename to snake_case (e.g. order_line) or set logical_name to the warehouse identifier.",
                        )
                    )
                else:
                    concept_naming_passed.append(
                        LintIssue(
                            rule_id="RULE_NAMING_CONVENTION",
                            severity="PASS",
                            object_type="CONCEPT",
                            object_name=c.name,
                            domain=dom_name or c.domain,
                            message=f"Concept '{c.name}' deployed identifier '{c_ident}' complies with identifier naming standard (snake_case / UPPER_SNAKE_CASE).",
                            remediation="",
                        )
                    )
                for attr in getattr(c, "attributes", None) or []:
                    a_ident = _governed_identifier(attr)
                    if a_ident and not _SNAKE_IDENT_RE.match(a_ident):
                        concept_naming_issues.append(
                            LintIssue(
                                rule_id="RULE_NAMING_CONVENTION",
                                severity="WARNING",
                                object_type="ATTRIBUTE",
                                object_name=f"{c.name}.{attr.name}",
                                domain=dom_name or c.domain,
                                message=(
                                    f"Attribute '{c.name}.{attr.name}' deployed identifier '{a_ident}' is not snake_case or UPPER_SNAKE_CASE."
                                ),
                                remediation="Rename to snake_case (e.g. order_amount) or set logical_name to the warehouse identifier.",
                            )
                        )
                    else:
                        concept_naming_passed.append(
                            LintIssue(
                                rule_id="RULE_NAMING_CONVENTION",
                                severity="PASS",
                                object_type="ATTRIBUTE",
                                object_name=f"{c.name}.{attr.name}",
                                domain=dom_name or c.domain,
                                message=f"Attribute '{c.name}.{attr.name}' deployed identifier '{a_ident}' complies with identifier naming standard (snake_case / UPPER_SNAKE_CASE).",
                                remediation="",
                            )
                        )
            _emit_aggregated_or_individual(
                rule_id="RULE_NAMING_CONVENTION",
                rule_issues=concept_naming_issues,
                rule_passed=concept_naming_passed,
                summary_prefix="Concept/attribute naming convention mismatch",
                remediation_text="Rename identifiers to snake_case or set logical_name to the warehouse identifier.",
            )

        # 3c. Metric Description & SQL Expression Checks
        desc_issues: List[LintIssue] = []
        desc_passed: List[LintIssue] = []
        expr_issues: List[LintIssue] = []
        expr_passed: List[LintIssue] = []
        for dom_name, m in all_metrics:
            eff_domain = dom_name or m.domain
            if self.require_description:
                if not m.description or len(m.description.strip()) < 5:
                    desc_issues.append(
                        LintIssue(
                            rule_id="RULE_MISSING_DESCRIPTION",
                            severity="WARNING",
                            object_type="METRIC",
                            object_name=m.name,
                            domain=eff_domain,
                            message=f"Metric '{m.name}' lacks a comprehensive business description.",
                            remediation="Provide an unambiguous description explaining the business logic.",
                        )
                    )
                else:
                    desc_passed.append(
                        LintIssue(
                            rule_id="RULE_MISSING_DESCRIPTION",
                            severity="PASS",
                            object_type="METRIC",
                            object_name=m.name,
                            domain=eff_domain,
                            message=f"Metric '{m.name}' has a comprehensive business description.",
                            remediation="",
                        )
                    )

            has_sql = bool(m.sql_expression and m.sql_expression.strip())
            has_binding = bool(getattr(m, "maps_to", None))
            deploy_reason = getattr(m, "deploy_reason", None)
            if not has_sql and not has_binding:
                if deploy_reason:
                    expr_issues.append(
                        LintIssue(
                            rule_id="RULE_EMPTY_EXPRESSION",
                            severity="INFO",
                            object_type="METRIC",
                            object_name=m.name,
                            domain=eff_domain,
                            message=f"Metric '{m.name}' has no compiled SQL due to deployment constraint: {deploy_reason}",
                            remediation="Query through a deployed SEMANTIC_VIEW or supply an explicit SQL override.",
                        )
                    )
                else:
                    expr_issues.append(
                        LintIssue(
                            rule_id="RULE_EMPTY_EXPRESSION",
                            severity="ERROR",
                            object_type="METRIC",
                            object_name=m.name,
                            domain=eff_domain,
                            message=f"Metric '{m.name}' has an empty or blank SQL expression.",
                            remediation="Define a valid calculation expression or bind it with maps_to.",
                        )
                    )
            else:
                expr_passed.append(
                    LintIssue(
                        rule_id="RULE_EMPTY_EXPRESSION",
                        severity="PASS",
                        object_type="METRIC",
                        object_name=m.name,
                        domain=eff_domain,
                        message=f"Metric '{m.name}' has a valid calculation formula.",
                        remediation="",
                    )
                )

        if self.require_description:
            _emit_aggregated_or_individual(
                rule_id="RULE_MISSING_DESCRIPTION",
                rule_issues=desc_issues,
                rule_passed=desc_passed,
                summary_prefix="Missing metric business descriptions",
                remediation_text="Provide unambiguous descriptions explaining business logic for the listed metrics.",
            )
        _emit_aggregated_or_individual(
            rule_id="RULE_EMPTY_EXPRESSION",
            rule_issues=expr_issues,
            rule_passed=expr_passed,
            summary_prefix="Metrics missing compiled SQL or binding",
            remediation_text="Define valid calculation expressions, bind with maps_to, or query through a deployed SEMANTIC_VIEW.",
        )

        # 3d. Metric Naming Convention Checks (RULE_METRIC_NAMING_CONVENTION / QL-011)
        if self.enforce_snake_case_metrics:
            metric_naming_issues: List[LintIssue] = []
            metric_naming_passed: List[LintIssue] = []
            for dom_name, m in all_metrics:
                eff_domain = dom_name or m.domain
                # Accept warehouse UPPER_SNAKE_CASE (COUNT_OF_BU), lower_snake_case (count_of_bu), or PascalCase (CountOfBU)
                if not _METRIC_IDENT_RE.match(m.name) or " " in m.name:
                    metric_naming_issues.append(
                        LintIssue(
                            rule_id="RULE_METRIC_NAMING_CONVENTION",
                            severity="WARNING",
                            object_type="METRIC",
                            object_name=m.name,
                            domain=eff_domain,
                            message=f"Metric name '{m.name}' does not match governed metric identifier casing (UPPER_SNAKE_CASE, lower_snake_case, or PascalCase).",
                            remediation="Use standard identifier casing without spaces or special symbols (e.g. COUNT_OF_BU, count_of_bu, or CountOfBU).",
                        )
                    )
                else:
                    metric_naming_passed.append(
                        LintIssue(
                            rule_id="RULE_METRIC_NAMING_CONVENTION",
                            severity="PASS",
                            object_type="METRIC",
                            object_name=m.name,
                            domain=eff_domain,
                            message=f"Metric name '{m.name}' complies with governed metric identifier naming standards (UPPER_SNAKE_CASE / lower_snake_case / PascalCase).",
                            remediation="",
                        )
                    )

            _emit_aggregated_or_individual(
                rule_id="RULE_METRIC_NAMING_CONVENTION",
                rule_issues=metric_naming_issues,
                rule_passed=metric_naming_passed,
                summary_prefix="Metric naming convention mismatch",
                remediation_text="Align project naming convention configuration with the model's identifier style (e.g. UPPER_SNAKE_CASE for warehouse deployments).",
            )

        # 4. Rule: Circular Joins & Self-Referencing Hierarchies per domain (E10, E11, E12)
        domain_rel_groups: List[Tuple[Optional[str], List[Any]]] = (
            [(dom.domain, list(dom.relationships or [])) for dom in sorted(domain_list, key=lambda d: d.domain.casefold())]
            if domain_list
            else ([] if allowed_cf else [(None, list(ontology.relationships or []))])
        )

        for dom_name, dom_rels in domain_rel_groups:
            graph: Dict[str, List[str]] = {}
            self_loops: List[str] = []
            seen_self: Set[str] = set()
            for rel in dom_rels:
                # Inactive relationships are already deactivated in BI/semantic models to prevent cycles
                if getattr(rel, "is_active", True) is False:
                    continue
                fc = rel.from_concept
                tc = rel.to_concept
                if fc == tc:
                    if fc not in seen_self:
                        seen_self.add(fc)
                        self_loops.append(fc)
                    continue
                adj = graph.setdefault(fc, [])
                if tc not in adj:
                    adj.append(tc)

            for sl in sorted(self_loops):
                issues.append(
                    LintIssue(
                        rule_id="RULE_CIRCULAR_JOIN",
                        severity="INFO",
                        object_type="RELATIONSHIP",
                        object_name=sl,
                        domain=dom_name,
                        message=f"Self-referencing hierarchy relationship detected on concept '{sl}'.",
                        remediation="Verify whether parent-child hierarchy self-join is intentional.",
                    )
                )

            # Report all distinct directed multi-node active cycles within this domain
            visited: Set[str] = set()
            reported_cycles: Set[Tuple[str, ...]] = set()
            path: List[str] = []
            on_stack: Set[str] = set()

            def _dfs(node: str) -> None:
                visited.add(node)
                on_stack.add(node)
                path.append(node)
                for nb in graph.get(node, []):
                    if nb in on_stack:
                        idx = path.index(nb)
                        cyc_nodes = path[idx:]
                        canon = tuple(sorted(cyc_nodes))
                        if canon not in reported_cycles:
                            reported_cycles.add(canon)
                            cycle_str = " -> ".join(cyc_nodes + [nb])
                            issues.append(
                                LintIssue(
                                    rule_id="RULE_CIRCULAR_JOIN",
                                    severity="ERROR",
                                    object_type="RELATIONSHIP",
                                    object_name=cyc_nodes[0],
                                    domain=dom_name,
                                    message=f"Circular relationship cycle detected: {cycle_str}.",
                                    remediation="Break the circular dependency in the relationship graph.",
                                )
                            )
                    elif nb not in visited:
                        _dfs(nb)
                path.pop()
                on_stack.remove(node)

            for node in sorted(graph.keys()):
                if node not in visited:
                    _dfs(node)

            if not reported_cycles:
                passed_checks.append(
                    LintIssue(
                        rule_id="RULE_CIRCULAR_JOIN",
                        severity="PASS",
                        object_type="RELATIONSHIP",
                        object_name=dom_name or "MODEL",
                        domain=dom_name,
                        message=f"No circular join cycles detected across {len(dom_rels)} relationship(s).",
                        remediation="",
                    )
                )

        metrics_checked = len(all_metrics)
        concepts_checked = len(all_concepts)
        error_count = sum(1 for i in issues if i.severity == "ERROR")
        warning_count = sum(1 for i in issues if i.severity == "WARNING")
        info_count = sum(1 for i in issues if i.severity == "INFO")
        passed_count = len(passed_checks)
        total_checks = len(issues) + passed_count

        # Size-invariant model health score: average per-rule pass rate using underlying object counts
        rule_stats: Dict[str, Dict[str, int]] = {}
        for p_item in passed_checks:
            st = rule_stats.setdefault(p_item.rule_code, {"passed": 0, "failed": 0})
            st["passed"] += 1
        for i_item in issues:
            st = rule_stats.setdefault(i_item.rule_code, {"passed": 0, "failed": 0})
            st["failed"] += len(i_item.affected_objects) if i_item.affected_objects else 1

        rule_breakdown: List[Dict[str, Any]] = []
        rule_healths: List[float] = []
        for r_code, st in sorted(rule_stats.items()):
            tot = st["passed"] + st["failed"]
            pass_rate = (st["passed"] / tot) if tot > 0 else 1.0
            # Exclude only rules explicitly marked as 'enrichment' when no object has configured them
            is_enrichment = r_code in ENRICHMENT_RULE_CODES
            is_info_rule = r_code in INFO_RULE_CODES
            excluded = (is_enrichment and st["passed"] == 0 and st["failed"] > 0) or is_info_rule
            if not excluded:
                rule_healths.append(pass_rate)
            granularity = "model" if r_code in {"QL-001", "QL-005"} else ("per_attribute" if r_code == "QL-012" else "per_object")
            if is_info_rule:
                rule_breakdown.append({
                    "rule_code": r_code,
                    "category": "info",
                    "granularity": granularity,
                    "objects_inspected": tot,
                    "unique_objects": st["passed"],
                    "objects_with_collisions": st["failed"],
                    "included_in_score": False,
                    "exclusion_reason": "Informational rule (does not penalize health score)",
                })
            else:
                rule_breakdown.append({
                    "rule_code": r_code,
                    "category": "enrichment" if is_enrichment else "defect",
                    "granularity": granularity,
                    "passed_objects": st["passed"],
                    "failed_objects": st["failed"],
                    "total_objects": tot,
                    "fail_share_pct": round((st["failed"] / tot) * 100.0, 1) if tot > 0 else 0.0,
                    "pass_rate_pct": round(pass_rate * 100.0, 1),
                    "included_in_score": not excluded,
                    "exclusion_reason": "Optional enrichment rule with 0 configured objects" if excluded else None,
                })

        lint_score = round((sum(rule_healths) / len(rule_healths)) * 100.0, 1) if rule_healths else 100.0

        if error_count > 0:
            status = "ERRORS FOUND"
        elif warning_count > 0:
            status = "WARNINGS FOUND"
        else:
            status = "ALL CHECKS PASSED"

        passed = error_count == 0 and (metrics_checked > 0 or concepts_checked > 0)

        summary = (
            f"CI/CD Governance Gate: {'PASSED' if passed else 'FAILED'} · "
            f"{error_count} Errors, {warning_count} Warnings across {metrics_checked} metrics."
        )

        return LintReport(
            passed=passed,
            total_checks=total_checks,
            passed_count=passed_count,
            warning_count=warning_count,
            error_count=error_count,
            info_count=info_count,
            total_issues=len(issues),
            lint_score=lint_score,
            status=status,
            scope="project" if allowed_cf else "federated",
            scoped_domains=[d.domain for d in domain_list],
            issues=issues,
            passed_checks=passed_checks,
            rule_breakdown=rule_breakdown,
            summary=summary,
            metrics_checked=metrics_checked,
            concepts_checked=concepts_checked,
            generated_metrics_excluded=len(generated_metrics),
        )
