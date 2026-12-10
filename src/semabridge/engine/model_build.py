"""Shared SIR extraction + normalization chain used by both Sync and Drift."""

from __future__ import annotations

from typing import Any, List, Mapping, Optional, Tuple

from semabridge.ai_lifter import apply_ai_resolutions_to_sir
from semabridge.engine.post_deploy import demote_for_target
from semabridge.engine.window_lowering import lower_window_operands
from semabridge.governance.field_mapping import apply_field_overrides_to_sir
from semabridge.governance.preflight_review import apply_ontology_overrides
from semabridge.sir import DropEntry, SIRModel
from semabridge.spi import RunCredentials
from semabridge.verifier import demote_failing_calculated_columns


def build_comparable_model(
    project: Mapping[str, Any],
    plugin: Any,
    config: Mapping[str, Any],
    creds: RunCredentials,
    *,
    target_plugin_obj: Optional[Any] = None,
) -> Tuple[SIRModel, List[DropEntry]]:
    """Run the canonical 6-step SIR transform chain:

    extract -> ontology overrides -> field overrides -> AI resolutions ->
    demote_for_target -> demote_failing_calculated_columns.
    """
    target_cfg = dict(project.get("target_config") or {})
    sir_model = plugin.extract_to_sir(config, creds)
    sir_model = apply_ontology_overrides(sir_model, target_cfg.get("ontology_overrides"))
    sir_model = apply_field_overrides_to_sir(sir_model, target_cfg.get("field_overrides"))
    sir_model = apply_ai_resolutions_to_sir(sir_model, target_cfg.get("ai_resolved_metrics"))
    sir_model = lower_window_operands(sir_model)
    sir_model = demote_for_target(sir_model, str(project.get("target_plugin") or ""), target_plugin_obj)
    return demote_failing_calculated_columns(sir_model)
