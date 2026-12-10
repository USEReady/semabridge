"""Zero-Config Host Runtime Adapters (local, azure, snowflake_native, databricks_app).

Automatically binds:
1. Host Identity (Entra EasyAuth, SPCS Sf-Context-Current-User, Databricks X-Forwarded-Email)
2. Host Target Warehouse Credentials (/snowflake/session/token, X-Forwarded-Access-Token OBO)
3. Host Database URL (SQLite local fallback, Azure Managed Identity PG, Lakebase, Snowflake Hybrid)
4. Zero-Egress Host LLM Provider metadata (Azure OpenAI, SNOWFLAKE.CORTEX.COMPLETE, Mosaic AI)
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Mapping, Optional

from semabridge.platform.easyauth import decode_client_principal, easyauth_trusted
from semabridge.platform.lakebase import (
    DurableDatabaseRequiredError,
    LakebaseTokenProvider,
    PasswordProvider,
    lakebase_database_url,
)
from semabridge.spi import RunCredentials
from semabridge.spi.file_access import runtime_data_dir


class DeploymentProfile(str, Enum):
    LOCAL = "local"
    AZURE = "azure"
    SNOWFLAKE_NATIVE = "snowflake_native"
    DATABRICKS_APP = "databricks_app"


# Profiles where warehouse calls run as the requesting user (SPCS executeAsCaller / Databricks OBO
# token). A background run there would have only the app's service identity, i.e. more privilege
# than its requester, so runs on these profiles are always executed inline as the caller.
CALLER_IDENTITY_PROFILES = frozenset({DeploymentProfile.SNOWFLAKE_NATIVE, DeploymentProfile.DATABRICKS_APP})


@dataclass(frozen=True)
class HostUserIdentity:
    provider: str
    user_id: str
    email: str
    display_name: str
    tenant_id: str = "default"


@dataclass(frozen=True)
class HostRuntimeContext:
    profile: DeploymentProfile
    database_url: str
    auto_bound_endpoint: Optional[str]  # None | "snowflake" | "databricks"
    llm_provider_name: str
    platform_auth_enabled: bool


def detect_deployment_profile(env: Optional[Mapping[str, str]] = None) -> DeploymentProfile:
    src = env if env is not None else os.environ
    raw = str(src.get("SEMABRIDGE_DEPLOYMENT_PROFILE") or "").strip().lower()
    aliases = {
        "": DeploymentProfile.LOCAL,
        "dev": DeploymentProfile.LOCAL,
        "local": DeploymentProfile.LOCAL,
        "azure": DeploymentProfile.AZURE,
        "snowflake": DeploymentProfile.SNOWFLAKE_NATIVE,
        "spcs": DeploymentProfile.SNOWFLAKE_NATIVE,
        "snowflake_native": DeploymentProfile.SNOWFLAKE_NATIVE,
        "databricks": DeploymentProfile.DATABRICKS_APP,
        "databricks_app": DeploymentProfile.DATABRICKS_APP,
    }
    if raw not in aliases:
        raise ValueError(f"Unknown SEMABRIDGE_DEPLOYMENT_PROFILE={raw!r}")
    return aliases[raw]


def resolve_host_runtime(env: Optional[Mapping[str, str]] = None) -> HostRuntimeContext:
    src = env if env is not None else os.environ
    profile = detect_deployment_profile(src)
    platform_auth = str(src.get("SEMABRIDGE_PLATFORM_AUTH") or "").strip().lower() in {"1", "true", "yes"}

    explicit_db = str(src.get("SEMABRIDGE_DATABASE_URL") or "").strip()
    if not explicit_db:
        lakebase_url = lakebase_database_url(src) if profile == DeploymentProfile.DATABRICKS_APP else None
        if lakebase_url:
            explicit_db = lakebase_url  # password: per-connection OAuth token (database_password_provider)
        else:
            data_dir = runtime_data_dir(src)
            data_dir.mkdir(parents=True, exist_ok=True)
            explicit_db = f"sqlite:///{(data_dir / 'semabridge.sqlite').resolve()}"

    if profile == DeploymentProfile.SNOWFLAKE_NATIVE:
        return HostRuntimeContext(
            profile=profile,
            database_url=explicit_db,
            auto_bound_endpoint="snowflake",
            llm_provider_name="snowflake_cortex_complete",
            platform_auth_enabled=platform_auth,
        )
    if profile == DeploymentProfile.DATABRICKS_APP:
        return HostRuntimeContext(
            profile=profile,
            database_url=explicit_db,
            auto_bound_endpoint="databricks",
            llm_provider_name="databricks_mosaic_ai",
            platform_auth_enabled=platform_auth,
        )
    if profile == DeploymentProfile.AZURE:
        return HostRuntimeContext(
            profile=profile,
            database_url=explicit_db,
            auto_bound_endpoint=None,
            llm_provider_name="azure_openai",
            platform_auth_enabled=platform_auth,
        )
    return HostRuntimeContext(
        profile=profile,
        database_url=explicit_db,
        auto_bound_endpoint=None,
        llm_provider_name="local_configured",
        platform_auth_enabled=False,
    )


def _sanitize_tenant(raw: str) -> str:
    return "".join(c if (c.isalnum() or c in {"_", "-"}) else "_" for c in raw).strip("_")


def _azure_easyauth_identity(norm: Mapping[str, str], env: Mapping[str, str]) -> Optional[HostUserIdentity]:
    """Entra user from EasyAuth headers; tenant comes from the principal's tenant-id claim."""
    if not easyauth_trusted(env):
        return None
    name = norm.get("x-ms-client-principal-name", "")
    if not name:
        return None
    sub = norm.get("x-ms-client-principal-id", name)
    principal = decode_client_principal(norm.get("x-ms-client-principal", ""))
    raw_tid = (principal.tenant_id if principal else None) or str(env.get("SEMABRIDGE_AZURE_TENANT_ID") or "").strip()
    if raw_tid == "*":
        return None
    tid = _sanitize_tenant(raw_tid) or "entra"
    return HostUserIdentity("azure_entra", sub, name if "@" in name else "", name, tenant_id=tid)


