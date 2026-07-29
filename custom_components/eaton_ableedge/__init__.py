"""The Eaton AbleEdge integration.

Local-only control of Eaton AbleEdge smart breakers over the
Smart Breaker Local Communications Protocol (SBLCP/EMLCP, UDP port 32866).
"""

from __future__ import annotations

from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant

from .const import CONF_UDP_KEY
from .coordinator import AbleEdgeConfigEntry, AbleEdgeCoordinator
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
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(
    hass: HomeAssistant, entry: AbleEdgeConfigEntry
) -> None:
    """Reload the entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: AbleEdgeConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        entry.runtime_data.client.close()
    return unload_ok
