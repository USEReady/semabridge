"""F3 ops: uploads on the durable data dir, CI workflows reference real paths, hosted workers run."""

from __future__ import annotations

import asyncio
import io
import re
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml
from fastapi import UploadFile

from semabridge.api.background import BackgroundSettings
from semabridge.api.uploads import save_tenant_upload
from semabridge.spi.file_access import resolve_read_path, runtime_data_dir, uploads_root

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
_PATH_TOKEN = re.compile(r"(?<![\w./-])((?:tests|Tests|Scripts|scripts|src|Config|deploy)/[\w./-]+)")


def test_uploads_land_under_data_dir_and_are_readable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace, data_dir = tmp_path / "app", tmp_path / "volume"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    monkeypatch.setenv("SEMABRIDGE_DATA_DIR", str(data_dir))
    assert runtime_data_dir() == data_dir and uploads_root() == data_dir / "uploads"

    upload = UploadFile(file=io.BytesIO(b"{}"), filename="model.bim")
    saved = asyncio.run(save_tenant_upload(upload, "acme"))
    stored = Path(saved["path"])
    assert stored.is_absolute() and stored.parent == (data_dir / "uploads" / "acme").resolve()
    assert not (workspace / ".semabridge_runtime").exists()

    assert resolve_read_path(saved["path"], {"_tenant_id": "acme"}, (".bim",)) == stored
    with pytest.raises(PermissionError):
        resolve_read_path(saved["path"], {"_tenant_id": "other"}, (".bim",))


def test_default_data_dir_keeps_cwd_relative_upload_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SEMABRIDGE_DATA_DIR", raising=False)
    saved = asyncio.run(save_tenant_upload(UploadFile(file=io.BytesIO(b"{}"), filename="m.bim"), "acme"))
    assert saved["path"].startswith(".semabridge_runtime/uploads/acme/")


def _run_scripts(node: Any) -> List[str]:
    if isinstance(node, dict):
        out = [str(node["run"])] if "run" in node else []
        return out + [s for v in node.values() for s in _run_scripts(v)]
    if isinstance(node, list):
        return [s for v in node for s in _run_scripts(v)]
    return []


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_workflows_reference_existing_paths(workflow: Path) -> None:
    doc = yaml.safe_load(workflow.read_text(encoding="utf-8"))
    missing = []
    for script in _run_scripts(doc):
        for token in _PATH_TOKEN.findall(script):
            if "*" in token or token.endswith((".log", ".json", ".sql")):
                continue
            if not (REPO_ROOT / token).exists():
                missing.append(token)
    assert not missing, f"{workflow.name} references missing paths: {missing}"


def test_ci_runs_ruff_gate() -> None:
    text = (REPO_ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert "ruff check src" in text


def _env_of(manifest: Dict[str, Any]) -> Dict[str, str]:
    if "spec" in manifest:
        return {k: str(v) for k, v in manifest["spec"]["containers"][0]["env"].items()}
    return {e["name"]: str(e.get("value", "")) for e in manifest.get("env", [])}


@pytest.mark.parametrize("manifest", ["deploy/snowflake-native/service.yaml", "deploy/databricks-app/app.yaml"])
def test_caller_identity_hosts_run_no_queue_worker(manifest: str) -> None:
    """Queued runs there could only use the app identity (more privilege than the requester)."""
    env = _env_of(yaml.safe_load((REPO_ROOT / manifest).read_text(encoding="utf-8")))
    assert BackgroundSettings.from_env(env).embedded_worker is False


def test_azure_replicas_share_the_data_volume() -> None:
    bicep = (REPO_ROOT / "deploy" / "azure" / "main.bicep").read_text(encoding="utf-8")
    assert "storageType: 'AzureFile'" in bicep
    assert bicep.count("volumes: dataVolumes") == 2  # API and worker
    assert "{ name: 'SEMABRIDGE_DATA_DIR', value: '/data' }" in bicep
