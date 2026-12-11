"""Symmetric Bidirectional Endpoint SPI (BI Layer <-> SIR <-> Data Layer)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple, Union, cast, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from semabridge.sir.graph import SIRModel
from semabridge.spi.credentials import RunCredentials

logger = logging.getLogger(__name__)


class EndpointRole(str, Enum):
    BI = "bi"
    DATA = "data"


class DiscoveredOption(BaseModel):
    """Selectable resource item returned by live endpoint discovery."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: str
    label: str
    description: str = ""


class ConfigFieldSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    label: str
    field_type: str = "text"  # "text" | "password" | "select" | "file" | "boolean" | "number"
    required: bool = True
    placeholder: str = ""
    help_text: str = ""
    default: Optional[Any] = None
    options: Tuple[str, ...] = Field(default_factory=tuple)
    resource_kind: str = ""  # e.g. "workspaces", "semantic_models", "databases", "schemas"
    depends_on: Tuple[str, ...] = Field(default_factory=tuple)
    allow_custom: bool = True


class EndpointSchema(BaseModel):
    """JSON-Schema-compatible metadata driving dynamic React connector forms."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plugin_id: str
    display_name: str
    role: EndpointRole
    description: str
    icon: str = "database"
    source_fields: Tuple[ConfigFieldSpec, ...] = Field(default_factory=tuple)
    target_fields: Tuple[ConfigFieldSpec, ...] = Field(default_factory=tuple)


@dataclass(frozen=True)
class EndpointCapabilities:
    supports_extract: bool = True
    supports_deploy: bool = True
    supports_live_truth_query: bool = False
    supports_native_ai: bool = False
    supports_staged_swap: bool = True
    supports_object_tags: bool = True
    native_window_metrics: bool = False
    native_semi_additive: bool = False
    max_join_depth: int = 8


@dataclass(frozen=True)
class NativeAIResponse:
    answered: bool
    provider_name: str
    generated_sql: str = ""
    explanation: str = ""
    error: Optional[str] = None


@dataclass(frozen=True)
class QueryResult:
    """Canonical row-capped live query result; ``truncated`` is preserved all the way to callers."""

    rows: Tuple[Dict[str, Any], ...]
    truncated: bool = False
    row_limit: Optional[int] = None


SqlExecutorFn = Callable[[str], List[Dict[str, Any]]]

# Config keys that decide WHERE credentials are sent or WHO they authenticate as. They belong to the
# saved account only: a project's source/target config may never set or override them.
CONNECTION_IDENTITY_KEYS = frozenset(
    {
        "host", "account", "url", "server", "server_host", "server_hostname", "server_url", "base_url",
        "endpoint", "endpoint_url", "workspace_url", "workspace_host", "account_url",
        "user", "username", "authenticator", "role", "client_id", "tenant_id", "authority",
        "token_endpoint", "token_url", "oauth_token_endpoint", "login_url",
    }
)
# The subset that says WHERE an account connects (as opposed to who it authenticates as).
CONNECTION_LOCATION_KEYS = frozenset(
    {"host", "account", "url", "server", "server_host", "server_hostname", "server_url", "base_url",
     "endpoint", "endpoint_url", "workspace_url", "workspace_host", "account_url", "tenant_id", "authority"}
)
CREDENTIAL_SECRET_KEYS = ("access_token", "private_key_pem", "password", "client_secret")
BROWSER_SSO_AUTH = "externalbrowser"


def account_readiness_gaps(auth_mode: str, config: Mapping[str, Any], secrets: Mapping[str, Any]) -> List[str]:
    """Endpoint-agnostic structural check of a saved account: where it connects and how it signs in."""
    missing: List[str] = []
    if not any(str(config.get(k) or "").strip() for k in CONNECTION_LOCATION_KEYS):
        missing.append("connection location (account / host / server URL / tenant ID)")
    sso = BROWSER_SSO_AUTH in {auth_mode.strip().lower(), str(config.get("authenticator") or "").strip().lower()}
    if not sso and not any(str(secrets.get(k) or "").strip() for k in CREDENTIAL_SECRET_KEYS):
        missing.append("credential (token / key-pair PEM / password / client secret, or browser SSO)")
    if str(secrets.get("client_secret") or "").strip() and not str(config.get("client_id") or "").strip():
        missing.append("client_id for the client secret")
    return missing


def connection_identity_keys_in(config: Mapping[str, Any]) -> List[str]:
    """Identity keys present (non-empty) in a project-level config."""
    return sorted(k for k, v in config.items() if k.lower() in CONNECTION_IDENTITY_KEYS and v not in (None, ""))


def bound_config(
    account_config: Mapping[str, Any],
    project_config: Mapping[str, Any],
    tenant_id: str,
    **extra: Any,
) -> Dict[str, Any]:
    """The one way to build a plugin config: account config overlaid with the project's config (minus
    identity keys, which only the account sets), plus ``extra`` server keys, with ``_tenant_id`` pinned."""
    dropped = connection_identity_keys_in(project_config)
    if dropped:
        logger.warning("Ignoring connection-identity keys %s in project config: they come only from the saved account", dropped)
    safe_project = {k: v for k, v in project_config.items() if k.lower() not in CONNECTION_IDENTITY_KEYS}
    return {**account_config, **safe_project, **extra, "_tenant_id": tenant_id}


ColumnKey = Tuple[str, str]  # (table_id, column_id)


def bare_identifier(ref: str) -> str:
    """Last segment of a (possibly qualified, possibly quoted) reference: ``A."B"`` -> ``B``."""
    return ref.rsplit(".", 1)[-1].strip('"`')


def ref_scope(ref: str) -> str:
    """Qualifier of a reference (``""`` for a flat namespace): two fields collide when scope and name match."""
    return ref.rsplit(".", 1)[0] if "." in ref else ""


@dataclass(frozen=True)
class DeployedNames:
    """Exactly what a data endpoint deploys (or would deploy) for a model, from its own naming code.

    Governance and the API read target names only from here, never re-deriving platform rules.
    ``metric_refs`` / ``dimension_refs`` are the exact query references ``build_metric_query`` accepts;
    ``physical_tables`` are fully qualified base tables and ``physical_columns`` their physical names.
    All mapping fields are wrapped as read-only ``MappingProxyType`` instances on construction."""

    view_fqn: str
    target_namespace: str
    sql_dialect: str = ""  # ``semabridge.sql_ast.SqlDialect`` value metric formulas render in
    view_kind: str = ""  # e.g. "semantic_view" / "metric_view"
    metric_refs: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    dimension_refs: Mapping[ColumnKey, str] = field(default_factory=lambda: MappingProxyType({}))
    physical_tables: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    physical_columns: Mapping[ColumnKey, str] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        for attr in ("metric_refs", "dimension_refs", "physical_tables", "physical_columns"):
            val = getattr(self, attr)
            if not isinstance(val, MappingProxyType):
                object.__setattr__(self, attr, MappingProxyType(dict(val)))


@runtime_checkable
class CompiledPlanProtocol(Protocol):
    """Typed SPI contract for structured warehouse deployment plans (e.g. ``DeploymentPlan``)."""

    plan_id: str
    project_id: str
    target_plugin: str
    model_hash: str
    plan_digest: str
    target_namespace: str
    staging_namespace: str
    primary_view_name: str
    statements: Sequence[Any]
    artifacts: Mapping[str, str]
    name_plan: Any


@runtime_checkable
class DeployReceiptProtocol(Protocol):
    """Typed SPI contract for warehouse deployment receipts (e.g. ``DeployReceipt``)."""

    plan_id: str
    status: str
    executed_steps: int
    error: Optional[str]


CompiledArtifacts = Union[CompiledPlanProtocol, Mapping[str, Any]]
DeployOutcome = Union[DeployReceiptProtocol, Mapping[str, Any]]


@runtime_checkable
class SemanticEndpointPlugin(Protocol):
    """Uniform contract implemented by every BI endpoint and every Data endpoint."""

    plugin_id: str
    display_name: str
    role: EndpointRole

    def capabilities(self) -> EndpointCapabilities: ...

    def config_schema(self) -> EndpointSchema: ...

    def extract_to_sir(
        self,
        config: Mapping[str, Any],
        creds: RunCredentials,
    ) -> SIRModel: ...

    def compile_artifacts(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        prior_names: Optional[Mapping[str, str]] = None,
        *,
        creds: Optional[RunCredentials] = None,
    ) -> CompiledArtifacts: ...

    def deploy_from_sir(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        creds: RunCredentials,
        *,
        sql_executor: Optional[SqlExecutorFn] = None,
        prior_names: Optional[Mapping[str, str]] = None,
        expected_plan_digest: Optional[str] = None,
    ) -> DeployOutcome: ...

    def build_metric_query(
        self,
        view_ref: str,
        metric_ids: Sequence[str],
        dimensions: Sequence[str] = (),
        where_sql: Optional[str] = None,
    ) -> str: ...

    def ask_native_ai(
        self,
        question: str,
        view_ref: str,
        config: Mapping[str, Any],
        creds: RunCredentials,
    ) -> NativeAIResponse: ...

    def discover_resources(
        self,
        resource_kind: str,
        config: Mapping[str, Any],
        creds: RunCredentials,
    ) -> Sequence[DiscoveredOption]: ...


@runtime_checkable
class DataEndpointPlugin(SemanticEndpointPlugin, Protocol):
    """Contract of every ``EndpointRole.DATA`` endpoint: the plugin, not its callers, owns target naming."""

    def deployed_names(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        active_names: Optional[Mapping[str, str]] = None,
    ) -> DeployedNames:
        """Deployed (or planned) names; ``active_names`` are the names recorded by the last deploy."""
        ...


def deployed_names_of(
    plugin: SemanticEndpointPlugin,
    model: SIRModel,
    config: Mapping[str, Any],
    active_names: Optional[Mapping[str, str]] = None,
) -> Optional[DeployedNames]:
    """The data endpoint's deployed names; None for BI endpoints (they deploy no warehouse fields)."""
    if plugin.role != EndpointRole.DATA:
        return None
    return cast(DataEndpointPlugin, plugin).deployed_names(model, config, active_names)
