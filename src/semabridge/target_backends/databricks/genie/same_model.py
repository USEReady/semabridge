"""Interim same-model guard for Genie space creation (until conflict handling with
content-checked reuse arrives): SemaBridge does not silently create a second Genie
space for a model that already has one.

"Same model" = the same pbix content fingerprint (SHA-256 of the file), never the
name. Only spaces SemaBridge recorded in the SAME Databricks workspace count. What
decides is whether the space EXISTS in Genie -- not whether its project is live:
confirmed gone -> no conflict; still there -> refuse (for a deleted project's space,
the message says to delete it in Genie); cannot be checked -> refuse and ask to try
again (never guess).
A record without a fingerprint is recovered from its project's pbix where possible;
otherwise its identity is unknown and only the existing title check applies.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, Optional, Tuple

from semabridge.target_backends.databricks.genie.client import GenieApiError

SAME_MODEL_EXISTS = "genie_same_model_exists"
SAME_MODEL_UNVERIFIED = "genie_same_model_unverified"


def same_model_conflict(*, client: Any, records: Iterable[Dict[str, Any]], project_id: str, model_key: str,
                        fingerprint: Optional[str],
                        fingerprint_of: Callable[[str, str], Optional[str]],
                        project_label: Callable[[str], Optional[str]]) -> Optional[Tuple[str, str]]:
    """(error code, message) when this model must not get a new space; None otherwise.

    ``project_label(project_id)`` gives the project's name when the current user may
    see it, else None (the message then says "another project")."""
    if not fingerprint:
        return None                                    # identity unknown: the title check still applies
    me = (str(project_id), str(model_key or ""))
    for rec in records:
        if (rec.get("project_id"), rec.get("model_key") or "") == me:
            continue
        if not rec.get("space_id"):
            continue
        theirs = rec.get("fingerprint") or fingerprint_of(rec["project_id"], rec.get("model_key") or "")
        if not theirs or theirs != fingerprint:
            continue
        where = project_label(rec["project_id"])
        who = f"Project '{where}'" if where else "Another project"
        if rec["project_id"] == me[0]:
            who = "Another model of this project"
        try:
            client.get_space(rec["space_id"], include_serialized_space=False)
        except GenieApiError as exc:
            if exc.http_status == 404:
                continue                               # confirmed gone: no conflict
            return SAME_MODEL_UNVERIFIED, (
                f"{who} has a Genie space for this same model (same pbix file), and it could not be confirmed "
                "whether that space still exists. Try again later.")
        except Exception:
            return SAME_MODEL_UNVERIFIED, (
                f"{who} has a Genie space for this same model (same pbix file), and it could not be confirmed "
                "whether that space still exists. Try again later.")
        if rec.get("project_deleted"):
            return SAME_MODEL_EXISTS, (
                f"A Genie space for this same model (same pbix file) from a deleted project still exists in Genie"
                f"{(': ' + repr(rec.get('title'))) if rec.get('title') else ''}. Delete it in Genie, then try again.")
        return SAME_MODEL_EXISTS, (
            f"{who} already has a Genie space for this model (same pbix file). A second space for the same "
            "model is not created; handling this case is not available yet.")
    return None
