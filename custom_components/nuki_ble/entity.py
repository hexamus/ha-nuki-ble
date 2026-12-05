"""Base entity of the Nuki BLE integration."""

from __future__ import annotations

from homeassistant.components.bluetooth.passive_update_coordinator import PassiveBluetoothCoordinatorEntity
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity import EntityDescription

from .const import DOMAIN
from .coordinator import NukiBleCoordinator


class NukiBleEntity(PassiveBluetoothCoordinatorEntity[NukiBleCoordinator]):
    """Entity bound to one lock; available while the lock is seen over BLE."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: NukiBleCoordinator, description: EntityDescription) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        address = coordinator.address
        self._attr_unique_id = f"{address}_{description.key}"
        config = coordinator.data.config
        firmware = config.get("firmware_version")
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, address)},
            connections={(CONNECTION_BLUETOOTH, address)},
            manufacturer="Nuki",
            name=coordinator.entry.title,
            sw_version=".".join(str(x) for x in firmware) if firmware else None,
        )

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.status is not None
