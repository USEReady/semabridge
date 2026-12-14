"""Platform name -> AiPlatform. The only place Ask AI chooses by platform.

Platforms are registered by the composition root (``semabridge.api.ai_wiring``)
-- never discovered by scanning and never imported from here, so
``semabridge.ai`` stays free of platform code. An unregistered platform
(Snowflake, on this branch) gets ``None``: its existing Ask AI path is used
unchanged."""

from __future__ import annotations

import threading
from typing import Dict, List, Optional

from semabridge.ai.platforms.base import AiPlatform


class PlatformRegistry:
    def __init__(self) -> None:
        self._platforms: Dict[str, AiPlatform] = {}
        self._lock = threading.Lock()

    def register(self, platform: AiPlatform, *, replace: bool = False) -> None:
        key = str(platform.name or "").strip().lower()
        if not key:
            raise ValueError("an AI platform needs a name")
        with self._lock:
            if key in self._platforms and not replace:
                raise RuntimeError(f"AI platform {key!r} is registered twice")
            self._platforms[key] = platform

    def get(self, target: Optional[str]) -> Optional[AiPlatform]:
        return self._platforms.get(str(target or "").strip().lower())

    def names(self) -> List[str]:
        return sorted(self._platforms)

    def clear(self) -> None:
        with self._lock:
            self._platforms.clear()


#: the process-wide registry (filled at startup by ``semabridge.api.ai_wiring``)
registry = PlatformRegistry()
