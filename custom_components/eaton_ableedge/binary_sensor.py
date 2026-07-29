"""Binary sensor platform: handle feedback mismatch diagnostics."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import AbleEdgeConfigEntry, AbleEdgeCoordinator
from .entity import AbleEdgeEntity
from .sblcp import HandlePosition


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbleEdgeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the diagnostics binary sensor."""
    async_add_entities([AbleEdgeFeedbackMismatchSensor(entry.runtime_data)])


class AbleEdgeFeedbackMismatchSensor(AbleEdgeEntity, BinarySensorEntity):
    """Reports when the contact feedback does not match the commanded state."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "feedback_mismatch"

    def __init__(self, coordinator: AbleEdgeCoordinator) -> None:
        super().__init__(coordinator, "feedback_mismatch")

    @property
    def is_on(self) -> bool:
        """Return True when the breaker reports a feedback mismatch."""
        return (
            self.coordinator.data.status.handle_position
            is HandlePosition.FEEDBACK_MISMATCH
        )
