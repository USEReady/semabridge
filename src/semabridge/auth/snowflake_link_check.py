"""Which Snowflake projects have no linked Snowflake account (read-only).

With auth on, such a project runs with the server's shared Snowflake login only
when the acting user or the project's owner is an admin or allow-listed
(core.engine.deployment.snowflake). Run this before switching auth on, to see who
needs to link an account:

    python -m semabridge.auth.snowflake_link_check
"""

from __future__ import annotations

from typing import Any, Dict, List


def _snowflake_target(parsed: Dict[str, Any]) -> Dict[str, Any] | None:
    targets = parsed.get("targets") if isinstance(parsed.get("targets"), list) else []
    target = parsed.get("target") if isinstance(parsed.get("target"), dict) else None
    candidates = [t for t in targets if isinstance(t, dict)] + ([target] if target else [])
    from semabridge.target_rules.registry import canonical_target

    for t in candidates:
        if canonical_target(str(t.get("type") or "snowflake")) == "snowflake":
            return t
    if not candidates:
        return {}                                   # no target saved: a Snowflake project (legacy)
    return None


def unlinked_snowflake_projects() -> List[Dict[str, str]]:
    """[{project_id, reason}] for real projects whose Snowflake target links no account."""
    import yaml

    from semabridge.api.services.project_config_store import latest_config_texts, project_ids_with_config

    ids = [p for p in project_ids_with_config() if p and not p.startswith("preview")]
    out = []
    for pid, text in sorted(latest_config_texts(ids).items()):
        try:
            parsed = yaml.safe_load(text) or {}
        except Exception:
            out.append({"project_id": pid, "reason": "config unreadable"})
            continue
        target = _snowflake_target(parsed if isinstance(parsed, dict) else {})
        if target is None:
            continue                                # not a Snowflake project
        if not str(target.get("identity_id") or "").strip():
            out.append({"project_id": pid, "reason": "no linked Snowflake account"})
    return out


if __name__ == "__main__":
    rows = unlinked_snowflake_projects()
    if not rows:
        print("Every Snowflake project links its own Snowflake account.")
    for r in rows:
        print(f"{r['project_id']}: {r['reason']}")
