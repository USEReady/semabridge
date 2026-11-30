"""Parity engine registry and factory."""
from __future__ import annotations

from typing import Optional

from semabridge.sync.parity_engines.base import EngineResult, ParityEngineAdapter, ParityResult
from semabridge.sync.parity_engines.databricks import DatabricksParityEngine
from semabridge.sync.parity_engines.snowflake import SnowflakeParityEngine


def get_engine_adapter(platform: str) -> Optional[ParityEngineAdapter]:
    """Return the ParityEngineAdapter for the given platform, or None if unsupported."""
    norm = str(platform or "").strip().lower()
    if norm == "snowflake":
        return SnowflakeParityEngine()
    elif norm in ("databricks", "spark"):
        return DatabricksParityEngine()
    return None


__all__ = [
    "EngineResult",
    "ParityResult",
    "ParityEngineAdapter",
    "SnowflakeParityEngine",
    "DatabricksParityEngine",
    "get_engine_adapter",
]
