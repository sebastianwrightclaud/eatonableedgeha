"""Button platform: identify the breaker via its bargraph LEDs."""

from __future__ import annotations

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import AbleEdgeConfigEntry, AbleEdgeCoordinator
from .entity import AbleEdgeEntity
from .sblcp import SblcpError


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbleEdgeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the identify button."""
    async_add_entities([AbleEdgeIdentifyButton(entry.runtime_data)])


class AbleEdgeIdentifyButton(AbleEdgeEntity, ButtonEntity):
    """Blinks the breaker's bargraph LEDs magenta for 10 seconds."""

    _attr_device_class = ButtonDeviceClass.IDENTIFY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: AbleEdgeCoordinator) -> None:
        super().__init__(coordinator, "identify")

    async def async_press(self) -> None:
        """Flash the LEDs so the breaker can be located in the panel."""
        try:
            await self.coordinator.client.async_set_bargraph_led(
                enabled=True,
                duration_s=10,
                colors=[(255, 0, 255, True)] * 5,
            )
        except SblcpError as err:
            raise HomeAssistantError(f"Failed to identify breaker: {err}") from err
