# Nuki BLE for Home Assistant (unofficial)

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![Validate](https://github.com/hexamus/ha-nuki-ble/actions/workflows/validate.yml/badge.svg)](https://github.com/hexamus/ha-nuki-ble/actions/workflows/validate.yml)
[![Integration](https://github.com/hexamus/ha-nuki-ble/actions/workflows/integration.yml/badge.svg)](https://github.com/hexamus/ha-nuki-ble/actions/workflows/integration.yml)

[Version française](README.fr.md)

> This is an **unofficial** community project. It is not affiliated with,
> endorsed by or supported by Nuki Home Solutions GmbH. "Nuki" is their
> trademark.

A Home Assistant custom integration that talks to a Nuki smart lock
**directly over Bluetooth LE**, through Home Assistant's own Bluetooth: no Nuki
Web, no Bridge, no ESP32. Its focus is **Keypad code management** (including
temporary codes), next to the lock you may already have in Home Assistant
through Matter.

## Features

- **Keypad codes**: add (the response gives the ID, and the code when it was
  generated), update, enable, disable, delete and list them, with validity
  dates, weekdays and a daily time window.
- **Keypad event** `nuki_ble_keypad_action` for each keypad use, including
  wrong codes.
- **Sensors**: lock state, door sensor, battery, last action, its trigger and
  author (the name of the keypad code, of the phone, "Matter"…).
- **Battery friendly**: no permanent connection. The integration connects,
  reads and disconnects.
- **Safe by design**: only codes created by the integration (name starting
  with `HA-`) can be changed or deleted; codes and PINs never appear in logs,
  attributes or diagnostics; the lock entity is disabled by default.

## Supported devices

| Device | Status |
| --- | --- |
| Smart Lock Pro 5th generation (Ultra protocol), Keypad 2 | Tested |
| Smart Lock Ultra | Same protocol, expected to work (not tested) |
| Smart Lock 1st–4th generation | Supported by pyNukiBT, not tested here |
| Opener, Keypad without a lock | Not supported |

Requirements: Home Assistant 2025.10 or later, and a Bluetooth adapter or an
[ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html)
with active connections within reach of the lock. Listen-only receivers (for
instance the Bluetooth proxy of Shelly devices) keep the entities available and
catch the lock's state change signal, but cannot connect: reads and actions
always go through an adapter or a proxy that can connect.

Tested another lock, keypad or Bluetooth adapter? Please share the result in a
[hardware test report](https://github.com/hexamus/ha-nuki-ble/issues/new?template=hardware_report.yml).

## Installation

With [HACS](https://hacs.xyz/): HACS › ⋮ › Custom repositories, add
`https://github.com/hexamus/ha-nuki-ble` as an **Integration**, install
"Nuki BLE (unofficial)" and restart Home Assistant.

Manually: copy `custom_components/nuki_ble` into your
`config/custom_components` folder and restart Home Assistant.

## Setup

1. In the Nuki app, check that Bluetooth pairing is allowed and note the
   lock's security PIN (6 digits on a 5th generation lock).
2. Put the lock in pairing mode: press its button for about 5 seconds.
3. Home Assistant usually discovers the lock; otherwise add the "Nuki BLE
   (unofficial)" integration and pick the lock.
4. Enter the security PIN.

Pairing adds **one** authorization named "Home Assistant" to the lock and
changes nothing else. The pairing keys and the PIN are stored in the config
entry.

### Options

- **Poll interval** (default 60 minutes): time between two regular reads.
- **Linked lock entity**: if the lock is also in Home Assistant through
  another integration (for example Matter), pick that entity. When its state
  changes, the integration reads the lock a few seconds later, so the last
  action, its author and keypad events show up quickly.

The lock is also read when its Bluetooth advertisement reports a change, and
after each action. After a failed read, it is read again after 1, then 2,
then every 5 minutes until a read works.

## Entities

| Entity | Description |
| --- | --- |
| Lock state | locked, unlocked, unlatched, … |
| Door sensor, Door | State of the door sensor (unavailable when none is paired) |
| Battery | Battery level of the lock |
| Battery, Charging | Critical battery and charging state of the lock |
| Keypad battery, Door sensor battery | Critical battery of the accessories |
| Last action, Last action trigger, Last action by | From the lock's activity log |
| Last read | When the lock was last read. The entities show the state of that read, also after a restart, until the next one works |
| Signal strength | **Disabled by default.** Strength (dBm) of the lock's advertisements as Home Assistant hears them (best receiver, listen-only ones included), refreshed every minute without connecting. The *Signal (receivers that can connect)* attribute is the one that matters for connections: around -80 dBm or weaker, they often fail |
| Lock | **Disabled by default.** Lock, unlock and open over Bluetooth |

## Actions

Step-by-step guide with examples (temporary codes, guest code by
notification, nightly clean-up): [Managing keypad codes](docs/keypad-codes.md).

All actions take an optional `config_entry_id` (needed only with several
locks).

| Action | Description |
| --- | --- |
| `nuki_ble.add_keypad_code` | Adds a code. `HA-` is added to the name if missing. Without `code`, a random valid code is generated. Returns the ID, and the code only when it was generated. |
| `nuki_ble.update_keypad_code` | Changes the name, code, dates, weekdays or daily window of an `HA-` code |
| `nuki_ble.enable_keypad_code`, `nuki_ble.disable_keypad_code` | Enables or disables an `HA-` code |
| `nuki_ble.delete_keypad_code` | Deletes an `HA-` code |
| `nuki_ble.list_keypad_codes` | Returns all codes (without the codes themselves), each with `managed` |

Code rules (checked before anything is sent): 6 digits from 1 to 9 (no 0),
not starting with "12". Dates without a timezone use Home Assistant's
timezone; the daily window is the lock's local time. Every change is read
back from the lock to confirm it. When the Bluetooth connection fails, a code
action connects again after 5, 15 and 30 seconds before giving up; the change
itself is never sent twice. Lock, unlock and unlatch make a single attempt.

Example: a code for a delivery, valid one day.

```yaml
action: nuki_ble.add_keypad_code
data:
  name: Delivery
  valid_from: "2026-12-24 08:00:00"
  valid_until: "2026-12-24 19:00:00"
response_variable: new_code
```

`new_code` then holds `code_id` and `code`: send the code to the person who
needs it, for instance in a notification.

## Event

`nuki_ble_keypad_action` is fired for each keypad use found in the activity
log:

| Field | Description |
| --- | --- |
| `code_id`, `code_name` | The code used (empty for a wrong code) |
| `managed` | `true` if the code was created by the integration |
| `action` | The action configured on the keypad, for example `UNLATCH` |
| `result` | `SUCCESS`, `INVALID_CODE`, … |
| `timestamp`, `log_index` | When it happened, and its position in the log |
| `config_entry_id` | The lock |

Example: be told when a wrong code is typed.

```yaml
triggers:
  - trigger: event
    event_type: nuki_ble_keypad_action
    event_data:
      result: INVALID_CODE
actions:
  - action: notify.notify
    data:
      message: "Wrong code typed on the keypad"
```

A wrong code does not change the lock state, so it shows up at the next read
(at the latest after the poll interval).

## Security and privacy

- No unlock or unlatch except through the lock entity, which is disabled by
  default. The keypad code actions never move the lock.
- Codes not created by the integration are read only.
- The keypad code actions require an administrator. Automations still work; a
  script started by a user who is not an administrator is refused.
- A code is only returned by `add_keypad_code`, when the integration generated
  it. A code you supply is never sent back. Codes are never logged and never
  in entity attributes.
- Diagnostics mask the keys, the PIN, the address, the names and the Nuki ID.

## Troubleshooting

- **The lock is seen but every connection times out.** The lock accepts one
  Bluetooth connection at a time: close the Nuki app on nearby phones (or turn
  their Bluetooth off for a few minutes). If it still fails while the Nuki app
  connects fine, the Bluetooth adapter may be stuck: unplug and replug it (for
  an adapter passed through to a virtual machine, a restart of Home Assistant
  is not enough).
- **Weak signal.** Around -80 dBm, advertisements are received but connections
  often fail. Move the adapter closer or add an ESPHome Bluetooth proxy near
  the door. Check the *Signal (receivers that can connect)* attribute of the
  signal strength sensor: a Shelly or another listen-only proxy can show a good
  signal while the receivers that can connect barely hear the lock.
- **Home Assistant asks to re-authenticate the lock.** The security PIN was
  changed in the Nuki app; enter the new one in the re-authentication form.
- A warning about the `construct` version comes from pyNukiBT and is harmless.

Protocol details and findings: [docs/protocol-notes.md](docs/protocol-notes.md).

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
