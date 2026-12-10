"""Tenant-safe, size-capped model file upload helper."""

from __future__ import annotations

import pathlib
import uuid
from typing import Dict

from fastapi import HTTPException, UploadFile

from semabridge.spi.file_access import safe_tenant_dir, uploads_root

MAX_UPLOAD_BYTES = 50 * 1024 * 1024


def _safe_tenant_dir(tenant_id: str) -> str:
    """Same sanitisation the file-access guard applies when checking upload ownership."""
    return safe_tenant_dir(tenant_id) or "default"


def _client_path(dest: pathlib.Path) -> str:
    """cwd-relative when the data dir sits under the cwd (local dev), else the absolute volume path."""
    cwd = pathlib.Path.cwd().resolve()
    return (dest.relative_to(cwd) if dest.is_relative_to(cwd) else dest).as_posix()


def _safe_file_name(raw: str) -> str:
    name = "".join(ch if (ch.isalnum() or ch in {"_", "-", "."}) else "_" for ch in pathlib.Path(raw).name)
    return name.strip("_.") or "uploaded_model.pbix"


async def save_tenant_upload(file: UploadFile, tenant_id: str) -> Dict[str, str]:
    """Store under ``<data dir>/uploads/<tenant>/<uuid8>_<name>`` (shared durable volume).

    The returned path is what source plugins resolve (``resolve_read_path``); uploads never overwrite.
    """
    safe_tid = _safe_tenant_dir(tenant_id)
    root = uploads_root().resolve()
    uploads_dir = (root / safe_tid).resolve()
    if not uploads_dir.is_relative_to(root):
        raise HTTPException(status_code=400, detail="Invalid tenant upload path.")
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Uploaded file exceeds 50 MB limit.")
    safe_name = _safe_file_name(file.filename or "")
    stored_name = f"{uuid.uuid4().hex[:8]}_{safe_name}"
    dest = (uploads_dir / stored_name).resolve()
    if not dest.is_relative_to(uploads_dir):
        raise HTTPException(status_code=400, detail="Invalid upload filename.")
    uploads_dir.mkdir(parents=True, exist_ok=True)
    with dest.open("xb") as fh:
        fh.write(content)
    return {"filename": stored_name, "path": _client_path(dest)}