def extract_host_identity(
    headers: Mapping[str, str],
    env: Optional[Mapping[str, str]] = None,
) -> Optional[HostUserIdentity]:
    ctx = resolve_host_runtime(env)
    if not ctx.platform_auth_enabled:
        return None
    norm = {k.lower(): v.strip() for k, v in headers.items() if v}

    if ctx.profile == DeploymentProfile.AZURE:
        return _azure_easyauth_identity(norm, env if env is not None else os.environ)
    if ctx.profile == DeploymentProfile.SNOWFLAKE_NATIVE:
        sf_user = norm.get("sf-context-current-user", "")
        if sf_user:
            return HostUserIdentity("snowflake_spcs", sf_user.lower(), "", sf_user, tenant_id="snowflake_consumer")
    if ctx.profile == DeploymentProfile.DATABRICKS_APP:
        email = norm.get("x-forwarded-email", "")
        sub = norm.get("x-forwarded-user", email)
        disp = norm.get("x-forwarded-preferred-username", email or sub)
        if sub or email:
            return HostUserIdentity("databricks_app", sub, email, disp, tenant_id="databricks_workspace")
    return None


def resolve_host_bound_credentials(
    headers: Optional[Mapping[str, str]] = None,
    env: Optional[Mapping[str, str]] = None,
    spcs_token_path: Path = Path("/snowflake/session/token"),
) -> RunCredentials:
    """Resolve zero-config warehouse credentials from the hosting runtime when available."""
    src = env if env is not None else os.environ
    hdrs = {k.lower(): v.strip() for k, v in (headers or {}).items() if v}
    profile = detect_deployment_profile(src)

    if profile == DeploymentProfile.SNOWFLAKE_NATIVE:
        caller_tok = hdrs.get("sf-context-current-user-token")
        if caller_tok:
            return RunCredentials(
                auth_mode="oauth_obo",
                principal_id=hdrs.get("sf-context-current-user", "spcs_caller"),
                access_token=caller_tok,
            )
        if spcs_token_path.exists():
            return RunCredentials(
                auth_mode="session_token",
                principal_id="spcs_service",
                access_token=spcs_token_path.read_text(encoding="utf-8").strip(),
            )

    if profile == DeploymentProfile.DATABRICKS_APP:
        obo_tok = hdrs.get("x-forwarded-access-token")
        if obo_tok:
            return RunCredentials(
                auth_mode="oauth_obo",
                principal_id=hdrs.get("x-forwarded-email", "dbx_user"),
                access_token=obo_tok,
            )
        if src.get("DATABRICKS_TOKEN"):
            return RunCredentials(
                auth_mode="service_principal",
                principal_id=src.get("DATABRICKS_CLIENT_ID", "dbx_app"),
                access_token=src["DATABRICKS_TOKEN"],
            )

    return RunCredentials(auth_mode="none")


def database_password_provider(ctx: HostRuntimeContext, env: Optional[Mapping[str, str]] = None) -> Optional[PasswordProvider]:
    """Per-connection password source for the control-plane DB, when the host requires one."""
    env = env if env is not None else os.environ
    if ctx.profile != DeploymentProfile.DATABRICKS_APP or not ctx.database_url.startswith("postgresql"):
        return None
    if str(env.get("SEMABRIDGE_DATABASE_URL") or "").strip():
        return None  # an explicit URL carries its own credentials
    host, cid, secret = (str(env.get(k) or "").strip() for k in ("DATABRICKS_HOST", "DATABRICKS_CLIENT_ID", "DATABRICKS_CLIENT_SECRET"))
    if not (host and cid and secret):
        raise DurableDatabaseRequiredError(
            "Lakebase is bound (PGHOST set) but the app OAuth credentials DATABRICKS_HOST / DATABRICKS_CLIENT_ID / "
            "DATABRICKS_CLIENT_SECRET are missing, so no database password can be issued."
        )
    return LakebaseTokenProvider(host, cid, secret)


def require_durable_database(ctx: HostRuntimeContext) -> None:
    """Databricks Apps have an ephemeral filesystem: a SQLite control plane would silently lose all state."""
    if ctx.profile == DeploymentProfile.DATABRICKS_APP and ctx.database_url.startswith("sqlite"):
        raise DurableDatabaseRequiredError(
            "The databricks_app profile needs a durable control-plane database: bind a Lakebase 'database' "
            "resource to the app (injects PGHOST/PGUSER/PGDATABASE) or set SEMABRIDGE_DATABASE_URL."
        )
