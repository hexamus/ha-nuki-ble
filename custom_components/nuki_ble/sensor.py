"""Sensors: lock state, door sensor, battery, last action and its author."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import NukiBleConfigEntry, NukiData
from .entity import NukiBleEntity

PARALLEL_UPDATES = 0

LOCK_STATES = [
    "uncalibrated",
    "locked",
    "unlocking",
    "unlocked",
    "locking",
    "unlatched",
    "unlocked_lock_n_go",
    "unlatching",
    "calibration",
    "boot_run",
    "motor_blocked",
    "undefined",
]
# "UNAVAILABLE" (no door sensor paired) is not an option: Home Assistant
# reserves the "unavailable" state, so the entity is shown as unavailable.
DOOR_STATES = [
    "deactivated",
    "door_closed",
    "door_opened",
    "door_state_unkown",
    "calibrating",
    "uncalibrated",
    "tampered",
    "unkown",
]


def _lower(value: str | None) -> str | None:
    return value.lower() if value else None


def _door_state(data: NukiData) -> str | None:
    state = data.status.door_sensor_state if data.status else None
    if state is None or state == "UNAVAILABLE":
        return None
    return state.lower()


@dataclass(frozen=True, kw_only=True)
class NukiSensorDescription(SensorEntityDescription):
    value_fn: Callable[[NukiData], str | int | None]


SENSORS: tuple[NukiSensorDescription, ...] = (
    NukiSensorDescription(
        key="lock_state",
        translation_key="lock_state",
        device_class=SensorDeviceClass.ENUM,
        options=LOCK_STATES,
        value_fn=lambda d: _lower(d.status.lock_state) if d.status else None,
    ),
    NukiSensorDescription(
        key="door_sensor_state",
        translation_key="door_sensor_state",
        device_class=SensorDeviceClass.ENUM,
        options=DOOR_STATES,
        value_fn=lambda d: _door_state(d),
    ),
    NukiSensorDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.status.battery_percentage if d.status else None,
    ),
    NukiSensorDescription(
        key="last_action",
        translation_key="last_action",
        value_fn=lambda d: _lower(d.status.last_lock_action) if d.status else None,
    ),
    NukiSensorDescription(
        key="last_action_trigger",
        translation_key="last_action_trigger",
        value_fn=lambda d: _lower(d.status.last_lock_action_trigger) if d.status else None,
    ),
    NukiSensorDescription(
        key="last_action_author",
        translation_key="last_action_author",
        value_fn=lambda d: d.last_author,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: NukiBleConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(NukiSensor(coordinator, description) for description in SENSORS)


class NukiSensor(NukiBleEntity, SensorEntity):
    entity_description: NukiSensorDescription

    @property
    def available(self) -> bool:
        if self.entity_description.key == "door_sensor_state":
            # No door sensor paired with the lock.
            return super().available and _door_state(self.coordinator.data) is not None
        return super().available

    @property
    def native_value(self) -> str | int | None:
        value = self.entity_description.value_fn(self.coordinator.data)
        options = self.entity_description.options
        if options is not None and value not in options:
            return None
        return value
