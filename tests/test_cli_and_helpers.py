"""CLI, credentials file, scanner parsing, log redaction and activity log."""

from __future__ import annotations

import contextlib
import json
import logging
import stat
from datetime import datetime
from types import SimpleNamespace

import pytest

import nuki_ble_lib.scanner as scanner
from nuki_ble_lib import Credentials, redact
from nuki_ble_lib.cli import main
from nuki_ble_lib.redact import install_log_redaction

from .conftest import ADDRESS
from .fake_lock import keypad_code

PIN = "123456"


@pytest.fixture
def cli_env(tmp_path, monkeypatch, paired, ble_device):
    """Credentials saved in a temporary file, PIN in the environment, BLE faked."""
    path = paired.save(tmp_path / "lock.json")

    @contextlib.asynccontextmanager
    async def _session(_address, timeout=20.0):
        yield ble_device

    monkeypatch.setattr(scanner, "ble_device_session", _session)
    monkeypatch.setenv("NUKI_BLE_PIN", PIN)
    return path


async def _run(*argv: str) -> int:
    # main() calls asyncio.run(); run it in a worker thread from the async test.
    import asyncio

    return await asyncio.to_thread(main, list(argv))


def test_credentials_file_is_private(tmp_path):
    creds = Credentials.new(ADDRESS)
    path = creds.save(tmp_path / "sub" / "c.json")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert Credentials.load(path) == creds
    shown = json.dumps(creds.redacted())
    assert creds.client_private_key not in shown


def test_client_name_limit():
    with pytest.raises(ValueError):
        Credentials.new(ADDRESS, "x" * 33)


async def test_cli_keypad_list_hides_codes(cli_env, lock, capsys):
    lock.keypad_codes = [keypad_code(1, 382915, "Family")]
    assert await _run("keypad-list", "--credentials", str(cli_env), "--json") == 0
    out = capsys.readouterr().out
    rows = json.loads(out)
    assert rows[0]["name"] == "Family"
    assert "code" not in rows[0]
    assert "382915" not in out
    assert PIN not in out


async def test_cli_keypad_list_show_codes(cli_env, lock, capsys):
    lock.keypad_codes = [keypad_code(1, 382915, "Family")]
    assert await _run("keypad-list", "--credentials", str(cli_env), "--show-codes") == 0
    assert "382915" in capsys.readouterr().out


