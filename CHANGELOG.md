# Changelog

All notable changes to this project. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.6] - 2026-12-28

### Changed

- The six keypad code actions now require an administrator. Automations still
  work, but a script or dashboard button used by a user who is not an
  administrator is refused.
- `add_keypad_code` returns the code only when the integration generated it,
  and `update_keypad_code` no longer returns it: a code supplied by the caller
  is not sent back.

### Fixed

- Adding or changing a code with a code of your choice failed; only generated
  codes worked.

## [0.2.5] - 2026-12-23

### Changed

- Keypad code actions (list, add, update, enable, disable, delete) connect
  again after 5, 15 and 30 seconds when the Bluetooth connection fails,
  instead of failing at once. No new attempt starts after 2 minutes. Only the
  connection is tried again: an error once the action has started is raised
  as it is, so a change is never sent twice. The exchange lock is released
  while waiting, so a lock action asked for meanwhile is not held up.
- Lock actions and reads still make a single connection attempt.
- A connection cancelled half-way is now disconnected too.

## [0.2.4] - 2026-12-16

### Added

- "Last read" sensor: when the lock was last read.
- The signal strength sensor shows the best receiver, listen-only proxies
  included, and the best receiver that can connect in its
  `connectable_rssi` attribute.

### Changed

- Advertisements are taken from every Bluetooth receiver, listen-only proxies
  (such as Shelly devices) included: the entities stay available while any of
  them hears the lock, and the state change signal is caught by all of them.
  Connections still go through an adapter or a proxy that can connect.
- The last state read is saved and shown again after a restart, until the
  next read works, instead of every entity being unavailable.

## [0.2.3] - 2026-12-07

### Fixed

- After a failed read (for instance right after a restart), the lock is read
  again after 1, then 2, then every 5 minutes until it works, instead of at the
  next poll interval: the entities no longer stay unavailable for up to an hour.
- A keypad code action that reaches the lock while the last read failed now
  reads the state right away.

## [0.2.2] - 2026-12-07

### Added

- Keypad code guide, in English and French (`docs/keypad-codes.md`).
- Issue form for hardware test reports.
- Signal strength sensor (RSSI, disabled by default), read from Home Assistant's
  Bluetooth data without connecting to the lock.

## [0.2.1] - 2026-12-06

### Added

- Brand icon shipped in the integration (`brand/`), shown by Home Assistant
  2026.3 and later.

## [0.2.0] - 2026-12-06

First public release.

### Added

- Home Assistant integration `nuki_ble`: Bluetooth discovery, pairing with the
  security PIN (leading zeros kept), re-authentication, options (poll interval,
  linked lock entity), diagnostics with secrets masked.
- Keypad code actions: `add_keypad_code` (returns the ID and the code),
  `update_keypad_code`, `enable_keypad_code`, `disable_keypad_code`,
  `delete_keypad_code`, `list_keypad_codes` (without the codes). Only codes
  whose name starts with `HA-` can be changed or deleted; every change is read
  back from the lock.
- Event `nuki_ble_keypad_action` for each keypad use, wrong codes included.
- Sensors: lock state, door sensor, battery, last action, its trigger and
  author; binary sensors for the door and critical batteries. A lock entity,
  disabled by default.
- Reads on a timer, on the "state changed" bit of the lock's beacon, a few
  seconds after a linked lock entity changes (for example the same lock in
  Matter), and after actions. No permanent connection.
- `nuki_ble_lib` library and `nuki-ble` command line tool, built on pyNukiBT:
  keypad codes and authorizations, PINs and codes masked in logs, lock actions
  refused by default.
- English and French translations.

### Fixed during testing on a 5th generation lock

- A lock whose advertisement does not change was read only once (Home
  Assistant forwards only changed advertisements).
- After a dropped link, every command failed until a restart; each exchange
  now uses a fresh connection.
- A keypad code list cut short was accepted as complete.
- A re-authentication reloaded the entry twice, so two connections to the lock
  could run at the same time.
- Door sensor entities are unavailable when no door sensor is paired.

[Unreleased]: https://github.com/hexamus/ha-nuki-ble/compare/v0.2.6...HEAD
[0.2.6]: https://github.com/hexamus/ha-nuki-ble/compare/v0.2.5...v0.2.6
[0.2.5]: https://github.com/hexamus/ha-nuki-ble/compare/v0.2.4...v0.2.5
[0.2.4]: https://github.com/hexamus/ha-nuki-ble/compare/v0.2.3...v0.2.4
[0.2.3]: https://github.com/hexamus/ha-nuki-ble/compare/V0.2.2...v0.2.3
[0.2.2]: https://github.com/hexamus/ha-nuki-ble/compare/v0.2.1...V0.2.2
[0.2.1]: https://github.com/hexamus/ha-nuki-ble/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/hexamus/ha-nuki-ble/releases/tag/v0.2.0
