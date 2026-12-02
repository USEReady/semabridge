"""Read-Only .env Credential Importer -> Fernet-Encrypted Saved Accounts (Zero os.environ Mutations)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from dotenv import dotenv_values

from semabridge.store.settings_ops import SettingsService


def import_accounts_from_dotenv(
    settings: SettingsService,
    env_path: str | Path = ".env",
    *,
    actor: str = "local_admin",
    tenant_id: str = "default",
) -> List[Dict[str, Any]]:
    """Parse workspace .env (read-only) and upsert matching Saved Accounts in the Vault."""
    path = Path(env_path)
    if not path.exists():
        return []

    vals = {k: str(v).strip() for k, v in dotenv_values(path).items() if v is not None and str(v).strip()}
    imported: List[Dict[str, Any]] = []

    if vals.get("FABRIC_TENANT_ID") and vals.get("FABRIC_CLIENT_ID"):
        imported.append(
            settings.save_account(
                account_id="acc-env-fabric",
                name="Workspace .env — Microsoft Fabric",
                plugin_id="fabric",
                auth_mode="service_principal",
                config={
                    "tenant_id": vals["FABRIC_TENANT_ID"],
                    "client_id": vals["FABRIC_CLIENT_ID"],
                    "workspace_id": vals.get("FABRIC_WORKSPACE_ID", ""),
                },
                secrets={"client_secret": vals.get("FABRIC_CLIENT_SECRET", "")},
                actor=actor,
                tenant_id=tenant_id,
            )
        )

    if vals.get("SNOWFLAKE_ACCOUNT"):
        sf_secrets: Dict[str, str] = {}
        if vals.get("SNOWFLAKE_PASSWORD"):
            sf_secrets["password"] = vals["SNOWFLAKE_PASSWORD"]
        if vals.get("SNOWFLAKE_TOKEN"):
            sf_secrets["access_token"] = vals["SNOWFLAKE_TOKEN"]
        if vals.get("SNOWFLAKE_PRIVATE_KEY_PATH") and Path(vals["SNOWFLAKE_PRIVATE_KEY_PATH"]).exists():
            sf_secrets["private_key_pem"] = Path(vals["SNOWFLAKE_PRIVATE_KEY_PATH"]).read_text(encoding="utf-8")
        auth_mode = "key_pair" if "private_key_pem" in sf_secrets else ("oauth" if "access_token" in sf_secrets else (vals.get("SNOWFLAKE_AUTHENTICATOR") or "password").lower())
        imported.append(
            settings.save_account(
                account_id="acc-env-snowflake",
                name=f"Workspace .env — Snowflake ({vals['SNOWFLAKE_ACCOUNT']})",
                plugin_id="snowflake",
                auth_mode=auth_mode,
                config={
                    "account": vals["SNOWFLAKE_ACCOUNT"],
                    "user": vals.get("SNOWFLAKE_USER", ""),
                    "warehouse": vals.get("SNOWFLAKE_WAREHOUSE", "COMPUTE_WH"),
                    "database": vals.get("SNOWFLAKE_DATABASE", ""),
                    "schema": vals.get("SNOWFLAKE_SCHEMA", "PUBLIC"),
                    "semantic_view": vals.get("SNOWFLAKE_SEMANTIC_VIEW", ""),
                    "role": vals.get("SNOWFLAKE_ROLE", ""),
                    "authenticator": vals.get("SNOWFLAKE_AUTHENTICATOR", ""),
                },
                secrets=sf_secrets,
                actor=actor,
                tenant_id=tenant_id,
            )
        )

    if vals.get("DATABRICKS_HOST"):
        imported.append(
            settings.save_account(
                account_id="acc-env-databricks",
                name="Workspace .env — Databricks",
                plugin_id="databricks",
                auth_mode="pat" if vals.get("DATABRICKS_TOKEN") else "oauth_m2m",
                config={
                    "host": vals["DATABRICKS_HOST"],
                    "http_path": vals.get("DATABRICKS_HTTP_PATH", ""),
                    "catalog": vals.get("DATABRICKS_CATALOG", "main"),
                    "schema": vals.get("DATABRICKS_SCHEMA", "default"),
                    "client_id": vals.get("DATABRICKS_CLIENT_ID", ""),
                },
                secrets={
                    k: v
                    for k, v in {
                        "access_token": vals.get("DATABRICKS_TOKEN", ""),
                        "client_secret": vals.get("DATABRICKS_CLIENT_SECRET", ""),
                    }.items()
                    if v
                },
                actor=actor,
                tenant_id=tenant_id,
            )
        )

    return imported

