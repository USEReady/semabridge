"""Review-gated Host LLM business description generator (one call per model)."""

from __future__ import annotations

import json
from typing import Any, Dict, Mapping, Optional

from semabridge.ai_lifter.providers import build_llm_client
from semabridge.sir import SIRModel
from semabridge.store import ControlPlaneStore, ProjectRole, ProjectRow, SettingsService


def generate_ontology_descriptions(
    store: ControlPlaneStore,
    settings: SettingsService,
    *,
    project_id: str,
    model: SIRModel,
    actor: str = "local_admin",
    tenant_id: str = "default",
    llm_client: Optional[Any] = None,
) -> Dict[str, str]:
    """Generate one-sentence business descriptions via a single Host LLM call and stage in ontology_overrides.

    Descriptions are stored in target_config.ontology_overrides.descriptions behind the review step
    and never auto-applied to a deployed snapshot.
    """
    row = store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id=tenant_id)
    proj = store.get_project_dict(row)
    client = llm_client or build_llm_client(settings.resolve_default_ai_provider(tenant_id))
    if client is None:
        raise ValueError("No Host LLM provider configured for ontology description generation.")

    catalog_payload = {
        "model": model.name,
        "tables": [
            {
                "table_id": t.table_id,
                "name": t.source_name,
                "columns": [c.source_name for c in t.columns if not c.presentation.is_hidden],
            }
            for t in model.tables
        ],
        "metrics": [{"metric_id": m.metric_id, "name": m.source_name} for m in model.metrics if m.is_deployable],
    }
    system_prompt = (
        "You are a semantic-layer data steward. Return ONLY valid JSON mapping object keys "
        "('table::<table_id>', '<table_id>.<column_id>', or '<metric_id>') to concise one-sentence business descriptions."
    )
    user_prompt = json.dumps(catalog_payload)
    raw_reply = client.complete(system_prompt, user_prompt) if hasattr(client, "complete") else client(system_prompt, user_prompt)
    parsed: Mapping[str, Any] = json.loads(raw_reply) if isinstance(raw_reply, str) else raw_reply
    descriptions = {str(k): str(v).strip() for k, v in parsed.items() if str(v).strip()}

    tcfg = dict(proj["target_config"] or {})
    ov = dict(tcfg.get("ontology_overrides") or {})
    existing = dict(ov.get("descriptions") or {})
    existing.update(descriptions)
    ov["descriptions"] = existing
    tcfg["ontology_overrides"] = ov
    with store.session(tenant_id) as sess:
        db_row = sess.get(ProjectRow, project_id)
        if db_row is not None:
            db_row.target_config_json = json.dumps(tcfg)
    return descriptions
