"""Create or update one Power BI model's Genie space, without overwriting edits
made in Genie. Databricks-specific (no generic container abstraction yet).

Edit detection uses two hashes, both kept in SemaBridge's deploy records:

* ``sent``   -- what SemaBridge sent (title, description, definition);
* ``stored`` -- what Genie returned right after SemaBridge's write.

At the next sync Genie's current definition is read again: if it no longer
hashes to ``stored``, someone changed the space in Genie, and SemaBridge skips
it with a warning. If it does, and the new definition differs from ``sent``,
the space is updated.

Records use the model key ``genie::<model key>`` and kind ``genie_space``, so
the metric view deploy (owned objects, runs, leases, reconcile) never sees them.
No migration: the existing deploy tables are reused.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple

from semabridge.target_backends.databricks.genie.client import GenieApiError, GenieClient
from semabridge.target_backends.databricks.genie.space_builder import SpaceSpec, canonical, checksum

logger = logging.getLogger(__name__)

KIND = "genie_space"
WRITER_REVISION = "genie-1"

VERIFY_PENDING = "verify_pending"
NOT_CREATED = "not_created"
UP_TO_DATE = "up_to_date"
NEEDS_UPDATE = "needs_update"
EDITED = "edited_in_genie"
MISSING = "missing_in_genie"
UNREACHABLE = "unreachable"


class _Retry(Exception):
    """A parallel request created the space while we waited: sync again as an update."""


class SpaceSyncError(RuntimeError):
    def __init__(self, message: str, *, code: str = "genie_space_sync_failed", uncertain: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.uncertain = uncertain


@dataclass(frozen=True)
class SpaceRecord:
    space_id: str
    sent: str
    stored: str
    outcome: str
    details: Dict[str, Any]


def genie_model_key(model_key: str) -> str:
    from semabridge.target_backends.databricks.deploy.store import GENIE_MODEL_PREFIX

    return f"{GENIE_MODEL_PREFIX}{model_key or ''}"


def latest_record(store: Any, project_id: str, model_key: str) -> Optional[SpaceRecord]:
    for rec in store.owned_objects(project_id, genie_model_key(model_key)).values():   # newest first
        if rec.get("kind") != KIND:
            continue
        details = rec.get("details") or {}
        return SpaceRecord(space_id=str(details.get("space_id") or rec["fqn"].split(".", 1)[-1]),
                           sent=str(rec.get("body_sha256") or ""), stored=str(rec.get("definition_hash") or ""),
                           outcome=str(rec.get("outcome") or ""), details=details)
    return None


def _sent_hash(body: Dict[str, Any]) -> str:
    """The hash Genie's copy will have if it holds exactly what was sent."""
    raw = body.get("serialized_space")
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except ValueError:
        parsed = {"unparsed": str(raw)}
    return checksum({"title": body.get("title") or "", "description": body.get("description") or "",
                     "space": parsed})


def _current_hash(space: Dict[str, Any]) -> str:
    raw = space.get("serialized_space")
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except ValueError:
        parsed = {"unparsed": str(raw)}
    return checksum({"title": space.get("title") or "", "description": space.get("description") or "",
                     "space": parsed})


