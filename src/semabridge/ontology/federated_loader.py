"""Federated Ontology Loader, Validator, and Merger.

Enables multi-team domain-driven ownership of semantic ontologies (e.g. finance.yaml, marketing.yaml).
Performs schema validation, cross-domain join resolution, metric conflict/collision detection,
and bidirectional conversion with OSI intermediate models.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union
import yaml
from pydantic import ValidationError

from semabridge.intermediate.models import (
    OSICardinality,
    OSIColumn,
    OSICrossFilterDirection,
    OSIDataset,
    OSIDataType,
    OSIDimension,
    OSIHierarchy,
    OSILevel,
    OSIMetric,
    OSIModel,
    OSIRelationship,
)
from semabridge.ontology.models import (
    CardinalityType,
    ConceptType,
    DomainAttribute,
    DomainConcept,
    DomainHierarchy,
    DomainHierarchyLevel,
    DomainMetric,
    DomainOntology,
    DomainPolicy,
    DomainRelationship,
    FederatedEnterpriseOntology,
    OntologyCollision,
    RelationshipType,
)
from semabridge.utils.identifiers import is_legacy_auto_column_name

logger = logging.getLogger("semabridge.ontology.federated_loader")

# Matches "<table>.<col> = <table>.<col>" terms inside a join expression.
_JOIN_TERM = re.compile(
    r"([A-Za-z_][\w$]*)\s*\.\s*([A-Za-z_][\w$]*)\s*=\s*([A-Za-z_][\w$]*)\s*\.\s*([A-Za-z_][\w$]*)"
)
_IDENT = re.compile(r"[A-Za-z_]\w*")

_OSI_TYPE_MAP: Dict[str, OSIDataType] = {
    "VARCHAR": OSIDataType.STRING,
    "STRING": OSIDataType.STRING,
    "TEXT": OSIDataType.STRING,
    "CHAR": OSIDataType.STRING,
    "INT": OSIDataType.INTEGER,
    "INTEGER": OSIDataType.INTEGER,
    "BIGINT": OSIDataType.INTEGER,
    "SMALLINT": OSIDataType.INTEGER,
    "DECIMAL": OSIDataType.DECIMAL,
    "NUMBER": OSIDataType.DECIMAL,
    "NUMERIC": OSIDataType.DECIMAL,
    "FLOAT": OSIDataType.FLOAT,
    "DOUBLE": OSIDataType.FLOAT,
    "REAL": OSIDataType.FLOAT,
    "BOOLEAN": OSIDataType.BOOLEAN,
    "BOOL": OSIDataType.BOOLEAN,
    "DATE": OSIDataType.DATE,
    "DATETIME": OSIDataType.DATETIME,
    "TIMESTAMP": OSIDataType.DATETIME,
    "TIMESTAMP_NTZ": OSIDataType.DATETIME,
    "TIMESTAMP_LTZ": OSIDataType.DATETIME,
    "TIMESTAMP_TZ": OSIDataType.DATETIME,
    "TIME": OSIDataType.TIME,
}


def _sanitize_name_part(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", value).upper()


def _norm_ident(raw: str) -> str:
    return re.sub(r"\s+", "_", raw.strip()).casefold()


def normalize_formula_for_compare(expr: Optional[str]) -> str:
    """Canonical form of a metric formula used only for equality checks.

    Column-reference syntax is reduced to the bare column name so equivalent
    spellings compare equal: ``[x]``, ``'T'[x]``, ``T[x]``, ``"x"``, ``"T"."x"``,
    ``T.x`` and ``x`` all become ``x``. Case, whitespace and spacing around
    operators are ignored. Single-quoted string literals are kept verbatim.
    """
    txt = str(expr or "").strip()
    if not txt:
        return ""
    literals: List[str] = []

    def _stash_literal(m: "re.Match[str]") -> str:
        literals.append(m.group(0))
        return f"\x00{len(literals) - 1}\x00"

    # DAX table-qualified refs: 'Table Name'[Col] / Table[Col] -> [Col]
    txt = re.sub(r"'(?:[^']|'')*'\s*(?=\[)", "", txt)
    txt = re.sub(r"\b[A-Za-z_][\w]*\s*(?=\[)", "", txt)
    # Remaining single-quoted strings are literals; protect them
    txt = re.sub(r"'(?:[^']|'')*'", _stash_literal, txt)
    # [Col] and "Col" -> col
    txt = re.sub(r"\[([^\]]+)\]", lambda m: _norm_ident(m.group(1)), txt)
    txt = re.sub(r'"([^"]+)"', lambda m: _norm_ident(m.group(1)), txt)
    # Dotted qualifiers (T.col, db.schema.t.col) -> col (numbers like 1.5 untouched)
    txt = re.sub(r"\b(?:[A-Za-z_]\w*\s*\.\s*)+([A-Za-z_]\w*)\b", r"\1", txt)
    txt = re.sub(r"\s+", " ", txt).casefold()
    txt = re.sub(r"\s*([(),+\-*/=<>])\s*", r"\1", txt)
    return re.sub(r"\x00(\d+)\x00", lambda m: literals[int(m.group(1))], txt)


class OntologyValidationError(ValueError):
    """Raised for invalid ontology content; ``errors`` holds one message per problem."""

    def __init__(self, errors: List[str]):
        self.errors = list(errors) or ["Invalid ontology"]
        super().__init__("; ".join(self.errors))


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys instead of silently keeping the last."""


def _construct_unique_mapping(loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False):
    seen: set = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            hashable = key in seen
        except TypeError:
            hashable = False
        if hashable:
            mark = key_node.start_mark
            raise OntologyValidationError(
                [f"Duplicate key '{key}' (line {mark.line + 1}, column {mark.column + 1})"]
            )
        try:
            seen.add(key)
        except TypeError:
            pass
    return loader.construct_mapping(node, deep=deep)


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def _loc(loc: Tuple[Any, ...], data: Any) -> str:
    """Human path for a pydantic error location, e.g. concepts[0] (Customer).attributes[1]."""
    parts: List[str] = []
    node = data
    for item in loc:
        if isinstance(item, int):
            name = ""
            try:
                node = node[item]
                if isinstance(node, dict) and node.get("name"):
                    name = f" ({node.get('name')})"
            except Exception:
                node = None
            parts[-1:] = [f"{parts[-1] if parts else ''}[{item}]{name}"]
        else:
            try:
                node = node.get(item) if isinstance(node, dict) else None
            except Exception:
                node = None
            parts.append(str(item))
    return ".".join(parts) or "root"


def format_validation_error(exc: ValidationError, data: Any = None) -> List[str]:
    """Turn a pydantic ValidationError into clear one-line messages naming the key."""
    messages: List[str] = []
    for err in exc.errors():
        loc = tuple(err.get("loc") or ())
        etype = err.get("type", "")
        if etype == "extra_forbidden":
            key = loc[-1] if loc else "?"
            where = _loc(loc[:-1], data) if len(loc) > 1 else "top level"
            messages.append(f"Unknown key '{key}' at {where}")
        elif etype == "missing":
            key = loc[-1] if loc else "?"
            where = _loc(loc[:-1], data) if len(loc) > 1 else "top level"
            messages.append(f"Missing required key '{key}' at {where}")
        else:
            msg = str(err.get("msg", "invalid value"))
            if msg.startswith("Value error, "):
                msg = msg[len("Value error, "):]
            messages.append(f"{_loc(loc, data)}: {msg}" if loc else msg)
    return messages


