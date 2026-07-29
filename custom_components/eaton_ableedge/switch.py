"""Switch platform: remote handle (breaker contacts) control."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import AbleEdgeConfigEntry, AbleEdgeCoordinator
from .entity import AbleEdgeEntity
from .sblcp import HandlePosition, SblcpError


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbleEdgeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the breaker switch."""
    async_add_entities([AbleEdgeBreakerSwitch(entry.runtime_data)])


class AbleEdgeBreakerSwitch(AbleEdgeEntity, SwitchEntity):
    """Controls the breaker's remotely operable contacts.

    ON = contacts closed (circuit energized), OFF = contacts open.
    """

    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_name = None  # main entity: takes the device name

    def __init__(self, coordinator: AbleEdgeCoordinator) -> None:
        super().__init__(coordinator, "breaker")

    @property
    def is_on(self) -> bool | None:
        """Return True when the contacts are closed."""
        position = self.coordinator.data.status.handle_position
        if position is HandlePosition.FEEDBACK_MISMATCH:
            return None
        return position is HandlePosition.CLOSED

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Close the breaker contacts."""
        await self._async_set_position(HandlePosition.CLOSED)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Open the breaker contacts."""
        await self._async_set_position(HandlePosition.OPEN)

    async def _async_set_position(self, position: HandlePosition) -> None:
        try:
            reported = await self.coordinator.client.async_set_handle_position(
                position
            )
        except SblcpError as err:
            raise HomeAssistantError(
                f"Failed to set breaker position: {err}"
            ) from err
        # Reflect the position the breaker reported without waiting for the
        # next poll.
        data = self.coordinator.data
        self.coordinator.async_set_updated_data(
            replace(data, status=replace(data.status, handle_position=reported))
        )
