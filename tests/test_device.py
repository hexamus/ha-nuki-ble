"""End-to-end tests against the simulated Ultra lock (real crypto, no hardware)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import pytest
from pyNukiBT import NukiErrorException

from nuki_ble_lib import Credentials, IncompleteListError, LockActionsDisabledError, validate_security_pin
from nuki_ble_lib.const import KeypadCodeEntry

from .fake_lock import CMD, authorization, keypad_code

PIN = 123456


async def test_pairing_ultra(fake_ble, lock, ble_device):
    creds = Credentials.new("AA:BB:CC:DD:EE:01", "HA test")
    device = creds.device(ble_device=ble_device)
    result = await device.pair(security_pin=PIN)
    creds.update_from_pairing(result, device)

    assert creds.paired
    assert device.is_ultra
    assert creds.device_type == "SMARTLOCK_ULTRA"
    assert bytes.fromhex(creds.auth_id) in lock.clients
    assert bytes.fromhex(creds.nuki_public_key) == lock.public_key
    assert lock.paired_name == "HA test"


async def test_pairing_ultra_requires_pin(fake_ble, ble_device):
    device = Credentials.new("AA:BB:CC:DD:EE:01").device(ble_device=ble_device)
    with pytest.raises(ValueError):
        await device.pair()


async def test_pairing_wrong_pin_is_refused(fake_ble, ble_device):
    device = Credentials.new("AA:BB:CC:DD:EE:01").device(ble_device=ble_device)
    with pytest.raises(NukiErrorException) as err:
        await device.pair(security_pin=654321)
    assert err.value.error_code == "K_ERROR_BAD_PIN"


async def test_read_status_and_config(paired, lock, ble_device):
    device = paired.device(ble_device=ble_device)
    status = await device.read_status()
    assert status.lock_state == "LOCKED"
    assert status.door_sensor_state == "DOOR_CLOSED"
    assert status.battery_percentage == 80
    assert status.keypad_battery_critical is False
    assert device.config["firmware_version"] == [5, 10, 6]
    assert device.config["has_keypad_v2"] == 1


async def test_keypad_codes(paired, lock, ble_device):
    lock.keypad_codes = [
        keypad_code(1, 382915, "Family"),
        keypad_code(
            7,
            594837,
            "HA-Delivery",
            time_limited=True,
            allowed_from=datetime(2026, 12, 5, 8, 0),
            allowed_until=datetime(2026, 12, 5, 18, 0),
            weekdays=["friday"],
        ),
    ]
    device = paired.device(ble_device=ble_device)
    codes = await device.request_keypad_codes(PIN)

    assert [c.code_id for c in codes] == [1, 7]
    assert codes[1].name == "HA-Delivery"
    assert codes[1].validity.time_limited
    assert codes[1].validity.weekdays == ["friday"]
    assert codes[1].validity.allowed_until == datetime(2026, 12, 5, 18, 0, tzinfo=UTC)
    # The code is kept for later updates, but hidden from repr and default dicts.
    assert codes[0].code == 382915
    assert "382915" not in repr(codes[0])
    assert "code" not in codes[0].as_dict()
    assert codes[0].as_dict(include_code=True)["code"] == 382915


@pytest.mark.parametrize(("send_count", "send_status"), [(True, False), (True, True)])
async def test_list_end_detection(paired, lock, ble_device, send_count, send_status):
    lock.keypad_codes = [keypad_code(i, 111111 + i, f"c{i}") for i in range(1, 6)]
    lock.send_list_count = send_count
    lock.send_list_status = send_status
    device = paired.device(ble_device=ble_device)
    assert len(await device.request_keypad_codes(PIN)) == 5


async def test_list_offset_and_count(paired, lock, ble_device):
    lock.keypad_codes = [keypad_code(i, 111111 + i, f"c{i}") for i in range(1, 6)]
    device = paired.device(ble_device=ble_device)
    codes = await device.request_keypad_codes(PIN, offset=3, count=10)
    assert [c.code_id for c in codes] == [4, 5]


async def test_empty_list(paired, lock, ble_device):
    device = paired.device(ble_device=ble_device)
    assert await device.request_keypad_codes(PIN) == []


async def test_incomplete_list_raises(paired, lock, ble_device):
    lock.keypad_codes = [keypad_code(i, 111111 + i, f"c{i}") for i in range(1, 6)]
    lock.drop_after_entries = 2
    device = paired.device(ble_device=ble_device)
    device.list_timeout = 0.2
    with pytest.raises(IncompleteListError):
        await device.request_keypad_codes(PIN)


async def test_status_before_all_entries_raises(paired, lock, ble_device):
    """Entries lost over the air: the closing status must not end a short list."""
    lock.keypad_codes = [keypad_code(i, 111111 + i, f"c{i}") for i in range(1, 7)]
    lock.drop_after_entries = 3
    lock.send_list_status = True
    device = paired.device(ble_device=ble_device)
    with pytest.raises(IncompleteListError, match="3 of 6"):
        await device.request_keypad_codes(PIN)


async def test_list_without_count_message_raises(paired, lock, ble_device):
    lock.keypad_codes = [keypad_code(i, 111111 + i, f"c{i}") for i in range(1, 4)]
    lock.send_list_count = False
    lock.send_list_status = True
    device = paired.device(ble_device=ble_device)
    with pytest.raises(IncompleteListError):
        await device.request_keypad_codes(PIN)


async def test_wrong_pin_on_list(paired, lock, ble_device):
    device = paired.device(ble_device=ble_device)
    with pytest.raises(NukiErrorException) as err:
        await device.request_keypad_codes(999999)
    assert err.value.error_code == "K_ERROR_BAD_PIN"


async def test_authorizations(paired, lock, ble_device):
    lock.authorizations = [authorization(0x11, "Phone"), authorization(0x22, "Keypad", "KEYPAD")]
    device = paired.device(ble_device=ble_device)
    entries = await device.request_authorizations(PIN)
    assert [(e.auth_id, e.id_type, e.name) for e in entries] == [(0x11, "APP", "Phone"), (0x22, "KEYPAD", "Keypad")]
    assert entries[0].lock_count == 42


async def test_name_with_garbage_padding(paired, lock, ble_device):
    # The Keypad 2.0 can leave non-UTF-8 bytes after the name's terminating NUL.
    raw = bytearray(KeypadCodeEntry.build(keypad_code(3, 222333, "Ok")))
    name_offset = 2 + 4
    raw[name_offset + 3 : name_offset + 6] = b"\xff\xfe\xfd"
    lock.keypad_codes = [bytes(raw)]
    device = paired.device(ble_device=ble_device)
    codes = await device.request_keypad_codes(PIN)
    assert codes[0].name == "Ok"


async def test_lock_actions_are_blocked(paired, lock, ble_device):
    device = paired.device(ble_device=ble_device)
    for action in (device.unlock, device.unlatch, device.lock):
        with pytest.raises(LockActionsDisabledError):
            await action()
    assert lock.lock_actions == []
    assert CMD.LOCK_ACTION not in lock.received


async def test_read_commands_never_send_lock_actions(paired, lock, ble_device):
    lock.keypad_codes = [keypad_code(1, 382915, "Family")]
    device = paired.device(ble_device=ble_device)
    await device.read_status()
    await device.request_keypad_codes(PIN)
    await device.request_authorizations(PIN)
    assert lock.lock_actions == []
    assert CMD.LOCK_ACTION not in lock.received


async def test_secrets_not_logged(paired, lock, ble_device, caplog):
    lock.keypad_codes = [keypad_code(1, 382915, "Family")]
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="pyNukiBT")
    caplog.set_level(logging.DEBUG, logger="pyNukiBT.nuki")
    device = paired.device(ble_device=ble_device)
    await device.request_keypad_codes(PIN)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "Sending encrypted command" in text  # pyNukiBT did log the payload…
    assert str(PIN) not in text  # …but the PIN was masked
    assert "382915" not in text


def test_validate_security_pin():
    assert validate_security_pin("123456", ultra=True) == 123456
    assert validate_security_pin(1234, ultra=False) == 1234
    for bad in ("12345", "1234567", "12a456", ""):
        with pytest.raises(ValueError) as err:
            validate_security_pin(bad, ultra=True)
        assert bad not in str(err.value) or bad == ""
    with pytest.raises(ValueError):
        validate_security_pin(70000, ultra=False)


async def test_lock_actions_allowed_only_inside_block(paired, lock, ble_device):
    from nuki_ble_lib import LockActionsDisabledError

    device = paired.device(ble_device=ble_device)
    with device.lock_actions_allowed():
        assert device._allow_lock_actions
    with pytest.raises(LockActionsDisabledError):
        await device.unlock()
    assert lock.lock_actions == []
