# Nuki BLE for Home Assistant (unofficial)

> **Work in progress — preview, not released yet.**
> This is an **unofficial** community project. It is not affiliated with,
> endorsed by or supported by Nuki Home Solutions GmbH. "Nuki" is their trademark.

Goal: a Home Assistant custom integration that talks to Nuki smart locks
**directly over Bluetooth LE** (no Nuki Web, no Bridge, no ESP32), with a focus
on managing **Keypad codes** (including temporary codes), and support for the
**5th generation / Smart Lock Ultra** protocol.

## Home Assistant integration (preview)

Domain `nuki_ble`. It needs a Bluetooth adapter or an ESPHome Bluetooth proxy
(with active connections) within reach of the lock.

Installation for testing: in HACS, add this repository as a custom repository
(type "Integration"), install "Nuki BLE (unofficial)" and restart Home
Assistant. Or copy `custom_components/nuki_ble` into your `config/custom_components`.

Setup: in the Nuki app, allow Bluetooth pairing; put the lock in pairing mode
(press its button about 5 seconds) and add the integration (it is usually
discovered). Pairing adds one authorization named "Home Assistant" and asks
for the security PIN, which is needed for keypad codes and the activity log.

- **No permanent connection**: the integration connects when the lock
  advertises a state change, once per poll interval (60 minutes by default,
  in the options), and for actions; it always disconnects afterwards.
- **Entities**: lock state, door sensor, battery, last action, its trigger and
  author; critical battery of the lock, keypad and door sensor; door. A `lock`
  entity exists but is **disabled by default** (the lock is often already in
  Home Assistant through Matter).
- **Actions**: `nuki_ble.add_keypad_code` (response: ID and code),
  `update_keypad_code`, `enable_keypad_code`, `disable_keypad_code`,
  `delete_keypad_code`, `list_keypad_codes` (response, without the codes).
  Only codes whose name starts with `HA-` can be changed or deleted; the prefix
  is added to new codes. Dates without a timezone use Home Assistant's
  timezone; the daily time window is the lock's local time.
- **Event** `nuki_ble_keypad_action`: `code_id`, `code_name`, `managed`,
  `action`, `result`, `timestamp`, for each keypad use found in the activity
  log.
- PIN and keys are stored in the config entry and masked in diagnostics; codes
  are never logged.
- **Linked lock entity** (option): if the lock is also in Home Assistant through
  another integration (for example Matter), pick that entity in the options.
  When its state changes, the integration reads the lock a few seconds later,
  so the last action, its author and keypad events show up quickly.

### Troubleshooting

- **The lock is seen but every connection times out.** The lock accepts one
  Bluetooth connection at a time: close the Nuki app on nearby phones (or turn
  their Bluetooth off for a few minutes). If it still fails while the Nuki app
  connects fine, the Bluetooth adapter may be stuck: unplug and replug it (for
  an adapter passed through to a virtual machine, a restart of Home Assistant
  is not enough).
- **Weak signal.** Around -80 dBm, advertisements are received but connections
  often fail. Move the adapter closer or add an ESPHome Bluetooth proxy near
  the door.
- **Home Assistant asks to re-authenticate the lock.** The security PIN was
  changed in the Nuki app; enter the new one in the re-authentication form.
- A warning about the `construct` version comes from pyNukiBT and is harmless.

## Library and command line tool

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

The library lives in `custom_components/nuki_ble/nuki_ble_lib` (installed with
the integration by HACS); `pip install -e .` installs the same code as the
`nuki_ble_lib` package with the CLI.

```bash
pip install -e ".[test]"
```

```bash
pytest
```

Home Assistant tests (Python 3.14):

```bash
pip install pytest-homeassistant-custom-component
```

```bash
pip install $(python scripts/ha_test_requirements.py)
```

```bash
pytest tests_ha
```

The tests run against a simulated Smart Lock Ultra that speaks the real
protocol (key exchange, encryption, CRC), so no hardware is needed.

## Credits and license

MIT. See [NOTICE.md](NOTICE.md) for the projects this work builds on.
