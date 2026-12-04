"""Keypad code rules and add / update / enable / delete against the simulated lock."""

from __future__ import annotations

import copy
import logging
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

import pytest

from nuki_ble_lib.keypad import (
    CodeSettings,
    KeypadCodeError,
    UnmanagedCodeError,
    generate_code,
    parse_weekdays,
    validate_code,
    validate_name,
)

from .fake_lock import CMD, keypad_code

PIN = 123456
PARIS = ZoneInfo("Europe/Paris")


# ------------------------------------------------------------------ rules


@pytest.mark.parametrize("code", ["123456", "120000", "12345", "1234567", "456780", "45a789", ""])
def test_invalid_codes(code):
    with pytest.raises(KeypadCodeError) as err:
        validate_code(code)
    if code:
        assert code not in str(err.value)


@pytest.mark.parametrize("code", ["456789", "999999", "211111", 131313])
def test_valid_codes(code):
    assert validate_code(code) == int(code)


def test_generated_codes_are_valid_and_new():
    taken = {456789}
    for _ in range(500):
        code = generate_code(taken)
        validate_code(code)
        assert code not in taken


def test_names():
    assert validate_name("HA-Livreur") == "HA-Livreur"
    with pytest.raises(UnmanagedCodeError):
        validate_name("Livreur")
    assert validate_name("Livreur", managed=False) == "Livreur"
    with pytest.raises(KeypadCodeError):
        validate_name("HA-" + "x" * 18)  # 21 bytes
    with pytest.raises(KeypadCodeError):
        validate_name("HA-ééééééééé")  # 21 bytes in UTF-8


def test_weekdays():
    assert parse_weekdays(["sat", "Monday", "mer", "samedi"]) == ["monday", "wednesday", "saturday"]
    with pytest.raises(KeypadCodeError):
        parse_weekdays(["funday"])


def test_settings_validation():
    with pytest.raises(KeypadCodeError):
        CodeSettings("HA-x", 456789, valid_from=datetime(2026, 12, 6, 8, 0)).validate()  # naive
    with pytest.raises(KeypadCodeError):
        CodeSettings(
            "HA-x", 456789, valid_from=datetime(2026, 12, 6, tzinfo=UTC), valid_until=datetime(2026, 12, 5, tzinfo=UTC)
        ).validate()
    with pytest.raises(KeypadCodeError):
        CodeSettings("HA-x", 456789, window_from=time(8, 0)).validate()
    assert "456789" not in repr(CodeSettings("HA-x", 456789))


# ------------------------------------------------------------ fixtures


EXISTING = [
    keypad_code(8192, 382915, "Family", weekdays=list(("monday", "tuesday", "wednesday"))),
    keypad_code(
        8196,
        594837,
        "livreur",
        time_limited=True,
        allowed_from=datetime(2026, 4, 7, 6, 0),
        allowed_until=datetime(2026, 4, 30, 17, 0),
        weekdays=["monday", "tuesday", "wednesday", "thursday", "friday", "saturday"],
    ),
]


@pytest.fixture
def device(paired, lock, ble_device):
    lock.keypad_codes = copy.deepcopy(EXISTING)
    lock._next_code_id = 0x2010
    return paired.device(ble_device=ble_device)


def _unchanged(lock) -> bool:
    current = [c for c in lock.keypad_codes if c["code_id"] in (8192, 8196)]
    return current == EXISTING


# --------------------------------------------------------------- writes


async def test_add_generated_code(device, lock):
    created = await device.add_keypad_code(PIN, "HA-Test")
    assert created.name == "HA-Test"
    assert created.enabled
    validate_code(created.code)
    assert created.code not in (382915, 594837)
    assert created.code_id == 0x2010
    assert not created.validity.time_limited
    assert _unchanged(lock)


async def test_add_with_validity_is_stored_in_utc(device, lock):
    created = await device.add_keypad_code(
        PIN,
        "HA-Livreur",
        456789,
        valid_from=datetime(2026, 7, 1, 8, 0, tzinfo=PARIS),
        valid_until=datetime(2026, 7, 1, 19, 0, tzinfo=PARIS),
        weekdays=["monday", "saturday"],
    )
    stored = lock.keypad_codes[-1]
    assert stored["allowed_from_date"] == datetime(2026, 7, 1, 6, 0)  # UTC on the wire
    assert stored["allowed_until_date"] == datetime(2026, 7, 1, 17, 0)
    assert stored["time_limited"] == 1
    assert created.validity.allowed_from == datetime(2026, 7, 1, 8, 0, tzinfo=PARIS)
    assert created.validity.weekdays == ["monday", "saturday"]


async def test_add_without_code_id_reply(device, lock):
    lock.reply_code_id = False
    created = await device.add_keypad_code(PIN, "HA-Test", 456789)
    assert created.code_id == 0x2010


async def test_add_refuses_unmanaged_name_without_sending(device, lock):
    with pytest.raises(UnmanagedCodeError):
        await device.add_keypad_code(PIN, "Test", 456789)
    assert CMD.ADD_KEYPAD_CODE not in lock.received