class GenieSpaceSync:
    def __init__(self, client: GenieClient, store: Any, *, project_id: str, model_key: str, catalog: str,
                 schema: str, warehouse_id: Optional[str], workspace_host: str, identity: str,
                 parent_path: Optional[str] = None, fingerprint: Optional[str] = None,
                 same_model_guard: Optional[Callable[[], Optional[Tuple[str, str]]]] = None) -> None:
        self.client = client
        #: the model's pbix fingerprint, recorded with the space (same-model check)
        self.fingerprint = fingerprint
        #: before a CREATE: (code, message) when another project's space is this same model
        self.same_model_guard = same_model_guard
        self.store = store
        self.project_id = str(project_id)
        self.model_key = str(model_key or "")
        self.catalog, self.schema = catalog, schema
        self.warehouse_id = warehouse_id
        self.workspace_host = workspace_host
        self.identity = identity
        self.parent_path = parent_path

    # --- read-only -------------------------------------------------------------------------------

    def status(self, spec: Optional[SpaceSpec]) -> Dict[str, Any]:
        rec = latest_record(self.store, self.project_id, self.model_key)
        if rec is None:
            return {"state": NOT_CREATED, "space_id": None}
        out: Dict[str, Any] = {"space_id": rec.space_id, "recorded_outcome": rec.outcome,
                               "url": f"https://{self.workspace_host}/genie/rooms/{rec.space_id}"}
        try:
            current = self.client.get_space(rec.space_id)
        except GenieApiError as exc:
            if exc.http_status == 404:
                return {**out, "state": MISSING, "message": "The space recorded by SemaBridge no longer exists in "
                                                           "Genie. Syncing creates a new one."}
            return {**out, "state": UNREACHABLE, "message": f"Genie could not be read: {exc}"}
        stored = rec.stored
        if rec.details.get("verify_pending"):
            # Our last write was recorded but could not be read back. Genie's copy counts as
            # ours only if it is exactly what we sent; anything else is protected as an edit.
            stored = str(rec.details.get("expected_hash") or "")
        if not stored or _current_hash(current) != stored:
            return {**out, "state": EDITED, "message": "This space was changed in Genie after SemaBridge's last "
                                                       "sync. SemaBridge will not overwrite it."}
        if spec is not None and spec.checksum == rec.sent:
            return {**out, "state": UP_TO_DATE}
        return {**out, "state": NEEDS_UPDATE}

    # --- writes (only after an explicit confirmation by the caller) --------------------------------

    def sync(self, spec: SpaceSpec, *, plan_revision: int, user_id: Optional[str]) -> Dict[str, Any]:
        if not spec.included:
            raise SpaceSyncError("No verified metric view of this model can go into a Genie space.",
                                 code="nothing_to_sync")
        st = self.status(spec)
        state = st["state"]
        if state == EDITED:
            return {**st, "outcome": "skipped"}
        if state == UP_TO_DATE:
            return {**st, "outcome": "no_op"}
        if state == UNREACHABLE:
            raise SpaceSyncError(st.get("message") or "Genie could not be read", code="genie_unreachable")
        body = {"title": spec.title, "description": spec.description,
                "serialized_space": canonical(spec.serialized_space)}
        creating = state in (NOT_CREATED, MISSING)
        rec = latest_record(self.store, self.project_id, self.model_key)
        old_title = str((rec.details if rec else {}).get("title") or "")
        retitle = not creating and bool(old_title) and old_title != spec.title
        holder, held = self._leases(spec.title) if creating or retitle else (None, [])
        try:
            if creating:
                again = self.status(spec)                    # under the leases: did a parallel request win?
                if again["state"] not in (NOT_CREATED, MISSING):
                    raise _Retry()
            space_id, outcome = self._write(spec, body, creating, st.get("space_id"), retitle)
            # Record what was sent BEFORE reading back: a failed read-back must never make
            # our own change look like an edit in Genie (which would stop all future syncs).
            self._record(space_id, outcome, spec, "", plan_revision, user_id, pending=True,
                         expected=_sent_hash(body))
        except _Retry:
            self._release(holder, held)
            holder, held = None, []
            return self.sync(spec, plan_revision=plan_revision, user_id=user_id)
        finally:
            self._release(holder, held)
        url = f"https://{self.workspace_host}/genie/rooms/{space_id}"
        try:
            stored = _current_hash(self.client.get_space(space_id))
        except Exception as exc:
            logger.warning("Genie space %s written but not read back: %s", space_id, exc)
            return {"state": VERIFY_PENDING, "outcome": outcome, "space_id": space_id, "url": url,
                    "message": "Saved in Genie, but it could not be read back; it is checked on the next sync "
                               "(any other change in Genie is then kept, never overwritten)."}
        self._record(space_id, outcome, spec, stored, plan_revision, user_id)
        return {"state": UP_TO_DATE, "outcome": outcome, "space_id": space_id, "url": url}

    def _write(self, spec: SpaceSpec, body: Dict[str, Any], creating: bool, space_id: Optional[str],
               retitle: bool) -> Tuple[str, str]:
        try:
            if creating:
                if self.same_model_guard is not None:
                    conflict = self.same_model_guard()
                    if conflict:
                        raise SpaceSyncError(conflict[1], code=conflict[0])
                self._refuse_duplicate_title(spec.title)
                if not self.warehouse_id:
                    raise SpaceSyncError("No SQL warehouse is known for this project's connection.",
                                         code="no_warehouse")
                create = {**body, "warehouse_id": self.warehouse_id}
                if self.parent_path:
                    create["parent_path"] = self.parent_path
                resp = self.client.create_space(create)
                new_id = str(resp.get("space_id") or resp.get("id") or "")
                if not new_id:
                    raise SpaceSyncError("Genie did not return the new space's id: check Genie for a space titled "
                                         f"'{spec.title}' before trying again.", code="genie_uncertain",
                                         uncertain=True)
                return new_id, "created"
            if retitle:                                       # the title changes: it must stay unique
                self._refuse_duplicate_title(spec.title, except_id=space_id)
            self.client.update_space(str(space_id), body)
            return str(space_id), "updated"
        except GenieApiError as exc:
            if exc.uncertain:
                raise SpaceSyncError(
                    f"Genie may or may not have applied the change ({exc}). Check the space titled '{spec.title}' "
                    "in Genie before trying again.", code="genie_uncertain", uncertain=True) from None
            raise SpaceSyncError(str(exc), code="genie_write_failed") from None

    def _leases(self, title: str) -> Tuple[str, list]:
        """Database leases (they work across server processes) on this workspace's pbix
        fingerprint and on the title, so two requests -- from this project or another --
        can never create two spaces for the same model or with the same title."""
        host = str(self.workspace_host or "").strip().lower()
        keys = [f"genie|{host}|title|{hashlib.sha256(title.casefold().encode('utf-8')).hexdigest()[:40]}"]
        if self.fingerprint:
            keys.append(f"genie|{host}|fp|{self.fingerprint}")
        holder = f"genie-{uuid.uuid4().hex[:24]}"
        held: list = []
        for key in sorted(keys):                              # fixed order: no deadlock
            if not self.store.acquire_lease(key, holder):
                self._release(holder, held)
                raise SpaceSyncError("Another Genie space change for this model or title is in progress. "
                                     "Try again in a moment.", code="genie_busy")
            held.append(key)
        return holder, held

    def _release(self, holder: Optional[str], held: list) -> None:
        for key in reversed(held or []):
            try:
                self.store.release_lease(key, holder)
            except Exception:
                logger.warning("could not release Genie lease %s", key)
        if held:
            held.clear()

    # --- internals -------------------------------------------------------------------------------

    def _refuse_duplicate_title(self, title: str, except_id: Optional[str] = None) -> None:
        """Before creating (or renaming): a space with the same title may be one an
        earlier, uncertain create left behind. Never make a second one silently."""
        token: Optional[str] = None
        for _ in range(20):
            page = self.client.list_spaces(token)
            for s in page.get("spaces") or []:
                sid = str(s.get("space_id") or s.get("id") or "")
                if except_id and sid == str(except_id):
                    continue
                if str(s.get("title") or "") == title:
                    raise SpaceSyncError(
                        f"A Genie space titled '{title}' already exists (id {s.get('space_id') or s.get('id')}). "
                        "Rename or delete it in Genie, or enter its id as this model's manual Genie space id.",
                        code="genie_space_title_exists")
            token = page.get("next_page_token")
            if not token:
                return

    def _record(self, space_id: str, outcome: str, spec: SpaceSpec, stored: str, plan_revision: int,
                user_id: Optional[str], *, pending: bool = False, expected: str = "") -> None:
        run_id = f"genie-{uuid.uuid4().hex[:24]}"
        mk = genie_model_key(self.model_key)
        self.store.start_run(run_id=run_id, project_id=self.project_id, model_key=mk,
                             plan_revision=int(plan_revision or 0), writer_revision=WRITER_REVISION,
                             catalog=self.catalog, schema=self.schema, stub_form="none",
                             workspace_host=self.workspace_host, warehouse_id=self.warehouse_id,
                             identity=self.identity)
        self.store.record_object(run_id=run_id, project_id=self.project_id, model_key=mk, kind=KIND,
                                 fqn=f"genie_space.{space_id}", outcome=outcome, body_sha256=spec.checksum,
                                 definition_hash=stored,
                                 details={"space_id": space_id, "title": spec.title, "label": spec.label,
                                          "fingerprint": self.fingerprint,
                                          "included": list(spec.included),
                                          "left_out": [dict(x) for x in spec.left_out], "by": user_id,
                                          **({"verify_pending": True, "expected_hash": expected} if pending
                                             else {})})
        self.store.finish_run(run_id, "succeeded", {"genie_space": space_id, "outcome": outcome})
