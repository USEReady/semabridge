"""Shared SIR extraction + normalization chain used by both Sync and Drift."""

from __future__ import annotations

from typing import Any, List, Mapping, Optional, Tuple

from semabridge.ai_lifter import apply_ai_resolutions_to_sir
from semabridge.engine.let_lowering import lower_let_bindings
from semabridge.engine.post_deploy import demote_for_target
from semabridge.engine.window_lowering import lower_window_operands
from semabridge.sir import DropEntry, SIRModel, apply_field_overrides_to_sir, apply_ontology_overrides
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
    target_plugin = str(project.get("target_plugin") or "")
    sir_model = lower_window_operands(sir_model)
    sir_model = demote_for_target(
        sir_model,
        target_plugin,
        target_plugin_obj,
        target_cfg=target_cfg,
    )
    if target_plugin.strip().lower() == "snowflake":
        sir_model = lower_let_bindings(sir_model)
    return demote_failing_calculated_columns(sir_model)
