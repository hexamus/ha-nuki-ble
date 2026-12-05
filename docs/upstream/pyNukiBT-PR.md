# Proposed pull request to pyNukiBT

Patch: [`0001-Add-keypad-code-and-authorization-list-messages-keep.patch`](0001-Add-keypad-code-and-authorization-list-messages-keep.patch),
made against ronengr/pyNukiBT `master` (commit a33865d).

## How to open it

1. Fork https://github.com/ronengr/pyNukiBT on GitHub.
2. Apply the patch on a branch of the fork and push it:

   ```bash
   git clone https://github.com/<your-account>/pyNukiBT.git
   cd pyNukiBT
   git checkout -b keypad-codes-and-fixes
   git am /path/to/0001-Add-keypad-code-and-authorization-list-messages-keep.patch
   git push -u origin keypad-codes-and-fixes
   ```

3. Open the pull request with the title and text below.

## Title

Add keypad code and authorization list messages; keep the PIN out of logs

## Text

This adds the message structures needed to read and manage keypad codes and
to read authorizations, plus a few small fixes found while using pyNukiBT
with a Smart Lock Pro 5th gen (Ultra protocol, firmware 5.10.6) and a
Keypad 2.0.

**Messages**

- Request Keypad Codes (0x0043), Keypad Code Count (0x0044), Keypad Code
  (0x0045), Keypad Code ID (0x0042), Update Keypad Code (0x0046) and Remove
  Keypad Code (0x0047).
- Request Authorization Entries (0x0009) and Authorization Entry Count
  (0x0027).
- They are registered in `message_types`, so they are built and parsed like
  the existing ones. The security PIN uses `NukiSecurityPinDataType` (uint32
  on Ultra, uint16 elsewhere).
- Keypad code and authorization names are decoded with `PaddedStringSafe`, as
  log entries already are: the Keypad 2.0 leaves non UTF-8 bytes in the
  padding, which made the whole message fail to parse. `PaddedStringSafe` is
  moved above `NukiConst` because class level structs now use it.

Reading a list needs more than `expected_response` (the lock answers with a
count message, then one message per entry), so this PR does not add
high-level methods. For reference, the
[ha-nuki-ble](https://github.com/hexamus/ha-nuki-ble) project collects them in
its `_notification_handler` override; I am happy to port that here if you
want it in the library.

**Fixes**

- `_send_encrypted_command` logged the full payload at INFO level. For
  commands that need the security PIN (and for keypad codes), this wrote the
  PIN and the codes to the Home Assistant log. It now logs the command only,
  at DEBUG level.
- `pair()` read `self._const` before connecting, so it failed unless the
  caller had connected first. It now connects first.
- `nuki.py` imports `async_timeout`, which was not declared as a dependency
  (it only worked inside Home Assistant, which installs it).

All existing behaviour is otherwise unchanged. Tested on hardware (pairing,
keyturner states, config, log, keypad code list/add/update/remove,
authorization list) and against a simulated lock.
