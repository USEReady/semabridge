"""
OSI to SML Converter.

Converts OSI (Open Semantic Interchange) canonical models into the SML (Semantic Modeling Language)
intermediate representation, applying semantic enrichment like DAX translation.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, Iterable, List, Optional, Set
from semabridge.core.interfaces import BaseConverter
from semabridge.core.exceptions import ConversionError
from semabridge.connectors.dataset_classification_keywords import is_calendar_like_name
from semabridge.intermediate.models import (
    OSIModel,
    OSIDataset,
    OSIColumn,
    OSIMetric,
    OSIDimension,
    OSIRelationship,
    OSIAttribute,
    OSIHierarchy,
    OSILevel,
    OSIDataType,
    OSIAggregationType,
    OSICardinality,
    OSICrossFilterDirection,
)
from semabridge.sml.models import (
    SMLModel,
    SMLDataset,
    SMLColumn,
    SMLMetric,
    SMLRelationship,
    SMLDimension,
    SMLAttribute,
    SMLHierarchy,
    SMLLevel,
    DataType as SMLDataType,
    AggregationType as SMLAggregationType,
    Cardinality as SMLCardinality,
    CrossFilterDirection as SMLCrossFilterDirection,
    SourcePlatform,
)
from semabridge.converter.dax_translator import DAXTranslator
from semabridge.converter.dax_ast_parser import (
    ADVISORY_CATEGORY_LAG_PERIOD_UNSHIFTED_FALLBACK,
    ADVISORY_NOTE_LAG_PERIOD_UNSHIFTED_FALLBACK,
    ADVISORY_CATEGORY_CALCULATE_FILTER_SEMANTICS,
    ADVISORY_NOTE_CALCULATE_FILTER_SEMANTICS,
    ADVISORY_CATEGORY_DISCONNECTED_SELECTOR_DECOMPOSED,
    ADVISORY_CATEGORY_TI_ANCHORED_TO_CURRENT_DATE,
    ADVISORY_NOTE_TI_ANCHORED_TO_CURRENT_DATE,
    ADVISORY_CATEGORY_CLOSING_BALANCE_NON_ADDITIVE,
    ADVISORY_NOTE_CLOSING_BALANCE_NON_ADDITIVE,
)
from semabridge.connectors.inference_engine import SmlInferenceEngine
from semabridge.connectors.measure_detector import MeasureDetector
from semabridge.utils.logger import get_logger
from semabridge.utils.naming import to_alias

logger = get_logger(__name__)

# Maps translation.advisory_categories entries to the advisory_notes text
# appended in lockstep (advisory_notes/advisory_categories are same-index
# parallel lists -- see SMLMetric.advisory_categories docstring).
_TRANSLATION_ADVISORY_NOTES = {
    ADVISORY_CATEGORY_LAG_PERIOD_UNSHIFTED_FALLBACK: ADVISORY_NOTE_LAG_PERIOD_UNSHIFTED_FALLBACK,
    ADVISORY_CATEGORY_CALCULATE_FILTER_SEMANTICS: ADVISORY_NOTE_CALCULATE_FILTER_SEMANTICS,
    ADVISORY_CATEGORY_TI_ANCHORED_TO_CURRENT_DATE: ADVISORY_NOTE_TI_ANCHORED_TO_CURRENT_DATE,
    ADVISORY_CATEGORY_CLOSING_BALANCE_NON_ADDITIVE: ADVISORY_NOTE_CLOSING_BALANCE_NON_ADDITIVE,
}


def _apply_translation_advisories(metric: SMLMetric, translation: DAXTranslation) -> None:
    """Mirror translation.advisory_categories onto metric.advisory_categories/notes.

    Idempotent (checked by category membership) so re-running a convergence
    pass over an already-translated metric doesn't duplicate entries.
    """
    for category in translation.advisory_categories or []:
        if category in metric.advisory_categories:
            continue
        metric.advisory_categories.append(category)
        metric.advisory_notes.append(_TRANSLATION_ADVISORY_NOTES.get(category, category))


class OSIToSMLConverter(BaseConverter):
    """
    Transforms OSI Model into SML Model with semantic enrichment.
    """

    def __init__(self, drop_ledger: Optional["DropLedger"] = None):
        from semabridge.core.drop_ledger import DropLedger

        self.dax_translator = DAXTranslator()
        self.drop_ledger = drop_ledger if drop_ledger is not None else DropLedger()

    def to_osi(self, sml_model: SMLModel) -> OSIModel:
        """
        Convert SMLModel object to OSIModel object.
        
        Delegates to SMLToOSIConverter for the actual conversion.
        This method exists to satisfy the BaseConverter interface.
        
        Args:
            sml_model: SMLModel object
            
        Returns:
            OSIModel object
        """
        from semabridge.converter.sml_to_osi import SMLToOSIConverter
        return SMLToOSIConverter().to_osi(sml_model)

    def convert(
        self,
        osi_model: OSIModel,
        row_counts: Optional[Dict[str, int]] = None,
    ) -> SMLModel:
        """Alias for from_osi to provide uniform convert interface."""
        return self.from_osi(osi_model, row_counts=row_counts)

    def to_sml(
        self,
        osi_model: OSIModel,
        row_counts: Optional[Dict[str, int]] = None,
    ) -> SMLModel:
        """Alias for from_osi to provide explicit to_sml interface."""
        return self.from_osi(osi_model, row_counts=row_counts)

    def from_osi(
        self,
        osi_model: OSIModel,
        row_counts: Optional[Dict[str, int]] = None,
    ) -> SMLModel:
        """
        Convert OSIModel object to SMLModel object.

        Args:
            osi_model: OSIModel object

        Returns:
            SMLModel object
        """
        try:
            sml = SMLModel(
                unique_name=osi_model.unique_name,
                label=osi_model.label,
                description=osi_model.description or "",
                source_system=osi_model.source_platform or "unknown",
                source_platform=SourcePlatform.FABRIC if osi_model.source_platform == "fabric" else SourcePlatform.SNOWFLAKE,
                version=osi_model.version,
                security_roles=list((osi_model.metadata or {}).get("security_roles") or []),
            )

            # 1. Convert Datasets (with deterministic, ledgered disambiguation
            # of column names that collide once sanitized to Snowflake
            # identifiers, e.g. "Sales Amount" vs "Sales_Amount").
            column_renames: Dict[str, Dict[str, str]] = {}
            for osi_ds in osi_model.datasets:
                sml_ds, renames = self._convert_dataset_with_renames(osi_ds)
                sml.datasets.append(sml_ds)
                if renames:
                    column_renames[osi_ds.unique_name] = renames

            # 2. Convert Dimensions
            for osi_dim in osi_model.dimensions:
                sml_dim = self._convert_dimension(osi_dim)
                renames = column_renames.get(osi_dim.dataset) or {}
                if renames:
                    for attr in sml_dim.attributes:
                        new_name = renames.get(attr.dataset_column)
                        if new_name and attr.dataset == osi_dim.dataset:
                            attr.dataset_column = new_name
                            attr.unique_name = new_name
                sml.dimensions.append(sml_dim)

            # Source-schema lookup for Tier 5's semantic validator (Step 3 of
            # the DAX translation consolidation). Built once here, from the
            # source datasets/columns just converted above — no
            # Snowflake-side physical schema exists yet at this stage.
            # General/schema-shape-derived (sanitize_column/to_alias, same
            # utilities already used throughout this module) — not
            # hardcoded to any table/column/model name.
            dax_dataset_col_lookup, dax_dataset_aliases = DAXTranslator.build_schema_lookup(sml.datasets)

            table_key_map = {}
            for d in getattr(sml, "datasets", []) or []:
                key_col = None
                # 1. Column metadata: is_key flag
                for c in getattr(d, "columns", []) or []:
                    if getattr(c, "is_key", False):
                        key_col = c.unique_name
                        break
                # 2. Dataset metadata: declared primary_key / primary_keys
                if not key_col:
                    pk_meta = getattr(d, "primary_key", None) or getattr(d, "primary_keys", None)
                    if isinstance(pk_meta, (list, tuple)) and pk_meta:
                        key_col = pk_meta[0]
                    elif isinstance(pk_meta, str) and pk_meta:
                        key_col = pk_meta
                # 3. Model metadata: target dimension key in relationships
                if not key_col and hasattr(osi_model, "relationships"):
                    for rel in getattr(osi_model, "relationships", []) or []:
                        if getattr(rel, "to_dataset", None) == d.unique_name and getattr(rel, "to_columns", None):
                            key_col = rel.to_columns[0]
                            break
                if not key_col:
                    # Do not guess PK from column name heuristics or fall back
                    # to columns[0]; tables without a real key have no PK.
                    key_col = None
                if key_col:
                    from semabridge.utils.identifiers import IdentifierSanitizer
                    table_key_map[d.unique_name.casefold()] = key_col
                    table_key_map[to_alias(d.unique_name).casefold()] = key_col
                    table_key_map[IdentifierSanitizer().sanitize_table_name(d.unique_name).casefold()] = key_col

            # 3. Convert Metrics with automated translation pipeline
            # Step 3a: Convert all metrics individually for Tier 1-4 translations

            known_measure_names = {m.unique_name for m in osi_model.metrics}
            model_columns = self._model_column_index(osi_model)
            for osi_metric in osi_model.metrics:
                missing_refs = self._missing_model_column_refs(
                    osi_metric.expression, model_columns, known_measure_names
                )
                if missing_refs:
                    sml_metric = self._source_broken_metric(osi_metric, missing_refs)
                else:
                    sml_metric = self._convert_metric(
                        osi_metric,
                        dataset_col_lookup=dax_dataset_col_lookup,
                        dataset_aliases=dax_dataset_aliases,
                        relationships=osi_model.relationships,
                        table_key_map=table_key_map,
                        known_measure_names=known_measure_names,
                    )
                if getattr(osi_metric, "folder", None) and not getattr(sml_metric, "folder", None):
                    sml_metric.folder = osi_metric.folder
                metric_renames = column_renames.get(sml_metric.dataset) or {}
                if metric_renames and sml_metric.source_column in metric_renames:
                    sml_metric.source_column = metric_renames[sml_metric.source_column]
                sml.metrics.append(sml_metric)

            # Step 3b: Resolve inter-measure dependencies now that all metrics are loaded.
            # This helps Category 2/3 formulas like [A]-[B], DIVIDE([A],[B]), TOTALYTD([A], ...)
            # when dependencies appear later in source order.
            # skip_tier5=True: deterministic (Tier 1-4) convergence only here --
            # a dependency chain through a metric that itself needs Tier 5 is
            # picked up by the second call below, AFTER the Step 3d batch has
            # had a chance to resolve that upstream metric. Without this, each
            # pass here could issue its own individual Tier5Service call per
            # metric (the dry-run-timeout root cause this fixes).
            self._resolve_metric_dependencies(
                sml,
                dataset_col_lookup=dax_dataset_col_lookup,
                dataset_aliases=dax_dataset_aliases,
                relationships=osi_model.relationships,
                skip_tier5=True,
                table_key_map=table_key_map,
            )

            # Step 3c: Collect unresolved metrics for Tier-5 batch fallback.
            from semabridge.converter.dax_ast_parser import is_by_design_excluded
            tier5_candidates = []  # (metric_name, dax, table_alias, dataset_name)
            for sml_metric in sml.metrics:
                if (
                    not sml_metric.sql_expression
                    and sml_metric.expression
                    and sml_metric.expression.strip()
                    and not is_by_design_excluded(sml_metric.sync_failure_reason)
                ):
                    dax = sml_metric.expression.strip()
                    table_alias = to_alias(sml_metric.dataset)
                    tier5_candidates.append((sml_metric.unique_name, dax, table_alias, sml_metric.dataset))

            # Step 3d: Batch translate all Tier 5 candidates at once (reduces API calls by 90%)
            if tier5_candidates:
                logger.info(f"📦 Batch translating {len(tier5_candidates)} Tier 5 metrics...")
                batch_results = self.dax_translator.batch_translate_tier5(
                    tier5_candidates,
                    dataset_col_lookup=dax_dataset_col_lookup,
                    dataset_aliases=dax_dataset_aliases,
                    # osi_model.relationships (not sml.relationships) --
                    # available from the start, before "4. Convert
                    # Relationships" below runs. Lets Tier 5 legally
                    # reference a relationship-reachable dimension's
                    # column directly instead of always declining
                    # cross-table filters (see batch_translate_tier5's
                    # docstring).
                    relationships=osi_model.relationships,
                )
                
                # Apply batch translation results back to metrics
                for metric in sml.metrics:
                    if metric.unique_name in batch_results and batch_results[metric.unique_name]:
                        translation = batch_results[metric.unique_name]
                        if translation and translation.is_success:
                            metric.sql_expression = translation.sql
                            metric.complexity_tier = translation.tier
                            metric.sync_enabled = True
                            metric.sync_failure_reason = None
                            metric.non_additive_dimension = getattr(translation, "non_additive_dimension", None)
                            # Display-only Tier-5 metadata -- None for
                            # Tiers 1-4, since translation.llm_self_reported_
                            # confidence/validation_notes are only ever
                            # populated by Tier5Service (tier == 5).
                            metric.llm_self_reported_confidence = translation.llm_self_reported_confidence
                            metric.validation_notes = list(translation.validation_notes or [])
                            _apply_translation_advisories(metric, translation)
                            logger.debug(f"✓ Applied batch translation for '{metric.unique_name}'")
                        else:
                            metric.sync_enabled = False
                            if not metric.sync_failure_reason:
                                metric.sync_failure_reason = getattr(translation, "failure_reason", None) or "Tier-5 translation produced no usable SQL"

                # Step 3e: one more deterministic-only convergence pass now that
                # the batch call may have populated sql_expression for metrics
                # that needed Tier 5 -- lets any purely Tier 1-4 metric whose
                # DAX references one of *those* (e.g. [A]-[B] where A needed an
                # LLM and B didn't) resolve via cheap substitution instead of
                # being sent to the LLM itself with an unresolved [A] reference
                # it has no schema context to make sense of. skip_tier5=True:
                # this is convergence only, never a second individual Tier-5
                # attempt for whatever the batch still left unresolved.
                self._resolve_metric_dependencies(
                    sml,
                    dataset_col_lookup=dax_dataset_col_lookup,
                    dataset_aliases=dax_dataset_aliases,
                    relationships=osi_model.relationships,
                    skip_tier5=True,
                    table_key_map=table_key_map,
                )

                # Step 3f: real incident -- '% Unit Market Share YOY Change'
                # ([% Units Market Share]-[% Units Market Share SPLY]) kept
                # showing the stale placeholder reason set BEFORE the batch
                # even ran ("DAX translation deferred to Tier-5 batch"),
                # even after the batch completed and genuinely couldn't
                # resolve it -- nothing in Step 3d/3e ever revisits a
                # metric's OWN reason once it's known the deferral is over.
                # Replace that specific stale placeholder (never a more
                # specific reason something else already set) with the
                # real, general explanation: either this metric is blocked
                # by an unresolved DEPENDENCY (the actual cause here --
                # this metric's own bracket-arithmetic DAX has nothing
                # wrong with it, it just can't substitute a sibling that
                # has no SQL of its own) or, if every dependency DID
                # resolve, the batch attempt for this metric specifically
                # produced nothing usable.
                self._replace_stale_tier5_deferred_reason(sml)

            # 4. Convert Relationships
            for osi_rel in osi_model.relationships:
                sml_rel = self._convert_relationship(osi_rel)
                if sml_rel:
                    from_renames = column_renames.get(sml_rel.from_dataset) or {}
                    to_renames = column_renames.get(sml_rel.to_dataset) or {}
                    if from_renames:
                        sml_rel.from_columns = [from_renames.get(c, c) for c in sml_rel.from_columns]
                    if to_renames:
                        sml_rel.to_columns = [to_renames.get(c, c) for c in sml_rel.to_columns]
                    sml.relationships.append(sml_rel)

            # 4a. Advisory-only: flag metrics whose DAX will fail Snowflake's
            # semantic-view compiler for a relationship-graph reason, even
            # though translation itself succeeds — see
            # _flag_unreachable_dimension_calculates' docstring. Must run
            # AFTER relationships are converted (immediately above) since
            # the check needs sml.relationships, and after all metrics
            # exist (Step 3 above) since it needs every metric's own
            # dataset for the optional "does the referenced measure reach
            # it instead" enrichment. Never touches sync_enabled/
            # sync_failure_reason/sql_expression — this changes only what
            # a user sees at mapping/dry-run time, never what deploys.
            self._flag_unreachable_dimension_calculates(sml)

            # 4a3. Governed splits at sync time: for each measure whose DAX is
            # CALCULATE(<agg>, <row-level predicate on one table>), emit a boolean
            # dimension on that table named from the measure (IS_<MEASURE>).
            emit_splits = (
                os.getenv("SEMABRIDGE_EMIT_GOVERNED_SPLITS", "false").lower() in ("true", "1")
                or getattr(self, "emit_governed_splits", False)
                or getattr(getattr(self, "behavior", None), "emit_governed_splits", False)
                or getattr(osi_model, "emit_governed_splits", False)
            )
            if emit_splits:
                self._emit_governed_splits(sml)

            # 4a2. Disconnected selector decomposition disabled — keep metrics single as built.
            # self._decompose_disconnected_selector_metrics(
            #     sml,
            #     dataset_col_lookup=dax_dataset_col_lookup,
            #     dataset_aliases=dax_dataset_aliases,
            # )

            # 4b. Advisory-only, opposite outcome of 4a: a metric whose
            # CALCULATE(...) filters a table that DOES have a relationship
            # path, but whose translation still failed today because
            # dry-run has no live connection to exploit that path (see
            # _flag_reachable_dimension_filters_pending_enrichment). Must
            # run after 4a and after Step 3 for the same reasons.
            self._flag_reachable_dimension_filters_pending_enrichment(sml)

            # 6. Ensure status consistency: any metric with a source expression but no
            # sql_expression must never be left as sync_enabled=True.
            for metric in sml.metrics:
                has_src = bool(metric.expression and str(metric.expression).strip())
                has_sql = bool(metric.sql_expression and str(metric.sql_expression).strip())
                if has_src and not has_sql:
                    metric.sync_enabled = False
                    if not metric.sync_failure_reason:
                        metric.sync_failure_reason = "DAX translation unavailable: no SQL expression produced"

            return sml

        except Exception as e:
            logger.error(f"OSI to SML conversion failed: {e}")
            raise ConversionError(
                f"Failed to convert OSI to SML: {e}",
                source_format="osi",
                target_format="sml",
                details={"error": str(e)}
            )

    def _convert_dataset(self, osi_ds: OSIDataset) -> SMLDataset:
        return self._convert_dataset_with_renames(osi_ds)[0]

    def _convert_dataset_with_renames(self, osi_ds: OSIDataset) -> "tuple[SMLDataset, Dict[str, str]]":
        from semabridge.core.drop_ledger import DropStage
        from semabridge.utils.identifiers import IdentifierSanitizer

        sanitizer = IdentifierSanitizer()
        columns = [self._convert_column(c) for c in osi_ds.columns]

        def ident(name: str) -> str:
            try:
                return sanitizer.sanitize_column(name).casefold()
            except Exception:
                return str(name).casefold()

        # First occurrence (source order) keeps its name; later colliding
        # columns get a deterministic "_2", "_3", ... suffix.
        renames: Dict[str, str] = {}
        taken: Dict[str, str] = {}
        all_idents = {ident(c.unique_name) for c in columns}
        for col in columns:
            key = ident(col.unique_name)
            if key not in taken:
                taken[key] = col.unique_name
                continue
            n = 2
            candidate = f"{col.unique_name}_{n}"
            while ident(candidate) in taken or ident(candidate) in all_idents:
                n += 1
                candidate = f"{col.unique_name}_{n}"
            taken[ident(candidate)] = candidate
            original = col.unique_name
            col.unique_name = candidate
            col.renamed_from = original
            if original not in renames and original != taken[key]:
                renames[original] = candidate
            self.drop_ledger.record(
                "column",
                original,
                DropStage.EXTRACTION,
                f"renamed to '{candidate}' — column name collides with '{taken[key]}' once "
                f"converted to a Snowflake identifier ({sanitizer.sanitize_column(original)}); "
                "Snowflake identifiers must be unique per table",
                dataset=osi_ds.unique_name,
                by_design=True,
            )
            logger.info(
                "Column '%s' on '%s' collides with '%s' after sanitization; renamed to '%s'",
                original, osi_ds.unique_name, taken[key], candidate,
            )

        return SMLDataset(
            unique_name=osi_ds.unique_name,
            label=osi_ds.label,
            description=osi_ds.description or "",
            source_table=osi_ds.source_table,
            source_schema=osi_ds.source_schema or "",
            columns=columns,
            is_hidden=osi_ds.is_hidden,
            is_fact=osi_ds.is_fact,
            dataset_kind=getattr(osi_ds, "dataset_kind", "table") or "table",
            expression=getattr(osi_ds, "expression", None),
            source_hint=getattr(osi_ds, "source_hint", None),
        ), renames

    def _convert_column(self, osi_col: OSIColumn) -> SMLColumn:
        # Dynamic lookup using name matching (e.g. INTEGER -> INTEGER)
        sml_type = getattr(SMLDataType, osi_col.data_type.name, SMLDataType.STRING)

        return SMLColumn(
            unique_name=osi_col.unique_name,
            label=osi_col.label,
            data_type=sml_type,
            description=osi_col.description or "",
            is_hidden=osi_col.is_hidden,
            is_key=osi_col.is_key,
            is_measure_candidate=getattr(osi_col, "is_measure_candidate", False),
            format_string=osi_col.format_string,
            # Cortex AI metadata (propagated from OSI)
            synonyms=list(osi_col.synonyms),
            synonym_sources=dict(osi_col.synonym_sources),
            has_report_alias=osi_col.has_report_alias,
            source_file=osi_col.source_file,
            is_enum=osi_col.is_enum,
            cortex_search_service=osi_col.cortex_search_service,
            sample_values=list(osi_col.sample_values),
            folder=getattr(osi_col, "folder", None),
            is_calculated=bool(getattr(osi_col, "is_calculated", False)),
            expression=getattr(osi_col, "expression", None),
            data_category=getattr(osi_col, "data_category", None),
            sort_by_column=getattr(osi_col, "sort_by_column", None),
        )

    def _convert_dimension(self, osi_dim: OSIDimension) -> SMLDimension:
        attributes = []
        for attr in osi_dim.attributes:
            attributes.append(SMLAttribute(
                unique_name=attr.unique_name,
                label=attr.label,
                dataset=attr.dataset,
                dataset_column=attr.source_column,
                is_hidden=attr.is_hidden
            ))
            
        hierarchies = [
            SMLHierarchy(
                unique_name=h.unique_name,
                label=h.label,
                levels=[
                    SMLLevel(unique_name=lv.unique_name, label=lv.label, attribute=lv.attribute)
                    for lv in h.levels
                ],
            )
            for h in (osi_dim.hierarchies or [])
        ]
        return SMLDimension(
            unique_name=osi_dim.unique_name,
            label=osi_dim.label,
            description=osi_dim.description or "",
            dataset=osi_dim.dataset,
            attributes=attributes,
            hierarchies=hierarchies,
            is_hidden=osi_dim.is_hidden
        )

    @staticmethod
    def _model_column_index(osi_model: OSIModel) -> Dict[str, Set[str]]:
        """Table name (casefolded) -> its column names (casefolded), as modelled in the source."""
        index: Dict[str, Set[str]] = {}
        for ds in osi_model.datasets or []:
            cols = {str(c.unique_name).casefold() for c in (ds.columns or [])}
            for name in (ds.unique_name, getattr(ds, "name", None), getattr(ds, "label", None)):
                if name:
                    index.setdefault(str(name).casefold(), set()).update(cols)
        return index

    # 'Table'[Column] or Table[Column] -- a column reference qualified by a table.
    _QUALIFIED_REF_RE = re.compile(r"(?:'((?:[^']|'')+)'|\b([A-Za-z_][A-Za-z0-9_]*))\s*\[([^\]]+)\]")

    @classmethod
    def _missing_model_column_refs(
        cls,
        expression: Optional[str],
        model_columns: Dict[str, Set[str]],
        measure_names: Set[str],
    ) -> List[str]:
        """Qualified column references whose table is in the model but has no such column.

        Only references to a table the model actually has are checked, so DAX
        variables and virtual tables (ADDCOLUMNS/SUMMARIZE results) are never
        flagged. Such a measure is broken in Power BI itself.
        """
        if not expression or not model_columns:
            return []
        text = re.sub(r'"(?:[^"]|"")*"', '""', str(expression))  # ignore string literals
        text = re.sub(r"//[^\n]*|--[^\n]*|/\*.*?\*/", " ", text, flags=re.S)  # and comments
        measures = {str(m).casefold() for m in measure_names or ()}
        missing: List[str] = []
        for quoted, bare, col in cls._QUALIFIED_REF_RE.findall(text):
            table = (quoted.replace("''", "'") if quoted else bare).strip()
            cols = model_columns.get(table.casefold())
            if cols is None:
                continue
            col_key = col.strip().casefold()
            if col_key in cols or col_key in measures:
                continue
            ref = f"{table}[{col.strip()}]"
            if ref not in missing:
                missing.append(ref)
        return missing

    def _source_broken_metric(self, osi_metric: OSIMetric, missing_refs: List[str]) -> SMLMetric:
        sml_agg = getattr(SMLAggregationType, osi_metric.aggregation.name, SMLAggregationType.SUM)
        return SMLMetric(
            unique_name=osi_metric.unique_name,
            label=osi_metric.label,
            description=osi_metric.description or "",
            dataset=osi_metric.dataset,
            expression=osi_metric.expression or "",
            sql_expression="CAST(NULL AS DOUBLE)",
            aggregation=sml_agg,
            format_string=osi_metric.format_string,
            is_hidden=osi_metric.is_hidden,
            complexity_tier=1,
            sync_enabled=False,
            is_placeholder=True,
            sync_failure_reason=(
                "not applicable: the Power BI measure refers to column(s) missing from the "
                f"source model, so it is broken in Power BI too: {', '.join(missing_refs[:5])}"
            ),
            advisory_categories=["translation_declined"],
            advisory_notes=[
                "not applicable: the Power BI measure refers to column(s) missing from the "
                f"source model, so it is broken in Power BI too: {', '.join(missing_refs[:5])}"
            ],
            access_modifier=osi_metric.access_modifier,
            synonyms=list(osi_metric.synonyms),
            synonym_sources=dict(osi_metric.synonym_sources),
            has_report_alias=osi_metric.has_report_alias,
            source_file=osi_metric.source_file,
        )

    def _convert_metric(
        self,
        osi_metric: OSIMetric,
        dataset_col_lookup: Optional[Dict[str, set]] = None,
        dataset_aliases: Optional[Dict[str, str]] = None,
        relationships: Optional[Iterable[Any]] = None,
        table_key_map: Optional[Dict[str, str]] = None,
        known_measure_names: Optional[Set[str]] = None,
    ) -> SMLMetric:
        # --- Snowflake-sourced metrics already have sql_expression ---
        # When the source is a Snowflake semantic view, the expression is already
        # valid SQL. Use SQLToDAXConverter to produce a DAX representation for
        # Fabric publishing, and preserve the sql_expression directly.
        # NOTE: The OSIMetric validator copies sql_expression → expression when
        # expression is absent, so we detect this path by checking if sql_expression
        # equals expression (i.e., no separate DAX was ever set).
        _has_separate_dax = (
            osi_metric.expression
            and osi_metric.sql_expression
            and osi_metric.expression != osi_metric.sql_expression
        )
        if osi_metric.sql_expression and not _has_separate_dax:
            from semabridge.converter.sql_to_dax import SQLToDAXConverter
            _sql_to_dax = SQLToDAXConverter()
            _dax, _tier = _sql_to_dax.translate(osi_metric.sql_expression, osi_metric.dataset)
            sml_agg = getattr(SMLAggregationType, osi_metric.aggregation.name, SMLAggregationType.SUM)
            metric = SMLMetric(
                unique_name=osi_metric.unique_name,
                label=osi_metric.label,
                description=osi_metric.description or "",
                dataset=osi_metric.dataset,
                expression=_dax if _tier > 0 else osi_metric.sql_expression,
                sql_expression=osi_metric.sql_expression,
                aggregation=sml_agg,
                format_string=osi_metric.format_string,
                is_hidden=osi_metric.is_hidden,
                complexity_tier=_tier if _tier > 0 else osi_metric.complexity_tier or 1,
                sync_enabled=True,
                access_modifier=osi_metric.access_modifier,
                synonyms=list(osi_metric.synonyms),
                synonym_sources=dict(osi_metric.synonym_sources),
                has_report_alias=osi_metric.has_report_alias,
                source_file=osi_metric.source_file,
            )
            if _tier == 0:
                metric.sync_failure_reason = "SQL→DAX reverse translation not available for this expression; raw SQL preserved"
            return metric

        # DAX Translation Logic
        expression = osi_metric.expression or ""
        # Implicit (column summarization) metrics carry a source column and
        # an aggregation but no expression: build the equivalent DAX so they
        # translate like any measure (SUM/AVERAGE/MIN/MAX/COUNT/DISTINCTCOUNT).
        if (not expression or not str(expression).strip()) and getattr(osi_metric, "source_column", None):
            _agg_name = str(getattr(osi_metric.aggregation, "name", osi_metric.aggregation) or "").upper()
            _dax_fn = {
                "SUM": "SUM", "AVG": "AVERAGE", "MIN": "MIN", "MAX": "MAX",
                "COUNT": "COUNT", "COUNT_DISTINCT": "DISTINCTCOUNT",
            }.get(_agg_name)
            if _dax_fn:
                _tbl = str(osi_metric.dataset or "").replace("'", "''")
                _col = str(osi_metric.source_column).replace("]", "]]")
                expression = f"{_dax_fn}('{_tbl}'[{_col}])"
                osi_metric = osi_metric.model_copy(update={"expression": expression})
        if not expression or not str(expression).strip():
            sml_agg = getattr(SMLAggregationType, osi_metric.aggregation.name, SMLAggregationType.SUM)
            return SMLMetric(
                unique_name=osi_metric.unique_name,
                label=osi_metric.label,
                description=osi_metric.description or "",
                dataset=osi_metric.dataset,
                expression="",
                sql_expression="CAST(NULL AS DOUBLE)",
                aggregation=sml_agg,
                format_string=osi_metric.format_string,
                is_hidden=osi_metric.is_hidden,
                complexity_tier=1,
                sync_enabled=False,
                sync_failure_reason="not applicable: no expression",
                access_modifier=osi_metric.access_modifier,
                synonyms=list(osi_metric.synonyms),
                synonym_sources=dict(osi_metric.synonym_sources),
                has_report_alias=osi_metric.has_report_alias,
                source_file=osi_metric.source_file,
            )

        # Constant expressions and string-producing root expressions are a
        # modeling-classification mismatch, not a DAX translation gap — a
        # Snowflake semantic-view metric must be an aggregate expression.
        # Detected purely from AST shape (no field/model names involved).
        if expression:
            from semabridge.converter.dax_ast_parser import (
                BY_DESIGN_EXCLUDED_PREFIX,
                dax_has_zero_data_dependencies,
                dax_root_is_string_producing,
                dax_context_transition_failure_reason,
            )
            by_design_reason = None
            if dax_has_zero_data_dependencies(expression):
                by_design_reason = (
                    f"{BY_DESIGN_EXCLUDED_PREFIX}: expression has no column/measure/table "
                    "reference (a compile-time constant) — there is nothing to "
                    "aggregate, so this is not a DAX translation failure."
                )
            elif dax_root_is_string_producing(expression):
                by_design_reason = (
                    f"{BY_DESIGN_EXCLUDED_PREFIX}: expression's root operation produces a "
                    "string value, not a numeric aggregate — Snowflake "
                    "semantic-view metrics must be aggregate expressions. This "
                    "field should be modeled as a dimension attribute instead."
                )
            elif dax_context_transition_failure_reason(expression):
                by_design_reason = (
                    f"{BY_DESIGN_EXCLUDED_PREFIX}: {dax_context_transition_failure_reason(expression)}"
                )
            if by_design_reason:
                sml_agg = getattr(SMLAggregationType, osi_metric.aggregation.name, SMLAggregationType.SUM)
                metric = SMLMetric(
                    unique_name=osi_metric.unique_name,
                    original_name=getattr(osi_metric, "original_name", None) or osi_metric.unique_name,
                    label=osi_metric.label,
                    description=osi_metric.description or "",
                    dataset=osi_metric.dataset,
                    expression=expression,
                    aggregation=sml_agg,
                    format_string=osi_metric.format_string,
                    is_hidden=osi_metric.is_hidden,
                    complexity_tier=1,
                    sync_enabled=False,
                    sync_failure_reason=by_design_reason,
                    access_modifier=osi_metric.access_modifier,
                    synonyms=list(osi_metric.synonyms),
                    synonym_sources=dict(osi_metric.synonym_sources),
                    has_report_alias=osi_metric.has_report_alias,
                    source_file=osi_metric.source_file,
                )
                return metric

        # Analyze Complexity
        metric_ident = getattr(osi_metric, "name", None) or osi_metric.unique_name
        complexity = self.dax_translator.analyze_complexity(expression, metric_name=metric_ident)
        
        sml_agg = getattr(SMLAggregationType, osi_metric.aggregation.name, SMLAggregationType.SUM)
        
        metric = SMLMetric(
            unique_name=osi_metric.unique_name,
            original_name=getattr(osi_metric, "original_name", None) or osi_metric.unique_name,
            label=osi_metric.label,
            description=osi_metric.description or "",
            dataset=osi_metric.dataset,
            expression=expression,
            aggregation=sml_agg,
            format_string=osi_metric.format_string,
            is_hidden=osi_metric.is_hidden,
            # Sync Metadata
            complexity_tier=complexity["tier"],
            requires_time_intel=complexity["requires_time_intel"],
            group_by_dimensions=complexity["group_by_dimensions"],
            depends_on_measures=complexity["depends_on_measures"],
            sync_enabled=complexity["sync_enabled"],
            sync_failure_reason=complexity["failure_reason"],
            partition_dimension="'Date'[Year]" if complexity["requires_time_intel"] else None,
        )
        
        # Attempt Translation using automated deterministic/AST/rule tiers only
        # (Tiers 1-4). If the expression references other measures, defer to
        # Step 3c (_resolve_metric_dependencies) where full metrics_context is
        # available and dependencies can be properly inlined.
        from semabridge.converter.dax_ast_parser import extract_measure_references_from_ast
        has_measure_deps = bool(extract_measure_references_from_ast(expression, known_measure_names)) if expression else False
        if expression and not has_measure_deps:
            from semabridge.utils.naming import to_alias
            safe_alias = to_alias(osi_metric.dataset)
            translation = self.dax_translator.translate(
                expression,
                safe_alias,
                osi_metric.dataset,
                metric_name=metric.unique_name,
                dataset_col_lookup=dataset_col_lookup,
                dataset_aliases=dataset_aliases,
                skip_tier5=True,
                relationships=relationships,
                table_key_map=table_key_map,
            )
            
            if translation.is_success:
                metric.sql_expression = translation.sql
                metric.complexity_tier = translation.tier
                metric.sync_enabled = True
                metric.sync_failure_reason = None
                metric.non_additive_dimension = getattr(translation, "non_additive_dimension", None)
                # skip_tier5=True above means this call never reaches
                # Tier5Service, so these are always None/empty here --
                # copied through anyway for consistency with the other two
                # translation.* -> metric.* assignment sites.
                metric.llm_self_reported_confidence = translation.llm_self_reported_confidence
                metric.validation_notes = list(translation.validation_notes or [])
                _apply_translation_advisories(metric, translation)
            elif getattr(translation, "sync_enabled", True) is False or translation.failure_reason:
                metric.sync_enabled = getattr(translation, "sync_enabled", False)
                metric.sync_failure_reason = translation.failure_reason
            elif metric.sync_enabled:
                from semabridge.converter.dax_ast_parser import (
                    dax_context_transition_failure_reason,
                    dax_lag_period_of_measure_reference_failure_reason,
                )
                context_transition_reason = dax_context_transition_failure_reason(expression)
                lag_period_reason = dax_lag_period_of_measure_reference_failure_reason(expression)
                if context_transition_reason:
                    metric.sync_failure_reason = context_transition_reason
                elif lag_period_reason:
                    metric.sync_failure_reason = lag_period_reason
                else:
                    metric.sync_failure_reason = f"DAX translation deferred to Tier-5 batch (Tier {translation.tier})"

        # Propagate Cortex AI metadata from OSI layer
        metric.access_modifier = osi_metric.access_modifier
        metric.synonyms = list(osi_metric.synonyms)
        metric.synonym_sources = dict(osi_metric.synonym_sources)
        metric.has_report_alias = osi_metric.has_report_alias
        metric.source_file = osi_metric.source_file
        if getattr(osi_metric, "original_name", None):
            metric.original_name = osi_metric.original_name

        return metric

    def _resolve_metric_dependencies(
        self,
        sml: SMLModel,
        max_passes: Optional[int] = None,
        dataset_col_lookup: Optional[Dict[str, set]] = None,
        dataset_aliases: Optional[Dict[str, str]] = None,
        relationships: Optional[Iterable[Any]] = None,
        skip_tier5: bool = False,
        table_key_map: Optional[Dict[str, str]] = None,
    ) -> None:
        """Resolve unresolved metrics using full metric context in deterministic passes.

        This performs lightweight topological convergence: each pass can unlock
        downstream expressions once upstream measures receive SQL.
        Iteration runs until a pass resolves nothing new, capped at the total number of metrics.
        """
        if not sml.metrics:
            return

        if dataset_col_lookup is None or dataset_aliases is None:
            dataset_col_lookup, dataset_aliases = DAXTranslator.build_schema_lookup(sml.datasets)

        from semabridge.converter.dax_ast_parser import (
            extract_measure_references_from_ast,
            is_by_design_excluded,
        )

        effective_max_passes = max_passes if max_passes is not None else max(1, len(sml.metrics))

        for pass_idx in range(effective_max_passes):
            resolved_this_pass = 0
            for metric in sml.metrics:
                if metric.sql_expression or not (metric.expression or "").strip():
                    continue
                # A by-design-excluded metric (constant expression /
                # string-producing root) was never a translation candidate —
                # re-attempting here could silently un-exclude it.
                if is_by_design_excluded(metric.sync_failure_reason):
                    continue

                safe_alias = to_alias(metric.dataset)
                translation = self.dax_translator.translate(
                    metric.expression,
                    safe_alias,
                    metric.dataset,
                    metric_name=metric.unique_name,
                    metrics_context=sml.metrics,
                    dataset_col_lookup=dataset_col_lookup,
                    dataset_aliases=dataset_aliases,
                    skip_tier5=skip_tier5,
                    relationships=relationships,
                    table_key_map=table_key_map,
                    datasets=sml.datasets,
                )
                if translation.is_success and translation.sql:
                    metric.sql_expression = translation.sql
                    metric.complexity_tier = translation.tier
                    metric.sync_enabled = True
                    metric.sync_failure_reason = None
                    metric.non_additive_dimension = getattr(translation, "non_additive_dimension", None)
                    metric.llm_self_reported_confidence = translation.llm_self_reported_confidence
                    metric.validation_notes = list(translation.validation_notes or [])
                    _apply_translation_advisories(metric, translation)
                    resolved_this_pass += 1
                elif getattr(translation, "sync_enabled", True) is False:
                    metric.sync_enabled = False
                    metric.sync_failure_reason = getattr(translation, "failure_reason", None)

            if resolved_this_pass == 0:
                break

            logger.info(
                "OSI->SML dependency resolution pass %d resolved %d metrics",
                pass_idx + 1,
                resolved_this_pass,
            )

        # Cycle Detection: Check for circular dependencies among unresolved metrics
        unresolved = [
            m for m in sml.metrics
            if not m.sql_expression
            and (m.expression or "").strip()
            and not is_by_design_excluded(m.sync_failure_reason)
        ]
        if unresolved:
            metric_map = {}
            for m in sml.metrics:
                if m.unique_name:
                    metric_map[str(m.unique_name).casefold()] = m
                orig = getattr(m, "original_name", None)
                if orig:
                    metric_map[str(orig).casefold()] = m
            for m in unresolved:
                visited_path: List[str] = []
                visited_set: Set[str] = set()

                def find_cycle(curr_name: str) -> Optional[List[str]]:
                    curr_cf = curr_name.casefold()
                    if curr_cf in visited_set:
                        idx = [p.casefold() for p in visited_path].index(curr_cf)
                        return visited_path[idx:] + [curr_name]
                    visited_set.add(curr_cf)
                    visited_path.append(curr_name)

                    target_m = metric_map.get(curr_cf)
                    if target_m and not target_m.sql_expression and target_m.expression:
                        deps = extract_measure_references_from_ast(target_m.expression)
                        for dep in deps:
                            if dep.casefold() in metric_map:
                                cycle = find_cycle(dep)
                                if cycle:
                                    return cycle
                    visited_path.pop()
                    visited_set.remove(curr_cf)
                    return None

                cycle = find_cycle(m.unique_name)
                if cycle:
                    cycle_names = " -> ".join(cycle)
                    m.sync_enabled = False
                    m.sync_failure_reason = f"Circular measure dependency cycle detected: {cycle_names}"
                    logger.warning(
                        "Circular measure dependency cycle detected for '%s': %s",
                        m.unique_name,
                        cycle_names,
                    )

    # Real incident: a placeholder reason set BEFORE the Tier-5 batch call
    # even runs ("DAX translation deferred to Tier-5 batch (Tier N)", see
    # _convert_metric) is only ever cleared on SUCCESS -- a metric the
    # batch (and every later convergence pass) still couldn't resolve keeps
    # showing that placeholder forever, which reads as "still pending"
    # long after the attempt is over and reveals nothing about why it
    # actually failed. Matched by substring, not equality, since the
    # placeholder's own tier number varies.
    _STALE_TIER5_DEFERRED_MARKER = "deferred to Tier-5 batch"

    def _replace_stale_tier5_deferred_reason(self, sml: SMLModel) -> None:
        """Replace the stale Tier-5-deferred placeholder on any metric
        still unresolved after the batch call and every convergence pass,
        with an honest, general (never metric-name-keyed) explanation:

        - If the metric's own DAX references another metric that itself
          has no sql_expression, report THAT as the cause — the real,
          general shape behind '% Unit Market Share YOY Change' ([% Units
          Market Share]-[% Units Market Share SPLY]): this metric's own
          bracket-arithmetic DAX has nothing wrong with it, it simply
          can't substitute a sibling ('% Units Market Share SPLY') that
          never got SQL of its own (a deterministic-renderer limitation
          for CALCULATE(SAMEPERIODLASTYEAR)-wrapping-a-ratio-measure —
          see dax_translator.py's _try_dependency_translation and
          tmsl_to_sml.py's TIME_INTELLIGENCE failure-reason map).
        - Otherwise, the metric's OWN Tier-5 batch attempt is what
          produced nothing usable — say that plainly instead of the
          stale "deferred" wording.
        """
        if not sml.metrics:
            return

        by_name = {
            str(m.unique_name or "").casefold(): m
            for m in sml.metrics
            if getattr(m, "unique_name", None)
        }
        for m in sml.metrics:
            orig = getattr(m, "original_name", None)
            if orig:
                by_name[str(orig).casefold()] = m

        for metric in sml.metrics:
            if metric.sql_expression or not (metric.expression or "").strip():
                continue
            metric.sync_enabled = False
            reason = metric.sync_failure_reason or ""
            is_generic = (
                self._STALE_TIER5_DEFERRED_MARKER in reason
                or not reason
                or any(g in reason.lower() for g in ("no sql expression produced", "tier-5", "unsupported dax pattern", "not translatable"))
            )
            if is_generic:
                unresolved_deps = []
                for ref in re.findall(r"\[([^\]]+)\]", metric.expression or ""):
                    dep = by_name.get(ref.strip().casefold())
                    if dep is not None and dep is not metric and not dep.sql_expression:
                        unresolved_deps.append(dep)

                if unresolved_deps:
                    dep_text = "; ".join(
                        f"'{dep.unique_name}' ({dep.sync_failure_reason or 'unresolved'})"
                        for dep in unresolved_deps
                    )
                    metric.sync_failure_reason = (
                        f"Cannot compute — depends on unresolved metric(s): {dep_text}. "
                        f"This metric's own DAX has no translation issue of its own."
                    )
                else:
                    from semabridge.converter.dax_ast_parser import (
                        DaxAstParser,
                        _calculate_has_direct_all_or_allexcept_modifier,
                        classify_dax_ast_not_applicable,
                    )
                    ast_node = DaxAstParser().parse(metric.expression)
                    classified_reason = classify_dax_ast_not_applicable(ast_node) if ast_node else None
                    if classified_reason:
                        metric.sync_failure_reason = classified_reason
                    elif ast_node and _calculate_has_direct_all_or_allexcept_modifier(ast_node):
                        metric.sync_failure_reason = "BY_DESIGN_EXCLUDED: not applicable: not decomposable for a window"
                    elif self._STALE_TIER5_DEFERRED_MARKER in reason or "tier-5" in reason.lower() or not reason:
                        # Nothing structural explains the miss: say what
                        # actually happened rather than asserting a
                        # window/iteration shape the DAX may not have.
                        metric.sync_failure_reason = (
                            "Tier-5 (LLM) batch translation was attempted for this metric and "
                            "did not produce a usable result."
                        )
                    # else: keep the existing (already non-stale) reason.

    def _decompose_disconnected_selector_metrics(
        self,
        sml: SMLModel,
        dataset_col_lookup: Optional[Dict[str, set]] = None,
        dataset_aliases: Optional[Dict[str, str]] = None,
    ) -> None:
        """For any metric whose DAX matches the disconnected-selector-table
        IF-chain shape (see dax_ast_parser.try_decompose_disconnected_
        selector_metric), create one new, standalone metric per
        decomposable branch -- each translated and deployed exactly like
        any ordinary metric -- and record an advisory on the original
        pointing at its new companions.

        Deliberately NOT gated on translation having already failed: this
        codebase's own AST renderer doesn't validate cross-table
        reachability for an inlined measure reference, so a metric
        matching this shape typically translates "successfully"
        (sql_expression populated, sync_enabled=True) by this codebase's
        own check even though it's genuinely broken -- confirmed against
        a real customer deploy where Snowflake rejected exactly this shape
        at DDL-execution time (error 010211) despite dry-run showing it as
        clean. The detector itself (via has_relationship_path) is what
        makes this safe to attempt broadly: it declines unless every
        non-trivial branch's table is genuinely unreachable from the
        metric's own dataset.

        The original metric's sync_enabled/sql_expression are left
        completely untouched either way (matching
        _flag_unreachable_dimension_calculates' same discipline) -- only
        advisory_categories/advisory_notes change. When a decomposition
        succeeds, the now-redundant, less-specific
        ADVISORY_CATEGORY_UNREACHABLE_DIMENSION entry (if 4a already added
        one) is removed and replaced with this one, since a working set of
        replacement metrics is a strictly more actionable diagnosis than a
        bare "this will fail, no real fix" note.

        Only ever ADDS metrics to sml.metrics; never mutates or removes an
        existing one apart from its own advisory fields, so this cannot
        change what any other metric does.
        """
        from semabridge.converter.dax_ast_parser import (
            try_decompose_disconnected_selector_metric,
            ADVISORY_CATEGORY_UNREACHABLE_DIMENSION,
        )

        if not sml.metrics:
            return

        metric_datasets = {m.unique_name: m.dataset for m in sml.metrics if m.dataset}
        existing_names_cf = {m.unique_name.casefold() for m in sml.metrics}

        for metric in list(sml.metrics):  # snapshot -- this loop appends to sml.metrics
            if not metric.expression or not metric.dataset:
                continue

            try:
                decomposition = try_decompose_disconnected_selector_metric(
                    metric.expression, metric.dataset, sml.relationships, metric_datasets,
                )
            except Exception as exc:  # noqa: BLE001 - best-effort, never fail conversion over it
                logger.debug(
                    "Disconnected-selector decomposition skipped for '%s' (non-fatal): %s",
                    metric.unique_name, exc,
                )
                continue
            if not decomposition:
                continue

            companion_names: List[str] = []
            parent_synonyms = list(getattr(metric, "synonyms", []) or [])
            parent_synonym_sources = dict(getattr(metric, "synonym_sources", {}) or {})

            for index, branch in enumerate(decomposition.branches, start=1):
                base_name = f"{metric.unique_name}_BRANCH_{index}"
                new_name = base_name
                suffix = 2
                while new_name.casefold() in existing_names_cf:
                    new_name = f"{base_name}_{suffix}"
                    suffix += 1
                existing_names_cf.add(new_name.casefold())

                # Do NOT copy generic parent synonyms to child branches (which causes duplicate synonym
                # warnings in Cortex when multiple branches share identical synonyms). Assign only explicit,
                # disambiguated branch technical labels to each child branch.
                branch_synonyms = []
                b_label = f"{metric.label or metric.unique_name} Branch {index}"
                if b_label not in branch_synonyms:
                    branch_synonyms.append(b_label)
                b_name_syn = f"{metric.unique_name} Branch {index}"
                if b_name_syn not in branch_synonyms:
                    branch_synonyms.append(b_name_syn)

                branch_syn_sources = {}
                for s in branch_synonyms:
                    branch_syn_sources[s] = "auto_generated"

                new_metric = SMLMetric(
                    unique_name=new_name,
                    label=f"{metric.label or metric.unique_name} ({branch.condition_dax})",
                    description=(
                        f"Auto-generated from '{metric.unique_name}' -- the value shown "
                        f"when {branch.condition_dax}."
                    ),
                    dataset=branch.branch_dataset,
                    expression=branch.branch_dax,
                    aggregation=SMLAggregationType.NONE,
                    complexity_tier=1,
                    parent_metric_name=metric.unique_name,
                    synonyms=branch_synonyms,
                    synonym_sources=branch_syn_sources,
                    sync_enabled=True,
                )

                safe_alias = to_alias(branch.branch_dataset)
                translation = self.dax_translator.translate(
                    branch.branch_dax,
                    safe_alias,
                    branch.branch_dataset,
                    metric_name=new_metric.unique_name,
                    metrics_context=sml.metrics,
                    dataset_col_lookup=dataset_col_lookup,
                    dataset_aliases=dataset_aliases,
                    skip_tier5=False,
                )
                if translation.is_success:
                    new_metric.sql_expression = translation.sql
                    new_metric.complexity_tier = translation.tier
                    new_metric.sync_enabled = True
                    new_metric.sync_failure_reason = None
                    new_metric.llm_self_reported_confidence = translation.llm_self_reported_confidence
                    new_metric.validation_notes = list(translation.validation_notes or [])
                    _apply_translation_advisories(new_metric, translation)
                else:
                    new_metric.sync_enabled = False
                    new_metric.sync_failure_reason = (
                        f"Auto-generated branch of '{metric.unique_name}' could not be "
                        "translated on its own either."
                    )

                new_metric.advisory_categories.append(ADVISORY_CATEGORY_DISCONNECTED_SELECTOR_DECOMPOSED)
                new_metric.advisory_notes.append(
                    f"Auto-generated from '{metric.unique_name}', which mixes a selector "
                    f"value from '{decomposition.selector_table}' with an aggregate from "
                    "a different, unrelated table in one expression -- something "
                    "Snowflake cannot compile as a single metric. This is the real "
                    f"value for the '{branch.condition_dax}' branch, standing alone."
                )
                sml.metrics.append(new_metric)
                companion_names.append(new_name)

            if companion_names:
                # Clear parent metric synonyms so dead parent placeholder metric (CAST NULL)
                # never hijacks Cortex NLP matching away from working branch metrics
                metric.synonyms = []
                metric.synonym_sources = {}
                # Supersede 4a's generic advisory, if it already fired for
                # this metric -- remove the (note, category) pair together
                # (they're parallel, same-index lists) so this metric ends
                # up with exactly one, more specific/actionable diagnosis
                # instead of two overlapping ones.
                if ADVISORY_CATEGORY_UNREACHABLE_DIMENSION in metric.advisory_categories:
                    stale_index = metric.advisory_categories.index(ADVISORY_CATEGORY_UNREACHABLE_DIMENSION)
                    metric.advisory_categories.pop(stale_index)
                    if stale_index < len(metric.advisory_notes):
                        metric.advisory_notes.pop(stale_index)
                metric.advisory_categories.append(ADVISORY_CATEGORY_DISCONNECTED_SELECTOR_DECOMPOSED)
                skipped_note = (
                    f" ({decomposition.skipped_trivial_count} branch(es) were a "
                    "constant value with nothing to translate, and were skipped)"
                    if decomposition.skipped_trivial_count else ""
                )
                metric.advisory_notes.append(
                    f"This metric mixes a selector value from '{decomposition.selector_table}' "
                    "with an aggregate from a different, unrelated table in one "
                    "expression, which Snowflake cannot compile as a single metric. "
                    f"It has been decomposed into standalone metrics: "
                    f"{', '.join(companion_names)}{skipped_note}. Recreate the "
                    "original selector logic in your reporting layer using these "
                    "instead."
                )

    def _flag_unreachable_dimension_calculates(self, sml: SMLModel) -> None:
        """Advisory-only: append a well-explained note to any metric whose
        DAX contains CALCULATE(...) filtering by a table its own dataset
        cannot reach via sml.relationships — the shape Snowflake's
        semantic-view compiler rejects as "a metric cannot refer to
        another dimension from an unrelated entity" (error 010211),
        regardless of whether translation itself succeeds (it can, and
        did, for the case this was written for — see
        dax_calculate_filters_unreachable_dimension's module-level
        comment: rewriting the SQL text doesn't fix which table the
        metric is declared under).

        Deliberately advisory, not corrective: this NEVER sets
        sync_enabled=False, never clears/overwrites sql_expression or
        sync_failure_reason, and never removes the metric from
        sml.metrics. The metric proceeds through translation and DDL
        emission exactly as it would without this check.

        IMPORTANT — this is NOT caught by DDL-deployment-time auto-
        remediation. connection_manager.py's _extract_invalid_identifier()
        only pattern-matches Snowflake's "invalid identifier '...'"
        (error 000904) and "Invalid metric definition for '...'"
        (error 010220) message shapes; it does not recognize error 010211
        ("a metric cannot refer to another dimension from an unrelated
        entity"), so a metric hitting this case that reaches a real
        deploy will most likely abort the whole DDL statement rather than
        being cleanly caught and dropped. This advisory note — surfaced
        with its structural category via SMLMetric.advisory_categories
        (see ADVISORY_CATEGORY_UNREACHABLE_DIMENSION) into a distinct
        "predicted_failure" status by project_mapping_engine.py — is
        therefore the ONLY pre-deploy signal for this failure class today.
        A user inspecting the model at mapping/dry-run time sees why,
        before spending a deploy attempt to find out.
        """
        from semabridge.converter.dax_ast_parser import dax_calculate_filters_unreachable_dimension

        if not sml.metrics:
            return

        metric_datasets = {m.unique_name: m.dataset for m in sml.metrics if m.dataset}

        for metric in sml.metrics:
            if not metric.expression or not metric.dataset:
                continue
            try:
                hit = dax_calculate_filters_unreachable_dimension(
                    metric.expression,
                    metric.dataset,
                    sml.relationships,
                    metric_datasets=metric_datasets,
                )
            except Exception as exc:  # noqa: BLE001 - advisory-only, never fail conversion over it
                logger.debug(
                    "Unreachable-dimension advisory check skipped for '%s' (non-fatal): %s",
                    metric.unique_name, exc,
                )
                continue
            if hit:
                metric.advisory_notes.append(hit.reason)
                metric.advisory_categories.append(hit.category)

    def _flag_reachable_dimension_filters_pending_enrichment(self, sml: SMLModel) -> None:
        """Advisory-only, mirrors _flag_unreachable_dimension_calculates
        but for the opposite reachability outcome: a metric whose
        CALCULATE(...) filters a table that DOES have a relationship path,
        yet whose translation still failed today — dry-run has no live
        connection, so it can't exploit the same precomputed-column
        rewrite that resolves this shape at real-deploy time (see
        dax_calculate_filters_reachable_dimension_pending_enrichment's
        docstring). A real deploy may well succeed where dry-run could
        not, so this is surfaced as STATUS_NEEDS_REVIEW, not
        STATUS_PREDICTED_FAILURE (see project_mapping_engine.py).

        Only fires for a metric whose translation actually failed — if
        some tier already produced valid SQL, this note would be
        misleading noise, not a signal. Never touches sync_enabled/
        sync_failure_reason/sql_expression itself.
        """
        from semabridge.converter.dax_ast_parser import (
            dax_calculate_filters_reachable_dimension_pending_enrichment,
        )

        if not sml.metrics:
            return

        for metric in sml.metrics:
            if not metric.expression or not metric.dataset:
                continue
            if metric.sql_expression:
                continue  # translation already succeeded -- nothing to flag
            if metric.sync_enabled is not False and not str(metric.sync_failure_reason or "").strip():
                continue  # not actually a failed metric
            if ADVISORY_CATEGORY_DISCONNECTED_SELECTOR_DECOMPOSED in metric.advisory_categories:
                continue  # already handled with a more specific diagnosis -- see the sibling check above
            try:
                hit = dax_calculate_filters_reachable_dimension_pending_enrichment(
                    metric.expression,
                    metric.dataset,
                    sml.relationships,
                )
            except Exception as exc:  # noqa: BLE001 - advisory-only, never fail conversion over it
                logger.debug(
                    "Pending-enrichment advisory check skipped for '%s' (non-fatal): %s",
                    metric.unique_name, exc,
                )
                continue
            if hit:
                metric.advisory_notes.append(hit.reason)
                metric.advisory_categories.append(hit.category)

    def _emit_governed_splits(self, sml: SMLModel) -> None:
        """For each measure whose DAX is CALCULATE(<agg>, <row-level predicate on one table>),
        emit a boolean dimension on that table named from the measure (IS_<MEASURE>), with the same predicate."""
        from semabridge.converter.dax_ast_parser import (
            DaxAstParser,
            DaxSqlRenderer,
            _collect_column_ref_tables,
            FunctionCallNode,
        )
        from semabridge.sml.models import SMLColumn, DataType as SMLDataType, SMLDimension, SMLAttribute

        parser = DaxAstParser()
        renderer = DaxSqlRenderer()

        for metric in sml.metrics:
            dax = (metric.expression or "").strip()
            if not dax or not dax.upper().startswith("CALCULATE"):
                continue

            try:
                node = parser.parse(dax)
            except Exception:
                continue

            if not (isinstance(node, FunctionCallNode) and node.func.upper() == "CALCULATE" and len(node.args) >= 2):
                continue

            filter_args = node.args[1:]
            all_tables: Set[str] = set()
            for f_arg in filter_args:
                all_tables |= _collect_column_ref_tables(f_arg)

            if len(all_tables) != 1:
                logger.debug(
                    "Skipping governed split for '%s': predicate references %d tables (%s)",
                    metric.unique_name,
                    len(all_tables),
                    all_tables,
                )
                continue

            target_table = next(iter(all_tables))
            ds = next(
                (d for d in sml.datasets if d.unique_name.casefold() == target_table.casefold()),
                None,
            )
            if not ds:
                continue

            rendered_preds = []
            skip = False
            for f_arg in filter_args:
                try:
                    p_sql = renderer._render_calc_filter_predicate(f_arg)
                    if p_sql:
                        rendered_preds.append(p_sql)
                except Exception as ex:
                    logger.debug("Skipping governed split for '%s': predicate is not row-level: %s", metric.unique_name, ex)
                    skip = True
                    break

            if skip or not rendered_preds:
                continue

            combined_sql = " AND ".join(rendered_preds)
            if re.search(r"\b(CURRENT_DATE|CURRENT_TIMESTAMP|GETDATE|SYSDATE|NOW|LOCALTIMESTAMP)\b", combined_sql, re.IGNORECASE):
                logger.info("Skipping governed split for '%s': predicate uses CURRENT_DATE or timestamp function", metric.unique_name)
                continue
            metric.filter_predicate = combined_sql

            from semabridge.utils.identifiers import IdentifierSanitizer
            sanitizer = IdentifierSanitizer()
            clean_m_name = sanitizer.to_alias(metric.unique_name).strip("_").upper()
            split_col_name = sanitizer.to_alias(f"IS_{clean_m_name}").strip("_").upper()

            from semabridge.core.upsert_delta import normalize_name

            existing_cols = {normalize_name(c.unique_name) for c in ds.columns}
            if normalize_name(split_col_name) in existing_cols:
                logger.info("Skipping governed split '%s': normalized name '%s' collides with existing column.", metric.unique_name, split_col_name)
                continue

            split_col = SMLColumn(
                unique_name=split_col_name,
                label=split_col_name,
                data_type=SMLDataType.BOOLEAN,
                is_calculated=True,
                is_split_dimension=True,
                expression=combined_sql,
            )
            ds.columns.append(split_col)

            existing_dim = next((d for d in sml.dimensions if d.dataset.casefold() == ds.unique_name.casefold()), None)
            new_attr = SMLAttribute(
                unique_name=split_col_name,
                label=split_col_name,
                dataset=ds.unique_name,
                dataset_column=split_col_name,
            )
            if existing_dim:
                existing_dim.attributes.append(new_attr)
            else:
                sml.dimensions.append(
                    SMLDimension(
                        unique_name=f"{ds.unique_name}_{split_col_name}",
                        label=split_col_name,
                        dataset=ds.unique_name,
                        attributes=[new_attr],
                    )
                )
            logger.info("Emitted governed split dimension '%s' on dataset '%s' with predicate '%s'", split_col_name, ds.unique_name, combined_sql)

    def _convert_relationship(self, osi_rel: OSIRelationship) -> Optional[SMLRelationship]:
        try:
             sml_card = getattr(SMLCardinality, osi_rel.cardinality.name, SMLCardinality.MANY_TO_ONE)
             sml_cf = getattr(SMLCrossFilterDirection, osi_rel.cross_filter_direction.name, SMLCrossFilterDirection.SINGLE)

             return SMLRelationship(
                 unique_name=osi_rel.unique_name,
                 from_dataset=osi_rel.from_dataset,
                 from_columns=osi_rel.from_columns,
                 to_dataset=osi_rel.to_dataset,
                 to_columns=osi_rel.to_columns,
                 cardinality=sml_card,
                 cross_filter=sml_cf,
                 is_active=osi_rel.is_active,
                 is_inferred=bool(getattr(osi_rel, "is_inferred", False)),
             )
        except Exception as e:
            logger.warning(f"Failed to convert relationship {osi_rel.unique_name}: {e}")
            return None

    def _inject_calendar_dimension(self, sml: SMLModel) -> None:
        # Same logic as TMSLTransformer
        if any(is_calendar_like_name(ds.unique_name) for ds in sml.datasets):
            return
            
        # Create standard Date column definitions
        cols = [
            SMLColumn(unique_name="Date", data_type=SMLDataType.DATE, is_key=True),
            SMLColumn(unique_name="Year", data_type=SMLDataType.INTEGER),
            SMLColumn(unique_name="Quarter", data_type=SMLDataType.INTEGER),
            SMLColumn(unique_name="Month", data_type=SMLDataType.INTEGER),
            SMLColumn(unique_name="MonthName", data_type=SMLDataType.STRING),
            SMLColumn(unique_name="DayOfWeek", data_type=SMLDataType.INTEGER),
            SMLColumn(unique_name="DayName", data_type=SMLDataType.STRING),
        ]
        
        date_ds = SMLDataset(
            unique_name="Date",
            label="Date",
            description="Auto-generated Calendar Dimension",
            source_table="DIM_DATE",
            columns=cols,
            is_fact=False
        )
        sml.datasets.append(date_ds)

    def _auto_detect_metrics(
        self,
        sml: SMLModel,
        row_counts: Optional[Dict[str, int]] = None,
    ) -> None:
        """Backfill simple metrics when the source provided none explicitly."""
        if sml.metrics:
            return

        tables_meta = {
            ds.unique_name: {"row_count": (row_counts or {}).get(ds.unique_name, 0)}
            for ds in sml.datasets
        }
        columns_meta = {
            ds.unique_name: [
                {"name": col.unique_name, "data_type": col.data_type.value}
                for col in ds.columns
            ]
            for ds in sml.datasets
        }
        relationships_meta = [
            {
                "from_table": rel.from_dataset,
                "from_column": rel.from_columns[0] if rel.from_columns else "",
                "to_table": rel.to_dataset,
                "to_column": rel.to_columns[0] if rel.to_columns else "",
            }
            for rel in sml.relationships
            if rel.from_columns and rel.to_columns
        ]

        classifier = SmlInferenceEngine(
            tables=tables_meta,
            columns=columns_meta,
            relationships=relationships_meta,
            primary_keys={},
        )
        scores = classifier.classify()

        classification_map: Dict[str, str] = {}
        for ds in sml.datasets:
            score = scores.get(ds.unique_name)
            if score:
                ds.is_fact = score.classification == "FACT"
                classification_map[ds.unique_name] = score.classification
            else:
                classification_map[ds.unique_name] = "FACT" if ds.is_fact else "DIMENSION"

        detector = MeasureDetector(
            tables=tables_meta,
            columns=columns_meta,
            relationships=relationships_meta,
        )
        detected = detector.detect_all_measures(classification=classification_map)
        existing_metrics = {metric.unique_name.upper() for metric in sml.metrics}

        added = 0
        for table_name, measures in detected.items():
            for measure in measures:
                measure_name = str(measure.get("name", "")).strip()
                column_name = str(measure.get("column", "")).strip()
                if not measure_name or not column_name:
                    continue
                if measure_name.upper() in existing_metrics:
                    continue

                agg = SMLAggregationType(measure["aggregation"])
                aggregation_sql = agg.value.upper()
                table_alias = to_alias(table_name)

                sml.metrics.append(
                    SMLMetric(
                        unique_name=measure_name,
                        label=measure_name,
                        dataset=table_name,
                        source_column=column_name,
                        expression=f"{aggregation_sql}([{column_name}])",
                        sql_expression=f'{aggregation_sql}({table_alias}."{column_name}")',
                        aggregation=agg,
                        confidence=float(measure.get("confidence", 0.7)),
                        sync_enabled=True,
                        is_synthesized=True,
                        complexity_tier=1,
                    )
                )
                existing_metrics.add(measure_name.upper())
                added += 1

        if added:
            logger.info("Auto-detected %d simple metrics because OSI contained no explicit measures", added)
