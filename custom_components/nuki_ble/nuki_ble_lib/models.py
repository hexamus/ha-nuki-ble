"""Plain data classes returned by :class:`nuki_ble_lib.device.NukiBleDevice`.

Keypad codes are kept in memory (an update has to send the code back to the
lock), but they are excluded from ``repr`` and from :meth:`as_dict` unless
explicitly asked for.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from typing import Any

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _utc(value: datetime | None) -> datetime | None:
    """The lock clock is UTC: attach the timezone to dates read from it."""
    if value is None:
        return None
    return value.replace(tzinfo=UTC)


def _weekdays(bits: Any) -> list[str]:
    if bits is None:
        return []
    return [day for day in WEEKDAYS if getattr(bits, day, 0)]


def _time(value: Any) -> time | None:
    if value is None:
        return None
    try:
        return time(value.hour, value.minute)
    except (AttributeError, ValueError):
        return None


# Authorization types; 5 is not in the documentation (0-3) and is what a
# Keypad 2.0 reports on a 5th generation lock (checked on hardware).
_ID_TYPES = {0: "APP", 1: "BRIDGE", 2: "FOB", 3: "KEYPAD", 5: "KEYPAD_2"}


def _id_type(value: Any) -> str:
    if isinstance(value, int) and not isinstance(value, str) and value in _ID_TYPES:
        return _ID_TYPES[value]
    return str(value)


def _str(value: Any) -> str:
    return str(value) if value is not None else ""


@dataclass(frozen=True)
class Validity:
    """Time restriction shared by keypad codes and authorizations."""

    time_limited: bool
    allowed_from: datetime | None
    allowed_until: datetime | None
    weekdays: list[str]
    from_time: time | None
    until_time: time | None

    @classmethod
    def from_container(cls, c: Any) -> Validity:
        midnight = time(0, 0)
        no_window = _time(c.allowed_from_time) in (None, midnight) and _time(c.allowed_until_time) in (None, midnight)
        return cls(
            time_limited=bool(c.time_limited),
            allowed_from=_utc(c.allowed_from_date),
            allowed_until=_utc(c.allowed_until_date),
            weekdays=_weekdays(c.allowed_weekdays),
            # 00:00-00:00 is how the lock stores "no daily time window".
            from_time=None if no_window else _time(c.allowed_from_time),
            until_time=None if no_window else _time(c.allowed_until_time),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "time_limited": self.time_limited,
            "allowed_from": self.allowed_from.isoformat() if self.allowed_from else None,
            "allowed_until": self.allowed_until.isoformat() if self.allowed_until else None,
            "weekdays": list(self.weekdays),
            "from_time": self.from_time.strftime("%H:%M") if self.from_time else None,
            "until_time": self.until_time.strftime("%H:%M") if self.until_time else None,
        }


@dataclass(frozen=True)
class KeypadCode:
    """One keypad code as stored in the lock (0x0045 Keypad Code)."""

    code_id: int
    name: str
    enabled: bool
    created: datetime | None
    last_active: datetime | None
    lock_count: int
    validity: Validity
    code: int = field(repr=False, compare=False)

    @classmethod
    def from_container(cls, c: Any) -> KeypadCode:
        return cls(
            code_id=c.code_id,
            name=_str(c.name),
            enabled=bool(c.enabled),
            created=_utc(c.date_created),
            last_active=_utc(c.date_last_active),
            lock_count=c.lock_count,
            validity=Validity.from_container(c),
            code=c.code,
        )

    def as_dict(self, include_code: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "code_id": self.code_id,
            "name": self.name,
            "enabled": self.enabled,
            "created": self.created.isoformat() if self.created else None,
            "last_active": self.last_active.isoformat() if self.last_active else None,
            "lock_count": self.lock_count,
            **self.validity.as_dict(),
        }
        if include_code:
            data["code"] = self.code
        return data


@dataclass(frozen=True)
class AuthorizationEntry:
    """One authorization (phone, bridge, keypad, fob…) (0x000A Authorization Entry)."""

    auth_id: int
    id_type: str
    name: str
    enabled: bool
    remote_allowed: bool
    created: datetime | None
    last_active: datetime | None
    lock_count: int
    validity: Validity

    @classmethod
    def from_container(cls, c: Any) -> AuthorizationEntry:
        return cls(
            auth_id=int.from_bytes(c.auth_id, "little"),
            id_type=_id_type(c.id_type),
            name=_str(c.name),
            enabled=bool(c.enabled),
            remote_allowed=bool(c.remote_allowed),
            created=_utc(c.date_created),
            last_active=_utc(c.date_last_active),
            lock_count=c.lock_count,
            validity=Validity.from_container(c),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "auth_id": self.auth_id,
            "type": self.id_type,
            "name": self.name,
            "enabled": self.enabled,
            "remote_allowed": self.remote_allowed,
            "created": self.created.isoformat() if self.created else None,
            "last_active": self.last_active.isoformat() if self.last_active else None,
            "lock_count": self.lock_count,
            **self.validity.as_dict(),
        }


@dataclass(frozen=True)
class LogEntry:
    """One entry of the lock's activity log (0x0032 Log Entry)."""

    index: int
    timestamp: datetime | None
    auth_id: int
    name: str
    type: str
    data: dict[str, Any]

    @classmethod
    def from_container(cls, c: Any) -> LogEntry:
        data: dict[str, Any] = {}
        if c.data is not None:
            for key, value in c.data.items():
                if key.startswith("_"):
                    continue
                data[key] = _str(value) if not isinstance(value, (int, bool)) else value
        return cls(
            index=c.index,
            timestamp=_utc(c.timestamp),
            auth_id=int.from_bytes(c.auth_id, "little"),
            name=_str(c.name),
            type=_str(c.type),
            data=data,
        )

    @property
    def keypad_code_id(self) -> int | None:
        """Id of the keypad code used, for keypad action entries."""
        if self.type == "KEYPAD_ACTION":
            return self.data.get("code_id")
        return None

    def as_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "auth_id": self.auth_id,
            "name": self.name,
            "type": self.type,
            **self.data,
        }