async def test_cli_state(cli_env, capsys):
    assert await _run("state", "--credentials", str(cli_env), "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["lock_state"] == "LOCKED"
    assert data["config"]["firmware"] == "5.10.6"


async def test_cli_wrong_pin(cli_env, monkeypatch, capsys):
    monkeypatch.setenv("NUKI_BLE_PIN", "999999")
    assert await _run("auth-list", "--credentials", str(cli_env)) == 3
    err = capsys.readouterr().err
    assert "K_ERROR_BAD_PIN" in err
    assert "999999" not in err


def test_cli_has_no_lock_action_commands():
    from nuki_ble_lib.cli import build_parser

    commands = build_parser()._subparsers._group_actions[0].choices
    assert not {"lock", "unlock", "unlatch", "open"} & set(commands)


async def test_log_keypad_action(paired, lock, ble_device):
    lock.log_entries = [
        {
            "index": 10,
            "timestamp": datetime(2026, 12, 4, 9, 30, 0),
            "auth_id": (0x22).to_bytes(4, "little"),
            "name": "Keypad",
            "type": "KEYPAD_ACTION",
            "data": {"lock_action": "UNLOCK", "source": 0, "completion_status": "SUCCESS", "code_id": 7},
        }
    ]
    device = paired.device(ble_device=ble_device)
    entries = await device.request_log(int(PIN), count=5)
    assert entries[0].type == "KEYPAD_ACTION"
    assert entries[0].keypad_code_id == 7
    assert entries[0].data["completion_status"] == "SUCCESS"


def test_parse_advertisement_pairing_ultra():
    adv = SimpleNamespace(
        service_uuids=[], service_data={"a92ee300-5501-11e4-916c-0800200c9a66": b"\x00"}, manufacturer_data={}, rssi=-60
    )
    parsed = scanner.parse_advertisement(ADDRESS, "Nuki_ABC", adv)
    assert parsed.pairing_mode
    assert parsed.kind == "smart lock ultra / 5th gen"


def test_parse_beacon_state_changed():
    uuid = bytes.fromhex("a92ee200550111e4916c0800200c9a66")
    data = bytes([0x02, 0x15]) + uuid + b"\x00\x01\x00\x02" + bytes([0xC5])
    assert scanner.parse_beacon({76: data}) == (True, True)
    assert scanner.parse_beacon({76: data[:-1] + bytes([0xC4])}) == (True, False)
    assert scanner.parse_beacon({}) == (False, None)


def test_parse_advertisement_ignores_other_devices():
    adv = SimpleNamespace(service_uuids=[], service_data={}, manufacturer_data={}, rssi=-50)
    assert scanner.parse_advertisement(ADDRESS, "Speaker", adv) is None


@pytest.mark.parametrize(
    "text",
    [
        "Sending encrypted command: 01020304 REQUEST_KEYPAD_CODES {'offset': 0, 'security_pin': 123456}",
        "Container(code_id=1, code=123456, name='x')",
        "security_pin = 123456",
        '{"code": "123456"}',
    ],
)
def test_redact(text):
    assert "123456" not in redact(text)


def test_redact_keeps_code_id():
    assert redact("code_id=7") == "code_id=7"


def test_log_filter(caplog):
    install_log_redaction()
    caplog.set_level(logging.INFO)
    logging.getLogger("pyNukiBT.nuki").info("payload %s", {"security_pin": 654321})
    assert "654321" not in caplog.text


async def test_cli_pair(tmp_path, monkeypatch, fake_ble, lock, ble_device, capsys):
    @contextlib.asynccontextmanager
    async def _session(_address, timeout=20.0):
        yield ble_device

    monkeypatch.setattr(scanner, "ble_device_session", _session)
    monkeypatch.setenv("NUKI_BLE_PIN", PIN)
    path = tmp_path / "new.json"
    assert await _run("pair", "--address", ADDRESS, "--credentials", str(path), "--yes", "--name", "HA test") == 0
    creds = Credentials.load(path)
    assert creds.paired
    assert creds.device_type == "SMARTLOCK_ULTRA"
    assert lock.paired_name == "HA test"
    assert PIN not in path.read_text()
    assert PIN not in capsys.readouterr().out


async def test_cli_pair_ultra_without_pin(tmp_path, monkeypatch, fake_ble, ble_device, capsys):
    @contextlib.asynccontextmanager
    async def _session(_address, timeout=20.0):
        yield ble_device

    monkeypatch.setattr(scanner, "ble_device_session", _session)
    monkeypatch.delenv("NUKI_BLE_PIN", raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    path = tmp_path / "new.json"
    assert await _run("pair", "--address", ADDRESS, "--credentials", str(path), "--yes") == 2
    assert "6-digit" in capsys.readouterr().err
    assert not path.exists()


def test_extra_bytes_warning_hidden(caplog):
    install_log_redaction()
    caplog.set_level(logging.WARNING)
    logging.getLogger("nuki_ble_lib").setLevel(logging.WARNING)
    logging.getLogger("pyNukiBT.nuki").warning("Got unexpected message length for command CONFIG. Got 1 unknown bytes")
    assert "unexpected message length" not in caplog.text


def test_keypad2_authorization_type():
    from nuki_ble_lib.models import _id_type

    assert _id_type(5) == "KEYPAD_2"
    assert _id_type("APP") == "APP"


async def test_cli_keypad_write_scenario(cli_env, lock, capsys):
    lock.keypad_codes = [keypad_code(8192, 382915, "Family")]
    cred = ["--credentials", str(cli_env)]
    assert (
        await _run(
            "keypad-add",
            *cred,
            "--json",
            "--name",
            "HA-Test",
            "--from",
            "2027-01-01T08:00+01:00",
            "--until",
            "2027-01-02T19:00+01:00",
            "--weekdays",
            "sat,sun",
            "--window",
            "08:00-19:00",
        )
        == 0
    )
    created = json.loads(capsys.readouterr().out)
    assert created["name"] == "HA-Test"
    assert created["allowed_from"] == "2027-01-01T07:00:00+00:00"
    assert created["weekdays"] == ["saturday", "sunday"]
    assert created["from_time"] == "08:00"
    code_id = str(created["code_id"])

    assert await _run("keypad-disable", *cred, "--id", code_id, "--json") == 0
    assert json.loads(capsys.readouterr().out)["enabled"] is False
    assert await _run("keypad-update", *cred, "--id", code_id, "--name", "HA-Test2", "--no-window", "--json") == 0
    updated = json.loads(capsys.readouterr().out)
    assert updated["name"] == "HA-Test2"
    assert updated["from_time"] is None
    assert "code" not in updated
    assert await _run("keypad-delete", *cred, "--id", code_id, "--yes") == 0
    assert [c["code_id"] for c in lock.keypad_codes] == [8192]


async def test_cli_refuses_unmanaged_codes(cli_env, lock, capsys):
    lock.keypad_codes = [keypad_code(8192, 382915, "Family")]
    cred = ["--credentials", str(cli_env)]
    assert await _run("keypad-disable", *cred, "--id", "8192") == 2
    assert await _run("keypad-delete", *cred, "--id", "8192", "--yes") == 2
    assert await _run("keypad-add", *cred, "--name", "Guest") == 2
    assert "HA-" in capsys.readouterr().err
    assert lock.keypad_codes[0]["enabled"] == 1
    assert len(lock.keypad_codes) == 1


async def test_cli_bad_pin_format_fails_before_connecting(cli_env, monkeypatch, capsys, fake_ble):
    before = len(fake_ble)
    monkeypatch.setenv("NUKI_BLE_PIN", "&é\"'(-")
    assert await _run("keypad-list", "--credentials", str(cli_env)) == 2
    err = capsys.readouterr().err
    assert "digits only" in err
    assert "&é" not in err
    monkeypatch.setenv("NUKI_BLE_PIN", "12345")
    assert await _run("keypad-list", "--credentials", str(cli_env)) == 2
    assert "received 5" in capsys.readouterr().err
    assert len(fake_ble) == before  # no connection was made


async def test_cli_retries_failed_connection_once(cli_env, lock, monkeypatch, capsys):
    import pyNukiBT.nuki
    from bleak import BleakError

    from .fake_lock import FakeClient

    calls = {"n": 0}

    async def _flaky(_client_cls, _device, _name, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise BleakError("device disappeared")
        return FakeClient(lock)

    monkeypatch.setattr(pyNukiBT.nuki, "establish_connection", _flaky)
    assert await _run("state", "--credentials", str(cli_env), "--json") == 0
    assert "retrying" in capsys.readouterr().err
    assert calls["n"] == 2


def test_pin_with_leading_zero():
    from nuki_ble_lib import validate_security_pin

    assert validate_security_pin("012345", ultra=True) == 12345
    # Already converted to a number (CLI, then library): still accepted.
    assert validate_security_pin(12345, ultra=True) == 12345
    with pytest.raises(ValueError):
        validate_security_pin("12345", ultra=True)
    with pytest.raises(ValueError):
        validate_security_pin(1_000_000, ultra=True)


async def test_cli_pin_with_leading_zero(cli_env, lock, monkeypatch, capsys):
    lock.security_pin = 12345
    monkeypatch.setenv("NUKI_BLE_PIN", "012345")
    lock.keypad_codes = [keypad_code(8192, 382915, "Family")]
    assert await _run("keypad-list", "--credentials", str(cli_env), "--json") == 0
    assert json.loads(capsys.readouterr().out)[0]["name"] == "Family"
