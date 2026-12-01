"""Parity engine registry and factory."""
from __future__ import annotations

from typing import List, Optional, Tuple

from semabridge.sync.parity_engines.base import EngineResult, ParityEngineAdapter, ParityResult
from semabridge.sync.parity_engines.databricks import DatabricksParityEngine
from semabridge.sync.parity_engines.fabric import FabricParityEngine
from semabridge.sync.parity_engines.mock import MockParityEngine
from semabridge.sync.parity_engines.snowflake import SnowflakeParityEngine

REGISTERED_ENGINES: Tuple[str, ...] = ("snowflake", "databricks", "fabric")


def list_registered_engines() -> List[str]:
    """Return the ordered list of registered parity engine identifiers."""
    return list(REGISTERED_ENGINES)


def get_engine_adapter(platform: str, mode: str = "live") -> Optional[ParityEngineAdapter]:
    """Return the ParityEngineAdapter for the given platform and mode, or None if unsupported."""
    norm = str(platform or "").strip().lower()
    base_adapter = None
    if norm == "snowflake":
        base_adapter = SnowflakeParityEngine()
    elif norm in ("databricks", "spark"):
        base_adapter = DatabricksParityEngine()
    elif norm in ("fabric", "powerbi"):
        base_adapter = FabricParityEngine()
    elif norm == "mock":
        return MockParityEngine(platform="mock")
    else:
        return None

    if str(mode or "").strip().lower() == "mock":
        return MockParityEngine(platform=norm, delegate_adapter=base_adapter)

    return base_adapter


__all__ = [
    "EngineResult",
    "ParityResult",
    "ParityEngineAdapter",
    "SnowflakeParityEngine",
    "DatabricksParityEngine",
    "FabricParityEngine",
    "MockParityEngine",
    "REGISTERED_ENGINES",
    "get_engine_adapter",
    "list_registered_engines",
]
