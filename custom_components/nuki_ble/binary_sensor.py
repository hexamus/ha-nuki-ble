"""Binary sensors: door, critical battery of the lock, keypad and door sensor."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import NukiBleConfigEntry, NukiData
from .entity import NukiBleEntity

PARALLEL_UPDATES = 0


def _door_open(data: NukiData) -> bool | None:
    state = data.status.door_sensor_state if data.status else None
    if state == "DOOR_OPENED":
        return True
    if state == "DOOR_CLOSED":
        return False
    return None


@dataclass(frozen=True, kw_only=True)
class NukiBinarySensorDescription(BinarySensorEntityDescription):
    value_fn: Callable[[NukiData], bool | None]


BINARY_SENSORS: tuple[NukiBinarySensorDescription, ...] = (
    NukiBinarySensorDescription(
        key="door",
        device_class=BinarySensorDeviceClass.DOOR,
        value_fn=_door_open,
    ),
    NukiBinarySensorDescription(
        key="battery_critical",
        device_class=BinarySensorDeviceClass.BATTERY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.status.battery_critical if d.status else None,
    ),
    NukiBinarySensorDescription(
        key="battery_charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.status.battery_charging if d.status else None,
    ),
    NukiBinarySensorDescription(
        key="keypad_battery_critical",
        translation_key="keypad_battery_critical",
        device_class=BinarySensorDeviceClass.BATTERY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.status.keypad_battery_critical if d.status else None,
    ),
    NukiBinarySensorDescription(
        key="door_sensor_battery_critical",
        translation_key="door_sensor_battery_critical",
        device_class=BinarySensorDeviceClass.BATTERY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.status.door_sensor_battery_critical if d.status else None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: NukiBleConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(NukiBinarySensor(coordinator, description) for description in BINARY_SENSORS)


class NukiBinarySensor(NukiBleEntity, BinarySensorEntity):
    entity_description: NukiBinarySensorDescription

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def available(self) -> bool:
        # Accessories that are not installed (no keypad, no door sensor) report nothing.
        return super().available and self.is_on is not None
