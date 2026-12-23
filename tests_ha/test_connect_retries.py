"""Connection retries of the keypad code actions (simulated time, no real wait)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pyNukiBT.nuki
import pytest
from bleak_retry_connector import BleakAbortedError
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nuki_ble.const import CONNECT_RETRY_DELAYS, CONNECT_RETRY_MAX_TIME, DOMAIN
from custom_components.nuki_ble.coordinator import NotReachableError, NukiBleCoordinator
from custom_components.nuki_ble.nuki_ble_lib import NukiBleDevice
from tests.fake_lock import FakeUltraLock

from .conftest import PIN


class Clock:
    """Simulated time: sleeping only moves the clock forward."""

    def __init__(self, coordinator: NukiBleCoordinator) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []
        coordinator._monotonic = lambda: self.now
        coordinator._sleep = self.sleep

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        self.now += delay


class FlakyConnection:
    """Fails the first ``failures`` connections, then connects to the fake lock."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, failures: list[BaseException]) -> None:
        self.failures = failures
        self.attempts = 0
        self._real = pyNukiBT.nuki.establish_connection
        monkeypatch.setattr(pyNukiBT.nuki, "establish_connection", self._connect)

    async def _connect(self, *args: Any, **kwargs: Any) -> Any:
        self.attempts += 1
        if self.failures:
            raise self.failures.pop(0)
        return await self._real(*args, **kwargs)


def aborted() -> BleakAbortedError:
    return BleakAbortedError("Nuki - connection aborted")


async def _add(hass: HomeAssistant, **data: Any) -> dict[str, Any]:
    return await hass.services.async_call(
        DOMAIN, "add_keypad_code", {"name": "Guest", **data}, blocking=True, return_response=True
    )


