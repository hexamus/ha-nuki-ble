"""Command line tool ``nuki-ble``: pair with a Nuki lock and read it.

Read only, apart from ``pair`` (which adds one authorization to the lock) and
the ``keypad-add/update/enable/disable/delete`` commands, which only touch
keypad codes whose name starts with "HA-". There is no command that locks,
unlocks or opens the door.

The security PIN is read from the ``NUKI_BLE_PIN`` environment variable or
asked interactively; it is never accepted as a command line argument (it would
end up in the shell history and the process list).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import json
import logging
import os
import sys
from collections.abc import AsyncIterator
from datetime import datetime, time
from pathlib import Path
from typing import Any

from bleak import BleakError
from pyNukiBT import NukiErrorException

from . import __version__
from .credentials import DEFAULT_CLIENT_NAME, Credentials
from .device import WriteNotConfirmedError
from .keypad import MANAGED_PREFIX, UnmanagedCodeError, parse_weekdays
from .redact import install_log_redaction

PIN_ENV = "NUKI_BLE_PIN"


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def _table(rows: list[dict[str, Any]], columns: list[str]) -> str:
    if not rows:
        return "(none)"
    widths = {c: max(len(c), *(len(str(r.get(c, "") if r.get(c) is not None else "")) for r in rows)) for c in columns}
    lines = ["  ".join(c.ljust(widths[c]) for c in columns)]
    lines.append("  ".join("-" * widths[c] for c in columns))
    for row in rows:
        lines.append("  ".join(str(row.get(c) if row.get(c) is not None else "").ljust(widths[c]) for c in columns))
    return "\n".join(lines)


def _read_pin(optional: bool = False) -> str:
    pin = os.environ.get(PIN_ENV)
    if pin:
        return pin
    if not sys.stdin.isatty():
        if optional:
            return ""
        raise SystemExit(f"Security PIN required: set {PIN_ENV} or run interactively")
    prompt = "Security PIN of the lock" + (" (empty for generations 1-4): " if optional else ": ")
    return getpass.getpass(prompt)


def _pin_for(creds: Credentials) -> int:
    """Read the PIN and check its format before connecting to the lock."""
    from .device import validate_security_pin

    ultra = creds.device_type in (None, "SMARTLOCK_ULTRA")
    if creds.device_type is None:
        # Unknown type (old credentials file): only check that it is digits.
        text = _read_pin().strip()
        if not text.isdigit():
            raise ValueError(f"The security PIN must contain digits only (received {len(text)} characters)")
        return int(text)
    return validate_security_pin(_read_pin(), ultra=ultra)


def _credentials_path(args: argparse.Namespace) -> Path:
    if args.credentials:
        return Path(args.credentials).expanduser()
    if args.address:
        return Credentials.default_path(args.address)
    raise SystemExit("Give --address or --credentials")


def _load(args: argparse.Namespace) -> Credentials:
    path = _credentials_path(args)
    if not path.exists():
        raise SystemExit(f"No credentials at {path}: run 'nuki-ble pair' first")
    creds = Credentials.load(path)
    if not creds.paired:
        raise SystemExit(f"{path} holds no completed pairing")
    return creds


def _session(address: str, args: argparse.Namespace):
    """Scan until the lock is seen, and keep scanning while talking to it."""
    from . import scanner

    return scanner.ble_device_session(address, timeout=args.timeout)


CONNECT_ATTEMPTS = 2


@contextlib.asynccontextmanager
async def _connected(creds: Credentials, args: argparse.Namespace) -> AsyncIterator[Any]:
    """Connected device for ``creds``; disconnected on exit.

    If connecting fails (BlueZ sometimes reports "device disappeared"), wait
    for the lock to advertise again and retry once. Only the connection is
    retried: nothing has been sent to the lock at that point.
    """
    for attempt in range(1, CONNECT_ATTEMPTS + 1):
        async with _session(creds.address, args) as ble_device:
            device = creds.device(ble_device=ble_device)
            try:
                await device.connect()
            except BleakError as exc:
                await device.disconnect()
                if attempt == CONNECT_ATTEMPTS:
                    raise
                print(f"Connection failed ({exc.__class__.__name__}), retrying…", file=sys.stderr)
                continue
            try:
                yield device
            finally:
                await device.disconnect()
            return


# ------------------------------------------------------------------ commands


async def cmd_scan(args: argparse.Namespace) -> int:
    from .scanner import discover

    print(f"Scanning for {args.timeout:.0f} s…", file=sys.stderr)
    found = await discover(args.timeout)
    rows = [a.__dict__ for a in found]
    if args.json:
        _print_json(rows)
    else:
        print(_table(rows, ["address", "name", "rssi", "pairing_mode", "kind", "state_changed"]))
    return 0


async def cmd_pair(args: argparse.Namespace) -> int:
    if not args.address:
        raise SystemExit("--address is required to pair")
    path = _credentials_path(args)
    if path.exists() and not args.force:
        raise SystemExit(f"{path} already exists (use --force to pair again)")
    print(
        "Pairing adds ONE new authorization named "
        f"'{args.name}' to the lock. Nothing else is changed.\n"
        "Put the lock in pairing mode first (press its button until the LED ring stays lit;\n"
        "on 5th generation locks 'Bluetooth pairing' must be enabled in the Nuki app).",
        file=sys.stderr,
    )
    if not args.yes:
        answer = input("Continue? [y/N] ").strip().lower()
        if answer not in ("y", "yes", "o", "oui"):
            print("Cancelled.", file=sys.stderr)
            return 1
    creds = Credentials.new(args.address, args.name)
    # Ask for the PIN before connecting: the pairing mode only lasts a few minutes.
    pin = _read_pin(optional=True) or None
    print("Waiting for the lock…", file=sys.stderr)
    async with _connected(creds, args) as device:
        if device.is_ultra and pin is None:
            raise ValueError("This lock (5th generation / Ultra) needs its 6-digit security PIN to pair")
        result = await device.pair(security_pin=pin)
    creds.update_from_pairing(result, device)
    saved = creds.save(path)
    print(f"Paired. Credentials saved to {saved} (mode 0600, keep this file private).")
    return 0


async def cmd_state(args: argparse.Namespace) -> int:
    creds = _load(args)
    async with _connected(creds, args) as device:
        status = await device.read_status()
        config = device.config or {}
    data = status.as_dict()
    if config:
        firmware = config.get("firmware_version")
        data["config"] = {
            "name": config.get("name"),
            "firmware": ".".join(str(x) for x in firmware) if firmware else None,
            "has_keypad": bool(config.get("has_keypad")),
            "has_keypad_v2": bool(config.get("has_keypad_v2")) if config.get("has_keypad_v2") is not None else None,
            "matter_status": str(config.get("matter_status")) if config.get("matter_status") is not None else None,
            "device_type": str(config.get("device_type")) if config.get("device_type") is not None else None,
        }
    if args.json:
        _print_json(data)
    else:
        for key, value in data.items():
            if isinstance(value, dict):
                for sub_key, sub_value in value.items():
                    print(f"{key}.{sub_key}: {sub_value}")
            else:
                print(f"{key}: {value}")
    return 0


async def cmd_auth_list(args: argparse.Namespace) -> int:
    creds = _load(args)
    pin = _pin_for(creds)
    async with _connected(creds, args) as device:
        entries = await device.request_authorizations(pin)
    rows = [e.as_dict() for e in entries]
    if args.json:
        _print_json(rows)
    else:
        print(_table(rows, ["auth_id", "type", "name", "enabled", "remote_allowed", "time_limited", "last_active"]))
    return 0


async def cmd_keypad_list(args: argparse.Namespace) -> int:
    creds = _load(args)
    pin = _pin_for(creds)
    async with _connected(creds, args) as device:
        codes = await device.request_keypad_codes(pin)
    rows = [c.as_dict(include_code=args.show_codes) for c in codes]
    if args.json:
        _print_json(rows)
    else:
        columns = [
            "code_id",
            "name",
            "enabled",
            "time_limited",
            "allowed_from",
            "allowed_until",
            "weekdays",
            "from_time",
            "until_time",
            "created",
        ]
        if args.show_codes:
            columns.insert(2, "code")
        print(_table(rows, columns))
    return 0


async def cmd_log(args: argparse.Namespace) -> int:
    creds = _load(args)
    pin = _pin_for(creds)
    async with _connected(creds, args) as device:
        entries = await device.request_log(pin, count=args.count)
    rows = [e.as_dict() for e in entries]
    if args.json:
        _print_json(rows)
    else:
        for row in rows:
            extra = {k: v for k, v in row.items() if k not in ("index", "timestamp", "auth_id", "name", "type")}
            print(f"{row['index']:>6}  {row['timestamp']}  {row['type']:<14} {row['name']:<20} {extra}")
    return 0


# ------------------------------------------------------------ keypad writes


def _parse_datetime(text: str) -> datetime:
    """ISO date/time; without a timezone it is the local time of this machine."""
    value = datetime.fromisoformat(text)
    return value if value.tzinfo else value.astimezone()


def _parse_window(text: str) -> tuple[time, time]:
    try:
        start, end = text.split("-", 1)
        return time.fromisoformat(start.strip()), time.fromisoformat(end.strip())
    except ValueError as exc:
        raise ValueError("--window expects HH:MM-HH:MM") from exc


def _validity_changes(args: argparse.Namespace) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    if getattr(args, "no_dates", False):
        changes.update(valid_from=None, valid_until=None)
    if args.valid_from:
        changes["valid_from"] = _parse_datetime(args.valid_from)
    if args.valid_until:
        changes["valid_until"] = _parse_datetime(args.valid_until)
    if getattr(args, "all_days", False):
        changes["weekdays"] = None
    if args.weekdays:
        changes["weekdays"] = parse_weekdays(args.weekdays.split(","))
    if getattr(args, "no_window", False):
        changes.update(window_from=None, window_until=None)
    if args.window:
        changes["window_from"], changes["window_until"] = _parse_window(args.window)
    return changes


def _print_code(code: Any, args: argparse.Namespace, show_code: bool) -> None:
    data = code.as_dict(include_code=show_code)
    if args.json:
        _print_json(data)
    else:
        for key, value in data.items():
            print(f"{key}: {value}")


async def _keypad_write(args: argparse.Namespace, action) -> Any:
    creds = _load(args)
    pin = _pin_for(creds)
    async with _connected(creds, args) as device:
        return await action(device, pin)


async def cmd_keypad_add(args: argparse.Namespace) -> int:
    changes = _validity_changes(args)
    created = await _keypad_write(
        args,
        lambda device, pin: device.add_keypad_code(pin, args.name, args.code, **changes),
    )
    print("Keypad code added (new codes are enabled).", file=sys.stderr)
    # The code was just created by the user: show it once so it can be used.
    _print_code(created, args, show_code=True)
    return 0


async def cmd_keypad_update(args: argparse.Namespace) -> int:
    changes = _validity_changes(args)
    if args.name:
        changes["name"] = args.name
    if args.code:
        changes["code"] = args.code
    if not changes:
        raise ValueError("Nothing to change")
    updated = await _keypad_write(args, lambda device, pin: device.update_keypad_code(pin, args.id, **changes))
    _print_code(updated, args, show_code=bool(args.code))
    return 0


async def cmd_keypad_enable(args: argparse.Namespace) -> int:
    enabled = args.command == "keypad-enable"
    updated = await _keypad_write(args, lambda device, pin: device.set_keypad_code_enabled(pin, args.id, enabled))
    _print_code(updated, args, show_code=False)
    return 0


async def cmd_keypad_delete(args: argparse.Namespace) -> int:
    if not args.yes:
        answer = input(f"Delete keypad code {args.id}? [y/N] ").strip().lower()
        if answer not in ("y", "yes", "o", "oui"):
            print("Cancelled.", file=sys.stderr)
            return 1
    await _keypad_write(args, lambda device, pin: device.delete_keypad_code(pin, args.id))
    print(f"Keypad code {args.id} deleted.")
    return 0


async def cmd_info(args: argparse.Namespace) -> int:
    _print_json(Credentials.load(_credentials_path(args)).redacted())
    return 0


# ---------------------------------------------------------------------- main


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nuki-ble",
        description="Unofficial tool to pair with a Nuki lock over Bluetooth LE, read it and manage "
        f'the keypad codes whose name starts with "{MANAGED_PREFIX}". It has no lock/unlock/open command.',
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--debug", action="store_true", help="protocol logs (PINs and codes are masked)")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--address", help="Bluetooth address of the lock (AA:BB:CC:DD:EE:FF)")
    common.add_argument("--credentials", help="credentials file (default: ~/.config/nuki-ble/<address>.json)")
    common.add_argument("--timeout", type=float, default=20.0, help="seconds to wait for the lock to advertise")
    common.add_argument("--json", action="store_true", help="JSON output")

    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="list Nuki devices nearby", parents=[common])
    scan.set_defaults(func=cmd_scan, timeout=10.0)

    pair = sub.add_parser("pair", help="pair with a lock in pairing mode (adds one authorization)", parents=[common])
    pair.add_argument("--name", default=DEFAULT_CLIENT_NAME, help="name of the new authorization (max 32 bytes)")
    pair.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    pair.add_argument("--force", action="store_true", help="overwrite existing credentials")
    pair.set_defaults(func=cmd_pair)

    sub.add_parser("info", help="show the stored credentials (without secrets)", parents=[common]).set_defaults(
        func=cmd_info
    )
    sub.add_parser("state", help="lock state, battery, door sensor, config", parents=[common]).set_defaults(
        func=cmd_state
    )
    sub.add_parser("auth-list", help="list authorizations (needs the PIN)", parents=[common]).set_defaults(
        func=cmd_auth_list
    )

    keypad = sub.add_parser("keypad-list", help="list keypad codes (needs the PIN)", parents=[common])
    keypad.add_argument("--show-codes", action="store_true", help="also print the codes themselves")
    keypad.set_defaults(func=cmd_keypad_list)

    log = sub.add_parser("log", help="recent activity log entries (needs the PIN)", parents=[common])
    log.add_argument("--count", type=int, default=20)
    log.set_defaults(func=cmd_log)

    managed = f'only codes whose name starts with "{MANAGED_PREFIX}"'
    validity = argparse.ArgumentParser(add_help=False)
    validity.add_argument("--from", dest="valid_from", help="valid from (ISO, e.g. 2026-12-24T08:00; local time)")
    validity.add_argument("--until", dest="valid_until", help="valid until (ISO; local time)")
    validity.add_argument("--weekdays", help="allowed days, e.g. mon,tue,sat")
    validity.add_argument("--window", help="daily time window HH:MM-HH:MM (sent as is, lock clock)")

    add = sub.add_parser("keypad-add", help=f"add a keypad code ({managed})", parents=[common, validity])
    add.add_argument("--name", required=True, help=f'name, must start with "{MANAGED_PREFIX}" (max 20 bytes)')
    add.add_argument("--code", help="6 digits 1-9, not starting with 12 (default: random)")
    add.set_defaults(func=cmd_keypad_add)

    update = sub.add_parser("keypad-update", help=f"change a keypad code ({managed})", parents=[common, validity])
    update.add_argument("--id", type=int, required=True, help="code id (see keypad-list)")
    update.add_argument("--name")
    update.add_argument("--code", help="new code")
    update.add_argument("--no-dates", action="store_true", help="remove the date limits")
    update.add_argument("--all-days", action="store_true", help="remove the weekday limit")
    update.add_argument("--no-window", action="store_true", help="remove the time window")
    update.set_defaults(func=cmd_keypad_update)

    for name, verb in (("keypad-enable", "enable"), ("keypad-disable", "disable")):
        toggle = sub.add_parser(name, help=f"{verb} a keypad code ({managed})", parents=[common])
        toggle.add_argument("--id", type=int, required=True)
        toggle.set_defaults(func=cmd_keypad_enable)

    delete = sub.add_parser("keypad-delete", help=f"delete a keypad code ({managed})", parents=[common])
    delete.add_argument("--id", type=int, required=True)
    delete.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    delete.set_defaults(func=cmd_keypad_delete)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    install_log_redaction()
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if not args.debug:
        # pyNukiBT logs every command at INFO level.
        logging.getLogger("pyNukiBT").setLevel(logging.WARNING)
    try:
        return asyncio.run(args.func(args))
    except KeyboardInterrupt:
        return 130
    except NukiErrorException as exc:
        print(f"Error reported by the lock: {exc.error_code} (command {exc.command})", file=sys.stderr)
        return 3
    except (LookupError, ValueError, TimeoutError, BleakError, UnmanagedCodeError, WriteNotConfirmedError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
