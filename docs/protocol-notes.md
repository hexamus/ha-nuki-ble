# Protocol notes

Notes gathered while porting, with their sources. "Checked on hardware" is
recorded per item once tested on a real lock.

## Smart Lock Ultra / 5th generation (incl. Smart Lock Pro 5th gen)

Source: I-Connect/NukiBleEsp32 (`NukiBle.cpp`), cross-checked with pyNukiBT.

- Same cryptography as generations 1–4: X25519 key exchange, HSalsa20 to
  derive the long term key, XSalsa20-Poly1305 (`crypto_secretbox`) with a
  24-byte nonce, CRC-16/CCITT-FALSE inside the plaintext.
- Pairing service `a92ee300-5501-11e4-916c-0800200c9a66`, characteristic
  `a92ee301-…` (generations 1–4: `a92ee100-…`/`a92ee101-…`).
- Pairing: request public key → send public key → challenge → authenticator
  (HMAC-SHA256 over both public keys and the challenge) → the lock answers with
  *Authorization Info* (0x004C) → **encrypted** *Authorization Data* (app id,
  32-byte name, 4-byte security PIN), sent with auth id `0x7FFFFFFF` on the
  pairing characteristic → encrypted *Authorization ID* (auth id + 16-byte
  uuid). No authorization-id confirmation step, no client type.
- Commands that carry the security PIN send it as **uint32** (6 digits) instead
  of uint16.
- Keypad message layouts are the same as on other locks: code uint32, name 20
  bytes, validity dates, weekday bits, time window.

## Checked on hardware (Smart Lock Pro 5th gen, firmware 5.10.6, Keypad 2.0)

- Ultra pairing with the 6-digit PIN works with pyNukiBT 0.0.20.
- Keyturner states, config, authorization list, keypad code list and activity
  log are read correctly.
- Undocumented trailing bytes: keyturner states +2, config +1, each
  authorization entry +5. Meaning unknown; ignored.
- The Keypad 2.0 authorization has type **5** (documented types: 0-3).
- The lock clock (`current_time`, log timestamps) is in **UTC**.
- Keypad codes without a weekday restriction are stored with all 7 days set.
- Keypad code ids start at 8192 (0x2000) on this lock.

## Keypad code changes

- 0x0041 Add Keypad Code has no "enabled" field: new codes are enabled.
  Answer: 0x0042 Keypad Code ID (then a status) per NukiBleEsp32; the library
  also accepts a bare status and finds the new id by reading the list.
- 0x0046 Update Keypad Code resends every field (including the code), so an
  update starts from the entry read from the lock.
- 0x0047 Remove Keypad Code: code id, nonce, PIN; answered by a status.
- Validity dates are in UTC; the daily time window and the weekdays are in
  the lock's local time (checked on hardware: dates sent as 07:00/18:00 UTC
  and a window sent as 08:00-09:00 are shown by the Nuki app as 08:00/19:00
  and 08:00-09:00 in winter, CET).
- Writes are sent once (the challenge nonce is single use) and confirmed by
  reading the list back.

## List requests (keypad codes, authorizations)

Source: NukiBleEsp32 `retrieveKeypadEntries`, `isExpectedResponse`.

Challenge → request (offset uint16, count uint16, nonce, PIN) → the lock sends
a count message (0x0044 / 0x0027), then one entry message per item (0x0045 /
0x000A), possibly followed by a status. `nuki_ble_lib` ends the list when the
announced number of entries has arrived or a status is received, and raises
`IncompleteListError` if the lock goes quiet before that.

## Advertisements

- iBeacon (manufacturer 76, type 0x02); bit 0 of the last byte (signal power)
  is set when the lock state changed and has not been read yet.
- In pairing mode, the pairing service UUID appears in the advertisement.

Checked on a 5th generation lock (firmware 5.10.6):

- iBeacon proximity UUID `a92ee200-5501-11e4-916c-0800200c9a66`; major and
  minor together are the Nuki ID.
- Service data for `a92ee300-5501-11e4-916c-0800200c9a66` (the Ultra pairing
  service) holding the Nuki ID is present **all the time**, not only in
  pairing mode. Pairing mode cannot be detected from the advertisement.
- The last byte of the iBeacon was `0xC9` (bit 0 set) for hours without any
  change on the lock; the meaning of bit 0 on this generation is not
  confirmed. The integration only uses its rising edge.
- Home Assistant forwards an advertisement to integrations only when its
  content changes. A lock whose advertisement stays the same is never polled
  by advertisements alone: the integration also polls on a timer.

## Activity log

- A keypad action is logged as `KEYPAD_ACTION` with the code ID (0 for a
  wrong code) and a completion status: `SUCCESS`, or `INVALID_CODE` for a
  wrong code (checked on hardware). The action is the one configured for the
  keypad (`UNLATCH` on the test lock).
- After a keypad action, the "last lock action trigger" of the keyturner
  state is `SYSTEM`, not a keypad-specific value.
- A wrong code does not change the lock state, so it is not seen by other
  integrations (Matter) and does not trigger a read: it shows up at the next
  read.

## pyNukiBT 0.0.20: issues found (to report / fix upstream)

Proposed fix: [upstream/pyNukiBT-PR.md](upstream/pyNukiBT-PR.md) (items 1, 2, 4, 5, 6).

1. `async_timeout` is imported but not declared as a dependency (works inside
   Home Assistant only because HA installs it).
2. `_send_encrypted_command` logs the whole payload at INFO level, which
   includes the security PIN and keypad codes. `nuki_ble_lib` masks them with a
   logging filter until this is fixed upstream.
3. `_send_command(response_retry=0)` is treated as "use the default" (3).
   Not a bug: `response_retry` counts attempts, so 1 means "send once".
4. `pair()` reads `self._const` before connecting, so it fails unless the
   caller connected first.
5. No support for the keypad and authorization list messages (0x0009, 0x0027,
   0x0042–0x0047); the single `expected_response` mechanism cannot collect a
   count message followed by entries.
6. Keypad and authorization names are decoded strictly; the Keypad 2.0 can leave
   non-UTF-8 bytes in the padding (already handled for log entries).
7. `connect()` returns early when the Bleak client says it is connected; after
   a dropped link the client can still say so, and every command then fails
   ("Not connected"). `nuki_ble_lib` users should use a new device object
   after a failure (the integration does).
8. `send_retry` defaults to 10 attempts per command, which keeps an action
   busy for minutes when the lock is out of reach. The integration uses 3.
9. A warning at import says that pyNukiBT wants construct 2.10.70 or above.
   Home Assistant pins construct 2.10.68; everything this project uses works
   with it (all tests run against 2.10.68).
