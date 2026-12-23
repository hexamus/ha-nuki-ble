"""Coordinator: one BLE connection at a time, only when needed.

The lock runs on batteries, so there is no permanent connection. The
coordinator connects, reads the state and the newest log entries, and
disconnects:

- once per poll interval (a timer: Home Assistant only forwards an
  advertisement when its content changes, so advertisements cannot be the
  clock);
- when the "state changed" bit of the lock's iBeacon goes from 0 to 1;
- a few seconds after the state of a linked lock entity changes (for
  instance the same lock in Matter), when one is set in the options;
- after a lock action. Keypad code actions connect on demand;
- after a failed read: again after 1, then 2, then every 5 minutes until a
  read works, and right away when a keypad code action reaches the lock.

A keypad code action whose connection fails connects again after 5, 15 and
30 seconds (see CONNECT_RETRY_DELAYS); the action itself is never run twice.
Lock actions and reads make a single connection attempt.

Advertisements are taken from every Bluetooth receiver, listen-only proxies
included, so the entities stay available while any of them hears the lock.
Connections only go through receivers that can connect. The last state read
is saved, and shown again after a restart until the next read.

Every exchange with the lock goes through :meth:`NukiBleCoordinator.async_run`,
which serializes them, uses a fresh connection each time and always
disconnects at the end.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from bleak import BleakError
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.active_update_coordinator import ActiveBluetoothDataUpdateCoordinator
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from pyNukiBT import NukiErrorException

from .const import (
    CONF_CREDENTIALS,
    CONF_SECURITY_PIN,
    CONNECT_RETRY_DELAYS,
    CONNECT_RETRY_MAX_TIME,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    EVENT_KEYPAD_ACTION,
    LOG_ENTRIES_PER_POLL,
    MIN_SECONDS_BETWEEN_POLLS,
    OPT_POLL_INTERVAL,
    OPT_TRIGGER_ENTITY,
    RETRY_DELAYS,
    TRIGGER_DELAY,
)
from .nuki_ble_lib import Credentials, KeypadCode, LockStatus, LogEntry, NukiBleDevice, validate_security_pin
from .nuki_ble_lib.keypad import UnmanagedCodeError, is_managed_name

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
SAVE_DELAY = 5  # seconds
DISCONNECT_TIMEOUT = 15
SEND_RETRY = 3
APPLE_MANUFACTURER_ID = 76
IBEACON_TYPE = 0x02

type NukiBleConfigEntry = ConfigEntry[NukiBleCoordinator]


class NotReachableError(HomeAssistantError):
    """No Bluetooth receiver that can connect hears the lock right now."""

    def __init__(self) -> None:
        super().__init__(translation_domain=DOMAIN, translation_key="not_reachable")


# Errors of the connection phase that are worth a new attempt.
CONNECT_ERRORS = (BleakError, TimeoutError, NotReachableError)


@dataclass
class NukiData:
    """What the integration knows about the lock."""

    status: LockStatus | None = None
    config: dict[str, Any] = field(default_factory=dict)
    codes: dict[int, KeypadCode] = field(default_factory=dict)
    codes_read: bool = False
    last_log: LogEntry | None = None
    last_author: str | None = None
    # Last read done by this run of Home Assistant (None: none yet).
    last_poll: datetime | None = None
    # Last read that worked, kept across restarts.
    last_read: datetime | None = None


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
        self._lock = asyncio.Lock()
        self._last_flag: bool | None = None
        self._device: NukiBleDevice | None = None
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self._last_log_index: int | None = None
        self._retry_attempt = 0
        self._cancel_retry: CALLBACK_TYPE | None = None
        # Replaced in tests, so that the connection retries take no real time.
        self._sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
        self._monotonic: Callable[[], float] = time.monotonic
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
            # Listen to every receiver, so the lock stays available while a
            # listen-only proxy hears it; _new_device picks a receiver that
            # can connect.
            connectable=False,
        )
        self.data = NukiData()
        self._request_debouncer: Debouncer = Debouncer(
            hass,
            _LOGGER,
            cooldown=MIN_SECONDS_BETWEEN_POLLS,
            immediate=True,
            function=self._async_safe_poll,
            background=True,
        )

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Listen to advertisements, start the poll timer and the linked entity."""
        unsubscribers = [
            super().async_start(),
            async_track_time_interval(
                self.hass,
                self._async_timer_poll,
                timedelta(seconds=self.poll_interval),
                name=f"{DOMAIN} poll",
                cancel_on_shutdown=True,
            ),
            self._request_debouncer.async_cancel,
            self._async_cancel_retry,
        ]
        if trigger := self.entry.options.get(OPT_TRIGGER_ENTITY):
            unsubscribers.append(async_track_state_change_event(self.hass, [trigger], self._async_trigger_changed))

        @callback
        def _stop() -> None:
            for unsubscribe in unsubscribers:
                unsubscribe()

        return _stop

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
        """Restore what the last read saved: the log position and the state."""
        stored = await self._store.async_load() or {}
        self._last_log_index = stored.get("last_log_index")
        try:
            if status := stored.get("status"):
                self.data.status = LockStatus.from_dict(status)
            if last_read := stored.get("last_read"):
                self.data.last_read = dt_util.parse_datetime(last_read)
        except (KeyError, TypeError, ValueError) as err:
            _LOGGER.debug("Ignoring the saved state: %r", err)
            self.data.status = None
            self.data.last_read = None
        self.data.last_author = stored.get("last_author")

    @callback
    def _async_save(self) -> None:
        """Save the log position and the last state read (no secret in it)."""

        def _data() -> dict[str, Any]:
            data = self.data
            return {
                "last_log_index": self._last_log_index,
                "status": data.status.as_dict() if data.status else None,
                "last_read": data.last_read.isoformat() if data.last_read else None,
                "last_author": data.last_author,
            }

        self._store.async_delay_save(_data, SAVE_DELAY)

    # ---------------------------------------------------------------- polls

    @callback
    def _needs_poll(self, service_info: bluetooth.BluetoothServiceInfoBleak, seconds_since_poll: float | None) -> bool:
        """Called for each advertisement whose content changed."""
        flag = state_changed_flag(service_info.manufacturer_data)
        rising = flag and self._last_flag is False
        self._last_flag = flag
        # The lock flags a new state, or nothing was read since Home Assistant
        # started. The timer handles the regular reads.
        # After a failed read, the retry timer decides when to try again.
        return rising or (self.data.last_poll is None and self._cancel_retry is None)

    async def _async_poll_lock(self, _service_info: bluetooth.BluetoothServiceInfoBleak) -> NukiData:
        """Read the state and the newest log entries (read only)."""
        try:
            await self.async_run(self._read_state_and_log)
        except Exception:
            self._async_schedule_retry()
            raise
        self._async_poll_worked()
        return self.data

    async def _async_timer_poll(self, _now: datetime) -> None:
        await self._request_debouncer.async_call()

    @callback
    def _async_trigger_changed(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        if old is None or new is None or old.state == new.state:
            return
        # Leave the lock a few seconds to finish its action and log it.
        async_call_later(self.hass, TRIGGER_DELAY, self._async_delayed_trigger)

    async def _async_delayed_trigger(self, _now: datetime) -> None:
        await self._request_debouncer.async_call()

    async def _async_safe_poll(self) -> None:
        """Poll from a timer or a trigger: errors are logged, not raised."""
        try:
            await self.async_request_poll()
        except (BleakError, TimeoutError, HomeAssistantError, NukiErrorException) as err:
            if self.last_poll_successful:
                _LOGGER.warning("Could not read the lock: %s", err)
                self.last_poll_successful = False
            self._async_schedule_retry()
            return
        if not self.last_poll_successful:
            _LOGGER.info("Reading the lock works again")
            self.last_poll_successful = True
        self._async_poll_worked()

    # -------------------------------------------------------------- retries

    @callback
    def _async_schedule_retry(self) -> None:
        """After a failed read, try again soon instead of waiting for the timer.

        Without this, a read that fails at startup leaves the entities
        unavailable until the lock's advertisement changes or the poll
        interval (one hour by default) is over.
        """
        if self._cancel_retry is not None:
            return
        delay = RETRY_DELAYS[min(self._retry_attempt, len(RETRY_DELAYS) - 1)]
        self._retry_attempt += 1
        _LOGGER.debug("Reading the lock again in %s s", delay)
        self._cancel_retry = async_call_later(self.hass, delay, self._async_retry)

    async def _async_retry(self, _now: datetime) -> None:
        self._cancel_retry = None
        await self._request_debouncer.async_call()

    @callback
    def _async_poll_worked(self) -> None:
        self._retry_attempt = 0
        self._async_cancel_retry()
        self._async_save()

    @callback
    def _async_cancel_retry(self) -> None:
        if self._cancel_retry is not None:
            self._cancel_retry()
            self._cancel_retry = None

    @callback
    def _async_refresh_if_stale(self) -> None:
        """The lock answered an action: if the last read failed, read it now."""
        if self.data.status is None or self._cancel_retry is not None:
            self._async_cancel_retry()
            self.hass.async_create_background_task(self._request_debouncer.async_call(), f"{DOMAIN} read after action")

    async def async_request_poll(self) -> None:
        """Poll now (used after a lock action and by the first setup)."""
        await self.async_run(self._read_state_and_log)
        self._async_poll_worked()
        self.async_update_listeners()

    async def _read_state_and_log(self, device: NukiBleDevice, pin: int) -> None:
        status = await device.read_status()
        self.data.status = status
        self.data.config = dict(device.config or {})
        self.data.last_poll = self.data.last_read = dt_util.utcnow()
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
        self._last_log_index = newest.index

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
            await self.async_run(self._read_codes, connect_retries=True)
            self._async_refresh_if_stale()
            self.async_update_listeners()
        return sorted(self.data.codes.values(), key=lambda c: c.code_id)

    async def async_change_code(
        self, action: Callable[[NukiBleDevice, int], Awaitable[KeypadCode | None]], code_id: int | None = None
    ) -> KeypadCode | None:
        """Run a keypad code change and update the cached list.

        ``code_id`` is the code changed or removed (None when adding). A code
        known not to be managed is refused without connecting; otherwise the
        library checks the prefix on the list read from the lock, and reads
        the list back to confirm the change.
        """
        known = self.data.codes.get(code_id) if code_id is not None else None
        if known is not None and not is_managed_name(known.name):
            raise UnmanagedCodeError(f"Keypad code {code_id} was not created by this integration")
        result = await self.async_run(action, connect_retries=True)
        if result is None:
            if code_id is not None:
                self.data.codes.pop(code_id, None)
        else:
            self.data.codes[result.code_id] = result
        self._async_refresh_if_stale()
        self.async_update_listeners()
        return result

    # ----------------------------------------------------------------- runner

    async def async_run[T](
        self, action: Callable[[NukiBleDevice, int], Awaitable[T]], *, connect_retries: bool = False
    ) -> T:
        """Connect, run ``action(device, security_pin)``, always disconnect.

        With ``connect_retries``, a failed connection is tried again after
        each of CONNECT_RETRY_DELAYS, until CONNECT_RETRY_MAX_TIME. Only the
        connection is tried again: once the action has started, its error is
        raised as it is, because running it again could, for instance, add
        the same keypad code twice. The exchange lock is released while
        waiting, so a lock action asked for meanwhile is not held up.
        """
        delays = CONNECT_RETRY_DELAYS if connect_retries else ()
        started = self._monotonic()
        attempt = 0
        while True:
            attempt += 1
            async with self._lock:
                try:
                    device = await self._async_connect()
                except CONNECT_ERRORS as err:
                    delay = delays[attempt - 1] if attempt <= len(delays) else None
                    if delay is None or self._monotonic() - started + delay > CONNECT_RETRY_MAX_TIME:
                        raise
                    _LOGGER.debug(
                        "Connection attempt %s failed (%s), trying again in %s s",
                        attempt,
                        err.__class__.__name__,
                        delay,
                    )
                else:
                    return await self._async_run_connected(device, action)
            await self._sleep(delay)

    async def _async_run_connected[T](
        self, device: NukiBleDevice, action: Callable[[NukiBleDevice, int], Awaitable[T]]
    ) -> T:
        try:
            return await action(device, self.security_pin)
        except NukiErrorException as err:
            if str(err.error_code) == "K_ERROR_BAD_PIN":
                self.entry.async_start_reauth(self.hass)
            raise
        finally:
            await self._async_disconnect(device)
            # Keep what the next connection does not need to read again.
            self.data.config = dict(device.config or self.data.config)

    def _new_device(self) -> NukiBleDevice:
        ble_device = bluetooth.async_ble_device_from_address(self.hass, self.address, connectable=True)
        if ble_device is None:
            raise NotReachableError
        # A fresh object each time: after a dropped link, pyNukiBT can keep
        # believing it is connected and fail every write.
        device = self.credentials.device(ble_device=ble_device)
        device.send_retry = SEND_RETRY
        if self._device is not None and self._device.config:
            device.config = self._device.config
            device.last_state = self._device.last_state
        return device

    async def _async_connect(self) -> NukiBleDevice:
        """Connect with a fresh device object.

        bleak-retry-connector already retries the connection a few times;
        a failure here is final for this exchange.
        """
        device = self._new_device()
        try:
            await device.connect()
        except BaseException:
            # Failed or cancelled: close what this attempt opened.
            await self._async_disconnect(device)
            raise
        self._device = device
        return device

    @staticmethod
    async def _async_disconnect(device: NukiBleDevice) -> None:
        try:
            async with asyncio.timeout(DISCONNECT_TIMEOUT):
                await device.disconnect()
        except (BleakError, TimeoutError) as err:
            _LOGGER.debug("Disconnect failed: %s", err.__class__.__name__)

    async def async_lock_action(self, action: str) -> None:
        """Run a lock action (lock, unlock, unlatch) for the lock entity."""

        async def _run(device: NukiBleDevice, _pin: int) -> None:
            with device.lock_actions_allowed():
                await getattr(device, action)()

        await self.async_run(_run)
        await self.async_request_poll()
