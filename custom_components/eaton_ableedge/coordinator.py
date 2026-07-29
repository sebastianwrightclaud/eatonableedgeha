"""Data update coordinator for Eaton AbleEdge smart breakers."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DEFAULT_SCAN_INTERVAL, DOMAIN
from .sblcp import DeviceStatus, SblcpClient, SblcpError

_LOGGER = logging.getLogger(__name__)

AbleEdgeConfigEntry = ConfigEntry["AbleEdgeCoordinator"]

# Consider a pole present when it reports at least 20 V RMS.
_POLE_PRESENT_MV = 20_000


@dataclass
class AbleEdgeData:
    """Coordinator data: latest status plus derived power figures."""

    status: DeviceStatus
    # Active power per phase in W, derived from the energy counter delta
    # between two polls (None until two polls have completed).
    power_w: tuple[float | None, float | None]

    @property
    def total_power_w(self) -> float | None:
        """Net active power across both poles."""
        powers = [p for p in self.power_w if p is not None]
        return sum(powers) if powers else None


class AbleEdgeCoordinator(DataUpdateCoordinator[AbleEdgeData]):
    """Polls one breaker over local UDP (SBLCP/EMLCP)."""

    config_entry: AbleEdgeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: AbleEdgeConfigEntry,
        client: SblcpClient,
    ) -> None:
        scan_interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=timedelta(seconds=scan_interval),
        )
        self.client = client
        self._last_energy: tuple[float, int, int] | None = None
        # Snapshot of the options this entry was set up with; the update
        # listener uses it to reload only on real option changes (key
        # rotation updates entry *data* while the entry stays loaded).
        self.setup_options: dict = dict(entry.options)
        # Set after platform setup when rotation support is initialized.
        self.rotation = None

    @property
    def device_id(self) -> str:
        """Unique breaker id, e.g. the 16-character SBLCP device id."""
        return self.client.device_id or self.config_entry.unique_id or "unknown"

    @property
    def two_pole(self) -> bool:
        """True when the breaker reports voltage on its second pole."""
        if self.data is None:
            return False
        return self.data.status.meter.phases[1].voltage_mv >= _POLE_PRESENT_MV

    async def _async_setup(self) -> None:
        try:
            await self.client.async_connect()
            await self.client.async_handshake()
        except SblcpError as err:
            raise UpdateFailed(f"Unable to reach breaker: {err}") from err

    async def _async_update_data(self) -> AbleEdgeData:
        try:
            status = await self.client.async_get_device_status()
        except SblcpError as err:
            self._last_energy = None
            raise UpdateFailed(f"Error communicating with breaker: {err}") from err

        now = time.monotonic()
        phases = status.meter.phases
        power_w: tuple[float | None, float | None] = (None, None)
        if self._last_energy is not None:
            last_time, last_mj0, last_mj1 = self._last_energy
            elapsed = now - last_time
            # Skip absurd intervals (paused event loop, counter reset, etc.)
            if 0 < elapsed <= max(
                60.0, 5 * (self.update_interval.total_seconds() if self.update_interval else 60)
            ):
                power_w = (
                    (phases[0].active_energy_mj - last_mj0) / elapsed / 1000,
                    (phases[1].active_energy_mj - last_mj1) / elapsed / 1000,
                )
        self._last_energy = (
            now,
            phases[0].active_energy_mj,
            phases[1].active_energy_mj,
        )
        return AbleEdgeData(status=status, power_w=power_w)
