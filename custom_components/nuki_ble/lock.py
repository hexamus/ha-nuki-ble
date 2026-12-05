"""Optional lock entity, disabled by default.

The lock is usually already in Home Assistant through Matter; this entity is
for setups without Matter. It is created disabled: lock actions are only
possible once the user enables it.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.lock import LockEntity, LockEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import NukiBleConfigEntry
from .entity import NukiBleEntity

PARALLEL_UPDATES = 1

LOCK = EntityDescription(key="lock", name=None, entity_registry_enabled_default=False)


async def async_setup_entry(
    hass: HomeAssistant, entry: NukiBleConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([NukiLock(entry.runtime_data, LOCK)])


class NukiLock(NukiBleEntity, LockEntity):
    _attr_supported_features = LockEntityFeature.OPEN

    @property
    def _lock_state(self) -> str | None:
        status = self.coordinator.data.status
        return status.lock_state if status else None

    @property
    def is_locked(self) -> bool | None:
        state = self._lock_state
        if state is None or state in ("UNDEFINED", "UNCALIBRATED", "CALIBRATION", "BOOT_RUN"):
            return None
        return state == "LOCKED"

    @property
    def is_locking(self) -> bool:
        return self._lock_state == "LOCKING"

    @property
    def is_unlocking(self) -> bool:
        return self._lock_state in ("UNLOCKING", "UNLATCHING")

    @property
    def is_open(self) -> bool:
        return self._lock_state == "UNLATCHED"

    @property
    def is_jammed(self) -> bool:
        return self._lock_state == "MOTOR_BLOCKED"

    async def async_lock(self, **kwargs: Any) -> None:
        await self.coordinator.async_lock_action("lock")

    async def async_unlock(self, **kwargs: Any) -> None:
        await self.coordinator.async_lock_action("unlock")

    async def async_open(self, **kwargs: Any) -> None:
        await self.coordinator.async_lock_action("unlatch")
