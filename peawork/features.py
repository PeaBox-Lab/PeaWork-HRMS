"""Organisation-level feature flags with sensible global fallbacks."""

from __future__ import annotations

from typing import Any

from .config import Settings, get_settings
from .models import Organization

# Flags stored in ``organizations.features`` (JSON).  A missing flag falls back
# to the global setting, so existing deployments keep their current behaviour.
FEATURE_SETTINGS = {
    "sso": "sso_enabled",
    "scim": "scim_enabled",
    "mfa_required": None,
    "billing": "billing_enabled",
    "object_storage": "object_storage_enabled",
    "ha": "ha_enabled",
}


def feature_enabled(
    name: str, org: Organization | None = None, settings: Settings | None = None
) -> bool:
    settings = settings or get_settings()
    flags: dict[str, Any] = {}
    if org is not None:
        raw = getattr(org, "features", None)
        if isinstance(raw, dict):
            flags = raw
    if name in flags:
        return bool(flags[name])
    setting_name = FEATURE_SETTINGS.get(name)
    return bool(getattr(settings, setting_name, False)) if setting_name else False


def set_feature(org: Organization, name: str, enabled: bool) -> None:
    flags = dict(getattr(org, "features", None) or {})
    flags[name] = bool(enabled)
    org.features = flags


__all__ = ["FEATURE_SETTINGS", "feature_enabled", "set_feature"]
