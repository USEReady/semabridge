"""Natural Language to Governed Semantic Query & SQL Engine.

Compiles plain English questions deterministically against a per-project
NLP lexicon built from ontology metadata, sqlglot-parsed metric filter
predicates, and deployed semantic view artifacts (dimensions & sample values).

Operates completely locally with zero warehouse credit consumption.
"""

from __future__ import annotations

import difflib
import logging
import re
from typing import Any, Dict, List, Literal, Optional, Set, Tuple
from pydantic import BaseModel, Field, model_validator

from semabridge.ai.nlp_lexicon import (
    _NUMERIC_TYPES,
    _TIME_SHIFT_TAGS,
    LexiconDimensionEntry,
    LexiconMetricEntry,
    ParsedMeasurePhrase,
    ParsedQuestion,
    ProjectLexicon,
    content_lemmas,
    lemmatize_phrase_tokens,
    lemmatize_token,
    parse_question,
    split_identifier_text,
    wordnet_related_lemmas,
)
from semabridge.ai.semantic_search import SemanticSearchIndex
from semabridge.utils.null_sentinel import is_null_cast_sql
from semabridge.ontology.models import (
    DomainAttribute,
    DomainConcept,
    DomainMetric,
    FederatedEnterpriseOntology,
    infer_aggregation_from_sql,
)

logger = logging.getLogger("semabridge.ai.nl_query_engine")

_DAX_INVALID_RE = re.compile(
    r"\b(CALCULATE|CALCULATETABLE|COUNTROWS|DIVIDE|SUMX|AVERAGEX|MINX|MAXX|"
    r"SELECTEDVALUE|ALLEXCEPT|ALLSELECTED|SAMEPERIODLASTYEAR|"
    r"DATESYTD|TOTALYTD|RELATED|USERELATIONSHIP|HASONEVALUE)\s*\("
    r"|\bVAR\s+\w+\s*=|\bRETURN\b|'[^']+'\[[^\]]+\]|#\s*Measures\b",
    re.I,
)


AskAIResponseStatus = Literal["success", "refusal", "validation_failure", "metadata_unavailable"]

ASK_AI_REASON_CODES = (
    "NO_DEPLOYED_VIEW",
    "VERIFIED_QUERY_WITHHELD",
    "UNANSWERABLE_METRIC",
    "FAN_OUT",
    "CURRENT_DATE_ANCHOR",
    "AMBIGUOUS_METRIC",
    "UNKNOWN_METRIC",
    "UNKNOWN_DIMENSION",
    "INCOMPLETE_ANSWER",
    "UNSUPPORTED_DIALECT",
    "AMBIGUOUS_SEMANTIC_VIEW",
    "VALIDATION_FAILED",
    "PLAN_CHECK_FAILED",
    "REFUSED",
    "METADATA_UNAVAILABLE",
    "CORTEX_UNAVAILABLE",
    "NO_PROJECT_DOMAINS",
    "ENGINE_NOT_INITIALIZED",
)

_METADATA_REASON_CODES = frozenset({
    "METADATA_UNAVAILABLE",
    "CORTEX_UNAVAILABLE",
    "NO_PROJECT_DOMAINS",
    "ENGINE_NOT_INITIALIZED",
})
_VALIDATION_REASON_CODES = frozenset({
    "VALIDATION_FAILED",
    "PLAN_CHECK_FAILED",
    "REFUSED",
})


class QueryResolutionPlan(BaseModel):
    """Execution plan generated from a natural language query covering all 4 response modes."""
    status: AskAIResponseStatus = "success"
    original_prompt: str
    detected_metrics: List[str] = Field(default_factory=list)
    detected_dimensions: List[str] = Field(default_factory=list)
    filters: List[str] = Field(default_factory=list)
    applied_policies: List[str] = Field(default_factory=list)
    derived_from_metrics: List[str] = Field(default_factory=list)
    resolved_tables: List[str] = Field(default_factory=list)
    join_clauses: List[str] = Field(default_factory=list)
    generated_sql: Optional[str] = None
    sql: Optional[str] = None
    confidence_score: float = 0.0
    explanation: str = ""
    warnings: List[str] = Field(default_factory=list)
    answerable: bool = True
    refused: bool = False
    reason_code: Optional[str] = None
    reason_text: Optional[str] = None
    engine: Optional[str] = "local"
    alternatives: List[Dict[str, Any]] = Field(default_factory=list)
    parsed_phrases: Dict[str, Any] = Field(default_factory=dict)
    # True when generated_sql reads physical tables directly (no deployed
    # semantic view): an offline draft, not a governed query.
    is_draft: bool = False
    # Which deployed semantic view / ontology domain answered (multi-model
    # projects have one view per model), and -- when the question matched
    # several views -- the views to choose from instead of a guess.
    answered_by_view: Optional[str] = None
    answered_by_domain: Optional[str] = None
    view: Optional[str] = None
    semantic_view: Optional[str] = None
    candidate_views: List[str] = Field(default_factory=list)
    query_path: Optional[str] = None
    is_certified: bool = False
    plan_checks_passed: bool = True
    assumptions: List[str] = Field(default_factory=list)
    guard_checks: List[Dict[str, Any]] = Field(default_factory=list)
    suggested_metrics: List[str] = Field(default_factory=list)
    verified_query_reused: bool = False
    verified_query_id: Optional[str] = None
    verified_query_name: Optional[str] = None
    verified_query_question: Optional[str] = None

    @model_validator(mode="after")
    def _normalize_mode_fields(self) -> "QueryResolutionPlan":
        rc_upper = (self.reason_code or "").strip().upper()
        if self.status == "success":
            if rc_upper in _METADATA_REASON_CODES:
                self.status = "metadata_unavailable"
            elif not self.plan_checks_passed or rc_upper in _VALIDATION_REASON_CODES:
                self.status = "validation_failure"
            elif self.refused or not self.answerable:
                self.status = "refusal"

        if self.status != "success":
            self.generated_sql = None
            self.sql = None
            self.answerable = False
            self.refused = True
            if self.status == "validation_failure":
                self.plan_checks_passed = False
                self.reason_code = self.reason_code or "VALIDATION_FAILED"
            elif self.status == "metadata_unavailable":
                self.reason_code = self.reason_code or "METADATA_UNAVAILABLE"
            else:
                self.reason_code = self.reason_code or "INCOMPLETE_ANSWER"
            self.reason_text = self.reason_text or self.explanation or "Query could not be resolved."
        else:
            if self.generated_sql == "":
                self.generated_sql = None
            self.reason_code = None
            self.reason_text = None
        return self


