"""Nuki device with keypad / authorization reading, on top of pyNukiBT.

:class:`NukiBleDevice` extends :class:`pyNukiBT.NukiDevice` (MIT, (c) 2023
ronengr). The list requests follow the flow used by I-Connect/NukiBleEsp32
(MIT, (c) 2024 I-Connect): challenge, request with security PIN, then a count
message followed by one message per entry (and possibly a final status).

Safety: lock actions (lock, unlock, unlatch…) are refused unless the device is
created with ``allow_lock_actions=True``. Nothing in this module calls them.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from pyNukiBT import NukiConst, NukiDevice, NukiErrorException

from .const import extend_const
from .models import AuthorizationEntry, KeypadCode, LockStatus, LogEntry
from .redact import install_log_redaction

_LOGGER = logging.getLogger(__name__)

install_log_redaction()

DEFAULT_LIST_TIMEOUT = 10.0
"""Seconds to wait for the next message of a list before giving up."""

MAX_KEYPAD_CODES = 200
MAX_AUTHORIZATIONS = 100


class LockActionsDisabledError(RuntimeError):
    """Raised when a lock action is requested on a device that forbids them."""


class IncompleteListError(TimeoutError):
    """Raised when a list request ends before all announced entries arrived."""


def validate_security_pin(pin: int | str, ultra: bool) -> int:
    """Check and convert a security PIN.

    Smart Lock Ultra / 5th generation: 6 digits (sent as uint32).
    Older locks and the Opener: 1 to 65535 (sent as uint16).
    The value is never included in the error message.
    """
    text = str(pin).strip()
    if not text.isdigit():
        raise ValueError("The security PIN must contain digits only")
    if ultra:
        if len(text) != 6:
            raise ValueError("The security PIN of this lock has 6 digits")
        return int(text)
    value = int(text)
    if not 0 <= value <= 0xFFFF:
        raise ValueError("The security PIN of this lock has at most 4 digits")
    return value


@dataclass
class _ListCollector:
    """Gathers the messages answering one list request."""

    count_cmd: Any
    entry_cmd: Any
    status_cmd: Any
    offset: int
    requested: int
    total: int | None = None
    entries: list[Any] = field(default_factory=list)
    finished: bool = False
    error: BaseException | None = None
    activity: asyncio.Event = field(default_factory=asyncio.Event)

    def handles(self, command: Any) -> bool:
        return command in (self.count_cmd, self.entry_cmd, self.status_cmd)

    def feed(self, command: Any, payload: Any) -> None:
        if command == self.count_cmd:
            available = max(int(payload["count"]) - self.offset, 0)
            self.total = min(available, self.requested)
        elif command == self.entry_cmd:
            self.entries.append(payload)
        elif command == self.status_cmd:
            # A status after the entries closes the list.
            self.finished = True
        if self.total is not None and len(self.entries) >= self.total:
            self.finished = True
        self.activity.set()

    def fail(self, error: BaseException) -> None:
        self.error = error
        self.activity.set()

    async def wait(self, inactivity_timeout: float) -> list[Any]:
        while True:
            if self.error is not None:
                raise self.error
            if self.finished:
                return self.entries
            self.activity.clear()
            try:
                await asyncio.wait_for(self.activity.wait(), inactivity_timeout)
            except TimeoutError as exc:
                raise IncompleteListError(
                    f"List incomplete: received {len(self.entries)} of "
                    f"{self.total if self.total is not None else 'unknown'} entries"
                ) from exc


class NukiBleDevice(NukiDevice):
    """pyNukiBT device with keypad and authorization reading and a lock-action guard."""

    def __init__(self, *args: Any, allow_lock_actions: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._allow_lock_actions = allow_lock_actions
        self._collector: _ListCollector | None = None
        self.list_timeout = DEFAULT_LIST_TIMEOUT

    # ------------------------------------------------------------------ basics

    @property
    def is_ultra(self) -> bool:
        return self._device_type == NukiConst.NukiDeviceType.SMARTLOCK_ULTRA

    @property
    def auth_id(self) -> bytes | None:
        return self._auth_id

    @property
    def nuki_public_key(self) -> bytes | None:
        return self._nuki_public_key

    async def connect(self) -> None:
        await super().connect()
        # pyNukiBT chooses its constants when it connects; swap in the extended set.
        self._const = extend_const(self._const)

    async def pair(self, security_pin: int | None = None) -> dict[str, bytes]:
        """Pair with a lock in pairing mode. Adds one authorization to the lock."""
        # pyNukiBT reads the constants before connecting: connect first so that
        # the device type (and the Ultra pairing service) is known.
        await self.connect()
        if self.is_ultra:
            if security_pin is None:
                raise ValueError("The security PIN is required to pair this lock")
            security_pin = validate_security_pin(security_pin, ultra=True)
        return await super().pair(security_pin=security_pin)

    # ---------------------------------------------------------- safety guard

    def _check_lock_actions_allowed(self) -> None:
        if not self._allow_lock_actions:
            raise LockActionsDisabledError("Lock actions are disabled for this device (allow_lock_actions=False)")

    async def lock(self) -> Any:
        self._check_lock_actions_allowed()
        return await super().lock()

    async def unlock(self) -> Any:
        self._check_lock_actions_allowed()
        return await super().unlock()

    async def unlatch(self) -> Any:
        self._check_lock_actions_allowed()
        return await super().unlatch()

    async def lock_action(self, action: Any, *args: Any, **kwargs: Any) -> Any:
        self._check_lock_actions_allowed()
        return await super().lock_action(action, *args, **kwargs)

    # ----------------------------------------------------------- notification

    async def _notification_handler(self, sender: Any, data: bytearray) -> None:
        collector = self._collector
        if collector is not None and self._const is not None and str(sender.uuid).lower() == self._const.BLE_CHAR:
            try:
                msg = self._parse_message(bytes(data), True)
            except Exception as exc:  # noqa: BLE001 - reported to the waiting caller
                collector.fail(exc)
                return
            if msg.command == self._const.NukiCommand.ERROR_REPORT:
                error = NukiErrorException(
                    error_code=msg.payload.error_code,
                    command=msg.payload.command_identifier,
                )
                self.last_action_status = error.error_code
                self.last_error_command = error.command
                collector.fail(error)
                return
            if collector.handles(msg.command):
                collector.feed(msg.command, msg.payload)
                return
        await super()._notification_handler(sender, data)

    # ------------------------------------------------------------------ lists

    async def _challenge(self) -> bytes:
        msg = await self._send_encrypted_command(
            self._const.NukiCommand.REQUEST_DATA,
            {"command": self._const.NukiCommand.CHALLENGE},
            expected_response=self._const.NukiCommand.CHALLENGE,
        )
        return msg["nonce"]

    async def _request_list(
        self,
        request_cmd: str,
        count_cmd: str,
        entry_cmd: str,
        security_pin: int,
        offset: int,
        count: int,
    ) -> list[Any]:
        await self.connect()
        security_pin = validate_security_pin(security_pin, ultra=self.is_ultra)
        commands = self._const.NukiCommand
        async with self._operation_lock:
            nonce = await self._challenge()
            collector = _ListCollector(
                count_cmd=getattr(commands, count_cmd),
                entry_cmd=getattr(commands, entry_cmd),
                status_cmd=commands.STATUS,
                offset=offset,
                requested=count,
            )
            self._collector = collector
            try:
                # No expected_response: the answer is gathered by the collector.
                await self._send_encrypted_command(
                    getattr(commands, request_cmd),
                    {
                        "offset": offset,
                        "count": count,
                        "nonce": nonce,
                        "security_pin": security_pin,
                    },
                )
                return await collector.wait(self.list_timeout)
            finally:
                self._collector = None

    async def request_keypad_codes(
        self, security_pin: int, offset: int = 0, count: int = MAX_KEYPAD_CODES
    ) -> list[KeypadCode]:
        """Read the keypad codes (0x0043). Read only."""
        entries = await self._request_list(
            "REQUEST_KEYPAD_CODES",
            "KEYPAD_CODE_COUNT",
            "KEYPAD_CODE",
            security_pin,
            offset,
            count,
        )
        return [KeypadCode.from_container(entry) for entry in entries]

    async def request_authorizations(
        self, security_pin: int, offset: int = 0, count: int = MAX_AUTHORIZATIONS
    ) -> list[AuthorizationEntry]:
        """Read the authorizations (phones, bridge, keypad, fob…) (0x0009). Read only."""
        entries = await self._request_list(
            "REQUEST_AUTHORIZATION_ENTRIES",
            "AUTHORIZATION_ENTRY_COUNT",
            "AUTHORIZATION_ENTRY",
            security_pin,
            offset,
            count,
        )
        return [AuthorizationEntry.from_container(entry) for entry in entries]

    async def request_log(self, security_pin: int, count: int = 20, start_index: int = 0) -> list[LogEntry]:
        """Read the most recent log entries, newest first. Read only."""
        await self.connect()
        security_pin = validate_security_pin(security_pin, ultra=self.is_ultra)
        entries = await self.request_log_entries(security_pin, sort_order=0x01, count=count, start_index=start_index)
        return [LogEntry.from_container(entry) for entry in entries]

    async def read_status(self) -> LockStatus:
        """Read the keyturner states (and the config when it changed). Read only."""
        await self.connect()
        await self.update_state()
        return LockStatus.from_state(self.last_state)


def keypad_names(codes: Iterable[KeypadCode]) -> dict[int, str]:
    """Map keypad code ids to names (used to label keypad log entries)."""
    return {code.code_id: code.name for code in codes}