class FederatedOntologyLoader:
    """Manages parsing, validating, merging, and serializing domain ontologies."""

    @staticmethod
    def parse_yaml_string(yaml_content: str, domain_override: Optional[str] = None) -> DomainOntology:
        """Parse raw YAML text into a validated DomainOntology object.

        The YAML ``domain`` key is the source of truth for the domain name.
        ``domain_override`` is only a fallback for programmatic callers whose
        YAML has no ``domain`` key; it never renames a domain. Raises
        :class:`OntologyValidationError` (a ValueError) with one message per problem.
        """
        try:
            data = yaml.load(yaml_content, Loader=_UniqueKeyLoader)  # noqa: S506 - SafeLoader subclass
        except OntologyValidationError:
            raise
        except Exception as e:
            raise OntologyValidationError([f"Invalid YAML syntax: {e}"]) from e

        if not isinstance(data, dict):
            raise OntologyValidationError(["YAML root must be a dictionary / mapping."])

        if not str(data.get("domain") or "").strip():
            if domain_override and str(domain_override).strip():
                data["domain"] = str(domain_override).strip()
            else:
                # User guidance guard: Detect when a user accidentally uploads a raw Semantic Model
                # (SML/OSI) file instead of a Domain Ontology YAML, providing an actionable error message.
                if "unique_name" in data or "datasets" in data:
                    raise OntologyValidationError([
                        "Missing required key 'domain' at top level. This file appears to be a Semantic Model (SML/OSI) "
                        "rather than a Domain Ontology YAML. To convert a semantic model into an ontology, please select "
                        "the project and use 'Generate from OSI' instead."
                    ])
                raise OntologyValidationError(["Missing required key 'domain' at top level"])
        domain_name = str(data["domain"]).strip()

        for section in ("concepts", "metrics", "relationships", "policies"):
            if section in data and data[section] is None:
                data[section] = []
            if section in data and not isinstance(data[section], list):
                raise OntologyValidationError([f"'{section}' must be a list"])

        # Set default domain on children if omitted
        for concept in data.get("concepts", []):
            if isinstance(concept, dict) and "domain" not in concept:
                concept["domain"] = domain_name
        for metric in data.get("metrics", []):
            if isinstance(metric, dict) and "domain" not in metric:
                metric["domain"] = domain_name
        for policy in data.get("policies", []):
            if isinstance(policy, dict) and "domain" not in policy:
                policy["domain"] = domain_name

        try:
            dom = DomainOntology(**data)
        except ValidationError as e:
            raise OntologyValidationError(format_validation_error(e, data)) from e

        FederatedOntologyLoader._auto_infer_metric_dependencies(dom)
        # Strip auto-synthesized identifier title-casing whenever a genuine human label/synonym exists
        FederatedOntologyLoader._strip_domain_synthetic_synonyms(dom)
        errors = FederatedOntologyLoader.validate_references(dom, [], require_external=False)
        if errors:
            raise OntologyValidationError(errors)
        return dom

    @staticmethod
    def _strip_synthetic_title_synonyms(
        synonyms: List[str],
        tech_name: str,
        approved_texts: Optional[List[Optional[str]]] = None,
    ) -> List[str]:
        """Drop synthetic 'TECH_NAME'.replace('_', ' ').title() variants when a genuine human spelling exists."""
        raw_tech = str(tech_name or "").strip()
        if not synonyms or "_" not in raw_tech:
            return list(synonyms)
        synthetic = raw_tech.replace("_", " ").title().strip()
        if not synthetic:
            return list(synonyms)
        candidates = list(approved_texts or []) + list(synonyms)
        has_real_human = any(
            str(t or "").strip()
            and str(t).strip().casefold() != raw_tech.casefold()
            and str(t).strip().casefold() != synthetic.casefold()
            for t in candidates
        )
        if not has_real_human:
            return list(synonyms)
        return [s for s in synonyms if str(s or "").strip().casefold() != synthetic.casefold()]

    @classmethod
    def _strip_domain_synthetic_synonyms(cls, dom: DomainOntology) -> None:
        """Generically normalize synthetic underscore-to-title variants on BI-origin metrics."""
        for m in dom.metrics:
            if m.origin != "bi":
                continue
            raw_tech = str(m.name or "").strip()
            if "_" not in raw_tech:
                continue
            synthetic = raw_tech.replace("_", " ").title().strip()
            cleaned = cls._strip_synthetic_title_synonyms(list(m.synonyms or []), raw_tech, [m.label])
            if cleaned != list(m.synonyms or []):
                m.synonyms = cleaned
            if m.label and m.label.strip().casefold() == synthetic.casefold():
                # Only a better spelling of the SAME words (e.g. "YTD Sales" for
                # "Ytd Sales") replaces the label -- never a different synonym
                # ("Margin" must not replace "Gross Margin").
                same_words = re.sub(r"[^0-9a-z]+", "", synthetic.casefold())
                human_alt = next(
                    (
                        s for s in cleaned
                        if s.strip() != synthetic
                        and s.strip().casefold() != raw_tech.casefold()
                        and re.sub(r"[^0-9a-z]+", "", s.casefold()) == same_words
                    ),
                    None,
                )
                if human_alt:
                    m.label = human_alt

    @staticmethod
    def _auto_infer_metric_dependencies(dom: DomainOntology) -> None:
        """Auto-populate ``derives_from`` when a metric's SQL expression references another metric in the domain."""
        if len(dom.metrics) < 2:
            return
        metric_by_key: Dict[str, str] = {m.name.casefold(): m.name for m in dom.metrics}
        label_by_key: Dict[str, str] = {
            m.label.casefold(): m.name for m in dom.metrics if m.label
        }
        all_attr_keys = {
            a.name.casefold()
            for c in dom.concepts
            for a in (c.attributes or [])
        }
        bracket_re = re.compile(r"\[([^\[\]]+)\]")
        for m in dom.metrics:
            expr = (m.sql_expression or "").strip()
            if not expr:
                continue
            self_key = m.name.casefold()
            inferred: List[str] = list(m.derives_from or [])
            seen = {d.casefold() for d in inferred}

            # 1. Bracketed references: [gross_revenue] or [Gross Revenue]
            for br in bracket_re.findall(expr):
                bk = br.strip().casefold()
                target = metric_by_key.get(bk) or label_by_key.get(bk)
                if target and target.casefold() != self_key and target.casefold() not in seen:
                    seen.add(target.casefold())
                    inferred.append(target)

            # 2. Identifier tokens that match another metric name and are NOT physical attributes
            for tok in _IDENT.findall(expr):
                tk = tok.casefold()
                if tk == self_key or tk in seen or tk in all_attr_keys:
                    continue
                target = metric_by_key.get(tk)
                if target:
                    seen.add(tk)
                    inferred.append(target)

            if len(inferred) > len(m.derives_from or []):
                m.derives_from = inferred

    @staticmethod
    def validate_references(
        dom: DomainOntology,
        other_domains: List[DomainOntology],
        require_external: bool = True,
    ) -> List[str]:
        """Return one error per reference to an undefined concept / attribute / metric / policy target.

        Rules:
        * a metric's ``concept`` must name a concept declared in the SAME domain
          (a domain owns the metrics computed over its concepts);
        * a metric's ``grain`` entries must be attributes of that concept (when
          the concept declares attributes);
        * a metric's ``derives_from`` cannot reference itself or form a cycle;
        * relationship endpoints and cross-domain ``derives_from`` may cross domains,
          so they are checked against this domain plus ``other_domains`` when
          ``require_external`` is True.
        """
        errors: List[str] = []
        local = {c.name.casefold(): c for c in dom.concepts}
        local_metrics = {m.name.casefold(): m for m in dom.metrics}

        for m in dom.metrics:
            if m.name.casefold() in {d.casefold() for d in m.derives_from}:
                errors.append(f"Metric '{m.name}' cannot derive from itself")

            if not m.concept:
                continue
            concept = local.get(m.concept.casefold())
            if concept is None:
                errors.append(
                    f"Metric '{m.name}' references undefined concept '{m.concept}' "
                    f"(metric concepts must be declared in domain '{dom.domain}')"
                )
                continue
            attr_names = {a.name.casefold() for a in concept.attributes}
            for g in m.grain:
                if attr_names and g.casefold() not in attr_names:
                    errors.append(
                        f"Metric '{m.name}' grain '{g}' is not an attribute of concept '{concept.name}'"
                    )

        # Detect metric dependency cycles across local (+ external if available) metrics
        all_metrics_map: Dict[str, DomainMetric] = dict(local_metrics)
        for other in other_domains:
            if other is dom or (other.id and other.id == dom.id):
                continue
            for om in other.metrics:
                all_metrics_map.setdefault(om.name.casefold(), om)

        for m in dom.metrics:
            visited: List[str] = [m.name.casefold()]
            stack = [(d.casefold(), [m.name, d]) for d in m.derives_from]
            while stack:
                curr_key, path = stack.pop()
                if curr_key == m.name.casefold() and len(path) > 2:
                    errors.append(f"Circular metric dependency detected: {' -> '.join(path)}")
                    break
                if curr_key in visited:
                    continue
                visited.append(curr_key)
                curr_m = all_metrics_map.get(curr_key)
                if curr_m:
                    for nxt in curr_m.derives_from:
                        stack.append((nxt.casefold(), path + [nxt]))

        # Validate policy targets within the domain (or across domains when require_external=True)
        known_policy_targets = set(local) | set(local_metrics)
        if require_external:
            for other in other_domains:
                if other is dom or (other.id and other.id == dom.id):
                    continue
                known_policy_targets.update(c.name.casefold() for c in other.concepts)
                known_policy_targets.update(m.name.casefold() for m in other.metrics)
        for pol in dom.policies:
            for target in pol.applies_to:
                if target == "*":
                    continue
                if target.casefold() not in known_policy_targets:
                    errors.append(
                        f"Policy '{pol.name}' references undefined concept or metric '{target}'"
                    )

        if require_external:
            known = set(local)
            known_metrics = set(local_metrics)
            for m in dom.metrics:
                if getattr(m, "logical_name", None):
                    known_metrics.add(str(m.logical_name).casefold())
                if getattr(m, "label", None):
                    known_metrics.add(str(m.label).casefold())
                if getattr(m, "synonyms", None):
                    known_metrics.update(str(s).casefold() for s in m.synonyms if s)
            for other in other_domains:
                if other is dom or (other.id and other.id == dom.id):
                    continue
                known.update(c.name.casefold() for c in other.concepts)
                for m in other.metrics:
                    known_metrics.add(m.name.casefold())
                    if getattr(m, "logical_name", None):
                        known_metrics.add(str(m.logical_name).casefold())
                    if getattr(m, "label", None):
                        known_metrics.add(str(m.label).casefold())
                    if getattr(m, "synonyms", None):
                        known_metrics.update(str(s).casefold() for s in m.synonyms if s)

            def _norm_metric_val(s: str) -> str:
                return re.sub(r"[\s_\-]+", "", str(s or "").casefold())

            known_metrics_norm = {_norm_metric_val(k) for k in known_metrics}

            for r in dom.relationships:
                label = r.name or f"{r.from_concept}->{r.to_concept}"
                for end in (r.from_concept, r.to_concept):
                    if end.casefold() not in known:
                        errors.append(f"Relationship '{label}' references undefined concept '{end}'")
            for m in dom.metrics:
                for dep in m.derives_from:
                    if dep.casefold() not in known_metrics and _norm_metric_val(dep) not in known_metrics_norm:
                        errors.append(
                            f"Metric '{m.name}' derives_from undefined metric '{dep}'"
                        )
        return errors

    @classmethod
    def load_from_file(cls, file_path: Union[str, Path]) -> DomainOntology:
        """Load and parse a single domain ontology YAML file.

        The domain name always comes from the file's ``domain`` key. Only legacy
        files without one fall back to a name derived from the file name.
        """
        p = Path(file_path)
        if not p.is_file():
            raise FileNotFoundError(f"Ontology file not found: {p}")

        content = p.read_text(encoding="utf-8")
        derived_domain = p.name.split(".")[0].replace("_", " ").title()
        return cls.parse_yaml_string(content, domain_override=derived_domain)

    @classmethod
    def load_from_directory(cls, dir_path: Union[str, Path]) -> FederatedEnterpriseOntology:
        """Find and load all *.ontology.yaml or *.yaml files in a directory."""
        directory = Path(dir_path)
        if not directory.is_dir():
            raise NotADirectoryError(f"Directory not found: {directory}")

        yaml_files = sorted(list(directory.glob("*.yaml")) + list(directory.glob("*.yml")))
        domains: List[DomainOntology] = []
        for yf in yaml_files:
            try:
                domains.append(cls.load_from_file(yf))
            except Exception as e:
                logger.warning("Failed to load ontology file %s: %s", yf, e)

        return cls.merge_domains(domains)

    @classmethod
    def merge_domains(cls, domain_list: List[DomainOntology]) -> FederatedEnterpriseOntology:
        """Merge multiple domain ontologies, detecting collisions and unresolved references.

        When the same concept or metric name (compared case-insensitively) is declared by
        more than one domain, the FIRST declaration wins deterministically and the
        duplicates are reported as collisions.
        """
        fed = FederatedEnterpriseOntology()

        # Track name occurrences for collision detection
        metric_sources: Dict[str, List[Tuple[str, DomainMetric]]] = {}
        concept_sources: Dict[str, List[Tuple[str, DomainConcept]]] = {}

        for dom in domain_list:
            fed.domains[dom.domain] = dom

            # Register Concepts
            for concept in dom.concepts:
                c_key = concept.name.casefold()
                owners = fed.concept_owners.setdefault(c_key, [])
                if dom.domain not in owners:
                    owners.append(dom.domain)
                if c_key not in concept_sources:
                    concept_sources[c_key] = []
                concept_sources[c_key].append((dom.domain, concept))

                # First occurrence wins; keyed by the case-insensitive name so a later
                # duplicate can never silently replace the winner.
                if len(concept_sources[c_key]) == 1:
                    fed.concepts[concept.name] = concept

            # Register Metrics (normalize spaces/underscores while preserving symbols like %)
            for metric in dom.metrics:
                m_key = re.sub(r"[\s_]+", "_", str(metric.name or "").strip()).casefold()
                m_owners = fed.metric_owners.setdefault(m_key, [])
                if dom.domain not in m_owners:
                    m_owners.append(dom.domain)
                if m_key not in metric_sources:
                    metric_sources[m_key] = []
                metric_sources[m_key].append((dom.domain, metric))

                # First occurrence wins (see concepts above).
                if len(metric_sources[m_key]) == 1:
                    fed.metrics[metric.name] = metric

            # Register Relationships
            for rel in dom.relationships:
                fed.relationships.append(rel)

            # Register Policies (first occurrence wins by case-insensitive name)
            existing_pol_keys = {k.casefold() for k in fed.policies}
            for pol in dom.policies:
                if pol.name.casefold() not in existing_pol_keys:
                    fed.policies[pol.name] = pol
                    existing_pol_keys.add(pol.name.casefold())

        # Group domains by source_project_id so re-exported duplicates of one model are flagged once as WARNING
        by_source_project: Dict[str, List[str]] = {}
        domain_project_map: Dict[str, str] = {}
        for dom in domain_list:
            src_pid = str(getattr(dom, "source_project_id", None) or "").strip()
            if src_pid:
                key_pid = src_pid.casefold()
                # One domain per MODEL of a project is expected: only two domains
                # of the same project AND the same model (or both project-wide)
                # are duplicates.
                model_part = str(getattr(dom, "source_model_id", None) or "").strip().casefold()
                by_source_project.setdefault(f"{key_pid}::{model_part}", []).append(dom.domain)
                domain_project_map[dom.domain.casefold()] = key_pid

        for key_pid, dom_names in sorted(by_source_project.items()):
            if len(dom_names) > 1:
                src_label = next(
                    (getattr(fed.domains[n], "source_project_id", None) or key_pid for n in dom_names if n in fed.domains),
                    key_pid.split("::", 1)[0],
                )
                fed.collisions.append(
                    OntologyCollision(
                        item_type="domain",
                        item_name=str(src_label),
                        conflicting_domains=dom_names,
                        severity="WARNING",
                        message=(
                            f"Duplicate domain of the same project '{src_label}' "
                            f"({', '.join(dom_names)}) — re-sync instead of keeping duplicate domains."
                        ),
                    )
                )

        _norm_formula_cmp = normalize_formula_for_compare

        # 1. Check Metric Collisions across distinct projects / business domains (plus intra-domain separator collisions)
        for m_key, occurrences in metric_sources.items():
            if len(occurrences) <= 1:
                continue

            # Intra-domain collisions (e.g. 'Dup Metric' and 'DUP_METRIC' inside the same domain)
            by_dom_intra: Dict[str, List[DomainMetric]] = {}
            for d_name, met in occurrences:
                by_dom_intra.setdefault(d_name, []).append(met)
            for d_name, dom_mets in by_dom_intra.items():
                if len(dom_mets) > 1:
                    exprs_intra = {_norm_formula_cmp(m.sql_expression) for m in dom_mets}
                    non_empty_intra = {e for e in exprs_intra if e}
                    names_str = ", ".join(m.name for m in dom_mets)
                    is_conflict = len(non_empty_intra) > 1
                    fed.collisions.append(
                        OntologyCollision(
                            item_type="metric",
                            item_name=names_str,
                            conflicting_domains=[d_name],
                            expressions={m.name: m.sql_expression for m in dom_mets},
                            severity="ERROR" if is_conflict else "WARNING",
                            identical=not is_conflict,
                            message=(
                                f"Intra-domain duplicate metric in '{d_name}': {names_str} "
                                f"({ 'conflicting formulas' if is_conflict else 'same normalized name' })."
                            ),
                        )
                    )

            # Collapse occurrences belonging to the same source_project_id to one representative
            distinct_proj_buckets: Dict[str, Tuple[str, DomainMetric]] = {}
            for d_name, met in occurrences:
                bucket = domain_project_map.get(d_name.casefold(), f"dom:{d_name.casefold()}")
                distinct_proj_buckets.setdefault(bucket, (d_name, met))
            if len(distinct_proj_buckets) < 2:
                continue

            filtered_occ = list(distinct_proj_buckets.values())
            domains = [occ[0] for occ in filtered_occ]
            metrics = [occ[1] for occ in filtered_occ]
            exprs = {occ[0]: occ[1].sql_expression for occ in filtered_occ}
            descs = {occ[0]: occ[1].description for occ in filtered_occ}

            # Compare formulas after whitespace/case normalization
            unique_exprs = {_norm_formula_cmp(occ[1].sql_expression) for occ in filtered_occ}
            non_empty_exprs = {e for e in unique_exprs if e}
            if len(non_empty_exprs) > 1:
                diff_parts = [f"{d}: {(exprs[d] or '').strip()!r}" for d in domains]
                fed.collisions.append(
                    OntologyCollision(
                        item_type="metric",
                        item_name=metrics[0].name,
                        conflicting_domains=domains,
                        descriptions=descs,
                        expressions=exprs,
                        severity="ERROR",
                        identical=False,
                        message=(
                            f"Metric collision: '{metrics[0].name}' defined with conflicting "
                            f"formulas across domains ({'; '.join(diff_parts)})."
                        ),
                    )
                )
            elif len(non_empty_exprs) == 1 and len(unique_exprs) > 1:
                fed.collisions.append(
                    OntologyCollision(
                        item_type="metric",
                        item_name=metrics[0].name,
                        conflicting_domains=domains,
                        descriptions=descs,
                        expressions=exprs,
                        severity="WARNING",
                        identical=False,
                        message=(
                            f"Metric partial definition: '{metrics[0].name}' has a formula in some "
                            f"domains ({', '.join(domains)}) and binding-only in others."
                        ),
                    )
                )
            elif len(non_empty_exprs) == 1:
                fed.collisions.append(
                    OntologyCollision(
                        item_type="metric",
                        item_name=metrics[0].name,
                        conflicting_domains=domains,
                        descriptions=descs,
                        expressions=exprs,
                        severity="INFO",
                        identical=True,
                        message=(
                            f"Metric '{metrics[0].name}' is shared across domains "
                            f"({', '.join(domains)}) with identical formula."
                        ),
                    )
                )

        # 2. Check Concept Collisions across distinct projects
        for c_key, occurrences in concept_sources.items():
            if len(occurrences) > 1:
                distinct_proj_buckets_c: Dict[str, Tuple[str, DomainConcept]] = {}
                for d_name, con in occurrences:
                    bucket = domain_project_map.get(d_name.casefold(), f"dom:{d_name.casefold()}")
                    distinct_proj_buckets_c.setdefault(bucket, (d_name, con))
                if len(distinct_proj_buckets_c) < 2:
                    continue
                filtered_c = list(distinct_proj_buckets_c.values())
                domains = [occ[0] for occ in filtered_c]
                concepts = [occ[1] for occ in filtered_c]
                descs = {occ[0]: occ[1].description for occ in filtered_c}
                fed.collisions.append(
                    OntologyCollision(
                        item_type="concept",
                        item_name=concepts[0].name,
                        conflicting_domains=domains,
                        descriptions=descs,
                        severity="WARNING",
                        message=(
                            f"Concept '{concepts[0].name}' declared across multiple domains: "
                            f"{', '.join(domains)}."
                        ),
                    )
                )

        # 3. Check for Unresolved Relationships and Metric Dependencies
        known_concepts = {c.casefold() for c in fed.concepts.keys()}
        known_metrics = {m.casefold() for m in fed.metrics.keys()}
        for m in fed.metrics.values():
            if getattr(m, "logical_name", None):
                known_metrics.add(str(m.logical_name).casefold())
            if getattr(m, "label", None):
                known_metrics.add(str(m.label).casefold())
            if getattr(m, "synonyms", None):
                known_metrics.update(str(s).casefold() for s in m.synonyms if s)

        def _norm_fed_metric(s: str) -> str:
            return re.sub(r"[\s_\-]+", "", str(s or "").casefold())

        known_metrics_norm = {_norm_fed_metric(k) for k in known_metrics}

        for rel in fed.relationships:
            if rel.from_concept.casefold() not in known_concepts:
                fed.unresolved_references.append(
                    f"Relationship '{rel.name or (rel.from_concept + '->' + rel.to_concept)}' "
                    f"references unknown source concept: '{rel.from_concept}'"
                )
            if rel.to_concept.casefold() not in known_concepts:
                fed.unresolved_references.append(
                    f"Relationship '{rel.name or (rel.from_concept + '->' + rel.to_concept)}' "
                    f"references unknown target concept: '{rel.to_concept}'"
                )
        for m in fed.metrics.values():
            for dep in m.derives_from:
                if dep.casefold() not in known_metrics and _norm_fed_metric(dep) not in known_metrics_norm:
                    fed.unresolved_references.append(
                        f"Metric '{m.name}' derives_from unknown metric: '{dep}'"
                    )

        return fed

    # ------------------------------------------------------------------
    # OSI conversion helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_metric_concept(
        metric: DomainMetric,
        concepts: Dict[str, DomainConcept],
        by_key: Dict[str, DomainConcept],
    ) -> Optional[DomainConcept]:
        """Pick the concept (OSI dataset) a metric is computed over.

        Order: explicit ``metric.concept`` -> best-matching concept in the metric's own
        domain (scored on grain / expression references) -> best match overall.
        Returns None when the ontology has no concepts at all.
        """
        if metric.concept:
            explicit = by_key.get(metric.concept.casefold())
            if explicit is not None:
                return explicit
            logger.warning(
                "Metric '%s' names concept '%s' which does not exist; inferring instead.",
                metric.name,
                metric.concept,
            )

        if not concepts:
            return None

        referenced = {g.casefold() for g in metric.grain}
        referenced.update(t.casefold() for t in _IDENT.findall(metric.sql_expression or ""))

        def score(c: DomainConcept) -> int:
            return sum(1 for a in c.attributes if a.name.casefold() in referenced)

        all_concepts = list(concepts.values())
        in_domain = [
            c for c in all_concepts
            if metric.domain and c.domain and c.domain.casefold() == metric.domain.casefold()
        ]
        pool = in_domain or all_concepts
        # max() keeps the first of equal scores, so ties resolve deterministically.
        return max(pool, key=score)

    @staticmethod
    def _parse_join_columns(
        rel: DomainRelationship,
        from_c: DomainConcept,
        to_c: DomainConcept,
    ) -> Optional[Tuple[List[str], List[str]]]:
        """Derive (from_columns, to_columns) for a relationship.

        Parses ``join_expression`` ("A.x = B.y [AND ...]"), accepting either orientation and
        either the concept name or its physical table. If there is no usable expression,
        falls back to the target's primary key only when the source has a same-named column.
        Never fabricates a join column.
        """
        from_names = {from_c.name.casefold()}
        to_names = {to_c.name.casefold()}
        if from_c.physical_table:
            from_names.add(from_c.physical_table.casefold())
        if to_c.physical_table:
            to_names.add(to_c.physical_table.casefold())

        from_cols: List[str] = []
        to_cols: List[str] = []
        for a_t, a_c, b_t, b_c in _JOIN_TERM.findall(rel.join_expression or ""):
            a_k, b_k = a_t.casefold(), b_t.casefold()
            if a_k in from_names and b_k in to_names:
                from_cols.append(a_c)
                to_cols.append(b_c)
            elif a_k in to_names and b_k in from_names:
                from_cols.append(b_c)
                to_cols.append(a_c)
        if from_cols:
            return from_cols, to_cols

        from_attrs = {a.name.casefold(): a.name for a in from_c.attributes}
        pk_pairs = [
            (from_attrs[a.name.casefold()], a.name)
            for a in to_c.attributes
            if a.is_primary_key and a.name.casefold() in from_attrs
        ]
        if pk_pairs:
            return [p[0] for p in pk_pairs], [p[1] for p in pk_pairs]
        return None

    @staticmethod
    def validate_bi_formula_immutability(
        candidate: DomainOntology,
        existing: Optional[DomainOntology],
    ) -> List[str]:
        """Reject edits to formulas of metrics that came from a PBIX/BI model (read-only)."""
        if existing is None:
            return []

        def _norm(expr: Optional[str]) -> str:
            return re.sub(r"\s+", " ", str(expr or "").strip())

        existing_by_name = {m.name.casefold(): m for m in existing.metrics}
        errors: List[str] = []
        for m in candidate.metrics:
            prev = existing_by_name.get(m.name.casefold())
            if prev is None or prev.origin != "bi":
                continue
            if _norm(m.sql_expression) != _norm(prev.sql_expression) or _norm(m.dax_expression) != _norm(prev.dax_expression):
                errors.append(
                    f"Formula of metric '{m.name}' comes from the PBIX model and is read-only; "
                    "edit the measure in Power BI instead of overriding it in the domain file."
                )
        return errors

    @staticmethod
    def validate_bi_formula_shadowing(
        candidate: DomainOntology,
        related: List[DomainOntology],
    ) -> List[str]:
        """Reject a metric that reuses the name of a PBIX/BI measure from another domain
        of the same project with a different formula (BI formulas are read-only)."""
        bi_by_name: Dict[str, Tuple[str, DomainMetric]] = {}
        for dom in related or []:
            if dom is candidate or dom.domain.casefold() == candidate.domain.casefold():
                continue
            for m in dom.metrics:
                if m.origin == "bi" and not m.stale:
                    bi_by_name.setdefault(m.name.casefold(), (dom.domain, m))
        errors: List[str] = []
        for m in candidate.metrics:
            if m.origin == "bi":
                continue
            hit = bi_by_name.get(m.name.casefold())
            if hit is None:
                continue
            mine = {normalize_formula_for_compare(f) for f in (m.sql_expression, m.dax_expression)} - {""}
            if not mine:
                continue  # annotation-only entry: fine
            theirs = {normalize_formula_for_compare(f) for f in (hit[1].sql_expression, hit[1].dax_expression)} - {""}
            if theirs and not (mine & theirs):
                errors.append(
                    f"Metric '{m.name}' has the same name as the PBIX measure in domain '{hit[0]}' but a "
                    "different formula. BI formulas are read-only: rename the metric or remove its formula."
                )
        return errors

    @classmethod
    def to_osi_model(cls, federated: FederatedEnterpriseOntology, model_name: str = "ENTERPRISE_ONTOLOGY") -> OSIModel:
        """Convert a Federated Enterprise Ontology into a standard SemaBridge OSIModel."""
        datasets: List[OSIDataset] = []
        metrics: List[OSIMetric] = []
        dimensions: List[OSIDimension] = []
        relationships: List[OSIRelationship] = []

        # Convert Concepts to OSIDatasets (and Dimensions when hierarchies exist)
        for concept in federated.concepts.values():
            cols: List[OSIColumn] = []
            for attr in concept.attributes:
                raw_type = attr.data_type.split("(")[0].strip().upper()
                mapped_type = _OSI_TYPE_MAP.get(raw_type, OSIDataType.STRING)
                cols.append(
                    OSIColumn(
                        unique_name=attr.name,
                        label=attr.name,
                        data_type=mapped_type,
                        description=attr.description,
                        is_key=attr.is_primary_key,
                        is_hidden=bool(getattr(attr, "is_hidden", False)),
                        format_string=getattr(attr, "format_string", None),
                        synonyms=attr.synonyms,
                    )
                )

            datasets.append(
                OSIDataset(
                    unique_name=concept.name,
                    source_table=concept.physical_table or concept.name,
                    label=concept.label or concept.name,
                    description=concept.description,
                    columns=cols,
                )
            )

            concept_hiers = getattr(concept, "hierarchies", None) or []
            if concept_hiers:
                osi_hiers: List[OSIHierarchy] = []
                for h in concept_hiers:
                    levels = [
                        OSILevel(
                            unique_name=lv.name,
                            label=lv.label or lv.name,
                            attribute=lv.attribute,
                        )
                        for lv in (getattr(h, "levels", None) or [])
                    ]
                    osi_hiers.append(
                        OSIHierarchy(
                            unique_name=h.name,
                            label=h.label or h.name,
                            description=getattr(h, "description", None),
                            is_hidden=bool(getattr(h, "is_hidden", False)),
                            levels=levels,
                        )
                    )
                dimensions.append(
                    OSIDimension(
                        unique_name=concept.name,
                        label=concept.label or concept.name,
                        description=concept.description,
                        dataset=concept.name,
                        hierarchies=osi_hiers,
                    )
                )

        by_key: Dict[str, DomainConcept] = {c.name.casefold(): c for c in federated.concepts.values()}

        # Convert Metrics (bound to a real concept/dataset, never to a domain name)
        for m in federated.metrics.values():
            has_sql = bool((m.sql_expression or "").strip())
            has_dax = bool((getattr(m, "dax_expression", None) or "").strip())
            if not has_sql and not has_dax:
                logger.info("Metric '%s' has no sql_expression/dax_expression (annotation-only); not compiled to OSI.", m.name)
                continue
            bound = cls._resolve_metric_concept(m, federated.concepts, by_key)
            if bound is None:
                logger.warning(
                    "Skipping metric '%s' in OSI conversion: ontology has no concepts to bind it to.",
                    m.name,
                )
                continue
            metrics.append(
                OSIMetric(
                    unique_name=m.name,
                    label=m.label or m.name,
                    dataset=bound.name,
                    expression=(getattr(m, "dax_expression", None) or m.sql_expression),
                    sql_expression=m.sql_expression,
                    description=m.description,
                    format_string=getattr(m, "format_string", None),
                    is_hidden=bool(getattr(m, "is_hidden", False)),
                    synonyms=m.synonyms,
                )
            )

        # Convert Relationships (columns come from the join expression)
        card_map = {
            CardinalityType.ONE_TO_ONE: OSICardinality.ONE_TO_ONE,
            CardinalityType.ONE_TO_MANY: OSICardinality.ONE_TO_MANY,
            CardinalityType.MANY_TO_ONE: OSICardinality.MANY_TO_ONE,
            CardinalityType.MANY_TO_MANY: OSICardinality.MANY_TO_MANY,
        }
        used_names: Dict[str, int] = {}
        for rel in federated.relationships:
            if rel.relationship_type != RelationshipType.JOIN and not (rel.join_expression or "").strip():
                continue
            from_c = by_key.get(rel.from_concept.casefold())
            to_c = by_key.get(rel.to_concept.casefold())
            label = rel.name or f"{rel.from_concept}->{rel.to_concept}"
            if from_c is None or to_c is None:
                logger.warning("Skipping relationship '%s' in OSI conversion: unknown concept.", label)
                continue

            joined = cls._parse_join_columns(rel, from_c, to_c)
            if joined is None:
                logger.warning(
                    "Skipping relationship '%s' in OSI conversion: no usable join_expression "
                    "and no shared primary-key column to infer one.",
                    label,
                )
                continue
            from_cols, to_cols = joined

            base = (
                f"REL_{_sanitize_name_part(from_c.name)}_{_sanitize_name_part(from_cols[0])}"
                f"__{_sanitize_name_part(to_c.name)}_{_sanitize_name_part(to_cols[0])}"
            )
            used_names[base] = used_names.get(base, 0) + 1
            rel_name = base if used_names[base] == 1 else f"{base}_{used_names[base]}"

            cfd_raw = str(getattr(rel, "cross_filter_direction", "") or "single").strip().lower()
            cfd = OSICrossFilterDirection.BOTH if cfd_raw in ("both", "bi", "bidirectional") else OSICrossFilterDirection.SINGLE

            relationships.append(
                OSIRelationship(
                    unique_name=rel_name,
                    from_dataset=from_c.name,
                    to_dataset=to_c.name,
                    from_columns=from_cols,
                    to_columns=to_cols,
                    cardinality=card_map.get(rel.cardinality, OSICardinality.MANY_TO_ONE),
                    cross_filter_direction=cfd,
                    is_active=bool(getattr(rel, "is_active", True)),
                )
            )

        # Enforce PRD boundary cap: at most 75 relationships per model
        if len(relationships) > 75:
            active_rels = [r for r in relationships if r.is_active]
            inactive_rels = [r for r in relationships if not r.is_active]
            relationships = (active_rels + inactive_rels)[:75]

        return OSIModel(
            unique_name=model_name,
            label=f"{model_name.replace('_', ' ').title()}",
            description="Federated Enterprise Ontology compiled to OSI Intermediate Model",
            datasets=datasets,
            metrics=metrics,
            dimensions=dimensions,
            relationships=relationships,
        )

    @staticmethod
    def _merge_description(existing: Any, bi_value: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
        """Return (description, bi_description) for a BI-backed item on re-sync.

        The user's text wins. An existing description that is empty or equal to
        the previous BI baseline was never edited, so it follows the new BI text.
        Legacy items (no baseline recorded) keep their description when non-empty.
        """
        bi_value = bi_value or None
        if existing is None:
            return bi_value, bi_value
        cur = existing.description or None
        prev_bi = getattr(existing, "bi_description", None)
        if cur is None:
            return bi_value, bi_value
        if prev_bi is not None and cur == prev_bi:
            return bi_value, bi_value  # unedited BI text -> refresh
        return cur, bi_value  # user-edited (or legacy) -> keep

    @staticmethod
    def _union(*lists: Optional[List[str]]) -> List[str]:
        out: List[str] = []
        seen: set = set()
        for lst in lists:
            for v in lst or []:
                t = str(v or "").strip()
                if t and t.casefold() not in seen:
                    seen.add(t.casefold())
                    out.append(t)
        return out

    @staticmethod
    def _to_logical_id(raw: str) -> str:
        """Table alias / metric name (IdentifierSanitizer.to_alias)."""
        from semabridge.utils.identifiers import IdentifierSanitizer
        return IdentifierSanitizer().to_alias(str(raw or "").strip() or "COL")

    @staticmethod
    def _to_dimension_name(raw: str) -> str:
        """A column's DIMENSION / FACT name in the semantic view: the emitter's
        semantic-name rule (sanitize_semantic_alias), so 'Date' -> DATE."""
        from semabridge.utils.identifiers import IdentifierSanitizer
        return IdentifierSanitizer().sanitize_semantic_alias(str(raw or "").strip() or "COL")

    @classmethod
    def _extract_semantic_view_metadata(cls, ddl: Optional[str]) -> Dict[str, Any]:
        """Extract deployed view name, table aliases, logical dim/metric names, and NULL reasons from DDL."""
        meta: Dict[str, Any] = {
            "view_name": None,
            "tables": {},      # norm_key -> table_alias
            "dims": {},        # (table_alias_upper, norm_col_key) -> logical_dim_name
            "metrics": {},     # norm_metric_key -> (table_alias, logical_metric_name, null_reason)
        }
        if not ddl or not isinstance(ddl, str):
            return meta

        hdr = re.search(r"CREATE\s+(?:OR\s+REPLACE\s+)?SEMANTIC\s+VIEW\s+([^\s(]+)", ddl, re.I)
        if hdr:
            raw_vn = hdr.group(1).strip()
            parts = [p.strip().strip('"') for p in raw_vn.split(".") if p.strip()]
            meta["view_name"] = ".".join(parts) if parts else raw_vn

        def _norm(val: str) -> str:
            return re.sub(r"[^a-z0-9]+", "", str(val or "").casefold())

        def _extract_block(keyword: str) -> str:
            m = re.search(rf"\b{keyword}\s*\(", ddl, re.I)
            if not m:
                return ""
            start = m.end()
            depth = 1
            in_sq = False
            i = start
            n = len(ddl)
            while i < n and depth > 0:
                ch = ddl[i]
                if in_sq:
                    if ch == "'":
                        if i + 1 < n and ddl[i + 1] == "'":
                            i += 2
                            continue
                        in_sq = False
                else:
                    if ch == "'":
                        in_sq = True
                    elif ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth -= 1
                        if depth == 0:
                            return ddl[start:i]
                i += 1
            return ""

        for line in _extract_block("TABLES").splitlines():
            tm = re.match(r"^\s*([A-Za-z0-9_]+)\s+AS\s+([^\s,(]+)", line, re.I)
            if tm:
                t_alias = tm.group(1).strip()
                phys_parts = [p.strip().strip('"') for p in tm.group(2).split(".") if p.strip()]
                phys_tbl = phys_parts[-1] if phys_parts else t_alias
                meta["tables"][_norm(t_alias)] = t_alias
                meta["tables"][_norm(phys_tbl)] = t_alias

        for line in _extract_block("DIMENSIONS").splitlines():
            dm = re.match(
                r'^\s*(PRIVATE\s+)?([A-Za-z0-9_]+)\."?([^"\s]+)"?\s+AS\s+([A-Za-z0-9_]+)\."?([^"\s,)]+)"?',
                line,
                re.I,
            )
            if dm and not dm.group(1):
                t_alias = dm.group(2).strip()
                logical_col = dm.group(3).strip()
                phys_col = dm.group(5).strip()
                tu = t_alias.upper()
                meta["dims"][(tu, _norm(phys_col))] = logical_col
                meta["dims"][(tu, _norm(logical_col))] = logical_col
                syn_m = re.search(r"WITH\s+SYNONYMS\s*=\s*\(([^)]+)\)", line, re.I)
                if syn_m:
                    for s in re.findall(r"'((?:[^']|'')*)'", syn_m.group(1)):
                        meta["dims"].setdefault((tu, _norm(s.replace("''", "'"))), logical_col)

        for line in _extract_block("METRICS").splitlines():
            mm = re.match(r'^\s*(PRIVATE\s+)?([A-Za-z0-9_]+)\."?([^"\s]+)"?\s+AS\s+(.+?)\s*,?\s*$', line, re.I)
            if not mm:
                continue
            is_priv = bool(mm.group(1))
            t_alias = mm.group(2).strip()
            logical_m = mm.group(3).strip()
            rhs = mm.group(4).strip()
            null_reason: Optional[str] = None
            if is_priv:
                null_reason = "Marked PRIVATE in deployed semantic view"
            elif re.match(r"^(?:CAST\s*\(\s*NULL\b|NULL\b)", rhs, re.I):
                cm = re.search(r"\bCOMMENT\s*=\s*'((?:[^']|'')*)'", rhs, re.I)
                null_reason = (cm.group(1).replace("''", "'") if cm else "Compiled as NULL placeholder during deployment")
            from semabridge.ontology.models import strip_ddl_clauses
            clean_rhs = strip_ddl_clauses(rhs)
            meta["metrics"][_norm(logical_m)] = (t_alias, logical_m, null_reason, clean_rhs)
            syn_m = re.search(r"WITH\s+SYNONYMS\s*=\s*\(([^)]+)\)", line, re.I)
            if syn_m:
                for s in re.findall(r"'((?:[^']|'')*)'", syn_m.group(1)):
                    meta["metrics"].setdefault(_norm(s.replace("''", "'")), (t_alias, logical_m, null_reason, clean_rhs))

        return meta

    @classmethod
    def from_osi_model(
        cls,
        model: OSIModel,
        domain_name: Optional[str] = None,
        existing_ontology: Optional[DomainOntology] = None,
        report: Optional[Dict[str, List[str]]] = None,
        semantic_view_ddl: Optional[str] = None,
        semantic_view_name: Optional[str] = None,
        deployment_error: Optional[str] = None,
    ) -> DomainOntology:
        """Convert an OSIModel into a DomainOntology, MERGING into ``existing_ontology``.

        Re-sync semantics (nothing a user entered is lost):
        * BI items (origin="bi") are refreshed from the model: physical table,
          data types, formula, BI description (unless the user edited it); BI
          synonyms are unioned with the user's synonyms;
        * user-authored fields (label, business rules, steward, tags, concept
          type, maps_to, synonyms, edited descriptions) are kept;
        * user-added items (origin "user"/unset and absent from BI) are kept;
        * new BI items are added;
        * BI items that disappeared from the model are kept and marked
          ``stale: true`` (listed in ``report['stale']``), never deleted.

        ``report`` (optional dict) receives lists: added, updated, stale, kept_user.
        """
        rep: Dict[str, List[str]] = report if report is not None else {}
        for k in ("added", "updated", "stale", "kept_user"):
            rep.setdefault(k, [])
        union = cls._union
        sv_meta = cls._extract_semantic_view_metadata(semantic_view_ddl)
        resolved_sv_name = (
            semantic_view_name
            or sv_meta.get("view_name")
            or (existing_ontology.semantic_view_name if existing_ontology else None)
        )
        if resolved_sv_name:
            _double_q = re.search(r'(\b[\w$]+\.[\w$]+)\.(?:")?\1\b', resolved_sv_name, re.I)
            if _double_q:
                resolved_sv_name = re.sub(r'(\b[\w$]+\.[\w$]+)\.(?:")?\1\b', r'\1', resolved_sv_name, flags=re.I).replace('"', '')

        def _norm_key(val: str) -> str:
            return re.sub(r"[^a-z0-9]+", "", str(val or "").casefold())

        domain = (
            (existing_ontology.domain if existing_ontology else None)
            or domain_name or model.label or model.unique_name or "Enterprise"
        )
        existing_concepts: Dict[str, DomainConcept] = {}
        existing_metrics: Dict[str, DomainMetric] = {}
        existing_rels: List[DomainRelationship] = []
        if existing_ontology:
            existing_concepts = {c.name.casefold(): c for c in existing_ontology.concepts}
            existing_metrics = {m.name.casefold(): m for m in existing_ontology.metrics}
            existing_rels = list(existing_ontology.relationships)

        osi_to_sql_type = {
            OSIDataType.STRING: "VARCHAR",
            OSIDataType.INTEGER: "INTEGER",
            OSIDataType.DECIMAL: "DECIMAL(18,2)",
            OSIDataType.FLOAT: "FLOAT",
            OSIDataType.BOOLEAN: "BOOLEAN",
            OSIDataType.DATE: "DATE",
            OSIDataType.DATETIME: "TIMESTAMP_NTZ",
            OSIDataType.TIME: "TIME",
            OSIDataType.BINARY: "BINARY",
            OSIDataType.VARIANT: "VARIANT",
            OSIDataType.UNKNOWN: "VARCHAR",
        }

        # 1. Datasets -> Concepts
        new_concepts: Dict[str, DomainConcept] = {}
        for ds in model.datasets:
            c_key = ds.unique_name.casefold()
            if c_key in new_concepts:
                continue
            exist_c = existing_concepts.get(c_key)
            ds_logical = (
                sv_meta["tables"].get(_norm_key(ds.unique_name))
                or sv_meta["tables"].get(_norm_key(ds.source_table or ""))
                or (exist_c.logical_name if exist_c and exist_c.logical_name else None)
                or cls._to_logical_id(ds.unique_name)
            )

            existing_attrs = {a.name.casefold(): a for a in (exist_c.attributes if exist_c else [])}
            attrs: List[DomainAttribute] = []
            bi_attr_keys: set = set()
            for col in ds.columns:
                a_key = col.unique_name.casefold()
                if a_key in bi_attr_keys:
                    continue
                bi_attr_keys.add(a_key)
                exist_a = existing_attrs.get(a_key)
                desc, bi_desc = cls._merge_description(exist_a, col.description)
                # A stored COL_DATE for 'Date' is only the old automatic
                # dimension name; the view now names it DATE.
                exist_logical = exist_a.logical_name if exist_a and exist_a.logical_name else None
                if exist_logical and is_legacy_auto_column_name(col.unique_name, exist_logical):
                    exist_logical = None
                col_logical = (
                    sv_meta["dims"].get((ds_logical.upper(), _norm_key(col.source_column or col.unique_name)))
                    or sv_meta["dims"].get((ds_logical.upper(), _norm_key(col.unique_name)))
                    or exist_logical
                    or cls._to_dimension_name(col.unique_name)
                )
                attrs.append(
                    DomainAttribute(
                        name=exist_a.name if exist_a else col.unique_name,
                        logical_name=col_logical,
                        data_type=osi_to_sql_type.get(col.data_type, "VARCHAR"),
                        description=desc,
                        is_primary_key=exist_a.is_primary_key if exist_a else col.is_key,
                        is_hidden=bool(getattr(col, "is_hidden", False)),
                        format_string=getattr(col, "format_string", None),
                        synonyms=union(exist_a.synonyms if exist_a else [], col.synonyms),
                        sample_values=union(exist_a.sample_values if exist_a else [], getattr(col, "sample_values", []) or []),
                        maps_to=exist_a.maps_to if exist_a else [],
                        origin="bi",
                        stale=False,
                        bi_description=bi_desc,
                    )
                )
            for a_key, exist_a in existing_attrs.items():
                if a_key in bi_attr_keys:
                    continue
                if exist_a.origin == "bi":
                    if not exist_a.stale:
                        rep["stale"].append(f"attribute {ds.unique_name}.{exist_a.name}")
                    attrs.append(exist_a.model_copy(update={"stale": True}))
                else:
                    rep["kept_user"].append(f"attribute {ds.unique_name}.{exist_a.name}")
                    attrs.append(exist_a)

            inferred_type = ConceptType.ENTITY if ds.is_fact else ConceptType.DIMENSION
            bi_syns: List[str] = list(getattr(ds, "synonyms", None) or [])
            # A label that only re-spaces the technical name ("FACT_SALES" ->
            # "fact sales") is not a real synonym.
            if (
                ds.label
                and ds.label.casefold() != ds.unique_name.casefold()
                and " ".join(ds.label.split()).casefold() != ds.unique_name.replace("_", " ").casefold()
            ):
                bi_syns.append(ds.label)
            desc, bi_desc = cls._merge_description(exist_c, ds.description)

            ds_hierarchies: List[DomainHierarchy] = []
            seen_h: set[str] = set()
            for dim in (getattr(model, "dimensions", None) or []):
                if (getattr(dim, "dataset", "") or "").casefold() != ds.unique_name.casefold():
                    continue
                for h in (getattr(dim, "hierarchies", None) or []):
                    hk = (h.unique_name or "").casefold()
                    if not hk or hk in seen_h:
                        continue
                    seen_h.add(hk)
                    ds_hierarchies.append(
                        DomainHierarchy(
                            name=h.unique_name,
                            label=getattr(h, "label", None) or h.unique_name,
                            description=getattr(h, "description", None),
                            is_hidden=bool(getattr(h, "is_hidden", False)),
                            levels=[
                                DomainHierarchyLevel(
                                    name=lv.unique_name,
                                    label=getattr(lv, "label", None) or lv.unique_name,
                                    attribute=lv.attribute,
                                )
                                for lv in (getattr(h, "levels", None) or [])
                            ],
                            origin="bi",
                        )
                    )
            if not ds_hierarchies and exist_c and getattr(exist_c, "hierarchies", None):
                ds_hierarchies = list(exist_c.hierarchies)

            new_concepts[c_key] = DomainConcept(
                name=exist_c.name if exist_c else ds.unique_name,
                logical_name=ds_logical,
                label=exist_c.label if (exist_c and exist_c.label) else (ds.label or ds.unique_name),
                concept_type=exist_c.concept_type if exist_c else inferred_type,
                domain=domain,
                description=desc,
                synonyms=union(exist_c.synonyms if exist_c else [], bi_syns),
                business_rules=exist_c.business_rules if exist_c else [],
                filter_expression=exist_c.filter_expression if exist_c else None,
                data_steward=exist_c.data_steward if exist_c else None,
                source_dataset=exist_c.source_dataset if exist_c else None,
                physical_table=ds.source_table or ds.unique_name,
                attributes=attrs,
                hierarchies=ds_hierarchies,
                tags=exist_c.tags if exist_c else [],
                maps_to=exist_c.maps_to if exist_c else [],
                origin="bi",
                stale=False,
                bi_description=bi_desc,
            )
            rep["updated" if exist_c else "added"].append(f"concept {ds.unique_name}")

        concepts: List[DomainConcept] = []
        for c_key, exist_c in existing_concepts.items():
            if c_key in new_concepts:
                concepts.append(new_concepts.pop(c_key))
            elif exist_c.origin == "bi":
                if not exist_c.stale:
                    rep["stale"].append(f"concept {exist_c.name}")
                concepts.append(exist_c.model_copy(update={"stale": True}))
            else:
                rep["kept_user"].append(f"concept {exist_c.name}")
                concepts.append(exist_c)
        concepts.extend(new_concepts.values())

        # 2. Metrics
        new_metrics: Dict[str, DomainMetric] = {}
        # BI measures a user-authored metric already binds via maps_to (e.g. the
        # copies merged into one metric by the wizard's Ontology step) are owned
        # by that metric: re-sync must not re-add them as separate metrics.
        bound_by_user: set = set()
        for exist in existing_metrics.values():
            if exist.origin == "bi":
                continue
            for binding in exist.maps_to:
                for key in (binding, binding.split(".")[-1]):
                    k = str(key or "").strip().casefold()
                    if k and k != exist.name.casefold():
                        bound_by_user.add(k)
        for m in model.metrics:
            m_key = m.unique_name.casefold()
            if m_key in new_metrics:
                continue
            if m_key in bound_by_user and m_key not in existing_metrics:
                continue
            exist_m = existing_metrics.get(m_key)

            # Separate compiled SQL expression from raw DAX formula:
            # - sql_expr: snowflake/databricks SQL generated during model compilation
            # - dax_expr: original Power BI DAX formula preserved for lineage / inspection
            sql_expr = getattr(m, "sql_expression", None)
            dax_expr = getattr(m, "expression", None)
            agg_fn = (m.aggregation.value if hasattr(m.aggregation, "value") else str(m.aggregation)).upper()
            calc_expr = sql_expr

            # Fallback AST translation: if the snapshot has no pre-compiled sql_expression,
            # translate the DAX formula to Snowflake SQL via AST parser so the ontology gets valid SQL instead of DAX.
            if not calc_expr and dax_expr:
                try:
                    from semabridge.converter.dax_ast_parser import try_ast_translate
                    ast_sql = try_ast_translate(dax_expr, m.dataset or "")
                    if ast_sql:
                        calc_expr = ast_sql
                except Exception:
                    pass

            if not calc_expr and m.source_column:
                # Raw columns get their aggregation function applied, complex calculations remain NONE/CUSTOM
                calc_expr = m.source_column if agg_fn in ("NONE", "CUSTOM") else f"{agg_fn}({m.source_column})"
            # Do not coerce NONE to SUM: calculated metrics, ratios, and percentages must retain NONE/CUSTOM
            agg_type = "NONE" if agg_fn in ("NONE", "CUSTOM") else agg_fn
            user_formula = bool(exist_m and exist_m.origin != "bi" and exist_m.sql_expression)
            desc, bi_desc = cls._merge_description(exist_m, m.description)

            # Domain-agnostic metadata propagation: inherit synonyms strictly from source BI metadata
            # without synthetic title-casing whenever genuine source labels/synonyms exist
            metric_synonyms = list(m.synonyms or [])
            orig_name = getattr(m, "original_name", None)
            if orig_name and orig_name not in metric_synonyms:
                metric_synonyms.append(orig_name)
            synthetic_title = m.unique_name.replace("_", " ").title() if "_" in m.unique_name else None
            if m.label and m.label not in metric_synonyms:
                if not synthetic_title or m.label.casefold() != synthetic_title.casefold():
                    metric_synonyms.append(m.label)

            sv_m_entry = (
                sv_meta["metrics"].get(_norm_key(m.unique_name))
                or sv_meta["metrics"].get(_norm_key(orig_name or ""))
                or sv_meta["metrics"].get(_norm_key(m.label or ""))
            )
            m_logical = (
                sv_m_entry[1]
                if sv_m_entry
                else (exist_m.logical_name if exist_m and exist_m.logical_name else cls._to_logical_id(m.unique_name))
            )
            m_deploy_reason = sv_m_entry[2] if sv_m_entry else (exist_m.deploy_reason if exist_m else None)
            if sv_m_entry and sv_m_entry[2] and not user_formula:
                # Metric compiled to NULL placeholder or PRIVATE in deployed DDL: mark unanswerable with reason
                calc_expr = None
            m_concept = m.dataset or (exist_m.concept if exist_m else None)
            if sv_m_entry:
                deployed_c = next(
                    (c_obj.name for c_obj in concepts if (c_obj.logical_name or "").upper() == sv_m_entry[0].upper()),
                    None,
                )
                if deployed_c:
                    m_concept = deployed_c

            metric_name_ref = exist_m.name if exist_m else m.unique_name
            merged_syns = cls._strip_synthetic_title_synonyms(
                union(exist_m.synonyms if exist_m else [], metric_synonyms),
                metric_name_ref,
                [orig_name, m.label],
            )
            human_label = (
                orig_name
                or (
                    m.label
                    if m.label
                    and m.label != m.unique_name
                    and (not synthetic_title or m.label.casefold() != synthetic_title.casefold())
                    else None
                )
            )
            exist_label_is_synth = bool(
                exist_m
                and exist_m.label
                and exist_m.origin != "user"
                and synthetic_title
                and exist_m.label.casefold() == synthetic_title.casefold()
                and human_label
            )
            resolved_label = (
                exist_m.label
                if (exist_m and exist_m.label and not exist_label_is_synth)
                else (human_label or m.unique_name)
            )

            if (getattr(model, "source_platform", None) or "").lower() == "snowflake" and sql_expr and dax_expr == sql_expr:
                dax_expr = None

            m_nab = getattr(m, "non_additive_dimension", None)
            if isinstance(m_nab, (tuple, list)):
                m_nab_str = ".".join(str(x) for x in m_nab if x) or None
            else:
                m_nab_str = str(m_nab) if m_nab else (getattr(exist_m, "non_additive_dimension", None) if exist_m else None)
            m_adv_cats = list(getattr(m, "advisory_categories", None) or (getattr(exist_m, "advisory_categories", None) if exist_m else None) or [])
            m_adv_notes = list(getattr(m, "advisory_notes", None) or (getattr(exist_m, "advisory_notes", None) if exist_m else None) or [])

            new_metrics[m_key] = DomainMetric(
                name=metric_name_ref,
                logical_name=m_logical,
                label=resolved_label,
                description=desc,
                sql_expression=exist_m.sql_expression if user_formula else calc_expr,
                dax_expression=getattr(exist_m, "dax_expression", None) or dax_expr,
                deploy_reason=m_deploy_reason,
                format_string=getattr(m, "format_string", None) or (getattr(exist_m, "format_string", None) if exist_m else None),
                is_hidden=bool(getattr(m, "is_hidden", False)),
                aggregation_type=exist_m.aggregation_type if user_formula else agg_type,
                grain=exist_m.grain if exist_m else [],
                synonyms=merged_syns,
                business_rules=exist_m.business_rules if exist_m else [],
                filter_expression=exist_m.filter_expression if exist_m else None,
                derives_from=exist_m.derives_from if exist_m else [],
                data_steward=(exist_m.data_steward if (exist_m and exist_m.data_steward) else (m.business_owner or None)),
                domain=domain,
                concept=m_concept,
                semantic_view_name=resolved_sv_name or (exist_m.semantic_view_name if exist_m else None),
                non_additive_dimension=m_nab_str,
                advisory_categories=m_adv_cats,
                advisory_notes=m_adv_notes,
                tags=exist_m.tags if exist_m else [],
                maps_to=exist_m.maps_to if exist_m else [],
                origin="bi",
                is_synthesized=(
                    bool(getattr(m, "is_synthesized", None))
                    if getattr(m, "is_synthesized", None) is not None
                    else bool(getattr(exist_m, "is_synthesized", False) if exist_m else False)
                ),
                stale=False,
                bi_description=bi_desc,
            )
            rep["updated" if exist_m else "added"].append(f"metric {m.unique_name}")

        metrics: List[DomainMetric] = []
        for m_key, exist_m in existing_metrics.items():
            if m_key in new_metrics:
                metrics.append(new_metrics.pop(m_key))
            elif exist_m.origin == "bi":
                if not exist_m.stale:
                    rep["stale"].append(f"metric {exist_m.name}")
                metrics.append(exist_m.model_copy(update={"stale": True}))
            else:
                rep["kept_user"].append(f"metric {exist_m.name}")
                metrics.append(exist_m)
        metrics.extend(new_metrics.values())

        from semabridge.utils.synonyms import disambiguate_metric_synonyms
        metrics, syn_colls = disambiguate_metric_synonyms(metrics, view_name=domain)
        if syn_colls:
            rep.setdefault("synonym_collisions", []).extend(syn_colls)

        # A metric concept must stay resolvable inside the domain (validation rule).
        concept_names = {c.name.casefold() for c in concepts}
        for i, met in enumerate(metrics):
            if met.concept and met.concept.casefold() not in concept_names:
                rep["stale"].append(
                    f"metric {met.name}: concept '{met.concept}' no longer exists; binding removed"
                )
                metrics[i] = met.model_copy(update={"concept": None})

        # 3. Relationships (keyed by endpoints)
        card_rev_map = {
            OSICardinality.ONE_TO_ONE: CardinalityType.ONE_TO_ONE,
            OSICardinality.ONE_TO_MANY: CardinalityType.ONE_TO_MANY,
            OSICardinality.MANY_TO_ONE: CardinalityType.MANY_TO_ONE,
            OSICardinality.MANY_TO_MANY: CardinalityType.MANY_TO_MANY,
        }

        # Disambiguate relationships between identical tables (e.g., role-playing or active vs inactive keys)
        # by including normalized join expression and relationship unique name in the composite lookup key.
        def _rkey(a: str, b: str, join_expr: Optional[str] = None, name: Optional[str] = None) -> str:
            norm_expr = (join_expr or "").replace(" ", "").casefold()
            if norm_expr:
                return f"{a.casefold()}->{b.casefold()}[{norm_expr}]"
            if name:
                return f"{a.casefold()}->{b.casefold()}#{name.casefold()}"
            return f"{a.casefold()}->{b.casefold()}"

        first_existing: Dict[str, DomainRelationship] = {}
        for r in existing_rels:
            k = _rkey(r.from_concept, r.to_concept, r.join_expression, r.name)
            first_existing.setdefault(k, r)
            first_existing.setdefault(f"{r.from_concept.casefold()}->{r.to_concept.casefold()}", r)

        new_rels: Dict[str, DomainRelationship] = {}
        matched_existing_to_rkey: Dict[int, str] = {}
        for rel in model.relationships:
            # Quote column identifiers that contain whitespace (e.g. Cases."Case Created On")
            def _qcol(c: str) -> str:
                return f'"{c}"' if " " in c and not c.startswith('"') else c

            pairs = [f"{rel.from_dataset}.{_qcol(fc)} = {rel.to_dataset}.{_qcol(tc)}" for fc, tc in zip(rel.from_columns, rel.to_columns)]
            join_expr = " AND ".join(pairs) if pairs else None
            r_key = _rkey(rel.from_dataset, rel.to_dataset, join_expr, rel.unique_name)
            if r_key in new_rels:
                continue
            exist_r = first_existing.get(r_key)
            if not exist_r:
                # Only fall back to endpoint-only matching if that existing relationship hasn't already been claimed
                cand = first_existing.get(f"{rel.from_dataset.casefold()}->{rel.to_dataset.casefold()}")
                if cand and id(cand) not in matched_existing_to_rkey:
                    exist_r = cand
            if exist_r and id(exist_r) not in matched_existing_to_rkey:
                matched_existing_to_rkey[id(exist_r)] = r_key
            user_r = bool(exist_r and exist_r.origin != "bi")
            card = card_rev_map.get(rel.cardinality, CardinalityType.MANY_TO_ONE)
            cfd_val = getattr(rel, "cross_filter_direction", None)
            cfd_str = (cfd_val.value if hasattr(cfd_val, "value") else str(cfd_val)) if cfd_val else None
            new_rels[r_key] = DomainRelationship(
                name=exist_r.name if (exist_r and exist_r.name) else rel.unique_name,
                from_concept=rel.from_dataset,
                to_concept=rel.to_dataset,
                cardinality=exist_r.cardinality if user_r else card,
                relationship_type=exist_r.relationship_type if exist_r else RelationshipType.JOIN,
                join_expression=(exist_r.join_expression if (user_r and exist_r.join_expression) else join_expr),
                predicate_label=exist_r.predicate_label if exist_r else None,
                cross_filter_direction=(getattr(exist_r, "cross_filter_direction", None) if user_r else cfd_str),
                # Preserve relationship activity flag (is_active) from the BI model
                is_active=getattr(exist_r, "is_active", None) if user_r else getattr(rel, "is_active", True),
                origin="bi",
            )

        relationships: List[DomainRelationship] = []
        for r in existing_rels:
            k = _rkey(r.from_concept, r.to_concept, r.join_expression, r.name)
            matched_rkey = matched_existing_to_rkey.get(id(r))
            if matched_rkey and matched_rkey in new_rels:
                relationships.append(new_rels.pop(matched_rkey))
            elif k in new_rels and first_existing.get(k) is r:
                relationships.append(new_rels.pop(k))
            elif r.origin == "bi":
                if not r.stale:
                    rep["stale"].append(f"relationship {r.name or k}")
                relationships.append(r.model_copy(update={"stale": True}))
            else:
                relationships.append(r)
        relationships.extend(new_rels.values())

        used_rel_names: set = set()
        deduped: List[DomainRelationship] = []
        for r in relationships:
            if r.name and r.name.casefold() in used_rel_names:
                base, n = r.name, 2
                while f"{base}_{n}".casefold() in used_rel_names:
                    n += 1
                r = r.model_copy(update={"name": f"{base}_{n}"})
            if r.name:
                used_rel_names.add(r.name.casefold())
            deduped.append(r)

        result = DomainOntology(
            domain=domain,
            id=existing_ontology.id if existing_ontology else None,
            owner=existing_ontology.owner if existing_ontology else None,
            version=existing_ontology.version if existing_ontology else "1.0.0",
            description=(
                existing_ontology.description
                if (existing_ontology and existing_ontology.description)
                else model.description
            ),
            semantic_view_name=resolved_sv_name,
            source_project_id=existing_ontology.source_project_id if existing_ontology else None,
            source_model_id=existing_ontology.source_model_id if existing_ontology else None,
            source_model_name=existing_ontology.source_model_name if existing_ontology else None,
            deployment_error=deployment_error or (existing_ontology.deployment_error if existing_ontology else None),
            concepts=concepts,
            metrics=metrics,
            relationships=deduped,
            policies=list(existing_ontology.policies) if existing_ontology else [],
        )
        cls._auto_infer_metric_dependencies(result)
        return result

    @staticmethod
    def dump_domain_yaml(domain_ontology: DomainOntology) -> str:
        """Serialize a DomainOntology to clean YAML string."""
        raw_dict = domain_ontology.model_dump(mode="json", exclude_none=True)

        def _prune(node: Any) -> Any:
            # Drop bookkeeping noise (stale: false, empty maps_to/derives_from/policies, default JOIN type) to keep files readable.
            if isinstance(node, dict):
                return {
                    k: _prune(v) for k, v in node.items()
                    if not (k == "stale" and v is False)
                    and not (k == "maps_to" and not v)
                    and not (k == "derives_from" and not v)
                    and not (k == "advisory_categories" and not v)
                    and not (k == "advisory_notes" and not v)
                    and not (k == "policies" and not v)
                    and not (k == "relationship_type" and v == "JOIN")
                }
            if isinstance(node, list):
                return [_prune(v) for v in node]
            return node

        return yaml.safe_dump(_prune(raw_dict), sort_keys=False, indent=2, allow_unicode=True)
