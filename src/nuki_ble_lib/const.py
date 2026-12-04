"""Message structures that pyNukiBT does not define yet.

pyNukiBT (MIT, (c) 2023 ronengr) picks one of its constant objects
(``NukiLockConst``, ``NukiUltraConst``, ``NukiOpenerConst``) when it connects.
:func:`extend_const` derives a subclass of the chosen one whose
``message_types`` also knows the keypad and authorization list messages, so
that incoming messages of these types are parsed and outgoing ones can be
built.

The layouts follow the Nuki Smart Lock Bluetooth API and the packed structs of
I-Connect/NukiBleEsp32 (MIT, (c) 2024 I-Connect).

These additions are meant to be proposed upstream to pyNukiBT.
"""

from __future__ import annotations

import functools

from construct import Bytes, Int8ul, Int16ul, Int32ul, Struct
from pyNukiBT.const import NukiConst, PaddedStringSafe

_EXTENDED_CLASSES: dict[type, type] = {}

# Same layout as pyNukiBT's KeypadCodeEntry, but the name is decoded leniently:
# the Keypad 2.0 leaves non-UTF-8 bytes in the padding of name fields (pyNukiBT
# already does this for log entries), and one bad name must not make the whole
# list unreadable.
KeypadCodeEntry = Struct(
    "code_id" / Int16ul,
    "code" / Int32ul,
    "name" / PaddedStringSafe(20, "utf8", "ignore"),
    "enabled" / Int8ul,
    "date_created" / NukiConst.NukiDateTime,
    "date_last_active" / NukiConst.NukiDateTime,
    "lock_count" / Int16ul,
    "time_limited" / Int8ul,
    "allowed_from_date" / NukiConst.NukiDateTime,
    "allowed_until_date" / NukiConst.NukiDateTime,
    "allowed_weekdays" / NukiConst.NukiWeekdaysBits,
    "allowed_from_time" / NukiConst.NukiTime,
    "allowed_until_time" / NukiConst.NukiTime,
)

AuthorizationEntry = Struct(
    "auth_id" / Bytes(4),
    "id_type" / NukiConst.NukiClientType,
    "name" / PaddedStringSafe(32, "utf8", "ignore"),
    "enabled" / Int8ul,
    "remote_allowed" / Int8ul,
    "date_created" / NukiConst.NukiDateTime,
    "date_last_active" / NukiConst.NukiDateTime,
    "lock_count" / Int16ul,
    "time_limited" / Int8ul,
    "allowed_from_date" / NukiConst.NukiDateTime,
    "allowed_until_date" / NukiConst.NukiDateTime,
    "allowed_weekdays" / NukiConst.NukiWeekdaysBits,
    "allowed_from_time" / NukiConst.NukiTime,
    "allowed_until_time" / NukiConst.NukiTime,
)


def _extended_class(base_cls: type) -> type:
    """Return (and cache) a subclass of ``base_cls`` with the extra messages."""
    if getattr(base_cls, "_nuki_ble_extended", False):
        return base_cls
    if base_cls in _EXTENDED_CLASSES:
        return _EXTENDED_CLASSES[base_cls]

    class Extended(base_cls):  # type: ignore[valid-type, misc]
        _nuki_ble_extended = True

        # 0x0044 Keypad Code Count / 0x0042 Keypad Code ID / 0x0027 Authorization Entry Count
        KeypadCodeCount = Struct("count" / Int16ul)
        KeypadCodeId = Struct("code_id" / Int16ul)
        AuthorizationEntryCount = Struct("count" / Int16ul)

        @functools.cached_property
        def RequestKeypadCodes(self):  # noqa: N802 - pyNukiBT naming style
            """0x0043 Request Keypad Codes."""
            return Struct(
                "offset" / Int16ul,
                "count" / Int16ul,
                "nonce" / Bytes(32),
                "security_pin" / self.NukiSecurityPinDataType,
            )

        @functools.cached_property
        def RequestAuthorizationEntries(self):  # noqa: N802
            """0x0009 Request Authorization Entries."""
            return Struct(
                "offset" / Int16ul,
                "count" / Int16ul,
                "nonce" / Bytes(32),
                "security_pin" / self.NukiSecurityPinDataType,
            )

        @functools.cached_property
        def RemoveKeypadCode(self):  # noqa: N802
            """0x0047 Remove Keypad Code."""
            return Struct(
                "code_id" / Int16ul,
                "nonce" / Bytes(32),
                "security_pin" / self.NukiSecurityPinDataType,
            )

        @functools.cached_property
        def message_types(self):
            types = dict(super().message_types)
            types.update(
                {
                    self.NukiCommand.REQUEST_KEYPAD_CODES: self.RequestKeypadCodes,
                    self.NukiCommand.KEYPAD_CODE_COUNT: self.KeypadCodeCount,
                    self.NukiCommand.KEYPAD_CODE: KeypadCodeEntry,
                    self.NukiCommand.KEYPAD_CODE_ID: self.KeypadCodeId,
                    self.NukiCommand.UPDATE_KEYPAD_CODE: self.UpdatedKeypadCode,
                    self.NukiCommand.REMOVE_KEYPAD_CODE: self.RemoveKeypadCode,
                    self.NukiCommand.REQUEST_AUTHORIZATION_ENTRIES: self.RequestAuthorizationEntries,
                    self.NukiCommand.AUTHORIZATION_ENTRY_COUNT: self.AuthorizationEntryCount,
                    self.NukiCommand.AUTHORIZATION_ENTRY: AuthorizationEntry,
                }
            )
            return types

    Extended.__name__ = f"Extended{base_cls.__name__}"
    Extended.__qualname__ = Extended.__name__
    _EXTENDED_CLASSES[base_cls] = Extended
    return Extended


def extend_const(const_obj):
    """Return a constants object like ``const_obj`` that knows the extra messages."""
    if const_obj is None or getattr(const_obj, "_nuki_ble_extended", False):
        return const_obj
    return _extended_class(type(const_obj))()
