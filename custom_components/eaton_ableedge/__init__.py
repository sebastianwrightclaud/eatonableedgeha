"""The Eaton AbleEdge integration.

Local-only control of Eaton AbleEdge smart breakers over the
Smart Breaker Local Communications Protocol (SBLCP/EMLCP, UDP port 32866),
with optional automatic UDP key rotation via Eaton's cloud API.
"""

from __future__ import annotations

from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError

from .const import CONF_UDP_KEY, DOMAIN, SERVICE_ROTATE_UDP_KEY
from .coordinator import AbleEdgeConfigEntry, AbleEdgeCoordinator
from .rotation import KeyRotationManager
from .sblcp import SblcpClient

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: AbleEdgeConfigEntry) -> bool:
    """Set up an AbleEdge breaker from a config entry."""
    client = SblcpClient(
        entry.data[CONF_HOST], bytes.fromhex(entry.data[CONF_UDP_KEY])
    )
    coordinator = AbleEdgeCoordinator(hass, entry, client)

    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        client.close()
        raise

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    coordinator.rotation = KeyRotationManager(hass, entry)
    coordinator.rotation.async_start()

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    _async_register_services(hass)
    return True


async def _async_update_listener(
    hass: HomeAssistant, entry: AbleEdgeConfigEntry
) -> None:
    """Reload the entry when its options change.

    Data-only updates (automatic key rotation persisting a verified key that
    is already applied to the live client) must not trigger a reload.
    """
    coordinator = entry.runtime_data
    if dict(entry.options) != coordinator.setup_options:
        await hass.config_entries.async_reload(entry.entry_id)


def _async_register_services(hass: HomeAssistant) -> None:
    """Register domain services (idempotent)."""
    if hass.services.has_service(DOMAIN, SERVICE_ROTATE_UDP_KEY):
        return

    async def _async_rotate(call: ServiceCall) -> None:
        entries = [
            entry
            for entry in hass.config_entries.async_loaded_entries(DOMAIN)
            if entry.runtime_data.rotation is not None
            and entry.runtime_data.rotation.enabled
        ]
        if not entries:
            raise HomeAssistantError(
                "No AbleEdge breakers have cloud credentials configured for"
                " key rotation (see the integration's options)"
            )
        results = [await entry.runtime_data.rotation.async_rotate() for entry in entries]
        if not all(results):
            failed = [
                entry.title for entry, ok in zip(entries, results) if not ok
            ]
            raise HomeAssistantError(
                f"UDP key rotation failed for: {', '.join(failed)}"
            )

    hass.services.async_register(DOMAIN, SERVICE_ROTATE_UDP_KEY, _async_rotate)


async def async_unload_entry(hass: HomeAssistant, entry: AbleEdgeConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        entry.runtime_data.client.close()
    return unload_ok
