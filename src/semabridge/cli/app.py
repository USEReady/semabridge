"""SemaBridge Typer CLI (serve, worker, endpoints, dry-run, sync)."""

from __future__ import annotations

import json
import typer
import uvicorn
from rich.console import Console
from rich.table import Table

from semabridge.api.app import create_app
from semabridge.endpoints.bootstrap import register_builtin_endpoints
from semabridge.engine import SyncEngine, run_worker_loop
from semabridge.platform import resolve_host_runtime
from semabridge.store import ControlPlaneStore

cli = typer.Typer(name="semabridge", help="Universal Bidirectional BI <-> Data Semantic Compiler")
console = Console()


@cli.command("endpoints")
def cmd_endpoints() -> None:
    """List all registered bidirectional BI and Data semantic endpoints."""
    reg = register_builtin_endpoints()
    tbl = Table(title="Registered SemaBridge Endpoints")
    tbl.add_column("ID", style="cyan", no_wrap=True)
    tbl.add_column("Role", style="green")
    tbl.add_column("Display Name", style="bold")
    tbl.add_column("Native AI")
    for schema in reg.list_schemas():
        caps = reg.get(schema.plugin_id).capabilities()
        tbl.add_row(schema.plugin_id, schema.role.value.upper(), schema.display_name, "Yes" if caps.supports_native_ai else "No")
    console.print(tbl)


@cli.command("serve")
def cmd_serve(host: str = "0.0.0.0", port: int = 8002) -> None:
    """Start the SemaBridge API and bundled web UI server."""
    uvicorn.run(create_app(), host=host, port=port)


@cli.command("worker")
def cmd_worker(worker_id: str = "cli-worker-1") -> None:
    """Start a durable background job queue worker."""
    reg = register_builtin_endpoints()
    ctx = resolve_host_runtime()
    store = ControlPlaneStore(ctx.database_url)
    run_worker_loop(SyncEngine(store=store, registry=reg), worker_id=worker_id)


@cli.command("compile-pbix")
def cmd_compile_pbix(
    pbix_path: str,
    target: str = "snowflake",
    database_or_catalog: str = "ANALYTICS",
    schema: str = "PUBLIC",
    staging_schema: str = "SEMABRIDGE_STAGING",
) -> None:
    """Run an instant offline PBIX -> SIR -> Target Plan compilation."""
    reg = register_builtin_endpoints()
    store = ControlPlaneStore("sqlite:///:memory:")
    tcfg = (
        {"catalog": database_or_catalog, "schema": schema, "staging_schema": staging_schema}
        if target == "databricks"
        else {"database": database_or_catalog, "schema": schema, "staging_schema": staging_schema}
    )
    proj = store.create_project(
        name=pbix_path.split("/")[-1],
        source_plugin="powerbi",
        target_plugin=target,
        source_config={"pbix_path": pbix_path},
        target_config=tcfg,
    )
    res = SyncEngine(store=store, registry=reg).execute_run(project_id=proj["project_id"], run_kind="dry_run")
    console.print_json(json.dumps({k: v for k, v in res.items() if k != "artifacts"}))


def main() -> None:
    cli()


if __name__ == "__main__":
    main()

