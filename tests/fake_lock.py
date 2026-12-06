"""A simulated Nuki Smart Lock Ultra / 5th generation, at the BLE protocol level.

It speaks the real protocol (X25519 + HSalsa20 key, XSalsa20-Poly1305
messages, CRC-16) so that pairing and the read commands of
:mod:`nuki_ble_lib` are exercised end to end without hardware. It records
every lock action it receives, so tests can assert that none was sent.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
from dataclasses import dataclass, field
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import nacl.secret
import nacl.utils
from nacl.bindings.crypto_box import crypto_box_beforenm
from nacl.public import PrivateKey
from pyNukiBT import NukiUltraConst
from pyNukiBT.const import crcCalc

from nuki_ble_lib.const import extend_const

C = extend_const(NukiUltraConst)
CMD = C.NukiCommand
PAIRING_CHAR = C.BLE_PAIRING_CHAR
KEYTURNER_CHAR = C.BLE_CHAR
PAIRING_AUTH_ID = b"\x7f\xff\xff\xff"

# The lock encodes "no date" as all zeros.
NO_DATE = SimpleNamespace(year=0, month=0, day=0, hour=0, minute=0, second=0)
WEEKDAY_NAMES = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _weekdays(days: list[str] | None = None) -> dict[str, int]:
    days = days or []
    return {d: int(d in days) for d in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")}


def keypad_code(code_id: int, code: int, name: str, enabled: bool = True, **kw: Any) -> dict[str, Any]:
    return {
        "code_id": code_id,
        "code": code,
        "name": name,
        "enabled": int(enabled),
        "date_created": kw.get("created", datetime(2026, 1, 2, 3, 4, 5)),
        "date_last_active": kw.get("last_active", NO_DATE),
        "lock_count": kw.get("lock_count", 0),
        "time_limited": int(kw.get("time_limited", False)),
        "allowed_from_date": kw.get("allowed_from", NO_DATE),
        "allowed_until_date": kw.get("allowed_until", NO_DATE),
        "allowed_weekdays": _weekdays(kw.get("weekdays")),
        "allowed_from_time": {"hour": 0, "minute": 0},
        "allowed_until_time": {"hour": 0, "minute": 0},
    }


def authorization(auth_id: int, name: str, id_type: str = "APP") -> dict[str, Any]:
    return {
        "auth_id": auth_id.to_bytes(4, "little"),
        "id_type": id_type,
        "name": name,
        "enabled": 1,
        "remote_allowed": 1,
        "date_created": datetime(2025, 5, 6, 7, 8, 9),
        "date_last_active": datetime(2026, 11, 30, 18, 0, 0),
        "lock_count": 42,
        "time_limited": 0,
        "allowed_from_date": NO_DATE,
        "allowed_until_date": NO_DATE,
        "allowed_weekdays": _weekdays(),
        "allowed_from_time": {"hour": 0, "minute": 0},
        "allowed_until_time": {"hour": 0, "minute": 0},
    }


def _plain(command: Any, payload: bytes) -> bytes:
    message = CMD.build(command) + payload
    return message + crcCalc.calc(message).to_bytes(2, "little")


@dataclass
class _Client:
    box: nacl.secret.SecretBox
    nonce: bytes | None = None


@dataclass
class FakeUltraLock:
    security_pin: int = 123456
    pairing_mode: bool = True
    door_sensor_state: str = "DOOR_CLOSED"
    keypad_codes: list[dict[str, Any]] = field(default_factory=list)
    authorizations: list[dict[str, Any]] = field(default_factory=list)
    log_entries: list[dict[str, Any]] = field(default_factory=list)
    send_list_count: bool = True
    send_list_status: bool = False
    drop_after_entries: int | None = None

    def __post_init__(self) -> None:
        self._key = PrivateKey.generate()
        self.public_key = bytes(self._key.public_key)
        self._pairing: dict[str, Any] = {}
        self.clients: dict[bytes, _Client] = {}
        self.lock_actions: list[Any] = []
        self.received: list[Any] = []
        self.reply_code_id = True  # answer Add Keypad Code with 0x0042 (else only a status)
        self.status_accepted_first = False  # send ACCEPTED before COMPLETED
        self._next_code_id = 0x2000

    # -------------------------------------------------------------- framing

    def _encrypt(self, client: nacl.secret.SecretBox, auth_id: bytes, command: Any, payload: dict | bytes) -> bytes:
        if isinstance(payload, bytes):
            # Raw payload bytes, to simulate malformed or unusual content.
            body = auth_id + CMD.build(command) + payload
            plain = body + crcCalc.calc(body).to_bytes(2, "little")
        else:
            plain = C.NukiMessage.build({"auth_id": auth_id, "command": command, "payload": payload})
        nonce = nacl.utils.random(24)
        encrypted = client.encrypt(plain, nonce)[24:]
        return nonce + auth_id + len(encrypted).to_bytes(2, "little") + encrypted

    def _decrypt(self, data: bytes) -> tuple[bytes, Any, nacl.secret.SecretBox]:
        header = C.NukiEncryptedMessage.parse(data)
        auth_id = header.auth_id
        if auth_id == PAIRING_AUTH_ID:
            box = self._pairing["box"]
        else:
            box = self.clients[auth_id].box
        plain = box.decrypt(header.nonce + header.encrypted)
        return auth_id, C.NukiMessage.parse(plain), box

    # ------------------------------------------------------------- dispatch

    def process(self, char: str, data: bytes) -> list[tuple[str, bytes]]:
        if char == PAIRING_CHAR:
            return self._process_pairing(data)
        if char == KEYTURNER_CHAR:
            return self._process_keyturner(data)
        raise AssertionError(f"write to unexpected characteristic {char}")

    def _process_pairing(self, data: bytes) -> list[tuple[str, bytes]]:
        if self._pairing.get("expect_encrypted"):
            auth_id, msg, box = self._decrypt(data)
            assert auth_id == PAIRING_AUTH_ID
            assert msg.command == CMD.AUTHORIZATION_DATA
            self.received.append(msg.command)
            self._pairing["expect_encrypted"] = False
            if msg.payload.security_pin != self.security_pin:
                return [
                    (
                        PAIRING_CHAR,
                        self._encrypt(
                            box,
                            PAIRING_AUTH_ID,
                            CMD.ERROR_REPORT,
                            {"error_code": "K_ERROR_BAD_PIN", "command_identifier": CMD.AUTHORIZATION_DATA},
                        ),
                    )
                ]
            new_id = os.urandom(4)
            self.clients[new_id] = _Client(box=box)
            self.paired_name = msg.payload.name
            return [
                (
                    PAIRING_CHAR,
                    self._encrypt(box, new_id, CMD.AUTHORIZATION_ID, {"auth_id": new_id, "uuid": os.urandom(16)}),
                )
            ]

        command = int.from_bytes(data[0:2], "little")
        payload = data[2:-2]
        assert crcCalc.calc(data[:-2]).to_bytes(2, "little") == data[-2:], "bad CRC"
        self.received.append(command)
        if not self.pairing_mode:
            return [(PAIRING_CHAR, _plain(CMD.ERROR_REPORT, bytes([0x10]) + data[0:2]))]
        if command == 0x0001 and payload == b"\x03\x00":  # request public key
            return [(PAIRING_CHAR, _plain(CMD.PUBLIC_KEY, self.public_key))]
        if command == 0x0003:  # client public key
            client_pub = bytes(payload)
            shared = crypto_box_beforenm(client_pub, bytes(self._key))
            nonce = os.urandom(32)
            self._pairing = {
                "client_pub": client_pub,
                "shared": shared,
                "nonce": nonce,
                "box": nacl.secret.SecretBox(shared),
            }
            return [(PAIRING_CHAR, _plain(CMD.CHALLENGE, nonce))]
        if command == 0x0005:  # authenticator
            expected = hmac.new(
                self._pairing["shared"],
                self._pairing["client_pub"] + self.public_key + self._pairing["nonce"],
                hashlib.sha256,
            ).digest()
            if bytes(payload) != expected:
                return [(PAIRING_CHAR, _plain(CMD.ERROR_REPORT, bytes([0x11]) + data[0:2]))]
            self._pairing["expect_encrypted"] = True
            return [(PAIRING_CHAR, _plain(CMD.AUTHORIZATION_INFO, b"\x01"))]
        raise AssertionError(f"unexpected pairing command {command:#06x}")

    def _error(self, box, auth_id, code: str, command: Any) -> tuple[str, bytes]:
        return (
            KEYTURNER_CHAR,
            self._encrypt(box, auth_id, CMD.ERROR_REPORT, {"error_code": code, "command_identifier": command}),
        )

    def _check(self, client: _Client, payload: Any, with_pin: bool) -> str | None:
        if payload.nonce != client.nonce:
            return "K_ERROR_BAD_NONCE"
        client.nonce = None  # a challenge is used once
        if with_pin and payload.security_pin != self.security_pin:
            return "K_ERROR_BAD_PIN"
        return None

    def _process_keyturner(self, data: bytes) -> list[tuple[str, bytes]]:
        auth_id, msg, box = self._decrypt(data)
        client = self.clients[auth_id]
        self.received.append(msg.command)
        out = lambda cmd, payload: (KEYTURNER_CHAR, self._encrypt(box, auth_id, cmd, payload))  # noqa: E731
        p = msg.payload

        if msg.command == CMD.REQUEST_DATA:
            if p.command == CMD.CHALLENGE:
                client.nonce = os.urandom(32)
                return [out(CMD.CHALLENGE, {"nonce": client.nonce})]
            if p.command == CMD.KEYTURNER_STATES:
                return [out(CMD.KEYTURNER_STATES, self.keyturner_states())]
            raise AssertionError(f"unexpected request data {p.command}")

        if msg.command == CMD.REQUEST_CONFIG:
            if err := self._check(client, p, with_pin=False):
                return [self._error(box, auth_id, err, msg.command)]
            return [out(CMD.CONFIG, self.config())]

        if msg.command in (CMD.ADD_KEYPAD_CODE, CMD.UPDATE_KEYPAD_CODE, CMD.REMOVE_KEYPAD_CODE):
            if err := self._check(client, p, with_pin=True):
                return [self._error(box, auth_id, err, msg.command)]
            return self._keypad_write(msg.command, p, out, box, auth_id)

        if msg.command == CMD.VERIFY_SECURITY_PIN:
            if err := self._check(client, p, with_pin=True):
                return [self._error(box, auth_id, err, msg.command)]
            return [out(CMD.STATUS, {"status": "COMPLETED"})]

        if msg.command == CMD.LOCK_ACTION:
            self.lock_actions.append(p.lock_action)
            return [out(CMD.STATUS, {"status": "COMPLETED"})]

        lists = {
            CMD.REQUEST_KEYPAD_CODES: (CMD.KEYPAD_CODE_COUNT, CMD.KEYPAD_CODE, self.keypad_codes),
            CMD.REQUEST_AUTHORIZATION_ENTRIES: (
                CMD.AUTHORIZATION_ENTRY_COUNT,
                CMD.AUTHORIZATION_ENTRY,
                self.authorizations,
            ),
        }
        if msg.command in lists:
            if err := self._check(client, p, with_pin=True):
                return [self._error(box, auth_id, err, msg.command)]
            count_cmd, entry_cmd, items = lists[msg.command]
            selected = items[p.offset : p.offset + p.count]
            if self.drop_after_entries is not None:
                selected = selected[: self.drop_after_entries]
            replies = []
            if self.send_list_count:
                replies.append(out(count_cmd, {"count": len(items)}))
            replies += [out(entry_cmd, item) for item in selected]
            if self.send_list_status:
                replies.append(out(CMD.STATUS, {"status": "COMPLETED"}))
            return replies

        if msg.command == CMD.REQUEST_LOG_ENTRIES:
            if err := self._check(client, p, with_pin=True):
                return [self._error(box, auth_id, err, msg.command)]
            replies = [out(CMD.LOG_ENTRY, e) for e in self.log_entries[: p.count]]
            replies.append(out(CMD.STATUS, {"status": "COMPLETED"}))
            return replies

        raise AssertionError(f"unexpected command {msg.command}")

    # ------------------------------------------------------- keypad writes

    def _status(self, out) -> list[tuple[str, bytes]]:
        replies = []
        if self.status_accepted_first:
            replies.append(out(CMD.STATUS, {"status": "ACCEPTED"}))
        replies.append(out(CMD.STATUS, {"status": "COMPLETED"}))
        return replies

    @staticmethod
    def _stored_validity(p: Any) -> dict[str, Any]:
        def date(value):
            return value if value is not None else NO_DATE

        return {
            "time_limited": p.time_limited,
            "allowed_from_date": date(p.allowed_from_date),
            "allowed_until_date": date(p.allowed_until_date),
            "allowed_weekdays": {d: p.allowed_weekdays[d] for d in WEEKDAY_NAMES},
            "allowed_from_time": {"hour": p.allowed_from_time.hour, "minute": p.allowed_from_time.minute},
            "allowed_until_time": {"hour": p.allowed_until_time.hour, "minute": p.allowed_until_time.minute},
        }

    def _find_code(self, code_id: int) -> dict[str, Any] | None:
        return next((c for c in self.keypad_codes if isinstance(c, dict) and c["code_id"] == code_id), None)

    def _keypad_write(self, command, p, out, box, auth_id) -> list[tuple[str, bytes]]:
        text = str(p.code) if command != CMD.REMOVE_KEYPAD_CODE else ""
        if command != CMD.REMOVE_KEYPAD_CODE and (len(text) != 6 or "0" in text or text.startswith("12")):
            return [self._error(box, auth_id, "K_ERROR_CODE_INVALID", command)]

        if command == CMD.ADD_KEYPAD_CODE:
            if any(isinstance(c, dict) and c["code"] == p.code for c in self.keypad_codes):
                return [self._error(box, auth_id, "K_ERROR_CODE_ALREADY_EXISTS", command)]
            used = {c["code_id"] for c in self.keypad_codes if isinstance(c, dict)}
            code_id = self._next_code_id
            while code_id in used:
                code_id += 1
            self._next_code_id = code_id + 1
            self.keypad_codes.append(
                {
                    "code_id": code_id,
                    "code": p.code,
                    "name": p.name,
                    "enabled": 1,
                    "date_created": datetime(2026, 12, 5, 9, 0, 0),
                    "date_last_active": NO_DATE,
                    "lock_count": 0,
                    **self._stored_validity(p),
                }
            )
            replies = [out(CMD.KEYPAD_CODE_ID, {"code_id": code_id})] if self.reply_code_id else []
            return replies + self._status(out)

        entry = self._find_code(p.code_id)
        if entry is None:
            return [self._error(box, auth_id, "K_ERROR_BAD_PARAMETER", command)]
        if command == CMD.REMOVE_KEYPAD_CODE:
            self.keypad_codes.remove(entry)
            return self._status(out)
        entry.update({"code": p.code, "name": p.name, "enabled": p.enabled, **self._stored_validity(p)})
        return self._status(out)

    # ---------------------------------------------------------------- data

    def keyturner_states(self) -> dict[str, Any]:
        return {
            "nuki_state": "DOOR_MODE",
            "lock_state": "LOCKED",
            "trigger": "SYSTEM",
            "current_time": datetime(2026, 12, 4, 10, 0, 0),
            "timezone_offset": 60,
            "critical_battery_state": (40 << 2),  # 80 %
            "config_update_count": 1,
            "lock_n_go_timer": 0,
            "last_lock_action": "LOCK",
            "last_lock_action_trigger": "AUTO_LOCK",
            "last_lock_action_completion_status": "SUCCESS",
            "door_sensor_state": self.door_sensor_state,
            "nightmode_active": 0,
            "accessory_battery_state": 0x01,  # keypad battery reported, not critical
            "remote_access_status": None,
            "ble_strength": None,
            "wifi_strength": None,
            "wifi_status": None,
            "mqtt_status": None,
            "thread_status": None,
        }

    def config(self) -> dict[str, Any]:
        return {
            "nuki_id": 0x12345678,
            "name": "Front door",
            "latitude": 0.0,
            "longitude": 0.0,
            "auto_unlatch": 0,
            "pairing_enabled": 1,
            "button_enabled": 1,
            "led_enabled": 1,
            "led_brightness": 3,
            "current_time": datetime(2026, 12, 4, 10, 0, 0),
            "timezone_offset": 60,
            "dst_mode": 1,
            "has_fob": 0,
            "fob_action_1": 0,
            "fob_action_2": 0,
            "fob_action_3": 0,
            "single_lock": 0,
            "advertising_mode": "AUTOMATIC",
            "has_keypad": 0,
            "firmware_version": [5, 10, 6],
            "hardware_revision": [1, 0],
            "homekit_status": 0,
            "timezone_id": "EUROPE_BERLIN",
            "device_type": "SMARTLOCK_ULTRA",
            "capabilities": 0,
            "has_keypad_v2": 1,
            "matter_status": "PAIRED",
        }


class _Characteristic:
    def __init__(self, uuid: str) -> None:
        self.uuid = uuid


class _Services:
    def __init__(self, chars: set[str]) -> None:
        self._chars = chars

    def get_characteristic(self, uuid: str) -> _Characteristic | None:
        return _Characteristic(uuid) if uuid in self._chars else None


class FakeClient:
    """Stands in for ``BleakClientWithServiceCache`` connected to a fake lock."""

    def __init__(self, lock: FakeUltraLock) -> None:
        self.lock = lock
        self.is_connected = True
        self.services = _Services({PAIRING_CHAR, KEYTURNER_CHAR})
        self._callbacks: dict[str, Any] = {}
        self._tasks: set[asyncio.Task] = set()
        self.errors: list[BaseException] = []

    async def start_notify(self, uuid: str, callback: Any) -> None:
        self._callbacks[uuid] = callback

    async def write_gatt_char(self, uuid: str, data: bytes, response: bool = True) -> None:
        replies = self.lock.process(uuid, bytes(data))
        task = asyncio.get_running_loop().create_task(self._deliver(replies))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _deliver(self, replies: list[tuple[str, bytes]]) -> None:
        for char, payload in replies:
            await asyncio.sleep(0)
            try:
                await self._callbacks[char](_Characteristic(char), bytearray(payload))
            except Exception as exc:  # noqa: BLE001 - surfaced through self.errors
                self.errors.append(exc)

    async def disconnect(self) -> None:
        self.is_connected = False