@dataclass(frozen=True)
class LockStatus:
    """Readable subset of the keyturner states (0x000C)."""

    nuki_state: str
    lock_state: str
    trigger: str
    door_sensor_state: str | None
    battery_percentage: int
    battery_critical: bool
    battery_charging: bool
    keypad_battery_critical: bool | None
    door_sensor_battery_critical: bool | None
    last_lock_action: str
    last_lock_action_trigger: str
    last_lock_action_completion_status: str
    current_time: datetime | None

    @classmethod
    def from_state(cls, state: Any) -> LockStatus:
        critical = state["critical_battery_state"]
        accessory = state.get("accessory_battery_state")
        keypad_critical = None
        door_sensor_critical = None
        # 0xFF: not available. Bit 0: keypad battery reported, bit 1: keypad
        # battery critical; bit 2: door sensor battery reported, bit 3: critical
        # (same reading as NukiBleEsp32).
        if accessory is not None and accessory != 0xFF:
            if accessory & 0x01:
                keypad_critical = bool(accessory & 0x02)
            if accessory & 0x04:
                door_sensor_critical = bool(accessory & 0x08)
        door = state.get("door_sensor_state")
        return cls(
            nuki_state=_str(state["nuki_state"]),
            lock_state=_str(state["lock_state"]),
            trigger=_str(state["trigger"]),
            door_sensor_state=_str(door) if door is not None else None,
            battery_percentage=((critical & 0xFC) >> 2) * 2,
            battery_critical=bool(critical & 0x01),
            battery_charging=bool(critical & 0x02),
            keypad_battery_critical=keypad_critical,
            door_sensor_battery_critical=door_sensor_critical,
            last_lock_action=_str(state["last_lock_action"]),
            last_lock_action_trigger=_str(state["last_lock_action_trigger"]),
            last_lock_action_completion_status=_str(state["last_lock_action_completion_status"]),
            current_time=_utc(state["current_time"]),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "nuki_state": self.nuki_state,
            "lock_state": self.lock_state,
            "trigger": self.trigger,
            "door_sensor_state": self.door_sensor_state,
            "battery_percentage": self.battery_percentage,
            "battery_critical": self.battery_critical,
            "battery_charging": self.battery_charging,
            "keypad_battery_critical": self.keypad_battery_critical,
            "door_sensor_battery_critical": self.door_sensor_battery_critical,
            "last_lock_action": self.last_lock_action,
            "last_lock_action_trigger": self.last_lock_action_trigger,
            "last_lock_action_completion_status": self.last_lock_action_completion_status,
            "current_time": self.current_time.isoformat() if self.current_time else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LockStatus:
        """Rebuild a status saved with :meth:`as_dict`."""
        values = {name: data[name] for name in cls.__dataclass_fields__}
        if values["current_time"]:
            values["current_time"] = datetime.fromisoformat(values["current_time"])
        return cls(**values)
