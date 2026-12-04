# Nuki BLE for Home Assistant (unofficial)

> **Work in progress — not usable in Home Assistant yet.**
> This is an **unofficial** community project. It is not affiliated with,
> endorsed by or supported by Nuki Home Solutions GmbH. "Nuki" is their trademark.

Goal: a Home Assistant custom integration that talks to Nuki smart locks
**directly over Bluetooth LE** (no Nuki Web, no Bridge, no ESP32), with a focus
on managing **Keypad codes** (including temporary codes), and support for the
**5th generation / Smart Lock Ultra** protocol.

## Current state: library and command line tool

`nuki_ble_lib` is a Python library built on
[pyNukiBT](https://github.com/ronengr/pyNukiBT). It adds reading of keypad
codes and authorizations, keeps PINs and codes out of logs, and refuses lock
actions by default. The `nuki-ble` command line tool uses it to test a lock
from any Linux machine with Bluetooth, outside Home Assistant.

Debian 12+/Ubuntu 23.04+ refuse `pip install` into the system Python
(PEP 668): use a virtual environment or pipx.

```bash
sudo apt install -y python3-venv git bluez
```

```bash
python3 -m venv ~/.venvs/nuki-ble
```

```bash
~/.venvs/nuki-ble/bin/pip install "git+https://github.com/hexamus/ha-nuki-ble"
```

```bash
~/.venvs/nuki-ble/bin/nuki-ble --help
```

Or with pipx:

```bash
pipx install "git+https://github.com/hexamus/ha-nuki-ble"
```

```bash
nuki-ble scan
```

```bash
nuki-ble pair --address AA:BB:CC:DD:EE:FF
```

```bash
nuki-ble state --address AA:BB:CC:DD:EE:FF
```

```bash
nuki-ble auth-list --address AA:BB:CC:DD:EE:FF
```

```bash
nuki-ble keypad-list --address AA:BB:CC:DD:EE:FF
```

```bash
nuki-ble log --address AA:BB:CC:DD:EE:FF --count 10
```

Keypad codes (only codes whose name starts with `HA-` can be added, changed
or deleted; others are refused before anything is sent):

```bash
nuki-ble keypad-add --address AA:BB:CC:DD:EE:FF --name HA-Delivery --from 2026-12-24T08:00 --until 2026-12-24T19:00
```

```bash
nuki-ble keypad-disable --address AA:BB:CC:DD:EE:FF --id 8200
```

```bash
nuki-ble keypad-update --address AA:BB:CC:DD:EE:FF --id 8200 --name HA-Delivery2 --weekdays mon,sat
```

```bash
nuki-ble keypad-delete --address AA:BB:CC:DD:EE:FF --id 8200
```

- Codes have 6 digits from 1 to 9 (no 0) and must not start with "12"; a
  random valid code is generated when `--code` is omitted.
- Dates without a timezone are the local time of the machine; the lock stores
  them in UTC and the tool converts.
- Every change is read back from the lock to confirm it.
- `pair` adds **one** authorization (type "app") to the lock and changes
  nothing else. 5th generation / Ultra locks need their 6-digit security PIN
  and "Bluetooth pairing" enabled in the Nuki app.
- The security PIN is read from the `NUKI_BLE_PIN` environment variable or
  asked interactively. It is never a command line argument and never stored.
- Credentials (client key pair, auth id) are stored in
  `~/.config/nuki-ble/<address>.json` with mode 0600. Keep that file private.
- There is **no command that locks, unlocks or opens the door**, and the
  library refuses lock actions unless explicitly allowed.
- `keypad-list` does not print the codes unless `--show-codes` is given.
- `--debug` prints protocol logs; PINs and codes are masked.

## Development

```bash
pip install -e ".[test]"
```

```bash
pytest
```

The tests run against a simulated Smart Lock Ultra that speaks the real
protocol (key exchange, encryption, CRC), so no hardware is needed.

## Credits and license

MIT. See [NOTICE.md](NOTICE.md) for the projects this work builds on.