async def test_add_refuses_duplicate_code_or_name(device, lock):
    with pytest.raises(KeypadCodeError):
        await device.add_keypad_code(PIN, "HA-Test", 382915)
    await device.add_keypad_code(PIN, "HA-Test", 456789)
    with pytest.raises(KeypadCodeError):
        await device.add_keypad_code(PIN, "HA-Test", 456788)
    assert lock.received.count(CMD.ADD_KEYPAD_CODE) == 1


async def test_add_refuses_invalid_code(device, lock):
    with pytest.raises(KeypadCodeError):
        await device.add_keypad_code(PIN, "HA-Test", 123456)
    assert CMD.ADD_KEYPAD_CODE not in lock.received


async def test_update_keeps_unchanged_fields(device, lock):
    created = await device.add_keypad_code(
        PIN,
        "HA-Test",
        456789,
        valid_from=datetime(2026, 12, 20, 8, 0, tzinfo=PARIS),
        valid_until=datetime(2026, 12, 21, 19, 0, tzinfo=PARIS),
    )
    updated = await device.update_keypad_code(PIN, created.code_id, name="HA-Test2")
    assert updated.name == "HA-Test2"
    assert updated.code == 456789
    assert updated.validity == created.validity
    assert _unchanged(lock)


async def test_update_change_validity_and_clear_it(device, lock):
    created = await device.add_keypad_code(PIN, "HA-Test", 456789)
    limited = await device.update_keypad_code(
        PIN,
        created.code_id,
        valid_from=datetime(2026, 12, 20, 8, 0, tzinfo=UTC),
        valid_until=datetime(2026, 12, 21, 8, 0, tzinfo=UTC),
        weekdays=["sunday"],
        window_from=time(8, 0),
        window_until=time(19, 0),
    )
    assert limited.validity.time_limited
    assert limited.validity.weekdays == ["sunday"]
    assert limited.validity.from_time == time(8, 0)
    cleared = await device.update_keypad_code(
        PIN, created.code_id, valid_from=None, valid_until=None, weekdays=None, window_from=None, window_until=None
    )
    assert not cleared.validity.time_limited
    assert len(cleared.validity.weekdays) == 7


async def test_enable_disable(device, lock):
    lock.status_accepted_first = True
    created = await device.add_keypad_code(PIN, "HA-Test", 456789)
    disabled = await device.set_keypad_code_enabled(PIN, created.code_id, False)
    assert not disabled.enabled
    enabled = await device.set_keypad_code_enabled(PIN, created.code_id, True)
    assert enabled.enabled
    assert enabled.code == 456789


async def test_update_refuses_unmanaged_code_without_sending(device, lock):
    for kwargs in ({"enabled": False}, {"name": "HA-Family"}):
        with pytest.raises(UnmanagedCodeError):
            await device.update_keypad_code(PIN, 8192, **kwargs)
    assert CMD.UPDATE_KEYPAD_CODE not in lock.received
    assert _unchanged(lock)


async def test_update_cannot_drop_the_prefix(device, lock):
    created = await device.add_keypad_code(PIN, "HA-Test", 456789)
    with pytest.raises(UnmanagedCodeError):
        await device.update_keypad_code(PIN, created.code_id, name="Test")
    assert CMD.UPDATE_KEYPAD_CODE not in lock.received


async def test_update_unknown_id(device):
    with pytest.raises(KeypadCodeError):
        await device.update_keypad_code(PIN, 9999, enabled=False)
    with pytest.raises(TypeError):
        await device.update_keypad_code(PIN, 8192, colour="red")


async def test_delete(device, lock):
    created = await device.add_keypad_code(PIN, "HA-Test", 456789)
    await device.delete_keypad_code(PIN, created.code_id)
    assert lock._find_code(created.code_id) is None
    assert _unchanged(lock)


async def test_delete_refuses_unmanaged_code_without_sending(device, lock):
    with pytest.raises(UnmanagedCodeError):
        await device.delete_keypad_code(PIN, 8196)
    assert CMD.REMOVE_KEYPAD_CODE not in lock.received
    assert _unchanged(lock)


async def test_full_scenario_never_sends_lock_actions(device, lock):
    created = await device.add_keypad_code(
        PIN, "HA-Test", valid_from=datetime(2027, 1, 1, tzinfo=UTC), valid_until=datetime(2027, 1, 2, tzinfo=UTC)
    )
    await device.set_keypad_code_enabled(PIN, created.code_id, False)
    await device.update_keypad_code(PIN, created.code_id, name="HA-Test2")
    await device.set_keypad_code_enabled(PIN, created.code_id, True)
    await device.set_keypad_code_enabled(PIN, created.code_id, False)
    await device.delete_keypad_code(PIN, created.code_id)
    assert _unchanged(lock)
    assert lock.lock_actions == []
    assert CMD.LOCK_ACTION not in lock.received


async def test_codes_not_logged_on_write(device, lock, caplog):
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="pyNukiBT.nuki")
    created = await device.add_keypad_code(PIN, "HA-Test", 456789)
    await device.update_keypad_code(PIN, created.code_id, code=567891)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "ADD_KEYPAD_CODE" in text
    for secret in ("456789", "567891", str(PIN), "382915"):
        assert secret not in text