async def test_connection_retried_then_action_runs_once(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    lock: FakeUltraLock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    coordinator = loaded_entry.runtime_data
    clock = Clock(coordinator)
    flaky = FlakyConnection(monkeypatch, [aborted(), TimeoutError()])
    calls = 0
    real_add = NukiBleDevice.add_keypad_code

    async def counted_add(self, *args, **kwargs):
        nonlocal calls
        calls += 1
        return await real_add(self, *args, **kwargs)

    monkeypatch.setattr(NukiBleDevice, "add_keypad_code", counted_add)
    before = len(lock.keypad_codes)

    with caplog.at_level(logging.DEBUG, logger="custom_components.nuki_ble"):
        created = await _add(hass)

    assert flaky.attempts == 3
    assert clock.sleeps == [5, 15]
    assert calls == 1
    assert len(lock.keypad_codes) == before + 1
    assert "Connection attempt 1 failed (BleakAbortedError), trying again in 5 s" in caplog.text
    assert "Connection attempt 2 failed (TimeoutError), trying again in 15 s" in caplog.text
    # Neither the new code nor the security PIN is logged.
    assert str(created["code"]) not in caplog.text
    assert PIN not in caplog.text


async def test_all_connections_fail_gives_the_same_error(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, lock: FakeUltraLock, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = loaded_entry.runtime_data
    clock = Clock(coordinator)
    flaky = FlakyConnection(monkeypatch, [aborted() for _ in range(10)])
    before = len(lock.keypad_codes)

    with pytest.raises(HomeAssistantError) as err:
        await _add(hass)

    assert err.value.translation_key == "communication_error"
    assert err.value.translation_placeholders == {"error": "BleakAbortedError"}
    assert flaky.attempts == len(CONNECT_RETRY_DELAYS) + 1
    assert clock.sleeps == list(CONNECT_RETRY_DELAYS)
    assert len(lock.keypad_codes) == before
    assert not coordinator._lock.locked()


async def test_not_reachable_is_retried(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = loaded_entry.runtime_data
    clock = Clock(coordinator)
    real_new_device = coordinator._new_device
    misses = [NotReachableError()]

    def new_device():
        if misses:
            raise misses.pop()
        return real_new_device()

    monkeypatch.setattr(coordinator, "_new_device", new_device)
    response = await hass.services.async_call(DOMAIN, "list_keypad_codes", {}, blocking=True, return_response=True)
    assert "codes" in response
    assert clock.sleeps == [5]


async def test_not_reachable_every_time_keeps_its_message(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = loaded_entry.runtime_data
    clock = Clock(coordinator)

    def new_device():
        raise NotReachableError

    monkeypatch.setattr(coordinator, "_new_device", new_device)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(DOMAIN, "list_keypad_codes", {}, blocking=True, return_response=True)
    assert err.value.translation_key == "not_reachable"
    assert clock.sleeps == list(CONNECT_RETRY_DELAYS)


async def test_error_during_the_action_is_not_retried(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, lock: FakeUltraLock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The connection worked: the add may have reached the lock, so no second add."""
    coordinator = loaded_entry.runtime_data
    clock = Clock(coordinator)
    flaky = FlakyConnection(monkeypatch, [])
    calls = 0

    async def broken_add(self, *args, **kwargs):
        nonlocal calls
        calls += 1
        raise aborted()

    monkeypatch.setattr(NukiBleDevice, "add_keypad_code", broken_add)
    before = len(lock.keypad_codes)

    with pytest.raises(HomeAssistantError) as err:
        await _add(hass)

    assert err.value.translation_key == "communication_error"
    assert calls == 1
    assert flaky.attempts == 1
    assert clock.sleeps == []
    assert len(lock.keypad_codes) == before


async def test_lock_action_makes_a_single_attempt(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = loaded_entry.runtime_data
    clock = Clock(coordinator)
    flaky = FlakyConnection(monkeypatch, [aborted(), aborted()])

    with pytest.raises(BleakAbortedError):
        await coordinator.async_lock_action("lock")
    assert flaky.attempts == 1
    assert clock.sleeps == []


async def test_reads_make_a_single_attempt(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = loaded_entry.runtime_data
    clock = Clock(coordinator)
    flaky = FlakyConnection(monkeypatch, [aborted(), aborted()])

    with pytest.raises(BleakAbortedError):
        await coordinator.async_request_poll()
    assert flaky.attempts == 1
    assert clock.sleeps == []


async def test_no_new_attempt_after_the_time_limit(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each failed connection takes 60 s: the third would start after the limit."""
    coordinator = loaded_entry.runtime_data
    clock = Clock(coordinator)
    FlakyConnection(monkeypatch, [aborted() for _ in range(10)])
    real_connect = coordinator._async_connect

    async def slow_connect():
        clock.now += 60
        return await real_connect()

    monkeypatch.setattr(coordinator, "_async_connect", slow_connect)
    with pytest.raises(HomeAssistantError):
        await _add(hass)
    # 60 + 5 + 60 = 125 s: waiting 15 s more would pass the limit.
    assert clock.sleeps == [5]
    assert 60 + 5 + 60 + 15 > CONNECT_RETRY_MAX_TIME


async def test_cancel_while_waiting_stops_the_retries(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = loaded_entry.runtime_data
    waiting = asyncio.Event()
    never = asyncio.Event()

    async def blocking_sleep(_delay: float) -> None:
        waiting.set()
        await never.wait()

    coordinator._sleep = blocking_sleep
    flaky = FlakyConnection(monkeypatch, [aborted() for _ in range(10)])
    task = hass.async_create_task(coordinator.async_list_codes())
    await waiting.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert flaky.attempts == 1
    assert not coordinator._lock.locked()


async def test_lock_action_is_not_held_up_by_the_wait(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, lock: FakeUltraLock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While a code action waits to connect again, a lock action runs right away."""
    coordinator = loaded_entry.runtime_data
    waiting = asyncio.Event()
    resume = asyncio.Event()

    async def blocking_sleep(_delay: float) -> None:
        waiting.set()
        await resume.wait()

    coordinator._sleep = blocking_sleep
    FlakyConnection(monkeypatch, [aborted()])
    codes_task = hass.async_create_task(coordinator.async_list_codes())
    await waiting.wait()
    assert not coordinator._lock.locked()

    # The code action is still waiting; the lock action does not wait for it.
    await asyncio.wait_for(coordinator.async_lock_action("lock"), timeout=5)
    assert not codes_task.done()

    resume.set()
    assert isinstance(await codes_task, list)


async def test_cancel_during_connection_closes_it(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A connection cancelled half-way is disconnected before the error goes up."""
    coordinator = loaded_entry.runtime_data
    started = asyncio.Event()
    disconnected: list[NukiBleDevice] = []

    async def hanging_connect(self) -> None:
        started.set()
        await asyncio.Event().wait()

    async def record_disconnect(device: NukiBleDevice) -> None:
        disconnected.append(device)

    monkeypatch.setattr(NukiBleDevice, "connect", hanging_connect)
    monkeypatch.setattr(coordinator, "_async_disconnect", record_disconnect)
    task = hass.async_create_task(coordinator.async_list_codes())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(disconnected) == 1
    assert not coordinator._lock.locked()
