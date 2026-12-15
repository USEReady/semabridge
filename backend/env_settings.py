"""
Environment (.env) and Databricks configuration manager.
Reads/writes .env in the project root, loads variables into os.environ,
and masks sensitive credentials before returning them to the UI.
"""

import json
import os
import re
from typing import Any

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_FILE = os.path.join(ROOT_DIR, ".env")
DATABRICKS_CFG_FILE = os.path.join(ROOT_DIR, "databricks_config.json")

SECRET_KEYS = {
    "DATABRICKS_TOKEN",
    "SF_PASSWORD",
    "SNOWFLAKE_PASSWORD",
    "SF_PRIVATE_KEY_PASSPHRASE",
    "API_SECRET_KEY",
}

ENV_SCHEMA = [
    {
        "key": "DATABRICKS_SERVER_HOSTNAME",
        "label": "Databricks Workspace Hostname",
        "group": "databricks",
        "secret": False,
        "placeholder": "adb-xxxxxxxxxxxx.xx.azuredatabricks.net",
        "description": "Workspace hostname without https:// prefix.",
    },
    {
        "key": "DATABRICKS_HTTP_PATH",
        "label": "SQL Warehouse HTTP Path",
        "group": "databricks",
        "secret": False,
        "placeholder": "/sql/1.0/warehouses/xxxxxxxxxxxxxxxx",
        "description": "HTTP path of the target Databricks SQL Warehouse.",
    },
    {
        "key": "DATABRICKS_CATALOG",
        "label": "Default Unity Catalog",
        "group": "databricks",
        "secret": False,
        "placeholder": "databricks_poc",
        "description": "Target Unity Catalog name for schemas and tables.",
    },
    {
        "key": "DATABRICKS_AUTH_TYPE",
        "label": "Authentication Type",
        "group": "databricks",
        "secret": False,
        "placeholder": "databricks-oauth",
        "description": "Use 'databricks-oauth' for browser SSO or 'pat' for Personal Access Token.",
    },
    {
        "key": "DATABRICKS_TOKEN",
        "label": "Databricks Personal Access Token",
        "group": "databricks",
        "secret": True,
        "placeholder": "dapi********************************",
        "description": "Optional PAT when not using browser OAuth SSO. Stored only in .env and never logged.",
    },
    {
        "key": "DATABRICKS_STAGING_VOLUME",
        "label": "Unity Catalog Staging Volume",
        "group": "databricks",
        "secret": False,
        "placeholder": "/Volumes/databricks_poc/default/staging",
        "description": "Optional UC Volume path for Parquet staging + COPY INTO. Leave blank for batched INSERT.",
    },
    {
        "key": "DEFAULT_TARGET_SCHEMA",
        "label": "Default Target Schema",
        "group": "migration",
        "secret": False,
        "placeholder": "PBIX_MIGRATION",
        "description": "Fallback schema name when not specified in a migration run.",
    },
    {
        "key": "MAX_UPLOAD_MB",
        "label": "Max PBIX Upload Size (MB)",
        "group": "migration",
        "secret": False,
        "placeholder": "250",
        "description": "Maximum allowed .pbix upload size in megabytes.",
    },
    {
        "key": "LOG_LEVEL",
        "label": "Backend Log Level",
        "group": "app",
        "secret": False,
        "placeholder": "INFO",
        "description": "Structured logging verbosity (DEBUG, INFO, WARNING, ERROR).",
    },
]


def _is_secret(key: str) -> bool:
    upper = key.upper()
    return upper in SECRET_KEYS or any(tok in upper for tok in ("TOKEN", "PASSWORD", "SECRET", "PRIVATE_KEY"))


