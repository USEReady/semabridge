"""Tenant-safe, size-capped model file upload helper."""

from __future__ import annotations

import pathlib
import uuid
from typing import Dict

from fastapi import HTTPException, UploadFile

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
UPLOADS_ROOT = pathlib.Path(".semabridge_runtime") / "uploads"


def _safe_tenant_dir(tenant_id: str) -> str:
    """Same sanitisation the Power BI plugin applies when checking upload ownership."""
    return "".join(ch if (ch.isalnum() or ch in {"_", "-"}) else "_" for ch in tenant_id).strip("_") or "default"


def _safe_file_name(raw: str) -> str:
    name = "".join(ch if (ch.isalnum() or ch in {"_", "-", "."}) else "_" for ch in pathlib.Path(raw).name)
    return name.strip("_.") or "uploaded_model.pbix"


async def save_tenant_upload(file: UploadFile, tenant_id: str) -> Dict[str, str]:
    """Store under ``uploads/<tenant>/<uuid8>_<name>`` and return the cwd-relative path.

    The relative path is what source plugins resolve against the process cwd, so the
    server's absolute filesystem layout is never disclosed and uploads never overwrite.
    """
    safe_tid = _safe_tenant_dir(tenant_id)
    uploads_root = UPLOADS_ROOT.resolve()
    uploads_dir = (uploads_root / safe_tid).resolve()
    if not uploads_dir.is_relative_to(uploads_root):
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
    return {"filename": stored_name, "path": (UPLOADS_ROOT / safe_tid / stored_name).as_posix()}
