"""Coordinator: one BLE connection at a time, only when needed.

The lock runs on batteries, so there is no permanent connection:

- the lock advertises an iBeacon whose last byte has a "state changed" bit;
  when it is set, the coordinator connects, reads the state and the newest
  log entries, then disconnects;
- otherwise it connects once per poll interval (battery level, door sensor…);
- keypad code actions and lock actions connect on demand.

Every exchange with the lock goes through :meth:`NukiBleCoordinator.async_run`,
which serializes them and always disconnects at the end.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from bleak import BleakError
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.active_update_coordinator import ActiveBluetoothDataUpdateCoordinator
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from pyNukiBT import NukiErrorException

from .const import (
    CONF_CREDENTIALS,
    CONF_SECURITY_PIN,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    EVENT_KEYPAD_ACTION,
    LOG_ENTRIES_PER_POLL,
    MIN_SECONDS_BETWEEN_POLLS,
    OPT_POLL_INTERVAL,
)
from .nuki_ble_lib import Credentials, KeypadCode, LockStatus, LogEntry, NukiBleDevice, validate_security_pin
from .nuki_ble_lib.keypad import is_managed_name

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
APPLE_MANUFACTURER_ID = 76
IBEACON_TYPE = 0x02

type NukiBleConfigEntry = ConfigEntry[NukiBleCoordinator]


@dataclass
class NukiData:
    """What the integration knows about the lock."""

    status: LockStatus | None = None
    config: dict[str, Any] = field(default_factory=dict)
    codes: dict[int, KeypadCode] = field(default_factory=dict)
    codes_read: bool = False
    last_log: LogEntry | None = None
    last_author: str | None = None
    last_poll: datetime | None = None


def state_changed_flag(manufacturer_data: dict[int, bytes]) -> bool:
    """Return the "state changed" bit of the lock's iBeacon advertisement."""
    data = manufacturer_data.get(APPLE_MANUFACTURER_ID)
    if not data or data[0] != IBEACON_TYPE or len(data) < 23:
        return False
    return bool(data[-1] & 0x01)


