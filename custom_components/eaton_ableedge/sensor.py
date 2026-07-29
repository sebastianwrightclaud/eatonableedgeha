"""Sensor platform: per-pole metering data."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    UnitOfApparentPower,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import AbleEdgeConfigEntry, AbleEdgeCoordinator, AbleEdgeData
from .entity import AbleEdgeEntity


@dataclass(frozen=True, kw_only=True)
class AbleEdgeSensorDescription(SensorEntityDescription):
    """Describes an AbleEdge sensor."""

    value_fn: Callable[[AbleEdgeData], float | int | None]
    second_pole: bool = False  # only meaningful on two-pole breakers


def _phase_descriptions(phase: int) -> list[AbleEdgeSensorDescription]:
    """Build the per-pole sensor descriptions (pole 0 -> L1, pole 1 -> L2)."""
    line = f"l{phase + 1}"
    second = phase == 1
    return [
        AbleEdgeSensorDescription(
            key=f"voltage_{line}",
            translation_key=f"voltage_{line}",
            device_class=SensorDeviceClass.VOLTAGE,
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1,
            second_pole=second,
            value_fn=lambda data, p=phase: data.status.meter.phases[p].voltage,
        ),
        AbleEdgeSensorDescription(
            key=f"current_{line}",
            translation_key=f"current_{line}",
            device_class=SensorDeviceClass.CURRENT,
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2,
            second_pole=second,
            value_fn=lambda data, p=phase: data.status.meter.phases[p].current,
        ),
        AbleEdgeSensorDescription(
            key=f"power_{line}",
            translation_key=f"power_{line}",
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.WATT,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1,
            second_pole=second,
            value_fn=lambda data, p=phase: data.power_w[p],
        ),
        AbleEdgeSensorDescription(
            key=f"apparent_power_{line}",
            translation_key=f"apparent_power_{line}",
            device_class=SensorDeviceClass.APPARENT_POWER,
            native_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1,
            entity_registry_enabled_default=False,
            second_pole=second,
            value_fn=lambda data, p=phase: data.status.meter.phases[
                p
            ].apparent_power_va,
        ),
        AbleEdgeSensorDescription(
            key=f"energy_{line}",
            translation_key=f"energy_{line}",
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            state_class=SensorStateClass.TOTAL,
            suggested_display_precision=3,
            second_pole=second,
            value_fn=lambda data, p=phase: data.status.meter.phases[
                p
            ].active_energy_kwh,
        ),
    ]


SENSORS: list[AbleEdgeSensorDescription] = [
    *_phase_descriptions(0),
    *_phase_descriptions(1),
    AbleEdgeSensorDescription(
        key="power",
        translation_key="power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda data: data.total_power_w,
    ),
    AbleEdgeSensorDescription(
        key="frequency",
        translation_key="frequency",
        device_class=SensorDeviceClass.FREQUENCY,
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda data: data.status.meter.frequency,
    ),
    AbleEdgeSensorDescription(
        key="voltage_l1_l2",
        translation_key="voltage_l1_l2",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        second_pole=True,
        value_fn=lambda data: data.status.meter.ll_voltage,
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbleEdgeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the metering sensors."""
    coordinator = entry.runtime_data
    # Second-pole sensors are only added when the breaker actually reports
    # voltage on its second pole (i.e. it is a two-pole model).
    async_add_entities(
        AbleEdgeSensor(coordinator, description)
        for description in SENSORS
        if coordinator.two_pole or not description.second_pole
    )


class AbleEdgeSensor(AbleEdgeEntity, SensorEntity):
    """A metering value read from the breaker."""

    entity_description: AbleEdgeSensorDescription

    def __init__(
        self,
        coordinator: AbleEdgeCoordinator,
        description: AbleEdgeSensorDescription,
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | int | None:
        """Return the current value."""
        return self.entity_description.value_fn(self.coordinator.data)
