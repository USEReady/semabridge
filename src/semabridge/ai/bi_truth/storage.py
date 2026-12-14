"""Safe storage for the BI-Truth JSON files (review fix B5).

* **All or nothing**: a file is written to a temporary file in the same folder and
  then renamed over the old one, so a crash never leaves half a file.
* **One lock per file, across processes**: a read-change-write takes the file's
  lock -- a thread lock for this process plus an exclusive lock file
  (``<file>.lock``, created with O_EXCL) for other processes. Reentrant within a
  thread. A lock file older than ``STALE_AFTER`` (a crashed holder) is taken over.
* **A damaged file is an error**, never "empty": it is left untouched (and copied
  aside once for inspection) and the caller gets ``StoreDamaged``.
* **Run history per project**: ``trim_runs`` keeps the newest ``limit`` runs of
  EACH project, so one busy project never pushes out another project's history.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

STALE_AFTER = 120.0          # seconds: a lock file older than this belongs to a crashed process
WAIT_FOR = 60.0              # seconds a writer waits for the lock before giving up

_registry_lock = threading.Lock()
_locks: Dict[str, "FileLock"] = {}


class StoreDamaged(RuntimeError):
    """A BI-Truth file exists but cannot be read; it is not treated as empty."""


class StoreBusy(RuntimeError):
    """Another process held the file's lock for too long."""


class FileLock:
    """Reentrant within a thread; exclusive across threads and processes."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self._thread_lock = threading.RLock()
        self._local = threading.local()

    def _depth(self) -> int:
        return getattr(self._local, "depth", 0)

    def acquire(self) -> None:
        self._thread_lock.acquire()
        if self._depth() == 0:
            try:
                self._acquire_file()
            except BaseException:
                self._thread_lock.release()
                raise
        self._local.depth = self._depth() + 1

    def release(self) -> None:
        depth = self._depth() - 1
        self._local.depth = depth
        if depth == 0:
            try:
                os.unlink(self.lock_path)
            except FileNotFoundError:
                pass
        self._thread_lock.release()

    def __enter__(self) -> "FileLock":
        self.acquire()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()

    def _acquire_file(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + WAIT_FOR
        while True:
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w") as fh:
                    fh.write(f"{os.getpid()} {time.time()}")
                return
            except FileExistsError:
                try:
                    if time.time() - self.lock_path.stat().st_mtime > STALE_AFTER:
                        os.unlink(self.lock_path)          # a crashed holder: take over
                        continue
                except FileNotFoundError:
                    continue
                if time.monotonic() > deadline:
                    raise StoreBusy(f"{self.path.name} is locked by another process; try again") from None
                time.sleep(0.05)


def lock_for(path: Path) -> FileLock:
    """The one lock of ``path`` in this process (every caller shares it)."""
    key = os.path.normcase(os.path.abspath(str(path)))
    with _registry_lock:
        lock = _locks.get(key)
        if lock is None:
            lock = _locks[key] = FileLock(Path(path))
        return lock


def read_json(path: Path, empty: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    """The file's JSON object; ``empty()`` only when the file does not exist."""
    p = Path(path)
    if not p.exists():
        return empty()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("the file does not hold a JSON object")
        return data
    except Exception as exc:
        keep = p.with_name(p.name + ".damaged")
        try:
            if not keep.exists():
                keep.write_bytes(p.read_bytes())
        except Exception:
            pass
        raise StoreDamaged(f"{p.name} is damaged and was not changed ({type(exc).__name__}: {exc}); "
                           f"a copy is kept as {keep.name}. Repair or remove it to continue.") from None


def write_json(path: Path, data: Dict[str, Any]) -> None:
    """Write atomically: temp file in the same folder, flushed, then renamed over the file."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


@contextmanager
def transaction(path: Path, empty: Callable[[], Dict[str, Any]]) -> Iterator[Dict[str, Any]]:
    """with transaction(p, empty) as data: change data -> written when the block ends."""
    with lock_for(path):
        data = read_json(path, empty)
        yield data
        write_json(path, data)


def trim_runs(runs: List[Dict[str, Any]], limit: int = 50, key: Optional[Callable[[Dict[str, Any]], Any]] = None
              ) -> List[Dict[str, Any]]:
    """Newest-first runs, keeping at most ``limit`` per project (order kept)."""
    key = key or (lambda r: (str(r.get("project_id") or ""), str(r.get("model_key") or "")))
    seen: Dict[Any, int] = {}
    out = []
    for r in runs:
        k = key(r)
        seen[k] = seen.get(k, 0) + 1
        if seen[k] <= limit:
            out.append(r)
    return out
