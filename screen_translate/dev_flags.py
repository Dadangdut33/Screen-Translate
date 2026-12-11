"""Development-only testing switches.

All ``DEV_*`` boolean flags in this module are strictly for local manual testing
and MUST remain ``False`` in commits and production builds. The test suite enforces
via :func:`all_dev_bool_flags` that no ``DEV_*`` flag is committed as ``True``.
"""

from __future__ import annotations

import os

# DEV-ONLY SWITCH: Set True temporarily (or set SCREEN_TRANSLATE_DEV_FORCE_UPDATE=1)
# to bypass semver/commit checks and force the in-app upgrader dialog for manual testing.
DEV_BYPASS_UPDATE_VERSION_CHECK: bool = False
DEV_BYPASS_UPDATE_ENV_VAR: str = "SCREEN_TRANSLATE_DEV_FORCE_UPDATE"


def _is_truthy_env(var_name: str) -> bool:
    """Return True when environment variable *var_name* holds a truthy flag value."""
    return os.environ.get(var_name, "").strip().lower() in {"1", "true", "yes", "on"}


def is_update_version_check_bypassed() -> bool:
    """Return True when the dev-only update-version check bypass is enabled."""
    return DEV_BYPASS_UPDATE_VERSION_CHECK or _is_truthy_env(DEV_BYPASS_UPDATE_ENV_VAR)


def all_dev_bool_flags() -> dict[str, bool]:
    """Return all ``DEV_*`` boolean flags defined in this module for CI prod checks."""
    return {
        name: val
        for name, val in globals().items()
        if name.startswith("DEV_") and isinstance(val, bool)
    }
