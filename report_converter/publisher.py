"""Databricks Lakeview REST API publisher (create, update, publish)."""

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

SCRIPT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _build_api_client(config_path: str | None = None):
    cfg_file = config_path or os.path.join(SCRIPT_DIR, "databricks_config.json")
    cfg = json.load(open(cfg_file, encoding="utf-8")) if os.path.exists(cfg_file) else {}
    host = re.sub(r"^https?://", "", (cfg.get("server_hostname") or os.environ.get("DATABRICKS_HOST") or "")).rstrip("/")
    token = cfg.get("access_token") or os.environ.get("DATABRICKS_TOKEN") or ""
    http_path = cfg.get("http_path") or os.environ.get("DATABRICKS_HTTP_PATH") or ""
    warehouse_id = http_path.rstrip("/").split("/")[-1] if http_path else ""

    if not host:
        sys.exit("ERROR: server_hostname is required in databricks_config.json or DATABRICKS_HOST.")

    if token:
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    else:
        from databricks.sql.auth.auth import get_auth_provider
        from databricks.sql.auth.common import ClientContext
        from databricks.sql.common.unified_http_client import UnifiedHttpClient

        ctx = ClientContext(
            hostname=host,
            auth_type="databricks-oauth",
            oauth_client_id="databricks-cli",
            oauth_scopes=["all-apis", "offline_access"],
            oauth_redirect_port_range=[8020, 8021, 8022, 8023, 8024],
        )
        provider = get_auth_provider(ctx, UnifiedHttpClient(ctx))
        headers = {"Content-Type": "application/json"}
        provider.add_headers(headers)

    def api(method, path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(f"https://{host}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            err = e.read().decode("utf-8", errors="ignore")
            raise RuntimeError(f"{method} {path} -> HTTP {e.code}: {err}") from None

    return host, warehouse_id, api


def push_dashboard_to_databricks(
    lvdash_path: str,
    schema: str,
    config_path: str | None = None,
    parent_path: str | None = None,
    publish: bool = False,
    return_snapshot: bool = False,
):
    """Create/update (and optionally publish) a Lakeview dashboard via Databricks REST API."""
    host, warehouse_id, api = _build_api_client(config_path)

    if not parent_path:
        me = api("GET", "/api/2.0/preview/scim/v2/Me")
        user_name = me.get("userName")
        parent_path = f"/Workspace/Users/{user_name}/SemaBridge_Dashboards"
        api("POST", "/api/2.0/workspace/mkdirs", {"path": parent_path})

    serialized = open(lvdash_path, encoding="utf-8").read()
    display_name = f"{schema}_Dashboard"

    existing_id = None
    pre_change_snapshot = None
    try:
        listing = api("GET", f"/api/2.0/lakeview/dashboards?parent_path={urllib.parse.quote(parent_path)}")
        for d in listing.get("dashboards", []):
            if d.get("display_name") == display_name:
                existing_id = d.get("dashboard_id")
                break
    except Exception:
        pass

    if existing_id and return_snapshot:
        try:
            prev = api("GET", f"/api/2.0/lakeview/dashboards/{existing_id}")
            if prev.get("serialized_dashboard"):
                pre_change_snapshot = {
                    "dashboard_id": existing_id,
                    "display_name": prev.get("display_name") or display_name,
                    "serialized_dashboard": prev["serialized_dashboard"],
                    "parent_path": prev.get("parent_path") or parent_path,
                    "warehouse_id": prev.get("warehouse_id") or warehouse_id,
                }
        except Exception:
            pass

    payload = {"display_name": display_name, "serialized_dashboard": serialized, "parent_path": parent_path}
    if warehouse_id:
        payload["warehouse_id"] = warehouse_id

    res = api("PATCH", f"/api/2.0/lakeview/dashboards/{existing_id}", payload) if existing_id else api("POST", "/api/2.0/lakeview/dashboards", payload)
    dash_id = res["dashboard_id"]
    if publish:
        pub_body = {"embed_credentials": True}
        if warehouse_id:
            pub_body["warehouse_id"] = warehouse_id
        api("POST", f"/api/2.0/lakeview/dashboards/{dash_id}/published", pub_body)

    url = f"https://{host}/sql/dashboardsv3/{dash_id}"
    return (url, dash_id, pre_change_snapshot) if return_snapshot else (url, dash_id)


def restore_dashboard_snapshot(snapshot: dict, config_path: str | None = None) -> str:
    """Restore a Lakeview dashboard to its pre-change snapshot."""
    host, _, api = _build_api_client(config_path)
    dash_id = snapshot["dashboard_id"]
    payload = {
        "display_name": snapshot["display_name"],
        "serialized_dashboard": snapshot["serialized_dashboard"],
        "parent_path": snapshot["parent_path"],
    }
    if snapshot.get("warehouse_id"):
        payload["warehouse_id"] = snapshot["warehouse_id"]
    api("PATCH", f"/api/2.0/lakeview/dashboards/{dash_id}", payload)
    return f"https://{host}/sql/dashboardsv3/{dash_id}"