class NukiBleCoordinator(ActiveBluetoothDataUpdateCoordinator[NukiData]):
    """Keeps the lock state and runs the BLE exchanges with the lock."""

    def __init__(self, hass: HomeAssistant, entry: NukiBleConfigEntry) -> None:
        self.entry = entry
        self.credentials = Credentials(**entry.data[CONF_CREDENTIALS])
        self.device: NukiBleDevice = self.credentials.device()
        self._lock = asyncio.Lock()
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self._last_log_index: int | None = None
        super().__init__(
            hass,
            _LOGGER,
            address=self.credentials.address,
            mode=bluetooth.BluetoothScanningMode.PASSIVE,
            needs_poll_method=self._needs_poll,
            poll_method=self._async_poll_lock,
            poll_debouncer=Debouncer(
                hass,
                _LOGGER,
                cooldown=MIN_SECONDS_BETWEEN_POLLS,
                immediate=True,
                background=True,
            ),
            connectable=True,
        )
        self.data = NukiData()

    # ------------------------------------------------------------- settings

    @property
    def poll_interval(self) -> int:
        """Seconds between two polls when nothing changed."""
        return int(self.entry.options.get(OPT_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)) * 60

    @property
    def security_pin(self) -> int:
        # 6 digits on a Smart Lock Ultra / 5th gen (and when the type is unknown).
        ultra = self.credentials.device_type in (None, "SMARTLOCK_ULTRA")
        return validate_security_pin(self.entry.data[CONF_SECURITY_PIN], ultra=ultra)

    async def async_load(self) -> None:
        stored = await self._store.async_load() or {}
        self._last_log_index = stored.get("last_log_index")

    # ---------------------------------------------------------------- polls

    @callback
    def _needs_poll(self, service_info: bluetooth.BluetoothServiceInfoBleak, seconds_since_poll: float | None) -> bool:
        if seconds_since_poll is None:
            return True
        if state_changed_flag(service_info.manufacturer_data):
            return True
        return seconds_since_poll >= self.poll_interval

    async def _async_poll_lock(self, _service_info: bluetooth.BluetoothServiceInfoBleak) -> NukiData:
        """Read the state and the newest log entries (read only)."""
        await self.async_run(self._read_state_and_log)
        return self.data

    async def async_request_poll(self) -> None:
        """Poll now (used after a lock action and by the first setup)."""
        await self.async_run(self._read_state_and_log)
        self.async_update_listeners()

    async def _read_state_and_log(self, device: NukiBleDevice, pin: int) -> None:
        status = await device.read_status()
        self.data.status = status
        self.data.config = dict(device.config or {})
        self.data.last_poll = dt_util.utcnow()
        try:
            entries = await device.request_log(pin, count=LOG_ENTRIES_PER_POLL)
        except NukiErrorException as err:
            if str(err.error_code) == "K_ERROR_BAD_PIN":
                raise
            # Logging disabled on the lock, or not available: state only.
            _LOGGER.debug("Could not read the activity log: %s", err.error_code)
            return
        await self._handle_log(device, pin, entries)

    async def _handle_log(self, device: NukiBleDevice, pin: int, entries: list[LogEntry]) -> None:
        if not entries:
            return
        entries = sorted(entries, key=lambda e: e.index)
        newest = entries[-1]
        previous = self._last_log_index
        if previous is None or newest.index < previous:
            # First run (or the log was cleared): remember where we are,
            # without firing events for old entries.
            new_entries: list[LogEntry] = []
        else:
            new_entries = [e for e in entries if e.index > previous]

        keypad_entries = [e for e in new_entries if e.keypad_code_id]
        if keypad_entries and any(e.keypad_code_id not in self.data.codes for e in keypad_entries):
            await self._read_codes(device, pin)

        for entry in new_entries:
            if entry.type == "KEYPAD_ACTION":
                self._fire_keypad_event(entry)

        actions = [e for e in entries if e.type in ("LOCK_ACTION", "KEYPAD_ACTION")]
        if actions:
            self.data.last_log = actions[-1]
            self.data.last_author = self._author(actions[-1])
        if newest.index != previous:
            self._last_log_index = newest.index
            await self._store.async_save({"last_log_index": newest.index})

    def _author(self, entry: LogEntry) -> str:
        if entry.type == "KEYPAD_ACTION":
            code = self.data.codes.get(entry.keypad_code_id or 0)
            return code.name if code else entry.name
        return entry.name

    def _fire_keypad_event(self, entry: LogEntry) -> None:
        code_id = entry.keypad_code_id or None
        code = self.data.codes.get(code_id or 0)
        self.hass.bus.async_fire(
            EVENT_KEYPAD_ACTION,
            {
                "config_entry_id": self.entry.entry_id,
                "code_id": code_id,
                "code_name": code.name if code else None,
                "managed": bool(code and is_managed_name(code.name)),
                "action": entry.data.get("lock_action"),
                "result": entry.data.get("completion_status"),
                "timestamp": entry.timestamp.isoformat() if entry.timestamp else None,
                "log_index": entry.index,
            },
        )

    # ---------------------------------------------------------- keypad codes

    async def _read_codes(self, device: NukiBleDevice, pin: int) -> list[KeypadCode]:
        codes = await device.request_keypad_codes(pin)
        self.data.codes = {code.code_id: code for code in codes}
        self.data.codes_read = True
        return codes

    async def async_list_codes(self, refresh: bool = True) -> list[KeypadCode]:
        if refresh or not self.data.codes_read:
            await self.async_run(self._read_codes)
            self.async_update_listeners()
        return sorted(self.data.codes.values(), key=lambda c: c.code_id)

    async def async_change_code(
        self, action: Callable[[NukiBleDevice, int], Awaitable[KeypadCode | None]], code_id: int | None = None
    ) -> KeypadCode | None:
        """Run a keypad code change and update the cached list.

        The library checks the managed prefix and reads the list back to
        confirm the change; ``code_id`` is the code removed when the action
        returns None (delete).
        """
        result = await self.async_run(action)
        if result is None:
            if code_id is not None:
                self.data.codes.pop(code_id, None)
        else:
            self.data.codes[result.code_id] = result
        self.async_update_listeners()
        return result

    # ----------------------------------------------------------------- runner

    async def async_run[T](self, action: Callable[[NukiBleDevice, int], Awaitable[T]]) -> T:
        """Connect, run ``action(device, security_pin)``, always disconnect."""
        async with self._lock:
            ble_device = bluetooth.async_ble_device_from_address(self.hass, self.address, connectable=True)
            if ble_device is None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="not_reachable",
                )
            self.device.set_ble_device(ble_device)
            try:
                return await action(self.device, self.security_pin)
            except NukiErrorException as err:
                if str(err.error_code) == "K_ERROR_BAD_PIN":
                    self.entry.async_start_reauth(self.hass)
                raise
            finally:
                try:
                    await self.device.disconnect()
                except (BleakError, TimeoutError) as err:
                    _LOGGER.debug("Disconnect failed: %s", err)

    async def async_lock_action(self, action: str) -> None:
        """Run a lock action (lock, unlock, unlatch) for the lock entity."""

        async def _run(device: NukiBleDevice, _pin: int) -> None:
            with device.lock_actions_allowed():
                await getattr(device, action)()

        await self.async_run(_run)
        await self.async_request_poll()
