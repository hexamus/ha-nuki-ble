"""Keypad code rules, generation and the wire format of code changes.

Rules checked before anything is sent to the lock:

- a code has 6 digits, each from 1 to 9 (no 0), and does not start with "12";
- a name is at most 20 bytes (UTF-8), and codes managed automatically carry
  the :data:`MANAGED_PREFIX` ("HA-") so that other codes are never touched.

Dates: the lock stores validity dates in **UTC** (checked on a 5th generation
lock: a code shown 08:00-19:00 in the Nuki app in summer is stored 06:00-17:00).
This module takes timezone-aware datetimes and converts them.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, time
from types import SimpleNamespace
from typing import Any

from .models import WEEKDAYS, KeypadCode

MANAGED_PREFIX = "HA-"
NAME_MAX_BYTES = 20
CODE_LENGTH = 6

# The lock encodes "no date" as all zeros.
NO_DATE = SimpleNamespace(year=0, month=0, day=0, hour=0, minute=0, second=0)
NO_TIME = {"hour": 0, "minute": 0}

_WEEKDAY_ALIASES = {
    "mon": "monday",
    "tue": "tuesday",
    "wed": "wednesday",
    "thu": "thursday",
    "fri": "friday",
    "sat": "saturday",
    "sun": "sunday",
    "lun": "monday",
    "mar": "tuesday",
    "mer": "wednesday",
    "jeu": "thursday",
    "ven": "friday",
    "sam": "saturday",
    "dim": "sunday",
}


class KeypadCodeError(ValueError):
    """A keypad code, name or validity that the lock would refuse (or that we refuse)."""


class UnmanagedCodeError(PermissionError):
    """Refused: the code was not created by this integration (no managed prefix)."""


def validate_code(code: int | str) -> int:
    """Return the code as int if it follows the keypad rules. Never echoes the code."""
    text = str(code).strip()
    if len(text) != CODE_LENGTH or not text.isdigit():
        raise KeypadCodeError("A keypad code has exactly 6 digits")
    if "0" in text:
        raise KeypadCodeError("A keypad code uses the digits 1 to 9 only (no 0)")
    if text.startswith("12"):
        raise KeypadCodeError('A keypad code must not start with "12"')
    return int(text)


def generate_code(existing: Iterable[int] = ()) -> int:
    """Return a random valid code that is not in ``existing``."""
    taken = set(existing)
    while True:
        text = "".join(str(secrets.randbelow(9) + 1) for _ in range(CODE_LENGTH))
        if text.startswith("12"):
            continue
        code = int(text)
        if code not in taken:
            return code


def validate_name(name: str, managed: bool = True) -> str:
    name = name.strip()
    if not name:
        raise KeypadCodeError("The name must not be empty")
    if len(name.encode("utf-8")) > NAME_MAX_BYTES:
        raise KeypadCodeError(f"The name is limited to {NAME_MAX_BYTES} bytes")
    if managed and not is_managed_name(name):
        raise UnmanagedCodeError(f'Names of managed codes must start with "{MANAGED_PREFIX}"')
    return name


def is_managed_name(name: str) -> bool:
    return name.startswith(MANAGED_PREFIX)


def parse_weekdays(days: Iterable[str] | None) -> list[str] | None:
    """Normalise weekday names (English or French, full or 3 letters)."""
    if days is None:
        return None
    result = []
    for day in days:
        key = day.strip().lower()
        key = _WEEKDAY_ALIASES.get(key[:3], key) if key not in WEEKDAYS else key
        if key not in WEEKDAYS:
            raise KeypadCodeError(f"Unknown weekday: {day}")
        if key not in result:
            result.append(key)
    return [d for d in WEEKDAYS if d in result]


def _to_lock_date(value: datetime | None) -> Any:
    if value is None:
        return NO_DATE
    if value.tzinfo is None:
        raise KeypadCodeError("Validity dates must be timezone-aware")
    return value.astimezone(UTC).replace(tzinfo=None, microsecond=0)


@dataclass(frozen=True)
class CodeSettings:
    """Everything that defines a keypad code except its id.

    ``weekdays=None`` and no time window mean "every day, all day".
    ``window_from``/``window_until`` are sent as they are, in the lock's clock.
    """

    name: str
    code: int
    enabled: bool = True
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    weekdays: list[str] | None = None
    window_from: time | None = None
    window_until: time | None = None

    def __repr__(self) -> str:  # never show the code
        return (
            f"CodeSettings(name={self.name!r}, enabled={self.enabled}, valid_from={self.valid_from}, "
            f"valid_until={self.valid_until}, weekdays={self.weekdays}, "
            f"window={self.window_from}-{self.window_until})"
        )

    @property
    def time_limited(self) -> bool:
        return bool(
            self.valid_from
            or self.valid_until
            or (self.weekdays is not None and len(self.weekdays) < 7)
            or self.window_from
            or self.window_until
        )

    def validate(self, managed: bool = True) -> CodeSettings:
        validate_name(self.name, managed=managed)
        validate_code(self.code)
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise KeypadCodeError("valid_until must be after valid_from")
        if (self.window_from is None) != (self.window_until is None):
            raise KeypadCodeError("A time window needs both a start and an end")
        if self.window_from is not None and self.window_until <= self.window_from:
            raise KeypadCodeError("The end of the time window must be after its start")
        if self.weekdays is not None and not self.weekdays:
            raise KeypadCodeError("At least one weekday is needed")
        for value in (self.valid_from, self.valid_until):
            if value is not None and value.tzinfo is None:
                raise KeypadCodeError("Validity dates must be timezone-aware")
        return self

    @classmethod
    def from_code(cls, entry: KeypadCode) -> CodeSettings:
        """Settings of an existing code, as read from the lock."""
        v = entry.validity
        all_days = len(v.weekdays) in (0, 7)
        midnight = time(0, 0)
        has_window = any(t not in (None, midnight) for t in (v.from_time, v.until_time))
        return cls(
            name=entry.name,
            code=entry.code,
            enabled=entry.enabled,
            valid_from=v.allowed_from if v.time_limited else None,
            valid_until=v.allowed_until if v.time_limited else None,
            weekdays=None if (all_days or not v.time_limited) else list(v.weekdays),
            window_from=v.from_time if (has_window and v.time_limited) else None,
            window_until=v.until_time if (has_window and v.time_limited) else None,
        )

    def _validity_payload(self) -> dict[str, Any]:
        days = self.weekdays if self.weekdays is not None else list(WEEKDAYS)
        return {
            "time_limited": int(self.time_limited),
            "allowed_from_date": _to_lock_date(self.valid_from),
            "allowed_until_date": _to_lock_date(self.valid_until),
            "allowed_weekdays": {d: int(d in days) for d in WEEKDAYS},
            "allowed_from_time": (
                {"hour": self.window_from.hour, "minute": self.window_from.minute} if self.window_from else NO_TIME
            ),
            "allowed_until_time": (
                {"hour": self.window_until.hour, "minute": self.window_until.minute} if self.window_until else NO_TIME
            ),
        }

    def add_payload(self) -> dict[str, Any]:
        """Payload of 0x0041 Add Keypad Code (without nonce and PIN)."""
        return {"code": self.code, "name": self.name, **self._validity_payload()}

    def update_payload(self, code_id: int) -> dict[str, Any]:
        """Payload of 0x0046 Update Keypad Code (without nonce and PIN)."""
        return {
            "code_id": code_id,
            "code": self.code,
            "name": self.name,
            "enabled": int(self.enabled),
            **self._validity_payload(),
        }