def _mask_value(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 8:
        return "••••••••"
    return f"{val[:4]}••••{val[-4:]}"


def parse_env_file(path: str = ENV_FILE) -> dict[str, str]:
    values: dict[str, str] = {}
    if not os.path.exists(path):
        return values
    with open(path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip()
            if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
                v = v[1:-1]
            values[k] = v
    return values


def load_databricks_json_defaults() -> dict[str, str]:
    if not os.path.exists(DATABRICKS_CFG_FILE):
        return {}
    try:
        with open(DATABRICKS_CFG_FILE, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        return {
            "DATABRICKS_SERVER_HOSTNAME": str(cfg.get("server_hostname") or ""),
            "DATABRICKS_HTTP_PATH": str(cfg.get("http_path") or ""),
            "DATABRICKS_CATALOG": str(cfg.get("catalog") or ""),
            "DATABRICKS_AUTH_TYPE": str(cfg.get("auth_type") or "databricks-oauth"),
            "DATABRICKS_TOKEN": str(cfg.get("access_token") or ""),
            "DATABRICKS_STAGING_VOLUME": str(cfg.get("staging_volume") or ""),
        }
    except Exception:
        return {}


def load_env_into_process() -> dict[str, str]:
    """Load .env values (and fallback databricks_config.json defaults) into os.environ."""
    defaults = load_databricks_json_defaults()
    file_vals = parse_env_file()
    merged = {**defaults, **file_vals}
    for k, v in merged.items():
        if v and k not in os.environ:
            os.environ[k] = v
    return merged


def get_settings_for_ui() -> dict[str, Any]:
    """Return schema-driven env settings plus custom .env keys, with all secrets masked."""
    defaults = load_databricks_json_defaults()
    file_vals = parse_env_file()
    known_keys = {item["key"] for item in ENV_SCHEMA}

    items = []
    for item in ENV_SCHEMA:
        k = item["key"]
        raw = file_vals.get(k) or os.environ.get(k) or defaults.get(k, "")
        if not raw:
            if k == "DATABRICKS_SERVER_HOSTNAME":
                raw = re.sub(r"^https?://", "", file_vals.get("DATABRICKS_HOST") or os.environ.get("DATABRICKS_HOST") or "").rstrip("/")
            elif k == "DATABRICKS_HTTP_PATH":
                wh = file_vals.get("DATABRICKS_WAREHOUSE_ID") or os.environ.get("DATABRICKS_WAREHOUSE_ID") or ""
                if wh:
                    raw = f"/sql/1.0/warehouses/{wh}"
            elif k == "DEFAULT_TARGET_SCHEMA":
                raw = file_vals.get("DATABRICKS_SCHEMA") or os.environ.get("DATABRICKS_SCHEMA") or ""
        secret = item["secret"] or _is_secret(k)
        items.append({
            **item,
            "secret": secret,
            "value": "" if secret else raw,
            "is_set": bool(raw),
            "masked_preview": _mask_value(raw) if (secret and raw) else "",
            "source": ".env" if k in file_vals else ("env" if k in os.environ else ("databricks_config.json" if defaults.get(k) else "unset")),
        })

    custom = []
    for k, v in sorted(file_vals.items()):
        if k in known_keys:
            continue
        secret = _is_secret(k)
        custom.append({
            "key": k,
            "value": "" if secret else v,
            "secret": secret,
            "is_set": bool(v),
            "masked_preview": _mask_value(v) if (secret and v) else "",
        })

    return {
        "env_file_path": os.path.relpath(ENV_FILE, ROOT_DIR),
        "env_file_exists": os.path.exists(ENV_FILE),
        "items": items,
        "custom": custom,
    }


def save_settings(updates: dict[str, str], custom: list[dict[str, str]] | None = None, sync_databricks_json: bool = False) -> dict[str, Any]:
    """Persist updated env variables to .env and update os.environ."""
    existing = parse_env_file()
    merged = dict(existing)

    for k, v in updates.items():
        clean_key = re.sub(r"[^A-Za-z0-9_]", "_", k.strip()).upper()
        if not clean_key:
            continue
        val_str = str(v) if v is not None else ""
        # Never overwrite an existing secret with a masked placeholder or empty string unless explicitly cleared
        if _is_secret(clean_key) and ("••••" in val_str or val_str == ""):
            continue
        if clean_key == "DATABRICKS_SERVER_HOSTNAME":
            val_str = re.sub(r"^https?://", "", val_str).rstrip("/")
        merged[clean_key] = val_str
        os.environ[clean_key] = val_str

    if custom is not None:
        known_keys = {item["key"] for item in ENV_SCHEMA}
        for k in list(merged.keys()):
            if k not in known_keys:
                del merged[k]
        for entry in custom:
            ck = re.sub(r"[^A-Za-z0-9_]", "_", (entry.get("key") or "").strip()).upper()
            cv = str(entry.get("value") or "")
            if not ck:
                continue
            if _is_secret(ck) and ("••••" in cv or cv == "") and ck in existing:
                merged[ck] = existing[ck]
            else:
                merged[ck] = cv
                os.environ[ck] = cv

    lines = [
        "# PBIX to Databricks Migration System Environment Configuration",
        "# Managed via Settings UI or edited directly. Never commit secrets.",
        "",
    ]
    for k, v in merged.items():
        escaped = v.replace('"', '\\"')
        lines.append(f'{k}="{escaped}"')

    with open(ENV_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    if sync_databricks_json and os.path.exists(DATABRICKS_CFG_FILE):
        try:
            with open(DATABRICKS_CFG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if merged.get("DATABRICKS_SERVER_HOSTNAME"):
                cfg["server_hostname"] = merged["DATABRICKS_SERVER_HOSTNAME"]
            if merged.get("DATABRICKS_HTTP_PATH"):
                cfg["http_path"] = merged["DATABRICKS_HTTP_PATH"]
            if merged.get("DATABRICKS_CATALOG"):
                cfg["catalog"] = merged["DATABRICKS_CATALOG"]
            if merged.get("DATABRICKS_AUTH_TYPE"):
                cfg["auth_type"] = merged["DATABRICKS_AUTH_TYPE"]
            if "DATABRICKS_STAGING_VOLUME" in merged:
                cfg["staging_volume"] = merged["DATABRICKS_STAGING_VOLUME"]
            with open(DATABRICKS_CFG_FILE, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2)
        except Exception:
            pass

    return get_settings_for_ui()


def clear_secret(key: str) -> dict[str, Any]:
    existing = parse_env_file()
    if key in existing:
        del existing[key]
        lines = [f'{k}="{v}"' for k, v in existing.items()]
        with open(ENV_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + ("\n" if lines else ""))
    os.environ.pop(key, None)
    return get_settings_for_ui()


def get_effective_databricks_config(overrides: dict[str, Any] | None = None) -> dict[str, str]:
    """Resolve effective Databricks connection config from overrides -> os.environ -> .env -> databricks_config.json."""
    load_env_into_process()
    defaults = load_databricks_json_defaults()
    file_vals = parse_env_file()
    ov = overrides or {}

    def pick(ov_key: str, *env_keys: str, default: str = "") -> str:
        v = ov.get(ov_key)
        if v is not None and str(v).strip() != "" and "••••" not in str(v):
            return str(v).strip()
        for ek in env_keys:
            val = os.environ.get(ek) or file_vals.get(ek) or defaults.get(ek)
            if val and str(val).strip():
                return str(val).strip()
        return default

    host = re.sub(r"^https?://", "", pick("server_hostname", "DATABRICKS_SERVER_HOSTNAME", "DATABRICKS_HOST")).rstrip("/")
    http_path = pick("http_path", "DATABRICKS_HTTP_PATH")
    if not http_path:
        wh_id = pick("warehouse_id", "DATABRICKS_WAREHOUSE_ID")
        if wh_id:
            http_path = f"/sql/1.0/warehouses/{wh_id}"
    token = pick("access_token", "DATABRICKS_TOKEN")
    auth_type = pick("auth_type", "DATABRICKS_AUTH_TYPE", default="pat" if token else "databricks-oauth")

    return {
        "server_hostname": host,
        "http_path": http_path,
        "catalog": pick("catalog", "DATABRICKS_CATALOG", default="databricks_poc"),
        "access_token": token,
        "auth_type": auth_type,
        "staging_volume": pick("staging_volume", "DATABRICKS_STAGING_VOLUME"),
    }
