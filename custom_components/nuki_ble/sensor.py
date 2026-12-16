"""Sensors: lock state, door sensor, battery, last action and its author, last read, signal."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from homeassistant.components import bluetooth
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, SIGNAL_STRENGTH_DECIBELS_MILLIWATT, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import NukiBleConfigEntry, NukiBleCoordinator, NukiData
from .entity import NukiBleEntity

PARALLEL_UPDATES = 0
# Only the signal sensor polls, and only Home Assistant's own Bluetooth data:
# it never connects to the lock.
SCAN_INTERVAL = timedelta(seconds=60)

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
    value_fn: Callable[[NukiData], str | int | datetime | None]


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
    NukiSensorDescription(
        key="last_read",
        translation_key="last_read",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.last_read,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: NukiBleConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        [*(NukiSensor(coordinator, description) for description in SENSORS), NukiRssiSensor(coordinator)]
    )


class NukiSensor(NukiBleEntity, SensorEntity):
    entity_description: NukiSensorDescription

    @property
    def available(self) -> bool:
        if self.entity_description.key == "door_sensor_state":
            # No door sensor paired with the lock.
            return super().available and _door_state(self.coordinator.data) is not None
        return super().available

    @property
    def native_value(self) -> str | int | datetime | None:
        value = self.entity_description.value_fn(self.coordinator.data)
        options = self.entity_description.options
        if options is not None and value not in options:
            return None
        return value


RSSI_DESCRIPTION = SensorEntityDescription(
    key="rssi",
    translation_key="rssi",
    device_class=SensorDeviceClass.SIGNAL_STRENGTH,
    native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    state_class=SensorStateClass.MEASUREMENT,
    entity_category=EntityCategory.DIAGNOSTIC,
    entity_registry_enabled_default=False,
)


class NukiRssiSensor(NukiBleEntity, SensorEntity):
    """Signal strength of the lock's last advertisement, as Home Assistant heard it.

    The value is the best receiver's, listen-only proxies included. The
    ``connectable_rssi`` attribute is the best receiver that can connect: that
    is the one the reads and actions go through.

    Home Assistant only passes on advertisements whose content changed, so the
    value is also refreshed every minute from its Bluetooth history. This reads
    no data from the lock and opens no connection.
    """

    @property
    def should_poll(self) -> bool:
        # Coordinator entities do not poll; this one reads HA's Bluetooth data.
        return True

    def __init__(self, coordinator: NukiBleCoordinator) -> None:
        super().__init__(coordinator, RSSI_DESCRIPTION)
        self._read_rssi()

    def _rssi(self, connectable: bool) -> int | None:
        info = bluetooth.async_last_service_info(
            self.coordinator.hass, self.coordinator.address, connectable=connectable
        )
        return info.rssi if info else None

    def _read_rssi(self) -> None:
        self._attr_native_value = self._rssi(connectable=False)
        self._attr_extra_state_attributes = {"connectable_rssi": self._rssi(connectable=True)}

    @property
    def available(self) -> bool:
        # Unlike the other sensors, this one does not need a successful read.
        return self.coordinator.available and self._attr_native_value is not None

    async def async_update(self) -> None:
        self._read_rssi()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._read_rssi()
        super()._handle_coordinator_update()
