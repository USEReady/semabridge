"""Bundle retention: a revision is pruned only when nothing depends on it. Deployments
(used intents) and open previews keep their revision however old; unreadable
references prune nothing; pruning and pinning a preview share one lock."""

from __future__ import annotations

import hashlib
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from semabridge.target_backends.databricks import bundle
from semabridge.target_backends.databricks.deploy import store


def _view(text="version: 1.1\n"):
    return SimpleNamespace(view="v", fqn="c.s.v", yaml=text, body_sha256=hashlib.sha256(text.encode()).hexdigest(),
                           tables=[], warnings=[])


def _write(out: Path, rev: int, current=True):
    bundle.write_bundle(out, {"views": [], "tables": []}, [_view()], plan_revision=rev, catalog="c", schema="s")
    if current:
        bundle.set_current(out, rev, reset=True)


def _revs(out: Path):
    return sorted(int(p.name) for p in (out / "views").iterdir() if p.is_dir() and p.name.isdigit())


def _intent(out: Path, rev: int, status="open", expires_in=timedelta(minutes=30)):
    iid = uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    store.save_intent(intent_id=iid, run_id=uuid.uuid4().hex, project_id="p", model_key="m", plan_revision=rev,
                      fingerprint="f", intent={"request": {"out_dir": str(out)}}, created_by="u",
                      now=now + expires_in - store.INTENT_TTL)
    if status != "open":
        store.set_intent_status(iid, status)
    return iid


@pytest.fixture
def out(tmp_path):
    return tmp_path / "databricks" / f"proj-{uuid.uuid4().hex[:6]}" / "M"


def test_unreferenced_old_revisions_are_pruned_but_the_newest_are_kept(out, monkeypatch):
    monkeypatch.setattr(bundle, "revisions_in_use", lambda o: set())
    for rev in range(1, 9):
        _write(out, rev)
    assert _revs(out) == [4, 5, 6, 7, 8]                      # newest KEEP=5 kept, current among them


def test_a_deployed_revision_is_kept_however_old(out, monkeypatch):
    monkeypatch.setattr(bundle, "revisions_in_use", lambda o: {2})
    for rev in range(1, 10):
        _write(out, rev)
    assert 2 in _revs(out) and 1 not in _revs(out)


def test_unreadable_references_prune_nothing(out, monkeypatch):
    def boom(_out):
        raise RuntimeError("db down")

    monkeypatch.setattr(store, "bundle_revisions_in_use", boom)
    for rev in range(1, 9):
        _write(out, rev)
    assert _revs(out) == list(range(1, 9))


def test_current_revision_is_never_pruned(out, monkeypatch):
    monkeypatch.setattr(bundle, "revisions_in_use", lambda o: set())
    for rev in range(1, 8):
        _write(out, rev, current=False)
    bundle.set_current(out, 1, reset=True)                    # an old revision made current again
    assert 1 in _revs(out)


def test_store_reports_used_and_unexpired_open_intents_only(out):
    _intent(out, 1, status="used")
    _intent(out, 2, status="open")
    _intent(out, 3, status="invalidated")
    _intent(out, 4, status="open", expires_in=timedelta(minutes=-5))      # expired preview
    _intent(out.parent / "OTHER", 5, status="used")                       # another folder
    assert store.bundle_revisions_in_use(out) == [1, 2]


def test_store_matches_the_folder_however_it_was_written(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rel = Path("output") / "databricks" / f"proj-{uuid.uuid4().hex[:6]}" / "M"     # how the engine writes it
    _intent(rel, 7, status="used")
    assert store.bundle_revisions_in_use(tmp_path / rel) == [7]                    # absolute form
    assert store.bundle_revisions_in_use(str(rel).upper() if __import__("os").name == "nt" else rel) == [7]


def test_pinned_refuses_a_revision_that_no_longer_exists(out):
    _write(out, 1)
    with bundle.pinned(out, 1):
        pass
    with pytest.raises(bundle.BundleError):
        with bundle.pinned(out, 99):
            pass


def test_pruning_waits_while_a_preview_is_being_pinned(out, monkeypatch):
    monkeypatch.setattr(bundle, "revisions_in_use", lambda o: set())
    for rev in range(1, 6):
        _write(out, rev)
    order = []
    pinned = threading.Event()

    def preview():
        with bundle.pinned(out, 1):
            pinned.set()
            time.sleep(0.4)
            order.append("pin stored")

    t = threading.Thread(target=preview)
    t.start()
    pinned.wait(5)
    _write(out, 6, current=False)
    bundle.set_current(out, 6, reset=True)                    # would prune revision 1: waits for the pin
    order.append("pruned")
    t.join(5)
    assert order == ["pin stored", "pruned"]


def test_end_to_end_a_used_intent_keeps_its_revision(out):
    for rev in range(1, 4):
        _write(out, rev)
    _intent(out, 1, status="used")
    for rev in range(4, 12):
        _write(out, rev)
    assert 1 in _revs(out) and 2 not in _revs(out)
