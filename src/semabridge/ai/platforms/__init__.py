"""Ask AI platforms: the factory interface and the registry."""

from semabridge.ai.platforms.base import AiPlatform
from semabridge.ai.platforms.registry import PlatformRegistry, registry

__all__ = ["AiPlatform", "PlatformRegistry", "registry"]
