"""Diagnostics support for the Eaton AbleEdge integration."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import (
    CONF_CLOUD_CLIENT_SECRET,
    CONF_CLOUD_SUBSCRIPTION_KEY,
    CONF_UDP_KEY,
)
from .coordinator import AbleEdgeConfigEntry

TO_REDACT = {CONF_UDP_KEY, CONF_CLOUD_CLIENT_SECRET, CONF_CLOUD_SUBSCRIPTION_KEY}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AbleEdgeConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    return {
        "entry_data": async_redact_data(dict(entry.data), TO_REDACT),
        "options": async_redact_data(dict(entry.options), TO_REDACT),
        "key_rotation_enabled": (
            coordinator.rotation.enabled if coordinator.rotation else False
        ),
        "key_age_days": (
            round(age.total_seconds() / 86400, 2)
            if coordinator.rotation and (age := coordinator.rotation.key_age)
            else None
        ),
        "device_id": coordinator.device_id,
        "protocol_revision": coordinator.client.protocol_revision,
        "two_pole": coordinator.two_pole,
        "power_w": list(coordinator.data.power_w),
        "status": asdict(coordinator.data.status),
    }
