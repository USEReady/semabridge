"""Symmetric Bidirectional Endpoint SPI (BI Layer <-> SIR <-> Data Layer)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from semabridge.sir.graph import SIRModel
from semabridge.spi.credentials import RunCredentials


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


SqlExecutorFn = Callable[[str], List[Dict[str, Any]]]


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
    ) -> Any: ...

    def deploy_from_sir(
        self,
        model: SIRModel,
        config: Mapping[str, Any],
        creds: RunCredentials,
        *,
        sql_executor: Optional[SqlExecutorFn] = None,
        prior_names: Optional[Mapping[str, str]] = None,
        expected_plan_digest: Optional[str] = None,
    ) -> Any: ...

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

