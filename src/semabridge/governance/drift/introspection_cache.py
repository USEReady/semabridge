"""Re-export introspection cache from store layer to preserve engine/governance layer boundaries."""

from semabridge.store.drift_cache import (  # noqa: F401
    IntrospectionCache,
    _CacheEntry,
    _DEFAULT_CACHE,
    _IDENTITY_KEYS,
    clear_cache,
    derive_connection_identity,
    get_introspection_cache,
    invalidate_project_cache,
)
