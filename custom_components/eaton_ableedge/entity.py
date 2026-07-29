"""Base entity for the Eaton AbleEdge integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, MODEL
from .coordinator import AbleEdgeCoordinator


class AbleEdgeEntity(CoordinatorEntity[AbleEdgeCoordinator]):
    """Common base for all AbleEdge entities."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: AbleEdgeCoordinator, key: str) -> None:
        super().__init__(coordinator)
        device_id = coordinator.device_id
        self._attr_unique_id = f"{device_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            manufacturer=MANUFACTURER,
            model=MODEL,
            name=coordinator.config_entry.title,
            serial_number=device_id,
        )
