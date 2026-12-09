"""C1: one server-side path guard for BI plugin reads (models/workbooks) and writes (exports)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from semabridge.endpoints.bi.powerbi_fabric.discovery import discover_powerbi_files
from semabridge.endpoints.bi.powerbi_fabric.plugin import PowerBIEndpointPlugin
from semabridge.endpoints.bi.tableau.discovery import discover_tableau_resources
from semabridge.endpoints.bi.tableau.plugin import TableauEndpointPlugin
from semabridge.sir import SIRColumn, SIRModel, SIRTable
from semabridge.spi import RunCredentials
from semabridge.spi.file_access import WATCH_DIRS_KEY, resolve_read_path, resolve_write_path

_TMSL = {"model": {"tables": [{"name": "Sales", "columns": [{"name": "Amount", "dataType": "decimal"}],
                               "measures": [{"name": "Total", "expression": "SUM(Sales[Amount])"}]}]}}
_TWB = """<workbook><datasources><datasource name="d"><connection class="snowflake">
<relation name="Orders" table="[PUBLIC].[ORDERS]" type="table"/></connection>
<column name="[Sales]" datatype="real" role="measure"/></datasource></datasources></workbook>"""


@pytest.fixture()
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SEMABRIDGE_MODEL_ROOTS", raising=False)
    return tmp_path


def _model() -> SIRModel:
    return SIRModel(model_id="m", name="m", tables=(SIRTable(table_id="t", source_name="T", columns=(SIRColumn(column_id="a", source_name="A"),)),))


def test_read_guard_tenant_uploads_extensions_and_symlink_escape(workspace: Path) -> None:
    uploads = workspace / ".semabridge_runtime" / "uploads"
    (uploads / "acme").mkdir(parents=True)
    (uploads / "other").mkdir(parents=True)
    (uploads / "acme" / "m.bim").write_text("{}")
    (uploads / "other" / "m.bim").write_text("{}")
    cfg = {"_tenant_id": "acme"}
    assert resolve_read_path(".semabridge_runtime/uploads/acme/m.bim", cfg, (".bim",)).name == "m.bim"
    with pytest.raises(PermissionError, match="Cross-tenant"):
        resolve_read_path(".semabridge_runtime/uploads/other/m.bim", cfg, (".bim",))
    with pytest.raises(PermissionError, match="extension"):
        resolve_read_path(".semabridge_runtime/uploads/acme/m.bim", cfg, (".pbix",))
    outside = workspace.parent / f"{workspace.name}_secret.bim"
    outside.write_text("{}")
    (uploads / "acme" / "link.bim").symlink_to(outside)
    with pytest.raises(PermissionError, match="outside allowed"):
        resolve_read_path(".semabridge_runtime/uploads/acme/link.bim", cfg, (".bim",))
    with pytest.raises(PermissionError, match="outside allowed"):
        resolve_read_path(str(outside), cfg, (".bim",))


def test_watch_folders_discovered_are_also_resolvable(workspace: Path) -> None:
    watch = workspace / "watched"
    watch.mkdir()
    (watch / "m.bim").write_text(json.dumps(_TMSL))
    (watch / "wb.twb").write_text(_TWB)
    cfg = {"_tenant_id": "acme", WATCH_DIRS_KEY: [str(watch)]}
    pbi_opts = discover_powerbi_files(cfg)
    assert [Path(o.value).name for o in pbi_opts] == ["m.bim"]
    model = PowerBIEndpointPlugin().extract_to_sir({**cfg, "pbix_path": pbi_opts[0].value}, RunCredentials())
    assert model.metric_map()["total"]
    tab_opts = discover_tableau_resources("local_workbooks", cfg, RunCredentials())
    tab_model = TableauEndpointPlugin().extract_to_sir({**cfg, "workbook_path": tab_opts[0].value}, RunCredentials())
    assert tab_model.table_map()["orders"]
    # The user-controllable 'watch_dirs' key is not trusted by either discovery or resolution.
    untrusted = {"_tenant_id": "acme", "watch_dirs": [str(watch)]}
    assert discover_powerbi_files(untrusted) == []
    with pytest.raises(PermissionError):
        PowerBIEndpointPlugin().extract_to_sir({**untrusted, "pbix_path": str(watch / "m.bim")}, RunCredentials())


def test_tableau_workbook_path_is_allow_listed(workspace: Path) -> None:
    stray = workspace / "stray"
    stray.mkdir()
    (stray / "wb.twb").write_text(_TWB)
    (stray / "passwd.txt").write_text("x")
    plugin = TableauEndpointPlugin()
    with pytest.raises(PermissionError, match="outside allowed"):
        plugin.extract_to_sir({"_tenant_id": "acme", "workbook_path": str(stray / "wb.twb")}, RunCredentials())
    with pytest.raises(PermissionError, match="extension"):
        plugin.extract_to_sir({"_tenant_id": "acme", "workbook_path": str(stray / "passwd.txt")}, RunCredentials())


def test_write_guard_confines_exports_to_tenant_output_folder(workspace: Path) -> None:
    cfg = {"_tenant_id": "acme"}
    dest = resolve_write_path("artifacts/model.bim", cfg, (".bim",))
    assert dest == (workspace / ".semabridge_runtime" / "outputs" / "acme" / "artifacts" / "model.bim").resolve()
    for bad, err in (("/etc/x.bim", "Absolute"), ("../../x.bim", "escapes"), ("artifacts/x.py", "extension")):
        with pytest.raises(PermissionError, match=err):
            resolve_write_path(bad, cfg, (".bim",))
    with pytest.raises(PermissionError, match="tenant"):
        resolve_write_path("model.bim", {}, (".bim",))
    escape_dir = workspace / "elsewhere"
    escape_dir.mkdir()
    (workspace / ".semabridge_runtime" / "outputs" / "acme" / "linked").symlink_to(escape_dir)
    with pytest.raises(PermissionError, match="escapes"):
        resolve_write_path("linked/model.bim", cfg, (".bim",))


def test_bi_deploys_write_only_inside_tenant_outputs(workspace: Path) -> None:
    cfg = {"_tenant_id": "acme", "output_bim_path": "out/model.bim", "output_tds_path": "out/ds.tds"}
    pbi = PowerBIEndpointPlugin().deploy_from_sir(_model(), cfg, RunCredentials())
    tab = TableauEndpointPlugin().deploy_from_sir(_model(), cfg, RunCredentials())
    assert pbi["status"] == tab["status"] == "deployed"
    assert (workspace / ".semabridge_runtime/outputs/acme/out/model.bim").is_file()
    assert (workspace / ".semabridge_runtime/outputs/acme/out/ds.tds").is_file()
    with pytest.raises(PermissionError):
        PowerBIEndpointPlugin().deploy_from_sir(_model(), {"_tenant_id": "acme", "output_bim_path": str(workspace / "x.bim")}, RunCredentials())
    with pytest.raises(PermissionError):
        TableauEndpointPlugin().deploy_from_sir(_model(), {"_tenant_id": "acme", "output_tds_path": "../../../x.tds"}, RunCredentials())
    assert not (workspace / "x.bim").exists()