class NLQueryEngine:
    """Interprets natural language questions via generic lexicon & phrase resolution."""

    def __init__(self, search_index: SemanticSearchIndex, ontology: FederatedEnterpriseOntology):
        self.search_index = search_index
        self.ontology = ontology

    @staticmethod
    def _is_numeric_attr(attr: DomainAttribute) -> bool:
        base = (attr.data_type or "").split("(")[0].strip().upper()
        return base in _NUMERIC_TYPES

    @staticmethod
    def _q_ident(ident: str) -> str:
        s = str(ident or "").strip()
        return f'"{s}"' if re.search(r"[^A-Za-z0-9_]", s) else s

    @staticmethod
    def _to_logical_id(raw: str) -> str:
        from semabridge.utils.identifiers import IdentifierSanitizer
        return IdentifierSanitizer().to_alias(str(raw or "").strip() or "COL")

    @staticmethod
    def _to_dimension_name(raw: str) -> str:
        """A dimension's name in the semantic view (emitter's semantic-name rules)."""
        from semabridge.utils.identifiers import IdentifierSanitizer
        return IdentifierSanitizer().sanitize_semantic_alias(str(raw or "").strip() or "COL")

    @classmethod
    def _sv_dim_ref(cls, concept: Any, attr: Any, lexicon: ProjectLexicon) -> str:
        """``TABLE_ALIAS.DIM_NAME`` of a dimension inside a deployed semantic view.

        Uses the alias recorded from the deployed view when known (the emitter
        may have de-duplicated it). Otherwise falls back to the same naming
        the semantic emitter applies to a dimension
        (``IdentifierSanitizer.sanitize_semantic_alias``: only warehouse
        reserved words get ``COL_``, so ``Date`` -> ``DATE``).
        """
        c_cf = str(getattr(concept, "name", "") or "").casefold()
        a_cf = str(getattr(attr, "name", "") or "").casefold()
        for de in lexicon.dimensions:
            if de.sv_dim_alias and de.concept.name.casefold() == c_cf and de.attribute.name.casefold() == a_cf:
                return f"{cls._q_ident(de.sv_dim_alias[0])}.{cls._q_ident(de.sv_dim_alias[1])}"
        from semabridge.utils.identifiers import is_legacy_auto_column_name

        tbl = getattr(concept, "logical_name", None) or cls._to_logical_id(concept.name)
        col = getattr(attr, "logical_name", None)
        if col and is_legacy_auto_column_name(attr.name, col):
            # A stored COL_DATE for 'Date' is the old automatic name; the
            # view names the dimension DATE now (semantic rule).
            col = None
        col = col or cls._to_dimension_name(attr.name)
        return f"{cls._q_ident(tbl)}.{cls._q_ident(col)}"

    @staticmethod
    def _unapplied_time_intent_warnings(
        parsed: ParsedQuestion,
        lexicon: ProjectLexicon,
        detected_metrics: List[DomainMetric],
        dim_to_pair: Dict[str, Tuple[DomainConcept, DomainAttribute]],
    ) -> List[str]:
        """Warn for each time/trend/growth phrase the generated query does not apply.

        A phrase counts as applied only when a selected metric itself expresses
        it (its name/label or time-intelligence tag, e.g. a "Revenue Growth" or
        "Sales YTD" metric) or, for "trend"/"over time", when the query groups
        by a date dimension. Relative periods ("last quarter", "this year") are
        never turned into filters here, so they are reported, not dropped.
        """
        if not parsed.time_intent_phrases:
            return []
        by_name = {me.metric.name: me for me in lexicon.metrics}
        m_lemmas: Set[str] = set()
        m_tags: Set[str] = set()
        for m in detected_metrics:
            me = by_name.get(m.name)
            if me:
                m_lemmas |= me.name_label_lemmas
                m_tags |= me.time_shift_tags
            else:
                m_lemmas |= set(content_lemmas(f"{m.name} {m.label or ''}"))
        groups_by_date = any(
            (a.data_type or "").split("(")[0].strip().upper() in {"DATE", "DATETIME", "TIMESTAMP", "TIMESTAMP_NTZ", "TIMESTAMP_LTZ", "TIMESTAMP_TZ"}
            for _, a in dim_to_pair.values()
        )
        names = ", ".join(f"'{m.label or m.name}'" for m in detected_metrics)
        out: List[str] = []
        for phrase in parsed.time_intent_phrases:
            p_cf = phrase.casefold()
            if re.match(r"^(?:trends?|trending|over time)", p_cf):
                if groups_by_date:
                    continue
                out.append(
                    f"'{phrase}' was not applied: no date dimension is grouped, so {names} is a single total. "
                    "Ask e.g. '... by <date column>' to see it over time."
                )
                continue
            p_lemmas = set(content_lemmas(phrase))
            if p_lemmas and (p_lemmas <= (m_lemmas | m_tags)):
                continue
            if re.match(r"^(?:last|previous|prior|past|this|current|next)\s", p_cf):
                out.append(
                    f"'{phrase}' was not applied: relative periods are not turned into filters, so {names} "
                    "covers all periods. Ask with an explicit year/quarter (e.g. 'in 2024 Q3') instead."
                )
            else:
                out.append(
                    f"'{phrase}' was not applied: no selected metric computes it, so {names} "
                    "is shown as a plain total."
                )
        return out

    @staticmethod
    def _stem_words(text: str) -> Set[str]:
        """Lemmatize alphanumeric tokens via NLTK WordNet."""
        return {lemmatize_token(w) for w in re.findall(r"[a-z0-9]+", split_identifier_text(text).casefold()) if w}

    @staticmethod
    def _effective_aggregation(m: DomainMetric) -> str:
        """Aggregation actually computed by the metric.

        The compiled SQL wins when it is a single aggregate call (it is what
        executes; legacy ontologies may carry a stale default of SUM on a
        COUNT metric). Otherwise the declared aggregation, else NONE.
        """
        from_sql = infer_aggregation_from_sql(getattr(m, "sql_expression", None))
        if from_sql != "NONE":
            return from_sql
        return (getattr(m, "aggregation_type", None) or "NONE").strip().upper() or "NONE"

    @staticmethod
    def _is_sql_count_metric(m: DomainMetric) -> bool:
        """Return True when the metric's own aggregation or SQL defines a count."""
        kind = getattr(m, "kind", None)
        shape = getattr(m, "shape", None)
        if kind in ("period", "growth", "ratio") or shape in ("ratio", "percent"):
            return False
        agg = NLQueryEngine._effective_aggregation(m)
        sx = (m.sql_expression or "").strip()
        dax = (getattr(m, "dax_expression", None) or "").strip()
        # If the metric formula divides by another expression, it's a ratio or rate, not a plain count
        if (sx and "/" in sx) or (dax and ("/" in dax or "DIVIDE" in dax.upper())):
            return False
        if agg in {"COUNT", "COUNT_DISTINCT", "DISTINCTCOUNT", "DISTINCT_COUNT"}:
            return True
        if sx and re.search(r"\b(?:COUNT|COUNT_IF|APPROX_COUNT_DISTINCT|DISTINCTCOUNT|COUNTROWS|COUNTA|COUNTX)\s*\(", sx, re.I):
            return True
        is_non_add = bool(getattr(m, "non_additive_by", None) or agg in ("NON_ADDITIVE", "NONADDITIVE", "SNAPSHOT"))
        if is_non_add and dax and re.search(r"\b(?:COUNT|COUNTA|COUNTX|DISTINCTCOUNT|COUNTROWS)\s*\(", dax, re.I):
            return True
        return False

    @classmethod
    def _metric_invalid_reason(
        cls,
        m: DomainMetric,
        deploy_error: Optional[str] = None,
        using_semantic_view: bool = False,
        metrics_by_key: Optional[Dict[str, DomainMetric]] = None,
        physical_attr_keys: Optional[Set[str]] = None,
    ) -> Optional[str]:
        """Return a deploy/translation/path reason if metric lacks valid executable SQL."""
        if getattr(m, "deploy_reason", None):
            return m.deploy_reason
        sx = (m.sql_expression or "").strip()
        if not sx:
            return deploy_error or "no compiled SQL expression in the ontology"
        if re.match(r"^(?:CAST\s*\(\s*NULL\b|NULL\b)", sx, re.I):
            return deploy_error or "compiled as a NULL placeholder during deployment"
        if _DAX_INVALID_RE.search(sx):
            return deploy_error or "expression contains untranslated DAX or unresolved placeholders"

        if not using_semantic_view:
            agg = (getattr(m, "aggregation_type", None) or "").strip().upper()
            expanded_sx = cls._expand_metric_expression(m, metrics_by_key) if metrics_by_key else sx
            if agg in {"NON_ADDITIVE", "NONADDITIVE", "SNAPSHOT"} or re.search(
                r"\b(?:NON\s+ADDITIVE|PARTITION\s+BY\s+EXCLUDING)\b", expanded_sx, re.I
            ):
                return "non-additive/snapshot metrics can only be queried through a deployed SEMANTIC_VIEW"
            if re.search(r"\bOVER\s*\(", expanded_sx, re.I):
                return "window metrics can only be queried through a deployed SEMANTIC_VIEW"
            if re.search(r"\[[^\]]+\]", expanded_sx):
                return "expression contains unexpanded [Metric] references that cannot run on raw tables"
            attr_keys = physical_attr_keys or set()
            m_keys = metrics_by_key or {}
            for q_tbl, u_tbl, q_col, u_col in re.findall(
                r'(?:"([^"]+)"|([A-Za-z_][A-Za-z0-9_]*))\s*\.\s*(?:"([^"]+)"|([A-Za-z_][A-Za-z0-9_]*))',
                expanded_sx,
            ):
                col_ref = (q_col or u_col or "").strip()
                if not col_ref:
                    continue
                col_cf = col_ref.casefold()
                col_id_cf = cls._to_logical_id(col_ref).casefold()
                if col_cf not in attr_keys and col_id_cf not in attr_keys:
                    if col_cf in m_keys or col_id_cf in m_keys:
                        tbl_ref = (q_tbl or u_tbl or "").strip()
                        return (
                            f"expression references semantic metric '{tbl_ref}.{col_ref}', "
                            "which is only executable via a deployed SEMANTIC_VIEW"
                        )
        return None

    @staticmethod
    def _is_window_metric(
        sql_expr: Optional[str],
        desc: Optional[str] = None,
        name: Optional[str] = None,
    ) -> Tuple[bool, List[str]]:
        """Detect if metric is a window metric and extract required dimensions from PARTITION BY EXCLUDING."""
        expr = str(sql_expr or "")
        pm = re.search(r"PARTITION\s+BY\s+EXCLUDING\s*\(([^)]+)\)", expr, re.I)
        if pm:
            dims = [d.strip().replace('"', '') for d in pm.group(1).split(",") if d.strip()]
            return True, dims
        pm_single = re.search(r"PARTITION\s+BY\s+EXCLUDING\s+([A-Za-z0-9_.\"]+)", expr, re.I)
        if pm_single:
            return True, [pm_single.group(1).strip().replace('"', '')]
        if re.search(r"\bOVER\s*\(", expr, re.I) or re.search(r"\b(LAG|LEAD)\s*\(", expr, re.I):
            return True, []
        return False, []

    @staticmethod
    def _get_semi_additive_dimension(m: DomainMetric, concepts: Optional[List[DomainConcept]] = None) -> Optional[str]:
        """Extract non-additive dimension from NON ADDITIVE BY or metadata."""
        expr = str(m.sql_expression or "")
        pm = re.search(r"NON\s+ADDITIVE\s+BY\s*\(\s*(?:([A-Za-z0-9_]+)\.)?([A-Za-z0-9_]+)", expr, re.I)
        if pm:
            return pm.group(2)
        if getattr(m, "non_additive_by", None):
            return str(m.non_additive_by).split(".")[-1].strip()
        agg = (getattr(m, "aggregation_type", "") or "").upper()
        if agg in ("NON_ADDITIVE", "NONADDITIVE", "SNAPSHOT"):
            if concepts:
                concept_list = list(concepts.values()) if isinstance(concepts, dict) else list(concepts)
                c_matches = [
                    c for c in concept_list
                    if isinstance(c, DomainConcept) and c.name == m.concept
                ]
                target_concepts = c_matches or [c for c in concept_list if isinstance(c, DomainConcept)]
                for c in target_concepts:
                    for a in (c.attributes or []):
                        dt = str(getattr(a, "data_type", "") or "").upper()
                        if dt in ("DATE", "DATETIME", "TIMESTAMP", "TIMESTAMP_NTZ", "TIMESTAMP_LTZ", "TIMESTAMP_TZ"):
                            return a.name
                return None
            return None
        return None

    @staticmethod
    def _is_unanswerable_or_null(m: DomainMetric) -> Tuple[bool, Optional[str]]:
        """Check if metric is deployed as a NULL placeholder or marked unanswerable/hidden."""
        expr = (m.sql_expression or "").strip()
        if not expr:
            return True, "no compiled SQL expression in the ontology"
        if is_null_cast_sql(expr) or re.match(r"^(?:CAST\s*\(\s*NULL\b|NULL\b)", expr, re.I):
            return True, "compiled as a NULL placeholder during deployment"
        if getattr(m, "is_unanswerable", False):
            return True, getattr(m, "deploy_reason", None) or "marked unanswerable"
        if getattr(m, "is_hidden", False):
            return True, getattr(m, "deploy_reason", None) or "marked hidden in semantic model"
        return False, None

    @staticmethod
    def _detect_fan_out_path(
        m_concept: str,
        d_concept: str,
        relationships: List[Any],
    ) -> Tuple[bool, Optional[str]]:
        """Check if join path from metric concept to dimension concept goes many->one->many (fan-out / chasm trap)."""
        if not m_concept or not d_concept or m_concept.casefold() == d_concept.casefold():
            return False, None

        adj: Dict[str, List[Tuple[str, str]]] = {}
        for r in relationships or []:
            if getattr(r, "is_active", True) is False:
                continue
            c1 = (getattr(r, "from_concept", None) or getattr(r, "from_dataset", None) or "").strip()
            c2 = (getattr(r, "to_concept", None) or getattr(r, "to_dataset", None) or "").strip()
            if not c1 or not c2:
                continue
            c1_cf = c1.casefold()
            c2_cf = c2.casefold()
            raw_card = getattr(r, "cardinality", None)
            val = getattr(raw_card, "value", str(raw_card or ""))
            card = str(val or "N:1").upper().replace(" ", "").replace("-", "_").replace("CARDINALITYTYPE.", "")

            if card in ("N:1", "MANY_TO_ONE", "MANYTOONE"):
                c1_to_c2 = "MANY_TO_ONE"
                c2_to_c1 = "ONE_TO_MANY"
            elif card in ("1:N", "ONE_TO_MANY", "ONETOMANY"):
                c1_to_c2 = "ONE_TO_MANY"
                c2_to_c1 = "MANY_TO_ONE"
            elif card in ("N:N", "MANY_TO_MANY", "MANYTOMANY"):
                c1_to_c2 = "MANY_TO_MANY"
                c2_to_c1 = "MANY_TO_MANY"
            else:
                c1_to_c2 = "ONE_TO_ONE"
                c2_to_c1 = "ONE_TO_ONE"

            adj.setdefault(c1_cf, []).append((c2_cf, c1_to_c2))
            adj.setdefault(c2_cf, []).append((c1_cf, c2_to_c1))

        start = m_concept.casefold()
        target = d_concept.casefold()
        queue = [(start, [])]
        visited = {start}

        while queue:
            curr, path_steps = queue.pop(0)
            if curr == target:
                for step in path_steps:
                    if step == "MANY_TO_MANY":
                        return True, f"Join path from '{m_concept}' to '{d_concept}' contains a many-to-many relationship (fan-out)."
                    if step == "ONE_TO_MANY":
                        return True, f"Join path from '{m_concept}' to '{d_concept}' contains a one-to-many relationship (fan-out / chasm trap); metric would multiply."
                return False, None

            for nxt, step_type in adj.get(curr, []):
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append((nxt, path_steps + [step_type]))

        return False, None

    @staticmethod
    def _reaches_via_many_to_one(
        start_concept: str,
        target_concept: str,
        relationships: List[Any],
    ) -> bool:
        """Check if start_concept reaches target_concept through many-to-one or one-to-one relationships only."""
        if not start_concept or not target_concept:
            return False
        if start_concept.casefold() == target_concept.casefold():
            return True

        adj: Dict[str, List[Tuple[str, str]]] = {}
        for r in relationships or []:
            if getattr(r, "is_active", True) is False:
                continue
            c1 = (getattr(r, "from_concept", None) or getattr(r, "from_dataset", None) or "").strip()
            c2 = (getattr(r, "to_concept", None) or getattr(r, "to_dataset", None) or "").strip()
            if not c1 or not c2:
                continue
            c1_cf = c1.casefold()
            c2_cf = c2.casefold()
            raw_card = getattr(r, "cardinality", None)
            val = getattr(raw_card, "value", str(raw_card or ""))
            card = str(val or "N:1").upper().replace(" ", "").replace("-", "_").replace("CARDINALITYTYPE.", "")

            if card in ("N:1", "MANY_TO_ONE", "MANYTOONE"):
                c1_to_c2 = "MANY_TO_ONE"
                c2_to_c1 = "ONE_TO_MANY"
            elif card in ("1:N", "ONE_TO_MANY", "ONETOMANY"):
                c1_to_c2 = "ONE_TO_MANY"
                c2_to_c1 = "MANY_TO_ONE"
            elif card in ("N:N", "MANY_TO_MANY", "MANYTOMANY"):
                c1_to_c2 = "MANY_TO_MANY"
                c2_to_c1 = "MANY_TO_MANY"
            else:
                c1_to_c2 = "ONE_TO_ONE"
                c2_to_c1 = "ONE_TO_ONE"

            if c1_to_c2 in ("MANY_TO_ONE", "ONE_TO_ONE"):
                adj.setdefault(c1_cf, []).append((c2_cf, c1_to_c2))
            if c2_to_c1 in ("MANY_TO_ONE", "ONE_TO_ONE"):
                adj.setdefault(c2_cf, []).append((c1_cf, c2_to_c1))

        queue = [start_concept.casefold()]
        visited = {start_concept.casefold()}
        target = target_concept.casefold()

        while queue:
            curr = queue.pop(0)
            if curr == target:
                return True
            for nxt, _ in adj.get(curr, []):
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)

        return False

    def _find_alternatives(
        self,
        dim_names: List[str],
        dim_to_pair: Dict[str, Any],
        refused_metrics: List[Any],
        extra_dim_concepts: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Metadata-driven alternatives: for requested dimensions, find up to 3 metrics
        whose table reaches every requested dimension through many-to-one relationships only.
        """
        target_dim_concepts: List[Tuple[str, str]] = []
        for d_name in dim_names:
            c_obj, a_obj = dim_to_pair.get(d_name, (None, None))
            c_name = getattr(c_obj, "name", None) if c_obj else None
            if not c_name and "." in d_name:
                c_name = d_name.split(".")[0]
            if c_name:
                target_dim_concepts.append((d_name, c_name))

        for extra_c in extra_dim_concepts or []:
            if extra_c and extra_c.casefold() not in [c.casefold() for _, c in target_dim_concepts]:
                target_dim_concepts.append((extra_c, extra_c))

        if not target_dim_concepts:
            return []

        refused_metric_names = {getattr(m, "name", "").casefold() for m in refused_metrics}
        alternatives: List[Dict[str, Any]] = []
        seen_questions: Set[str] = set()

        ontology_metrics = getattr(self.ontology, "metrics", []) or []
        if isinstance(ontology_metrics, dict):
            ontology_metrics = list(ontology_metrics.values())
        relationships = getattr(self.ontology, "relationships", []) or []
        if isinstance(relationships, dict):
            relationships = list(relationships.values())

        display_dims = [d.split(".")[-1] for d in dim_names]
        for extra_c in extra_dim_concepts or []:
            c_tail = extra_c.split(".")[-1]
            if c_tail.casefold() not in [d.casefold() for d in display_dims]:
                display_dims.append(c_tail)

        for cand in ontology_metrics:
            cand_name = getattr(cand, "name", "")
            if not cand_name or cand_name.casefold() in refused_metric_names:
                continue

            is_unans, _ = self._is_unanswerable_or_null(cand)
            if is_unans:
                continue

            cand_concept = getattr(cand, "concept", None)
            if not cand_concept:
                continue

            can_reach_all = True
            for _, d_c in target_dim_concepts:
                if not self._reaches_via_many_to_one(cand_concept, d_c, relationships):
                    can_reach_all = False
                    break

            if can_reach_all:
                cand_label = getattr(cand, "label", None) or cand_name
                dim_str = " and ".join(display_dims) if len(display_dims) <= 2 else ", ".join(display_dims)
                q_text = f"{cand_label} by {dim_str}"
                if q_text.casefold() not in seen_questions:
                    seen_questions.add(q_text.casefold())
                    alternatives.append({
                        "question": q_text,
                        "metrics": [cand_label],
                        "dimensions": list(display_dims),
                    })
                    if len(alternatives) >= 3:
                        break

        return alternatives

    # ------------------------------------------------------------------
    # Generic Phrase Scoring Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _score_measure_phrase(
        phrase: ParsedMeasurePhrase,
        lexicon: ProjectLexicon,
        parsed: ParsedQuestion,
        all_concept_lemmas: Set[str],
    ) -> Tuple[List[Tuple[float, float, LexiconMetricEntry]], str]:
        """Score every metric in the project lexicon against one parsed measure phrase."""
        raw_explicit = list(dict.fromkeys(phrase.content_lemmas))

        # When a temporal year/quarter filter is present, strip verb/noun tokens that name a DATE/TIMESTAMP
        # column (e.g. 'created' matching 'Case Created On') so they act as date anchors, not missing metrics.
        date_attr_lemmas: Set[str] = set()
        if parsed.year_filters or parsed.quarter_filters:
            for de in lexicon.dimensions:
                if de.is_date:
                    date_attr_lemmas.update(de.lemmas - de.concept_lemmas)

        explicit_toks = [t for t in raw_explicit if t not in date_attr_lemmas] or raw_explicit
        # "number of <X>" is count syntax (like "count of"/"how many"), not a
        # content word that a metric must spell. Drop it so the noun after it is
        # matched; the phrase still sets COUNT intent and exact-label matching
        # still uses the raw text (a metric literally called "Number of X").
        if parsed.aggregation_intent in ("COUNT", "DISTINCT") and re.search(r"\bnumber\s+of\b", phrase.raw_text, re.I):
            explicit_toks = [t for t in explicit_toks if t != "number"] or explicit_toks
        combined_toks = list(dict.fromkeys(explicit_toks + phrase.inherited_subject_lemmas))
        if not combined_toks:
            return [], "not found"

        non_concept_toks = [t for t in explicit_toks if t not in all_concept_lemmas]
        phrase_set = set(combined_toks)
        total_w = sum(lexicon.weight(t) for t in combined_toks) or 1.0
        raw_cf = phrase.raw_text.strip().casefold()
        # Dynamically detect filter/status qualifier phrases from metric filter literals and dimension sample values
        qualifier_prefix = bool(re.search(r"\b(who|those|that|which|still|currently)\b", raw_cf))
        if qualifier_prefix:
            filter_words: Set[str] = set()
            for me in lexicon.metrics:
                for vals in me.filter_literals.values():
                    for v in vals:
                        filter_words.update(re.findall(r"[a-z0-9]+", str(v).casefold()))
            for val_k in lexicon.sample_value_index.keys():
                filter_words.update(re.findall(r"[a-z0-9]+", str(val_k).casefold()))
            for de in lexicon.dimensions:
                for sv in (getattr(de.attribute, "sample_values", None) or []):
                    filter_words.update(re.findall(r"[a-z0-9]+", str(sv).casefold()))

            phrase_words = set(re.findall(r"[a-z0-9]+", raw_cf))
            meaningful_words = [w for w in phrase_words if w not in {"who", "those", "that", "are", "is", "were", "was", "still", "currently"}]
            is_metric_name = any(raw_cf == me.metric.name.casefold() or raw_cf == (me.metric.label or "").casefold() for me in lexicon.metrics)
            if meaningful_words and all(w in filter_words for w in meaningful_words) and not is_metric_name:
                return [], "not found"
        by_lemmas = {tok for bp in parsed.by_phrases for tok in content_lemmas(bp)}

        deriv_cache: Dict[str, frozenset[str]] = {t: wordnet_related_lemmas(t) for t in combined_toks}

        scored: List[Tuple[float, float, LexiconMetricEntry]] = []
        for me in lexicon.metrics:
            matched_w = 0.0
            matched_tokens: Set[str] = set()
            matched_non_concept = False
            matched_name_or_filter = False
            matched_filter_literal = False

            filter_lemmas: Set[str] = set()
            for vals in me.filter_literals.values():
                for v in vals:
                    filter_lemmas.update(lemmatize_phrase_tokens(v, use_pos=False))

            # The metric's aggregated column / description may answer the question
            # only when the question states the same aggregation ("sum of amount"
            # -> a SUM over AMOUNT, never an AVG or COUNT over it).
            intent = parsed.aggregation_intent
            agg_ok = (not intent) or (
                me.aggregation == intent or (intent == "DISTINCT" and me.aggregation == "COUNT_DISTINCT")
            )
            for tok in combined_toks:
                w = lexicon.weight(tok)
                if tok in filter_lemmas and tok in me.qualifier_lemmas:
                    matched_w += w * 2.6
                    matched_tokens.add(tok)
                    matched_filter_literal = True
                    matched_name_or_filter = True
                    if tok in non_concept_toks:
                        matched_non_concept = True
                elif tok in me.qualifier_lemmas:
                    matched_w += w * 2.2
                    matched_tokens.add(tok)
                    matched_name_or_filter = True
                    if tok in non_concept_toks:
                        matched_non_concept = True
                elif tok in me.name_label_lemmas:
                    matched_w += w * 1.8
                    matched_tokens.add(tok)
                    matched_name_or_filter = True
                    if tok in non_concept_toks:
                        matched_non_concept = True
                elif tok in me.concept_lemmas:
                    if parsed.aggregation_intent == "COUNT" and me.is_count and not me.has_filter_clause:
                        matched_w += w * 2.2
                        matched_tokens.add(tok)
                        matched_name_or_filter = True
                        matched_non_concept = True
                    else:
                        matched_w += w * 0.85
                        matched_tokens.add(tok)
                elif agg_ok and (tok in me.measure_lemmas or tok in me.description_lemmas):
                    matched_w += w * (1.5 if tok in me.measure_lemmas else 1.0)
                    matched_tokens.add(tok)
                    matched_name_or_filter = True
                    if tok in non_concept_toks:
                        matched_non_concept = True
                else:
                    tok_fam = deriv_cache[tok]
                    if tok_fam & me.qualifier_lemmas:
                        matched_w += w * 1.6
                        matched_tokens.add(tok)
                        matched_name_or_filter = True
                        if tok in non_concept_toks:
                            matched_non_concept = True
                    elif tok_fam & me.name_label_lemmas:
                        matched_w += w * 1.3
                        matched_tokens.add(tok)
                        matched_name_or_filter = True
                        if tok in non_concept_toks:
                            matched_non_concept = True
                    elif any(
                        (len(tok) >= 3 and len(nl) >= 3 and (tok.startswith(nl) or nl.startswith(tok)))
                        for nl in me.name_label_lemmas
                    ):
                        matched_w += w * 1.5
                        matched_tokens.add(tok)
                        matched_name_or_filter = True
                        if tok in non_concept_toks:
                            matched_non_concept = True

            if matched_w <= 0.0:
                continue

            m_syns_cf = {s.casefold() for s in (getattr(me.metric, "synonyms", None) or [])}
            is_exact_phrase = bool(
                (raw_cf and raw_cf in {me.metric.name.casefold(), (me.metric.label or "").casefold()} | m_syns_cf)
                or (
                    len(explicit_toks) >= 1
                    and me.is_pct_or_ratio == parsed.asks_pct_ratio
                    and (
                        set(explicit_toks) == me.name_label_lemmas
                        or (bool(by_lemmas) and set(explicit_toks) | by_lemmas == me.name_label_lemmas)
                    )
                )
            )
            if non_concept_toks and not matched_non_concept and not is_exact_phrase:
                continue
            if not matched_name_or_filter and not is_exact_phrase:
                if not (parsed.aggregation_intent == "COUNT" and me.is_count and not me.has_filter_clause):
                    continue
                extra_specific = me.qualifier_lemmas - phrase_set - parsed.time_shift_tags
                if extra_specific:
                    continue

            coverage = len(matched_tokens) / max(len(combined_toks), 1)
            score = (matched_w / total_w) * (0.45 + 0.55 * coverage)

            q_shifts = parsed.time_shift_tags
            m_shifts = me.time_shift_tags
            if not is_exact_phrase:
                if m_shifts and not parsed.asks_time_intel:
                    score *= 0.25
                elif m_shifts and parsed.asks_time_intel:
                    if m_shifts & q_shifts:
                        score += 0.55
                    elif not q_shifts:
                        score += 0.20
                    else:
                        score *= 0.35

                if me.is_pct_or_ratio and not parsed.asks_pct_ratio and not (m_shifts & q_shifts):
                    score *= (0.15 if parsed.aggregation_intent == "COUNT" else 0.30)
                elif me.is_pct_or_ratio and parsed.asks_pct_ratio and not (m_shifts and not parsed.asks_time_intel):
                    score += 0.45

                if parsed.aggregation_intent == "COUNT":
                    if me.is_count:
                        score += 0.45
                    elif not parsed.asks_pct_ratio:
                        score *= 0.45
                elif parsed.aggregation_intent in ("AVG", "MIN", "MAX"):
                    agg_tok = parsed.aggregation_intent.lower()
                    if agg_tok in me.name_label_lemmas or NLQueryEngine._effective_aggregation(me.metric) == parsed.aggregation_intent:
                        score += 0.35

                extra_quals = me.qualifier_lemmas - phrase_set - q_shifts - by_lemmas
                if extra_quals:
                    score *= max(0.35, 1.0 - 0.12 * min(len(extra_quals), 4))
                qual_and_desc_lemmas = me.qualifier_lemmas | me.description_lemmas
                matched_qual = bool(
                    non_concept_toks
                    and any(
                        (
                            nct in qual_and_desc_lemmas
                            or any((len(ql) >= 3 and len(nct) >= 3 and (nct.startswith(ql) or ql.startswith(nct))) for ql in qual_and_desc_lemmas)
                        )
                        for nct in non_concept_toks
                    )
                )
                if me.has_filter_clause and not matched_filter_literal and not matched_qual:
                    score *= 0.45

            if matched_filter_literal:
                score += 0.25

            # Tie-break metric variants whose own qualifier names the requested BY dimension (e.g. 'Cases % by Subject')
            if by_lemmas and (by_lemmas & me.name_label_lemmas):
                score += 0.35

            # Exact metric name/label/synonym matches always outrank partial matches
            if is_exact_phrase:
                score += 2.5

            scored.append((round(score, 4), round(coverage, 4), me))

        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        if not scored or scored[0][0] < 0.40:
            return [], "not found"

        if scored[0][1] >= 0.99 and len(combined_toks) >= 2:
            scored = [item for item in scored if item[1] >= 0.99 or item[0] >= scored[0][0] - 0.05]

        top_score = scored[0][0]
        top_exact = raw_cf and raw_cf in {scored[0][2].metric.name.casefold(), (scored[0][2].metric.label or "").casefold()}
        ambig_window = 0.04 if top_exact else 0.15
        if len(scored) > 1 and (top_score - scored[1][0]) <= ambig_window and abs(scored[0][1] - scored[1][1]) < 0.01:
            return scored, "ambiguous"
        return scored, "resolved"

    @staticmethod
    def _resolve_by_phrase(
        raw_by: str,
        lexicon: ProjectLexicon,
    ) -> Tuple[Optional[LexiconDimensionEntry], List[LexiconDimensionEntry], str]:
        """Resolve one BY-clause dimension request strictly to a non-numeric semantic-view dimension."""
        sbt = raw_by.strip()
        sbt_cf = sbt.casefold()
        sbt_nospace = re.sub(r"[^a-z0-9]+", "", sbt_cf)
        bt_lemmas = content_lemmas(sbt)
        bt_set = set(bt_lemmas)

        # Explicitly check numeric columns first so numeric attributes never group
        for _, col_name in lexicon.numeric_columns:
            col_cf = col_name.casefold()
            col_ns = re.sub(r"[^a-z0-9]+", "", col_cf)
            if sbt_cf == col_cf or (sbt_nospace and sbt_nospace == col_ns):
                return None, [], "numeric column cannot group"

        exact_hits: List[LexiconDimensionEntry] = []
        scored: List[Tuple[float, LexiconDimensionEntry]] = []

        bt_initials = "".join(w[0] for w in re.findall(r"[a-z0-9]+", sbt_cf))

        for de in lexicon.dimensions:
            a_cf = de.attribute.name.casefold()
            a_ns = re.sub(r"[^a-z0-9]+", "", a_cf)
            c_cf = de.concept.name.casefold()
            syns_cf = {s.casefold() for s in (de.attribute.synonyms or [])}
            attr_label = (getattr(de.attribute, "label", None) or "").casefold()
            concept_label = (getattr(de.concept, "label", None) or "").casefold()

            if (
                sbt_cf == a_cf
                or sbt_nospace == a_ns
                or sbt_cf in syns_cf
                or sbt_cf == f"{c_cf} {a_cf}"
                or sbt_cf == f"{c_cf}.{a_cf}"
                or sbt_nospace == re.sub(r"[^a-z0-9]+", "", f"{c_cf}.{a_cf}")
                or (attr_label and (sbt_cf == attr_label or sbt_nospace == re.sub(r"[^a-z0-9]+", "", attr_label)))
                or (concept_label and (sbt_cf == concept_label or sbt_nospace == re.sub(r"[^a-z0-9]+", "", concept_label)))
                or (bt_initials and (bt_initials == a_cf or bt_initials == c_cf or bt_initials in syns_cf))
                or (len(sbt_cf.split()) == 1 and (sbt_cf.startswith(a_cf) or sbt_cf.startswith(c_cf)) and (len(a_cf) <= 4 or len(c_cf) <= 4))
            ):
                exact_hits.append(de)
                continue

            score = 0.0
            if bt_set:
                attr_overlap = bt_set & de.lemmas
                concept_overlap = bt_set & de.concept_lemmas
                if attr_overlap:
                    score += sum(lexicon.weight(t) * 2.0 for t in attr_overlap)
                    # Syntactic head bonus: right-most noun in English compound BY phrase matching attribute lemma
                    if len(bt_lemmas) >= 2 and bt_lemmas[-1] in attr_overlap:
                        score += lexicon.weight(bt_lemmas[-1]) * 1.5
                    if bt_set.issubset(de.lemmas | de.concept_lemmas):
                        score += 1.5
                    is_key_attr = bool(
                        getattr(de.attribute, "is_primary_key", False)
                        or getattr(de.attribute, "is_foreign_key", False)
                        or getattr(de.attribute, "is_key", False)
                    )
                    if is_key_attr and "key" not in bt_lemmas:
                        score *= 0.45
                    if concept_overlap:
                        score += 0.6 * len(concept_overlap)
                elif len(bt_lemmas) == 1 and bt_lemmas[0] in a_cf:
                    score += 0.8
            if score > 0.0:
                scored.append((round(score, 4), de))

        if len(exact_hits) == 1:
            return exact_hits[0], exact_hits, "resolved"
        if len(exact_hits) > 1:
            # If multiple attributes from the same concept matched via concept label, prefer exact attribute name, then descriptive/name attribute over ID/key
            def _exact_priority(e: LexiconDimensionEntry) -> int:
                attr_nm = e.attribute.name.casefold()
                attr_ns = re.sub(r"[^a-z0-9]+", "", attr_nm)
                is_exact_attr = (sbt_cf == attr_nm or sbt_nospace == attr_ns)
                is_k = bool(
                    getattr(e.attribute, "is_primary_key", False)
                    or getattr(e.attribute, "is_foreign_key", False)
                    or getattr(e.attribute, "is_key", False)
                    or getattr(e.attribute, "is_hidden", False)
                    or (attr_nm.endswith("id") and not sbt_nospace.endswith("id"))
                    or (attr_nm.endswith("_id") and not sbt_nospace.endswith("id"))
                )
                if is_exact_attr and not is_k:
                    return -2
                if is_exact_attr:
                    return -1
                if ("key" not in bt_lemmas) and is_k:
                    return 3
                if "name" in attr_nm or "label" in attr_nm or "desc" in attr_nm:
                    return 0
                return 1

            exact_hits.sort(key=_exact_priority)
            p0 = _exact_priority(exact_hits[0])
            p1 = _exact_priority(exact_hits[1])
            is_resolved = (p0 < p1)
            return exact_hits[0], exact_hits, "resolved" if is_resolved else "ambiguous"

        scored.sort(key=lambda x: x[0], reverse=True)
        if not scored or scored[0][0] < 0.75:
            return None, [], "not found"

        top_s = scored[0][0]
        tied = [d for s, d in scored if (top_s - s) <= 0.05]
        if len(tied) > 1:
            return tied[0], tied, "ambiguous"
        return scored[0][1], [scored[0][1]], "resolved"

    # ------------------------------------------------------------------
    # Main Entry Point
    # ------------------------------------------------------------------

    def resolve_query(
        self,
        prompt: str,
        dialect: Optional[str] = None,
        semantic_view: Optional[str] = None,
        allowed_domains: Optional[List[str]] = None,
        deployment_error: Optional[str] = None,
        offline_draft: Optional[bool] = None,
        project_id: Optional[str] = None,
    ) -> QueryResolutionPlan:
        """Parse natural language prompt against the auto-built project lexicon and compile SQL.

        ``offline_draft`` controls physical-table SQL when no deployed semantic
        view is known: ``True`` explicitly requests an offline draft, while
        ``False`` or ``None`` (omitted) refuses unless ``dialect`` is ``LOCAL``.
        Whenever physical-table SQL is produced it is labelled as a draft.
        """
        if not prompt or not prompt.strip():
            raise ValueError("Prompt cannot be empty.")

        clean_prompt = prompt.strip()

        # 1. Build initial project lexicon (scoped by allowed_domains & active semantic_view when known)
        lexicon = ProjectLexicon.build(
            ontology=self.ontology,
            allowed_domains=allowed_domains,
            semantic_view=semantic_view,
            is_count_fn=self._is_sql_count_metric,
        )
        parsed = parse_question(clean_prompt, lexicon=lexicon)

        all_concept_lemmas: Set[str] = set()
        for c in lexicon.scoped_concepts:
            all_concept_lemmas.update(content_lemmas(f"{c.name} {getattr(c, 'label', None) or ''} {' '.join(c.synonyms or [])}"))
        for me in lexicon.metrics:
            all_concept_lemmas.update(me.concept_lemmas)

        # 2. Resolve each measure phrase independently
        detected_metrics: List[DomainMetric] = []
        seen_metric_names: Set[str] = set()
        measure_trace: List[Dict[str, Any]] = []
        warnings: List[str] = []

        for m_phrase in parsed.measure_phrases:
            candidates, outcome = self._score_measure_phrase(
                phrase=m_phrase,
                lexicon=lexicon,
                parsed=parsed,
                all_concept_lemmas=all_concept_lemmas,
            )
            if outcome == "not found" or not candidates:
                measure_trace.append({"phrase": m_phrase.raw_text, "status": "not found", "selected": None})
                if len(parsed.measure_phrases) > 1 and m_phrase.content_lemmas:
                    warnings.append(f"Measure '{m_phrase.raw_text}' not found in domain.")
                continue

            if len(candidates) > 1:
                # If top candidate is a filtered metric but an unfiltered base metric is also present,
                # prefer the unfiltered base metric unless the user explicitly requested the filter qualifier
                top_cand = candidates[0]
                unfiltered = [c for c in candidates if not getattr(c[2], "has_filter_clause", False)]
                if getattr(top_cand[2], "has_filter_clause", False) and unfiltered:
                    score_diff = top_cand[0] - unfiltered[0][0]
                    if score_diff <= 0.35:
                        candidates.remove(unfiltered[0])
                        candidates.insert(0, unfiltered[0])

            if outcome == "ambiguous":
                seen_opt_names = set()
                opt_names = []
                for item in candidates[:4]:
                    if (candidates[0][0] - item[0]) <= 0.15:
                        d_name = str(getattr(item[2], "display_name", None) or getattr(item[2], "name", "")).strip()
                        if d_name and d_name.casefold() not in seen_opt_names:
                            seen_opt_names.add(d_name.casefold())
                            opt_names.append(d_name)
                base_cand = [c for c in candidates if not getattr(c[2], "has_filter_clause", False)]
                if len(opt_names) > 1 and len(base_cand) != 1:
                    clarification = f"Measure phrase '{m_phrase.raw_text}' is ambiguous between: {', '.join(opt_names)}. Which metric would you like to use?"
                    early_dims: List[str] = []
                    for bp in parsed.by_phrases:
                        chosen_de, _, _ = self._resolve_by_phrase(bp, lexicon)
                        if chosen_de and getattr(chosen_de, "attribute", None):
                            early_dims.append(chosen_de.attribute.name)
                    return QueryResolutionPlan(
                        original_prompt=prompt,
                        detected_metrics=[],
                        detected_dimensions=early_dims,
                        resolved_tables=[],
                        generated_sql="",
                        sql=None,
                        confidence_score=0.0,
                        answerable=False,
                        refused=True,
                        reason_code="AMBIGUOUS_METRIC",
                        reason_text=clarification,
                        engine="local",
                        explanation=clarification,
                        warnings=[clarification],
                        query_path="none",
                        guard_checks=[],
                    )
                measure_trace.append(
                    {"phrase": m_phrase.raw_text, "status": f"ambiguous ({', '.join(opt_names)})", "selected": opt_names[0]}
                )
                warnings.append(
                    f"Measure phrase '{m_phrase.raw_text}' is ambiguous ({', '.join(opt_names)}); selected '{opt_names[0]}'."
                )
            else:
                measure_trace.append(
                    {"phrase": m_phrase.raw_text, "status": "resolved", "selected": candidates[0][2].display_name}
                )

            chosen_m = candidates[0][2].metric
            other_names = [
                c[2].display_name
                for c in candidates[1:4]
                if (candidates[0][0] - c[0]) <= 0.25 and c[2].display_name != candidates[0][2].display_name
            ]
            if other_names:
                warnings.append(
                    f"Interpreted as '{candidates[0][2].display_name}'; also available: {', '.join(other_names)}"
                )
            if chosen_m.name not in seen_metric_names:
                seen_metric_names.add(chosen_m.name)
                detected_metrics.append(chosen_m)

        # 3. Determine primary domain and rebuild domain-scoped lexicon if multi-domain store lacked allowed_domains
        target_domain: Optional[str] = detected_metrics[0].domain if detected_metrics else None
        if target_domain and not allowed_domains:
            lexicon = ProjectLexicon.build(
                ontology=self.ontology,
                allowed_domains=[target_domain],
                target_domain=target_domain,
                semantic_view=semantic_view,
                is_count_fn=self._is_sql_count_metric,
            )

        target_dom_obj = next(
            (d for d in self.ontology.domains.values() if target_domain and d.domain.casefold() == target_domain.casefold()),
            None,
        )
        effective_deploy_error = deployment_error or (getattr(target_dom_obj, "deployment_error", None) if target_dom_obj else None)

        resolved_dialect = str(dialect or "").strip().upper()
        dom_pid = getattr(target_dom_obj, "source_project_id", None) if target_dom_obj else None
        if not dom_pid and allowed_domains:
            allowed_cf = {str(a).casefold() for a in allowed_domains if a}
            for d_obj in self.ontology.domains.values():
                if str(getattr(d_obj, "domain", "")).casefold() in allowed_cf and getattr(d_obj, "source_project_id", None):
                    dom_pid = d_obj.source_project_id
                    break

        if not resolved_dialect and dom_pid:
            try:
                from semabridge.ai.project_connection import _project_meta
                from semabridge.governance.drift.adapters.registry import resolve_project_platform
                resolved_dialect = str(resolve_project_platform(_project_meta(dom_pid)) or "").strip().upper()
            except Exception:
                resolved_dialect = ""

        if not resolved_dialect or resolved_dialect in ("NOT_SET", "UNKNOWN"):
            refusal_msg = "No target warehouse dialect specified or configured for this project."
            return QueryResolutionPlan(
                original_prompt=prompt,
                detected_metrics=[m.label or m.name for m in detected_metrics],
                detected_dimensions=[],
                resolved_tables=[],
                generated_sql="",
                sql=None,
                confidence_score=0.0,
                answerable=False,
                refused=True,
                reason_code="UNSUPPORTED_DIALECT",
                reason_text=refusal_msg,
                engine="local",
                explanation=refusal_msg,
                warnings=warnings + [refusal_msg],
                view=semantic_view,
                semantic_view=semantic_view,
                query_path="none",
                guard_checks=[],
            )
        dialect = resolved_dialect

        effective_semantic_view = semantic_view
        if not effective_semantic_view and dom_pid and dialect != "LOCAL":
            try:
                from semabridge.repository.model_repository import ModelRepository
                deps = ModelRepository().list_project_deployments(dom_pid, include_unmanaged=True)
                plat_deps = [
                    d for d in deps
                    if str(d.get("platform") or d.get("target_platform") or "").strip().upper() == dialect
                ]
                latest = next((d for d in plat_deps if d.get("is_latest")), plat_deps[0] if plat_deps else None)
                if latest and latest.get("semantic_view"):
                    effective_semantic_view = latest["semantic_view"]
            except Exception:
                pass
        if not effective_semantic_view:
            if detected_metrics:
                effective_semantic_view = getattr(detected_metrics[0], "semantic_view_name", None)
            if not effective_semantic_view and target_dom_obj:
                effective_semantic_view = getattr(target_dom_obj, "semantic_view_name", None)

        # Re-scope lexicon cleanly if semantic_view was discovered from domain metadata
        if effective_semantic_view and not semantic_view:
            lexicon = ProjectLexicon.build(
                ontology=self.ontology,
                allowed_domains=allowed_domains or ([target_domain] if target_domain else None),
                target_domain=target_domain,
                semantic_view=effective_semantic_view,
                is_count_fn=self._is_sql_count_metric,
            )

        domain_metrics_by_key: Dict[str, DomainMetric] = {}
        for me in lexicon.metrics:
            vm = me.metric
            for k_opt in filter(None, [vm.name, vm.label, getattr(vm, "logical_name", None)]):
                domain_metrics_by_key[k_opt.casefold()] = vm
                domain_metrics_by_key[self._to_logical_id(k_opt).casefold()] = vm

        physical_attr_keys: Set[str] = set()
        for c_chk in lexicon.scoped_concepts:
            for a_chk in c_chk.attributes:
                for a_opt in filter(None, [a_chk.name, getattr(a_chk, "logical_name", None)]):
                    physical_attr_keys.add(a_opt.casefold())
                    physical_attr_keys.add(self._to_logical_id(a_opt).casefold())
                for m_ref in getattr(a_chk, "maps_to", None) or []:
                    col_part = str(m_ref).split(".")[-1].strip()
                    if col_part:
                        physical_attr_keys.add(col_part.casefold())
                        physical_attr_keys.add(self._to_logical_id(col_part).casefold())

        # 4. Validate executable SQL for each detected metric
        matched_before_sql_check = list(detected_metrics)
        answerable_metrics: List[DomainMetric] = []
        has_unanswerable_metric = False
        for m in detected_metrics:
            m_sv = effective_semantic_view or getattr(m, "semantic_view_name", None)
            bad_reason = self._metric_invalid_reason(
                m,
                effective_deploy_error,
                using_semantic_view=bool(m_sv),
                metrics_by_key=domain_metrics_by_key,
                physical_attr_keys=physical_attr_keys,
            )
            if bad_reason:
                has_unanswerable_metric = True
                warnings.append(f"Metric '{m.label or m.name}' is not answerable: {bad_reason}.")
            else:
                answerable_metrics.append(m)
        detected_metrics = answerable_metrics

        # If no metric was found, compute close metric suggestions without hallucinating
        if not detected_metrics and not matched_before_sql_check:
            cand_labels = [me.display_name for me in lexicon.metrics]
            sugs = difflib.get_close_matches(clean_prompt, cand_labels, n=3, cutoff=0.25)
            if not sugs:
                broad_hits = self.search_index.search(
                    clean_prompt,
                    domain_filter=allowed_domains[0] if allowed_domains and len(allowed_domains) == 1 else None,
                    item_type_filter="METRIC",
                    limit=3,
                    min_score=0.05,
                )
                sugs = [h.name for h in broad_hits]
            sug_text = f" Did you mean: {', '.join(sugs)}?" if sugs else ""
            warnings.append(f"Metric not found matching '{clean_prompt}'.{sug_text}")

        # 5. Resolve BY dimensions strictly against semantic-view non-numeric dimensions
        dim_names: List[str] = []
        dim_to_pair: Dict[str, Tuple[DomainConcept, DomainAttribute]] = {}
        by_trace: List[Dict[str, Any]] = []
        all_dim_labels = [de.attribute.name for de in lexicon.dimensions]

        for bp in parsed.by_phrases:
            chosen_de, all_matches, outcome = self._resolve_by_phrase(bp, lexicon)
            if outcome == "numeric column cannot group":
                by_trace.append({"phrase": bp, "status": "not allowed (numeric column)", "selected": None})
                warnings.append(f"Column '{bp}' is numeric and cannot be used as a grouping dimension.")
                continue
            if outcome == "not found" or chosen_de is None:
                close_dims: List[str] = []
                # Check WordNet synonym/hypernym overlap across concepts & attributes (e.g. customer -> Accounts.Account Name)
                try:
                    from nltk.corpus import wordnet as _wn
                    bp_toks = content_lemmas(bp)
                    bp_syn_words: Set[str] = set(bp_toks)
                    for bt in bp_toks:
                        for syn in _wn.synsets(bt):
                            for lm in syn.lemmas():
                                bp_syn_words.add(lemmatize_token(lm.name()))
                            for hyp in syn.hypernyms():
                                for lm in hyp.lemmas():
                                    bp_syn_words.add(lemmatize_token(lm.name()))
                    for de in lexicon.dimensions:
                        if de.is_date:
                            continue
                        if (de.concept_lemmas & bp_syn_words) and ("name" in de.lemmas or len(de.lemmas) <= 2):
                            cand_d = f"{de.concept.name}.{de.attribute.name}"
                            if cand_d not in close_dims:
                                close_dims.append(cand_d)
                except Exception as ex:
                    logger.debug("Dimension concept lemma lookup failed: %s", ex)
                if not close_dims:
                    close_dims = difflib.get_close_matches(bp, all_dim_labels, n=2, cutoff=0.55)
                sug_part = f" Did you mean: {', '.join(close_dims[:2])}?" if close_dims else ""
                by_trace.append({"phrase": bp, "status": "not found", "selected": None})
                warnings.append(f"Dimension '{bp}' not found in domain.{sug_part}")
                if offline_draft is False:
                    clarification = f"Dimension '{bp}' not found in domain.{sug_part}"
                    return QueryResolutionPlan(
                        original_prompt=prompt,
                        detected_metrics=[],
                        detected_dimensions=[],
                        resolved_tables=[],
                        generated_sql="",
                        sql=None,
                        confidence_score=0.0,
                        answerable=False,
                        refused=True,
                        reason_code="UNKNOWN_DIMENSION",
                        reason_text=clarification,
                        engine="local",
                        explanation=clarification,
                        warnings=[clarification],
                        query_path="none",
                        guard_checks=[],
                    )
                continue
            if outcome == "ambiguous":
                opts = [f"{d.concept.name}.{d.attribute.name}" for d in all_matches[:4]]
                by_trace.append({"phrase": bp, "status": f"ambiguous ({', '.join(opts)})", "selected": chosen_de.attribute.name})
                warnings.append(
                    f"Dimension '{bp}' is ambiguous ({', '.join(opts)}); selected '{chosen_de.concept.name}.{chosen_de.attribute.name}'."
                )
            else:
                by_trace.append({"phrase": bp, "status": "resolved", "selected": chosen_de.attribute.name})

            if chosen_de.attribute.name not in dim_names:
                dim_names.append(chosen_de.attribute.name)
                dim_to_pair[chosen_de.attribute.name] = (chosen_de.concept, chosen_de.attribute)

        # Inline non-metric attribute check when prompt didn't use a BY clause (exclude WHERE/filter phrases)
        if not parsed.by_phrases and not parsed.filter_phrases:
            measure_only_text = " ".join(mp.raw_text for mp in parsed.measure_phrases)
            prompt_lemmas = set(content_lemmas(measure_only_text))
            for de in lexicon.dimensions:
                if de.is_date or not de.lemmas:
                    continue
                if de.lemmas.issubset(prompt_lemmas) and not any(
                    de.lemmas.issubset(me.name_label_lemmas) for me in lexicon.metrics if me.metric in detected_metrics
                ):
                    if de.attribute.name not in dim_names:
                        dim_names.append(de.attribute.name)
                        dim_to_pair[de.attribute.name] = (de.concept, de.attribute)

        # 6. Collect policy filters & explicit/sample-value filter phrases
        filters: List[str] = []
        applied_policies: List[str] = []
        derived_from_metrics: List[str] = []
        metrics_by_key: Dict[str, DomainMetric] = {k.casefold(): v for k, v in self.ontology.metrics.items()}
        for m in detected_metrics:
            for dep in getattr(m, "derives_from", None) or []:
                dep_m = metrics_by_key.get(dep.casefold())
                dep_name = dep_m.name if dep_m else dep
                if dep_name not in derived_from_metrics:
                    derived_from_metrics.append(dep_name)

        concept_by_name: Dict[str, DomainConcept] = {c.name.casefold(): c for c in lexicon.scoped_concepts}
        metric_owner_concepts = [
            concept_by_name[m.concept.casefold()]
            for m in detected_metrics
            if m.concept and m.concept.casefold() in concept_by_name
        ]
        dim_concepts = [pair[0] for pair in dim_to_pair.values()]
        policy_concepts: List[DomainConcept] = []
        for c_pol in metric_owner_concepts + dim_concepts:
            if c_pol not in policy_concepts:
                policy_concepts.append(c_pol)

        self._collect_policy_filters(
            detected_concepts=policy_concepts,
            detected_metrics=detected_metrics,
            metrics_by_key=metrics_by_key,
            filters=filters,
            applied_policies=applied_policies,
        )

        filter_trace: List[Dict[str, Any]] = []
        for fp in parsed.filter_phrases:
            if not fp.column_hint or not fp.value_text:
                filter_trace.append({"phrase": fp.raw_text, "status": "not found"})
                continue
            f_de, _, f_out = self._resolve_by_phrase(fp.column_hint, lexicon)
            if f_de is None or f_out == "not found":
                filter_trace.append({"phrase": fp.raw_text, "status": "not found"})
                warnings.append(f"Filter column '{fp.column_hint}' not found in domain.")
                continue
            escaped_val = fp.value_text.replace("'", "''")
            if effective_semantic_view:
                pred_sql = f"{self._sv_dim_ref(f_de.concept, f_de.attribute, lexicon)} = '{escaped_val}'"
            else:
                pred_sql = f"{self._q_ident(f_de.concept.name)}.{self._q_ident(f_de.attribute.name)} = '{escaped_val}'"
            if pred_sql not in filters:
                filters.append(pred_sql)
            filter_trace.append({"phrase": fp.raw_text, "status": "resolved", "predicate": pred_sql})

        # 7. Resolve needed concepts, date filter, and joins
        needed_concepts: Set[str] = set()
        for c_obj, _ in dim_to_pair.values():
            needed_concepts.add(c_obj.name)
        for m in detected_metrics:
            if m.concept:
                needed_concepts.add(m.concept)

        primary_table: Optional[str] = None
        for m in detected_metrics:
            if m.concept and m.concept in needed_concepts:
                primary_table = m.concept
                break
        if not primary_table and needed_concepts:
            primary_table = sorted(needed_concepts)[0]

        if (parsed.year_filters or parsed.quarter_filters) and detected_metrics and primary_table:
            date_c, date_a = self._resolve_related_date_column(
                primary_table=primary_table,
                needed_concepts=needed_concepts,
                scoped_concepts=lexicon.scoped_concepts,
                lexicon_dimensions=lexicon.dimensions if lexicon.sv_enforced else None,
                target_domain=target_domain,
                has_metrics=bool(detected_metrics),
                prompt_lemmas=set(content_lemmas(clean_prompt)),
            )
            if date_c and date_a:
                if effective_semantic_view:
                    date_ref = self._sv_dim_ref(date_c, date_a, lexicon)
                elif len(needed_concepts) > 1:
                    date_ref = f"{self._q_ident(date_c.name)}.{self._q_ident(date_a.name)}"
                else:
                    date_ref = self._q_ident(date_a.name)
                if parsed.year_filters:
                    filters.append(f"YEAR({date_ref}) = {parsed.year_filters[0]}")
                if parsed.quarter_filters:
                    filters.append(f"QUARTER({date_ref}) = {parsed.quarter_filters[0]}")
            else:
                warnings.append(
                    "No date dimension related to the metric's table was found; year/quarter filter omitted."
                )
        elif (parsed.year_filters or parsed.quarter_filters) and detected_metrics:
            # Never return an all-time total silently for a question that asked for a period.
            warnings.append(
                "The metric is not linked to a table with a date column; year/quarter filter omitted, "
                "so the result covers all periods."
            )

        # 7b. Relative-period / trend / growth wording that nothing in the plan
        # applies must never be dropped silently.
        if detected_metrics:
            warnings.extend(self._unapplied_time_intent_warnings(parsed, lexicon, detected_metrics, dim_to_pair))

        # 7c. Plan checks before execution (Requirement 2)
        plan_checks_failed = bool(has_unanswerable_metric)
        failed_check_reasons: List[str] = [w for w in warnings if "is not answerable:" in w]

        # 2e: Metrics deployed as NULL or marked unanswerable
        for m in list(detected_metrics):
            is_unans, unans_msg = self._is_unanswerable_or_null(m)
            if is_unans:
                plan_checks_failed = True
                failed_check_reasons.append(f"Metric '{m.label or m.name}' cannot be used: {unans_msg}.")

        # 2a: Join path from each metric's table may only go many->one (no many->one->many)
        fan_out_detected = False
        fan_out_reasons: List[str] = []
        for m in detected_metrics:
            m_c = m.concept or primary_table
            if not m_c:
                continue
            for d_name in dim_names:
                c_obj, _ = dim_to_pair.get(d_name, (None, None))
                if c_obj and c_obj.name:
                    is_fan_out, fan_out_msg = self._detect_fan_out_path(m_c, c_obj.name, self.ontology.relationships)
                    if is_fan_out:
                        plan_checks_failed = True
                        fan_out_detected = True
                        msg = fan_out_msg or f"Fan-out join path detected from '{m_c}' to '{c_obj.name}'."
                        fan_out_reasons.append(msg)
                        failed_check_reasons.append(msg)

        # 2c (Part 1): Window metrics include their PARTITION BY EXCLUDING dimensions
        for m in detected_metrics:
            is_win, req_dims = self._is_window_metric(m.sql_expression, m.description, m.name)
            if is_win and req_dims:
                missing_dims = []
                for rd in req_dims:
                    rd_clean = rd.split(".")[-1].strip().casefold()
                    in_dims = any(d.split(".")[-1].strip().casefold() == rd_clean for d in dim_names)
                    if not in_dims:
                        missing_dims.append(rd)
                if missing_dims:
                    plan_checks_failed = True
                    failed_check_reasons.append(
                        f"Window metric '{m.label or m.name}' requires excluded partition dimension(s) "
                        f"({', '.join(missing_dims)}) from PARTITION BY EXCLUDING clause."
                    )

        # 2d: Semi-additive (NON ADDITIVE BY) metrics never summed over their non-additive dimension
        for m in detected_metrics:
            semi_dim = self._get_semi_additive_dimension(m, self.ontology.concepts if hasattr(self, "ontology") and self.ontology else None)
            if semi_dim:
                semi_clean = semi_dim.split(".")[-1].strip().casefold()
                grouped_by_semi = any(d.split(".")[-1].strip().casefold() == semi_clean for d in dim_names)
                filtered_semi = any(semi_clean in f.casefold() for f in filters)
                if not grouped_by_semi and not filtered_semi:
                    plan_checks_failed = True
                    failed_check_reasons.append(
                        f"Semi-additive metric '{m.label or m.name}' has non-additive dimension '{semi_dim}' "
                        f"(NON ADDITIVE BY) and cannot be summed over it without grouping or filtering by that dimension."
                    )

        if plan_checks_failed:
            warnings.extend(failed_check_reasons)
            answerable = False

        # 8. Refuse cleanly without fake 'FROM ANALYTICS' fallback when unanswerable
        is_distinct_dim_query = bool(
            parsed.aggregation_intent == "DISTINCT" and not detected_metrics and dim_names and not effective_semantic_view and primary_table
        )
        answerable = (bool(detected_metrics) or is_distinct_dim_query) and not plan_checks_failed

        # Physical-table SQL (no deployed semantic view) is only ever an offline
        # draft: refuse it unless explicitly requested via offline_draft=True or LOCAL.
        is_draft = answerable and not effective_semantic_view
        no_view_refusal = False
        if is_draft and offline_draft is not True and dialect.upper() != "LOCAL":
            no_view_refusal = True
            warnings.append(
                "No deployed semantic view is configured for this project, so no governed SQL can be generated. "
                "Deploy the semantic view, or explicitly request an offline draft against the physical tables."
            )
            answerable = False
            is_draft = False

        parsed_phrases = {
            "aggregation": parsed.aggregation_intent,
            "time": parsed.year_filters + [f"Q{q}" for q in parsed.quarter_filters] + sorted(parsed.time_shift_tags),
            "time_intent": list(parsed.time_intent_phrases),
            "measure": measure_trace,
            "by": by_trace,
            "filter": filter_trace,
        }

        if not answerable:
            unanswerable_warning = next((w for w in warnings if "not answerable" in str(w).lower() or "unanswerable" in str(w).lower()), None)
            if no_view_refusal:
                reason_code = "NO_DEPLOYED_VIEW"
                reason_text = "No deployed semantic view is configured for this project, so no governed SQL can be generated. Deploy the semantic view, or explicitly request an offline draft."
            elif unanswerable_warning:
                reason_code = "UNANSWERABLE_METRIC"
                reason_text = unanswerable_warning
            elif fan_out_detected:
                reason_code = "FAN_OUT"
                reason_text = fan_out_reasons[0] if fan_out_reasons else "The metric's table cannot be grouped by the requested dimension because the join path contains a one-to-many relationship (fan-out trap), which risks multiplying or double counting metric values."
            elif "CURRENT_DATE_ANCHOR" in warnings or "CURRENT_DATE_ANCHOR" in failed_check_reasons:
                reason_code = "CURRENT_DATE_ANCHOR"
                reason_text = "Query contains current date anchoring on historical data without a corresponding period metric."
            elif not detected_metrics and not is_distinct_dim_query:
                reason_code = "UNKNOWN_METRIC"
                reason_text = "No matching governed metric was found in the model for this question."
            else:
                reason_code = "INCOMPLETE_ANSWER"
                reason_text = "; ".join(failed_check_reasons if failed_check_reasons else warnings) or "Query cannot be answered from this model's governed ontology."

            # Compute alternatives
            refused_dim_concepts = []
            if fan_out_detected:
                for m in detected_metrics:
                    m_c = getattr(m, "concept", None)
                    if m_c and m_c not in refused_dim_concepts:
                        refused_dim_concepts.append(m_c)

            alts = self._find_alternatives(
                dim_names=dim_names,
                dim_to_pair=dim_to_pair,
                refused_metrics=detected_metrics,
                extra_dim_concepts=refused_dim_concepts,
            )

            return QueryResolutionPlan(
                status="refusal",
                original_prompt=clean_prompt,
                detected_metrics=[m.label or m.name for m in detected_metrics],
                detected_dimensions=dim_names,
                filters=filters,
                applied_policies=applied_policies,
                derived_from_metrics=derived_from_metrics,
                resolved_tables=[],
                join_clauses=[],
                generated_sql=None,
                sql=None,
                confidence_score=0.0,
                explanation=reason_text,
                warnings=warnings,
                answerable=False,
                refused=True,
                reason_code=reason_code,
                reason_text=reason_text,
                engine="local",
                alternatives=alts,
                parsed_phrases=parsed_phrases,
                plan_checks_passed=not plan_checks_failed,
                is_certified=False,
                view=effective_semantic_view,
                semantic_view=effective_semantic_view,
                query_path="none",
                guard_checks=[],
            )

        # 9. Build relational joins & executable SQL
        resolved_tables_list = [primary_table] if primary_table else []
        join_clauses: List[str] = []

        if not effective_semantic_view and len(needed_concepts) > 1 and primary_table:
            in_query_tables: Set[str] = {primary_table.casefold()}
            remaining_concepts = {c for c in needed_concepts if c.casefold() not in in_query_tables}
            for rel in self.ontology.relationships:
                if not remaining_concepts:
                    break
                if getattr(rel, "is_active", True) is False:
                    continue
                from_c, to_c = rel.from_concept, rel.to_concept
                if from_c.casefold() in in_query_tables and to_c.casefold() in {c.casefold() for c in remaining_concepts}:
                    clean_join = self._quote_join_expression(rel.join_expression)
                    if clean_join:
                        tbl_str = f'"{to_c}"' if " " in to_c else to_c
                        join_clauses.append(f"LEFT JOIN {tbl_str} ON {clean_join}")
                        in_query_tables.add(to_c.casefold())
                        resolved_tables_list.append(to_c)
                        remaining_concepts = {c for c in remaining_concepts if c.casefold() != to_c.casefold()}
                elif to_c.casefold() in in_query_tables and from_c.casefold() in {c.casefold() for c in remaining_concepts}:
                    clean_join = self._quote_join_expression(rel.join_expression)
                    if clean_join:
                        tbl_str = f'"{from_c}"' if " " in from_c else from_c
                        join_clauses.append(f"LEFT JOIN {tbl_str} ON {clean_join}")
                        in_query_tables.add(from_c.casefold())
                        resolved_tables_list.append(from_c)
                        remaining_concepts = {c for c in remaining_concepts if c.casefold() != from_c.casefold()}

        limit_val = parsed.top_n or 100
        select_parts: List[str] = []
        group_by_parts: List[str] = []
        first_metric_order_col: Optional[str] = None

        sql_builder = None
        if effective_semantic_view:
            from semabridge.ai.sql_builders import get_builder
            from semabridge.ai.window_builders import get_window_builder

            sql_builder = get_builder(dialect)
            if sql_builder is None:
                refusal_msg = f"No SQL builder available for dialect '{dialect}'."
                return QueryResolutionPlan(
                    original_prompt=prompt,
                    detected_metrics=[m.name for m in detected_metrics],
                    detected_dimensions=dim_names,
                    resolved_tables=sorted(needed_concepts),
                    generated_sql="",
                    sql=None,
                    confidence_score=0.0,
                    answerable=False,
                    refused=True,
                    reason_code="UNSUPPORTED_DIALECT",
                    reason_text=refusal_msg,
                    engine="local",
                    explanation=refusal_msg,
                    warnings=warnings + [refusal_msg],
                    view=effective_semantic_view,
                    semantic_view=effective_semantic_view,
                    query_path="none",
                    guard_checks=[],
                )

            sv_metrics: List[str] = []
            sv_dims: List[str] = []
            for m in detected_metrics:
                m_c_name = m.concept or primary_table or ""
                m_c_obj = concept_by_name.get(m_c_name.casefold())
                tbl_logical = self._q_ident(
                    (getattr(m_c_obj, "logical_name", None) if m_c_obj else None)
                    or self._to_logical_id(m_c_name)
                )
                met_logical = self._q_ident(getattr(m, "logical_name", None) or self._to_logical_id(m.name))
                sv_metrics.append(f"{tbl_logical}.{met_logical}")
                if not first_metric_order_col:
                    first_metric_order_col = met_logical

            for d in dim_names:
                c_obj, a_obj = dim_to_pair[d]
                sv_dims.append(self._sv_dim_ref(c_obj, a_obj, lexicon))

            metric_arg = ", ".join(sv_metrics) if sv_metrics else ""
            if parsed.top_n:
                governed_core_sql = sql_builder.build_top_n(
                    effective_semantic_view, metric_arg, sv_dims, n=parsed.top_n
                )
            elif sv_dims:
                governed_core_sql = sql_builder.build_sliced(
                    effective_semantic_view, metric_arg, sv_dims
                )
            else:
                governed_core_sql = sql_builder.build_total(
                    effective_semantic_view, metric_arg
                )

            if filters:
                win_builder = get_window_builder(dialect)
                if win_builder is not None:
                    for flt in filters:
                        narrowed = win_builder.build(governed_core_sql, flt)
                        if narrowed:
                            governed_core_sql = narrowed
                if not governed_core_sql.rstrip().endswith(";"):
                    governed_core_sql = governed_core_sql.rstrip() + ";"

            from_target: Optional[str] = None
        else:
            select_parts: List[str] = []
            if is_distinct_dim_query:
                primary_dim = dim_names[0]
                dim_col = self._q_ident(primary_dim)
                alias = f"UNIQUE_{re.sub(r'[^A-Za-z0-9_]', '_', primary_dim).upper()}"
                select_parts.append(f"    COUNT(DISTINCT {dim_col}) AS {alias}")
                for idx, dim in enumerate(dim_names[1:], 1):
                    select_parts.insert(idx - 1, f"    {self._q_ident(dim)}")
                    group_by_parts.append(str(idx))
            else:
                for idx, dim in enumerate(dim_names, 1):
                    select_parts.append(f"    {self._q_ident(dim)}")
                    if detected_metrics:
                        group_by_parts.append(str(idx))

            for m in detected_metrics:
                expr = self._expand_metric_expression(m, metrics_by_key)
                if not expr:
                    continue
                alias = self._q_ident(m.name)
                select_parts.append(f"    {expr} AS {alias}")
                if not first_metric_order_col:
                    first_metric_order_col = alias

            tbl_name = primary_table or ""
            from_target = f'"{tbl_name}"' if " " in tbl_name else tbl_name

        target_engine = (
            getattr(sql_builder, "engine_label", "SemaBridge Governed Engine")
            if sql_builder is not None
            else "SemaBridge Local Engine"
        )
        if is_draft:
            target_engine = "SemaBridge Local Engine (offline draft on physical tables)"
            warnings.append(
                "OFFLINE DRAFT: this SQL reads the physical tables directly, not a deployed semantic view; "
                "it is not governed and must be reviewed before use."
            )
        sql_lines: List[str] = [
            "-- SemaBridge AI OFFLINE DRAFT (physical tables, no semantic view; not governed)"
            if is_draft
            else "-- SemaBridge AI Generated Governed Semantic Query",
            f"-- Target Engine: {target_engine}",
            f"-- Question: \"{clean_prompt}\"",
            f"-- Dialect: {dialect.upper()}",
        ]
        for m in detected_metrics:
            agg = self._effective_aggregation(m)
            sql_lines.append(f"-- Metric: {m.label or m.name} (Aggregation: {agg})")
        distinct_fact_concepts = list(dict.fromkeys(m.concept for m in detected_metrics if m.concept))
        is_multi_fact_physical = (not effective_semantic_view and len(distinct_fact_concepts) > 1)

        if is_multi_fact_physical:
            # 2b. Metrics from different fact tables are aggregated separately then combined (never Cartesian multiplied)
            cte_definitions = []
            cte_names = []
            for idx, f_concept in enumerate(distinct_fact_concepts, 1):
                c_metrics = [m for m in detected_metrics if m.concept == f_concept]
                cte_name = f"__agg_fact_{idx}"
                cte_names.append(cte_name)
                m_selects = []
                for m in c_metrics:
                    expr = self._expand_metric_expression(m, metrics_by_key)
                    if expr:
                        m_selects.append(f"{expr} AS {self._q_ident(m.name)}")
                d_selects = [self._q_ident(d) for d in dim_names]
                all_selects = d_selects + m_selects
                cte_sql = f"{cte_name} AS (\n    SELECT {', '.join(all_selects)}\n    FROM {self._q_ident(f_concept)}"
                if dim_names:
                    cte_sql += f"\n    GROUP BY {', '.join(str(i) for i in range(1, len(dim_names) + 1))}"
                cte_sql += "\n)"
                cte_definitions.append(cte_sql)

            with_clause = "WITH " + ",\n".join(cte_definitions)
            if dim_names:
                coalesce_dims = [f"COALESCE({', '.join(f'{cn}.{self._q_ident(d)}' for cn in cte_names)}) AS {self._q_ident(d)}" for d in dim_names]
                all_m_cols = [f"{cn}.{self._q_ident(m.name)}" for cn, f_c in zip(cte_names, distinct_fact_concepts) for m in detected_metrics if m.concept == f_c]
                from_join = cte_names[0]
                for next_cn in cte_names[1:]:
                    join_cond = " AND ".join(f"{cte_names[0]}.{self._q_ident(d)} = {next_cn}.{self._q_ident(d)}" for d in dim_names)
                    from_join += f" FULL OUTER JOIN {next_cn} ON {join_cond}"
                combine_sql = f"{with_clause}\nSELECT {', '.join(coalesce_dims + all_m_cols)}\nFROM {from_join}"
            else:
                all_m_cols = [f"{cn}.{self._q_ident(m.name)}" for cn, f_c in zip(cte_names, distinct_fact_concepts) for m in detected_metrics if m.concept == f_c]
                from_join = " CROSS JOIN ".join(cte_names)
                combine_sql = f"{with_clause}\nSELECT {', '.join(all_m_cols)}\nFROM {from_join}"
            generated_sql = combine_sql + f"\nLIMIT {limit_val};"
        elif effective_semantic_view:
            sql_lines.append(governed_core_sql)
            generated_sql = "\n".join(sql_lines)
        else:
            sql_lines.append("SELECT")
            sql_lines.append(",\n".join(select_parts))
            if from_target:
                sql_lines.append(f"FROM {from_target}")
            for j in join_clauses:
                sql_lines.append(j)
            if not effective_semantic_view and filters:
                sql_lines.append(f"WHERE {' AND '.join(filters)}")
            if not effective_semantic_view and group_by_parts:
                sql_lines.append(f"GROUP BY {', '.join(group_by_parts)}")
            order_col = first_metric_order_col or "1"
            sql_lines.append(f"ORDER BY {order_col} DESC")
            sql_lines.append(f"LIMIT {limit_val};")

            generated_sql = "\n".join(sql_lines)

        confidence = min(0.95, 0.55 + (0.35 if dim_names else 0.15) - (0.10 if warnings else 0.0))
        explanation_parts = []
        if detected_metrics:
            explanation_parts.append(f"Calculated metrics: {', '.join(m.name for m in detected_metrics)}")
        if derived_from_metrics:
            explanation_parts.append(f"Derived from upstream metrics: {', '.join(derived_from_metrics)}")
        if dim_names:
            explanation_parts.append(f"Grouped by dimensions: {', '.join(dim_names)}")
        if applied_policies:
            explanation_parts.append(f"Enforced policies: {', '.join(applied_policies)}")
        if filters:
            explanation_parts.append(f"Applied filters: {', '.join(filters)}")
        for w in warnings:
            explanation_parts.append(f"Warning: {w}")

        guard_assumptions: List[str] = []
        guard_checks: List[Dict[str, Any]] = []
        suggested_metrics: List[str] = []
        try:
            from semabridge.ai.sql_validator import (
                metadata_from_domain,
                select_domain_for_view,
                validate_and_rewrite_generated_sql,
            )
            val_domain = None
            if hasattr(self.ontology, "domains") and self.ontology.domains:
                val_domain = select_domain_for_view(
                    self.ontology,
                    effective_semantic_view,
                    project_id=project_id,
                )
                if not val_domain and target_domain and target_domain in self.ontology.domains:
                    val_domain = self.ontology.domains[target_domain]
                if not val_domain and self.ontology.domains:
                    val_domain = next(iter(self.ontology.domains.values()), None)

            val_model = (
                metadata_from_domain(val_domain, view=effective_semantic_view, platform=dialect.lower())
                if val_domain
                else None
            )
            builder_provenance = (
                {
                    "source": "builder",
                    "view": effective_semantic_view,
                    "project_id": project_id,
                    "metrics": [m.name for m in detected_metrics],
                }
                if (effective_semantic_view and detected_metrics)
                else None
            )
            val_res = validate_and_rewrite_generated_sql(
                sql=generated_sql,
                model=val_model,
                provenance=builder_provenance,
                question=clean_prompt,
            )
            guard_assumptions = val_res.assumptions
            guard_checks = val_res.checks
            effective_val = val_res
            if val_res.rewritten_sql:
                generated_sql = val_res.rewritten_sql
                # Re-validate rewritten SQL
                reval_res = validate_and_rewrite_generated_sql(
                    sql=generated_sql,
                    model=val_model,
                    question=clean_prompt,
                )
                if reval_res.rewritten_sql:
                    generated_sql = reval_res.rewritten_sql
                guard_checks = reval_res.checks
                if reval_res.assumptions:
                    guard_assumptions = reval_res.assumptions
                for gw in reval_res.warnings:
                    if gw not in warnings:
                        warnings.append(gw)
                effective_val = reval_res
            else:
                for gw in val_res.warnings:
                    if gw not in warnings:
                        warnings.append(gw)

            if not effective_val.allowed:
                ref_reason = effective_val.refusal_reason or "Refused by SQL governance guard."
                ref_code = "INCOMPLETE_ANSWER"
                if "CURRENT_DATE_ANCHOR" in effective_val.warnings:
                    ref_code = "CURRENT_DATE_ANCHOR"
                elif "FAN_OUT" in val_res.warnings or "NON_UNIQUE_JOIN" in val_res.warnings:
                    ref_code = "FAN_OUT"
                elif "UNKNOWN_METRIC" in val_res.warnings:
                    ref_code = "UNKNOWN_METRIC"

                return QueryResolutionPlan(
                    original_prompt=clean_prompt,
                    detected_metrics=[m.label or m.name for m in detected_metrics],
                    detected_dimensions=dim_names,
                    filters=filters,
                    applied_policies=applied_policies,
                    derived_from_metrics=derived_from_metrics,
                    resolved_tables=[],
                    join_clauses=[],
                    generated_sql="",
                    sql=None,
                    confidence_score=0.0,
                    explanation=ref_reason,
                    warnings=warnings,
                    answerable=False,
                    refused=True,
                    reason_code=ref_code,
                    reason_text=ref_reason,
                    engine="local",
                    alternatives=self._find_alternatives(
                        dim_names=dim_names,
                        dim_to_pair=dim_to_pair,
                        refused_metrics=detected_metrics,
                    ),
                    parsed_phrases=parsed_phrases,
                    plan_checks_passed=False,
                    is_certified=False,
                    view=effective_semantic_view,
                    semantic_view=effective_semantic_view,
                    query_path="none",
                    guard_checks=guard_checks,
                )
        except Exception as guard_err:
            logger.warning("NLQueryEngine guard check failed: %s", guard_err)

        return QueryResolutionPlan(
            original_prompt=clean_prompt,
            detected_metrics=[m.label or m.name for m in detected_metrics],
            detected_dimensions=dim_names,
            filters=filters,
            applied_policies=applied_policies,
            derived_from_metrics=derived_from_metrics,
            resolved_tables=resolved_tables_list,
            join_clauses=join_clauses,
            generated_sql=generated_sql,
            confidence_score=round(max(confidence, 0.0), 2),
            explanation="; ".join(explanation_parts) if explanation_parts else "Resolved against semantic ontology.",
            warnings=warnings,
            answerable=True,
            parsed_phrases=parsed_phrases,
            is_draft=is_draft,
            view=effective_semantic_view,
            semantic_view=effective_semantic_view,
            query_path="semantic_view" if effective_semantic_view else "governed_ontology",
            is_certified=False,
            plan_checks_passed=True,
            assumptions=guard_assumptions,
            guard_checks=guard_checks,
            suggested_metrics=suggested_metrics,
        )

    @staticmethod
    def _expand_metric_expression(
        metric: DomainMetric,
        metrics_by_key: Dict[str, DomainMetric],
        _seen: Optional[Set[str]] = None,
    ) -> str:
        """Expand bracketed composite metric references (``[Metric]``) into executable SQL."""
        expr = (metric.sql_expression or "").strip()
        if not expr:
            return ""
        deps: List[str] = list(getattr(metric, "derives_from", None) or [])
        for inline_ref in re.findall(r"\[([^\]]+)\]", expr):
            if inline_ref not in deps:
                deps.append(inline_ref)
        if not deps:
            return expr
        seen = set(_seen or set())
        seen.add(metric.name.casefold())

        expanded = expr
        for dep_name in deps:
            dep_key = dep_name.casefold()
            if dep_key in seen:
                continue
            dep_m = metrics_by_key.get(dep_key)
            if not dep_m or not (dep_m.sql_expression or "").strip():
                continue
            dep_sql = NLQueryEngine._expand_metric_expression(dep_m, metrics_by_key, seen)
            if not dep_sql:
                continue
            for token in filter(None, [dep_m.name, dep_m.label, dep_name]):
                expanded = re.sub(
                    r"\[" + re.escape(token) + r"\]",
                    f"({dep_sql})",
                    expanded,
                    flags=re.IGNORECASE,
                )
        return expanded

    def _collect_policy_filters(
        self,
        detected_concepts: List[DomainConcept],
        detected_metrics: List[DomainMetric],
        metrics_by_key: Dict[str, DomainMetric],
        filters: List[str],
        applied_policies: List[str],
    ) -> None:
        """Append enforceable SQL filter expressions when their domain or target is active."""
        seen_filters = {f.strip().casefold() for f in filters if f.strip()}
        seen_policies = {p.casefold() for p in applied_policies}

        def add_filter(sql_pred: Optional[str], policy_label: Optional[str] = None) -> None:
            pred = (sql_pred or "").strip()
            if not pred:
                return
            if pred.casefold() not in seen_filters:
                seen_filters.add(pred.casefold())
                filters.append(pred)
            if policy_label and policy_label.casefold() not in seen_policies:
                seen_policies.add(policy_label.casefold())
                applied_policies.append(policy_label)

        def extract_inline_sql_rules(rules: List[str], owner_name: str) -> None:
            for rule in rules or []:
                m = re.match(r"^(?:SQL|FILTER)\s*:\s*(.+)$", str(rule or "").strip(), flags=re.IGNORECASE)
                if m:
                    add_filter(m.group(1), f"{owner_name} rule")

        active_names: Set[str] = set()
        active_domains: Set[str] = set()

        for c in detected_concepts:
            active_names.add(c.name.casefold())
            if c.domain:
                active_domains.add(c.domain.casefold())
            if getattr(c, "filter_expression", None):
                add_filter(c.filter_expression, f"{c.name} filter")
            extract_inline_sql_rules(c.business_rules, c.name)

        all_involved_metrics: List[DomainMetric] = list(detected_metrics)
        for m in detected_metrics:
            for dep in getattr(m, "derives_from", None) or []:
                dep_m = metrics_by_key.get(dep.casefold())
                if dep_m and dep_m not in all_involved_metrics:
                    all_involved_metrics.append(dep_m)

        for m in all_involved_metrics:
            active_names.add(m.name.casefold())
            if m.domain:
                active_domains.add(m.domain.casefold())
            if getattr(m, "filter_expression", None):
                add_filter(m.filter_expression, f"{m.name} filter")
            extract_inline_sql_rules(m.business_rules, m.name)

        all_policies = list(getattr(self.ontology, "policies", {}).values())
        for dom in self.ontology.domains.values():
            for pol in getattr(dom, "policies", None) or []:
                if pol not in all_policies:
                    all_policies.append(pol)

        for pol in all_policies:
            applies = [a.strip().casefold() for a in (getattr(pol, "applies_to", None) or []) if a.strip()]
            pol_dom = (getattr(pol, "domain", None) or "").strip().casefold()
            if not applies or "*" in applies:
                if pol_dom and pol_dom in active_domains:
                    add_filter(pol.filter_expression, pol.name)
            elif any(a in active_names for a in applies) and (not pol_dom or pol_dom in active_domains):
                add_filter(pol.filter_expression, pol.name)

    _DATE_TYPES = {"DATE", "DATETIME", "TIMESTAMP", "TIMESTAMP_NTZ", "TIMESTAMP_LTZ", "TIMESTAMP_TZ"}

    def _resolve_related_date_column(
        self,
        primary_table: str,
        needed_concepts: Set[str],
        scoped_concepts: List[DomainConcept],
        lexicon_dimensions: Optional[List[LexiconDimensionEntry]] = None,
        target_domain: Optional[str] = None,
        has_metrics: bool = True,
        prompt_lemmas: Optional[Set[str]] = None,
    ) -> Tuple[Optional[DomainConcept], Optional[DomainAttribute]]:
        """Find a date dimension attribute directly on or actively related to the metric's table."""
        by_name: Dict[str, DomainConcept] = {c.name.casefold(): c for c in scoped_concepts}
        sv_allowed_pairs: Optional[Set[Tuple[str, str]]] = None
        if lexicon_dimensions is not None:
            sv_allowed_pairs = {
                (de.concept.name.casefold(), de.attribute.name.casefold())
                for de in lexicon_dimensions
                if de.is_date
            }

        p_lems = prompt_lemmas or set()

        def pick_date_attr(c: DomainConcept) -> Optional[DomainAttribute]:
            date_attrs = [
                a for a in c.attributes
                if (a.data_type or "").split("(")[0].strip().upper() in self._DATE_TYPES
                and (sv_allowed_pairs is None or (c.name.casefold(), a.name.casefold()) in sv_allowed_pairs)
            ]
            if not date_attrs:
                return None
            if p_lems:
                verb_matched = [a for a in date_attrs if set(content_lemmas(a.name)) & p_lems]
                if verb_matched:
                    return verb_matched[0]
            grain_matched = [a for a in date_attrs if getattr(a, "is_grain_date", False) or getattr(a, "is_primary_key", False)]
            return (grain_matched or date_attrs)[0]

        anchor_names = (
            {primary_table.casefold()}
            if has_metrics and primary_table
            else {n.casefold() for n in needed_concepts} | ({primary_table.casefold()} if primary_table else set())
        )

        # If the user specifically named a date verb/attribute (e.g. 'created' -> Case Created On), prefer direct match first
        if p_lems and primary_table:
            p_obj = by_name.get(primary_table.casefold())
            if p_obj:
                d_attrs = [
                    a for a in p_obj.attributes
                    if (a.data_type or "").split("(")[0].strip().upper() in self._DATE_TYPES
                    and (sv_allowed_pairs is None or (p_obj.name.casefold(), a.name.casefold()) in sv_allowed_pairs)
                    and (set(content_lemmas(a.name)) & p_lems)
                ]
                if d_attrs:
                    return p_obj, d_attrs[0]

        dom_obj = next(
            (d for d in self.ontology.domains.values() if target_domain and d.domain.casefold() == target_domain.casefold()),
            None,
        )
        rels = list(dom_obj.relationships) if dom_obj else list(self.ontology.relationships)
        for rel in rels:
            if getattr(rel, "is_active", True) is False:
                continue
            fc = rel.from_concept.casefold()
            tc = rel.to_concept.casefold()
            linked_name = tc if fc in anchor_names else (fc if tc in anchor_names else None)
            if linked_name and linked_name in by_name:
                attr = pick_date_attr(by_name[linked_name])
                if attr:
                    return by_name[linked_name], attr

        check_order = [primary_table] if has_metrics else [primary_table, *sorted(needed_concepts)]
        for cname in check_order:
            c_obj = by_name.get(cname.casefold())
            if c_obj:
                attr = pick_date_attr(c_obj)
                if attr:
                    return c_obj, attr

        return None, None

    @staticmethod
    def _quote_join_expression(expr: Optional[str]) -> Optional[str]:
        """Quote identifiers with spaces in join condition parts."""
        if not expr:
            return None

        def quote_col_part(p: str) -> str:
            p = p.strip()
            if "." in p:
                t, c = p.split(".", 1)
                t_str = f'"{t}"' if (" " in t and not t.startswith('"')) else t
                c_str = f'"{c}"' if (" " in c and not c.startswith('"')) else c
                return f"{t_str}.{c_str}"
            return f'"{p}"' if (" " in p and not p.startswith('"')) else p

        if " AND " in expr:
            sub = [NLQueryEngine._quote_join_expression(s.strip()) for s in expr.split(" AND ")]
            return " AND ".join(s for s in sub if s)

        if "=" in expr:
            left, right = expr.split("=", 1)
            return f"{quote_col_part(left)} = {quote_col_part(right)}"
        return expr
