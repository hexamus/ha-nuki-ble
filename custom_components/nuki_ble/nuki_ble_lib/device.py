"""Nuki device with keypad / authorization reading, on top of pyNukiBT.

:class:`NukiBleDevice` extends :class:`pyNukiBT.NukiDevice` (MIT, (c) 2023
ronengr). The list requests follow the flow used by I-Connect/NukiBleEsp32
(MIT, (c) 2024 I-Connect): challenge, request with security PIN, then a count
message followed by one message per entry (and possibly a final status).

Safety:

- lock actions (lock, unlock, unlatch…) are refused unless the device is
  created with ``allow_lock_actions=True``. Nothing in this module calls them;
- keypad codes are changed or removed only if their name starts with
  ``HA-`` (:data:`nuki_ble_lib.keypad.MANAGED_PREFIX`), unless the caller
  passes ``allow_unmanaged=True``;
- write commands are sent once, never retried blindly: the result is checked
  by reading the list again.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from pyNukiBT import NukiConst, NukiDevice, NukiErrorException

from .const import extend_const
from .keypad import CodeSettings, KeypadCodeError, UnmanagedCodeError, generate_code, is_managed_name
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


class WriteNotConfirmedError(RuntimeError):
    """The lock accepted a change but reading it back does not show it."""


DEFAULT_COMMAND_TIMEOUT = 15.0
"""Seconds to wait for the answer to a write command."""


def validate_security_pin(pin: int | str, ultra: bool) -> int:
    """Check and convert a security PIN.

    Smart Lock Ultra / 5th generation: 6 digits (sent as uint32).
    Older locks and the Opener: 1 to 65535 (sent as uint16).
    The value is never included in the error message.
    """
    if isinstance(pin, int) and not isinstance(pin, bool):
        # Already converted: a 6-digit PIN may start with 0 (012345 -> 12345),
        # so check the range instead of the number of digits.
        if ultra:
            if not 0 <= pin <= 999_999:
                raise ValueError("The security PIN of this lock has 6 digits")
        elif not 0 <= pin <= 0xFFFF:
            raise ValueError("The security PIN of this lock has at most 4 digits")
        return pin
    text = str(pin).strip()
    # The value is never shown; its length helps to spot a typing mistake
    # (e.g. an AZERTY keyboard without Shift gives &é"'(- instead of digits).
    if not text.isdigit():
        raise ValueError(f"The security PIN must contain digits only (received {len(text)} characters, not all digits)")
    if ultra:
        if len(text) != 6:
            raise ValueError(f"The security PIN of this lock has 6 digits (received {len(text)})")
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
            # A status closes the list. It must hold every announced entry:
            # a message lost over the air must never pass for a shorter list.
            if self.total is not None and len(self.entries) < self.total:
                self.error = IncompleteListError(
                    f"List incomplete: received {len(self.entries)} of {self.total} entries"
                )
            elif self.total is None and self.entries:
                self.error = IncompleteListError("List incomplete: the count message was not received")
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


@dataclass
class _ResponseWaiter:
    """Waits for the final answer to one command (ignoring an ACCEPTED status)."""

    wanted: tuple[Any, ...]
    status_cmd: Any
    result: tuple[Any, Any] | None = None
    error: BaseException | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)

    def handles(self, command: Any) -> bool:
        return command in self.wanted

    def feed(self, command: Any, payload: Any) -> None:
        if command == self.status_cmd and str(payload["status"]) == "ACCEPTED":
            return
        if self.result is None:
            self.result = (command, payload)
        self.done.set()

    def fail(self, error: BaseException) -> None:
        self.error = error
        self.done.set()

    async def wait(self, timeout: float) -> tuple[Any, Any]:
        await asyncio.wait_for(self.done.wait(), timeout)
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


class NukiBleDevice(NukiDevice):
    """pyNukiBT device with keypad and authorization reading and a lock-action guard."""

    def __init__(self, *args: Any, allow_lock_actions: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._allow_lock_actions = allow_lock_actions
        self._collector: _ListCollector | _ResponseWaiter | None = None
        self.list_timeout = DEFAULT_LIST_TIMEOUT
        self.command_timeout = DEFAULT_COMMAND_TIMEOUT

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

    @contextlib.contextmanager
    def lock_actions_allowed(self) -> Iterator[None]:
        """Allow lock actions for the duration of the block only.

        Meant for a caller that has its own, explicit authorization for one
        action (e.g. a lock entity the user enabled), so that the device
        object stays protected the rest of the time.
        """
        previous = self._allow_lock_actions
        self._allow_lock_actions = True
        try:
            yield
        finally:
            self._allow_lock_actions = previous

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

    # ----------------------------------------------------------- keypad writes

    async def _command_with_pin(
        self, command: str, payload: dict[str, Any], security_pin: int, wanted: tuple[str, ...]
    ) -> tuple[Any, Any]:
        """Challenge, then send ``command`` once and wait for its answer.

        The command is not retried: the challenge nonce is single-use, so a
        resend could only fail, and the caller checks the outcome by reading.
        """
        commands = self._const.NukiCommand
        async with self._operation_lock:
            nonce = await self._challenge()
            waiter = _ResponseWaiter(
                wanted=tuple(getattr(commands, name) for name in wanted),
                status_cmd=commands.STATUS,
            )
            self._collector = waiter
            try:
                await self._send_encrypted_command(
                    getattr(commands, command),
                    {**payload, "nonce": nonce, "security_pin": security_pin},
                )
                return await waiter.wait(self.command_timeout)
            finally:
                self._collector = None

    async def _keypad_codes_by_id(self, security_pin: int) -> dict[int, KeypadCode]:
        return {code.code_id: code for code in await self.request_keypad_codes(security_pin)}

    async def add_keypad_code(
        self,
        security_pin: int,
        name: str,
        code: int | None = None,
        *,
        valid_from: Any = None,
        valid_until: Any = None,
        weekdays: list[str] | None = None,
        window_from: Any = None,
        window_until: Any = None,
        allow_unmanaged: bool = False,
    ) -> KeypadCode:
        """Add a keypad code (0x0041) and return it as stored by the lock.

        A random valid code is generated when ``code`` is None. New codes are
        enabled (the command has no "enabled" field).
        """
        await self.connect()
        security_pin = validate_security_pin(security_pin, ultra=self.is_ultra)
        existing = await self._keypad_codes_by_id(security_pin)
        if code is None:
            code = generate_code(c.code for c in existing.values())
        settings = CodeSettings(
            name=name.strip(),
            code=code,
            valid_from=valid_from,
            valid_until=valid_until,
            weekdays=weekdays,
            window_from=window_from,
            window_until=window_until,
        ).validate(managed=not allow_unmanaged)
        if any(c.code == settings.code for c in existing.values()):
            raise KeypadCodeError("This code is already used by another keypad code")
        if any(c.name == settings.name for c in existing.values()):
            raise KeypadCodeError(f"A keypad code named {settings.name!r} already exists")

        command, payload = await self._command_with_pin(
            "ADD_KEYPAD_CODE", settings.add_payload(), security_pin, ("KEYPAD_CODE_ID", "STATUS")
        )
        code_id = payload["code_id"] if command == self._const.NukiCommand.KEYPAD_CODE_ID else None

        after = await self._keypad_codes_by_id(security_pin)
        if code_id is None:
            new_ids = [i for i in after if i not in existing and after[i].name == settings.name]
            code_id = new_ids[0] if len(new_ids) == 1 else None
        if code_id is None or code_id not in after:
            raise WriteNotConfirmedError("The new keypad code is not in the list read back from the lock")
        return after[code_id]

    async def update_keypad_code(
        self,
        security_pin: int,
        code_id: int,
        *,
        allow_unmanaged: bool = False,
        **changes: Any,
    ) -> KeypadCode:
        """Change a keypad code (0x0046). Fields not given keep their value.

        ``changes`` may hold: name, code, enabled, valid_from, valid_until,
        weekdays, window_from, window_until (None clears a restriction).
        """
        allowed = {"name", "code", "enabled", "valid_from", "valid_until", "weekdays", "window_from", "window_until"}
        unknown = set(changes) - allowed
        if unknown:
            raise TypeError(f"Unknown fields: {', '.join(sorted(unknown))}")
        await self.connect()
        security_pin = validate_security_pin(security_pin, ultra=self.is_ultra)
        existing = await self._keypad_codes_by_id(security_pin)
        current = existing.get(code_id)
        if current is None:
            raise KeypadCodeError(f"No keypad code with id {code_id}")
        if not allow_unmanaged and not is_managed_name(current.name):
            raise UnmanagedCodeError(f"Keypad code {code_id} was not created by this integration")

        base = CodeSettings.from_code(current)
        merged = {**base.__dict__, **changes}
        settings = CodeSettings(**merged).validate(managed=not allow_unmanaged)
        if "code" in changes and any(c.code == settings.code and i != code_id for i, c in existing.items()):
            raise KeypadCodeError("This code is already used by another keypad code")

        await self._command_with_pin("UPDATE_KEYPAD_CODE", settings.update_payload(code_id), security_pin, ("STATUS",))
        after = await self._keypad_codes_by_id(security_pin)
        updated = after.get(code_id)
        if updated is None or updated.name != settings.name or updated.enabled != settings.enabled:
            raise WriteNotConfirmedError("The change is not visible in the list read back from the lock")
        return updated

    async def set_keypad_code_enabled(
        self, security_pin: int, code_id: int, enabled: bool, *, allow_unmanaged: bool = False
    ) -> KeypadCode:
        return await self.update_keypad_code(security_pin, code_id, enabled=enabled, allow_unmanaged=allow_unmanaged)

    async def delete_keypad_code(self, security_pin: int, code_id: int, *, allow_unmanaged: bool = False) -> None:
        """Remove a keypad code (0x0047)."""
        await self.connect()
        security_pin = validate_security_pin(security_pin, ultra=self.is_ultra)
        existing = await self._keypad_codes_by_id(security_pin)
        current = existing.get(code_id)
        if current is None:
            raise KeypadCodeError(f"No keypad code with id {code_id}")
        if not allow_unmanaged and not is_managed_name(current.name):
            raise UnmanagedCodeError(f"Keypad code {code_id} was not created by this integration")
        await self._command_with_pin("REMOVE_KEYPAD_CODE", {"code_id": code_id}, security_pin, ("STATUS",))
        after = await self._keypad_codes_by_id(security_pin)
        if code_id in after:
            raise WriteNotConfirmedError("The keypad code is still in the list read back from the lock")

    async def read_status(self) -> LockStatus:
        """Read the keyturner states (and the config when it changed). Read only."""
        await self.connect()
        await self.update_state()
        return LockStatus.from_state(self.last_state)


def keypad_names(codes: Iterable[KeypadCode]) -> dict[int, str]:
    """Map keypad code ids to names (used to label keypad log entries)."""
    return {code.code_id: code.name for code in codes}
