# Managing keypad codes

[Version française](keypad-codes.fr.md)

This guide shows how to list, add, change, disable and delete Keypad codes
with the integration, first by hand, then in scripts and automations.

## Before you start

- **Your existing codes are protected.** The integration only changes,
  disables or deletes codes whose name starts with `HA-`. The others (made
  in the Nuki app) are only listed; any attempt to change them is refused
  without even contacting the lock.
- **The `HA-` prefix is added for you** to the name of a new code when it is
  missing: `Delivery` becomes `HA-Delivery`. The full name is at most
  20 bytes, prefix included.
- **Code rules**, checked before anything is sent: 6 digits, 1 to 9 only
  (no 0), not starting with "12".
- **Administrators only.** A script started by a user who is not an
  administrator is refused; automations still work.
- **A generated code is shown once**, in the response of the action that
  creates it: write it down or send it straight away (see the examples
  below). A code you supply is not sent back. Codes never appear in logs,
  attributes or diagnostics.
- **Each action connects to the lock** over Bluetooth, then checks the
  result by reading the code list back. Allow a few seconds. Close the Nuki
  app on nearby phones if the lock does not answer: it accepts one
  connection at a time.
- **A failed connection is tried again** after 5, 15 and 30 seconds, so with
  a weak signal an action can take one to three minutes before it succeeds
  or gives up. Only the connection is tried again: once the lock has
  received the change, an error is reported as it is, and the change is
  never sent twice. List the codes before trying again by hand.
- With several locks, pick one in the `config_entry_id` field of each
  action. With a single lock, leave it out.

## Running an action by hand

1. Open **Developer tools**, **Actions** tab.
2. Pick the action, for example "Nuki BLE (unofficial): List keypad codes".
3. Fill in the form, or switch to **YAML mode** to paste the examples of
   this guide.
4. Click **Perform action**. The response (list, new code…) appears below
   the button.

## Listing the codes

```yaml
action: nuki_ble.list_keypad_codes
```

Response (excerpt):

```yaml
codes:
  - code_id: 8197
    name: HA-Delivery
    enabled: true
    managed: true
    time_limited: true
    allowed_from: "2026-12-24T07:00:00+00:00"
    allowed_until: "2026-12-24T18:00:00+00:00"
    weekdays: [...]
    from_time: null
    until_time: null
    created: "..."
    last_active: "..."
    lock_count: 0
```

- `code_id`: the code's ID. **This is what you give to change, enable,
  disable or delete a code.**
- `managed`: `true` if the integration created the code (name in `HA-`).
- Dates (`allowed_from`, `allowed_until`, `created`, `last_active`) are in
  UTC. In a template, `as_datetime()` turns them into dates you can compare
  with `now()`.
- The codes themselves are never returned by this action.
- `refresh: false` returns the last list read without connecting to the
  lock.

## Adding a code

### Permanent, random code

```yaml
action: nuki_ble.add_keypad_code
data:
  name: Family
```

The response holds the `code_id` and the 6-digit `code` picked by the
integration (it follows the rules and is not already in use).

### Chosen code

```yaml
action: nuki_ble.add_keypad_code
data:
  name: Cleaner
  code: "385729"
```

Quote the code. A code that breaks the rules is refused before anything is
sent.

### Temporary code (between two dates)

```yaml
action: nuki_ble.add_keypad_code
data:
  name: Delivery
  valid_from: "2026-12-24 08:00:00"
  valid_until: "2026-12-24 19:00:00"
```

Dates without a timezone are in Home Assistant's timezone. After
`valid_until` the lock refuses the code; it stays in the list until you
delete it (see the clean-up automation below).

### Recurring code (some days, some hours)

```yaml
action: nuki_ble.add_keypad_code
data:
  name: Cleaning
  weekdays: [tuesday, friday]
  window_from: "08:30:00"
  window_until: "12:00:00"
```

- `weekdays`: `monday` to `sunday`. Without it, every day.
- `window_from` and `window_until` go together: the daily time window, in
  the lock's local time.
- Dates, days and time window can be combined.

## Changing a code

Give the `code_id` and **only what changes**; the rest is kept.

```yaml
action: nuki_ble.update_keypad_code
data:
  code_id: 8197
  valid_until: "2026-12-31 23:59:00"
```

Changing the code itself (the response does not repeat it):

```yaml
action: nuki_ble.update_keypad_code
data:
  code_id: 8197
  code: "947318"
```

Removing a restriction:

| Field | Effect |
| --- | --- |
| `clear_dates: true` | Removes the start and end dates |
| `clear_weekdays: true` | Valid every day |
| `clear_window: true` | Valid at any time of day |

## Disabling or enabling a code

A disabled code stays in the lock but no longer opens it. Handy to cut
access for a while without losing its settings.

```yaml
action: nuki_ble.disable_keypad_code
data:
  code_id: 8197
```

```yaml
action: nuki_ble.enable_keypad_code
data:
  code_id: 8197
```

## Deleting a code

```yaml
action: nuki_ble.delete_keypad_code
data:
  code_id: 8197
```

Deleting is final. It only works for an `HA-` code.

## In scripts and automations

### Create a guest code and get it in a notification

A script to run from a dashboard button: it creates a code valid for
24 hours and sends it in a notification. Replace `notify.notify` with your
notification service.

```yaml
sequence:
  - action: nuki_ble.add_keypad_code
    data:
      name: Guest
      valid_from: "{{ now().strftime('%Y-%m-%d %H:%M:%S') }}"
      valid_until: "{{ (now() + timedelta(days=1)).strftime('%Y-%m-%d %H:%M:%S') }}"
    response_variable: new_code
  - action: notify.notify
    data:
      title: Guest code
      message: >-
        Code {{ new_code.code }} valid until tomorrow
        {{ (now() + timedelta(days=1)).strftime('%H:%M') }}.
```

The notification holds the code: send it to a trusted device only.

### Delete expired `HA-` codes every night

```yaml
triggers:
  - trigger: time
    at: "03:00:00"
actions:
  - action: nuki_ble.list_keypad_codes
    response_variable: listing
  - repeat:
      for_each: >-
        {% set ns = namespace(ids=[]) %}
        {% for c in listing.codes
           if c.managed and c.time_limited and c.allowed_until
              and as_datetime(c.allowed_until) < now() %}
          {% set ns.ids = ns.ids + [c.code_id] %}
        {% endfor %}
        {{ ns.ids }}
      sequence:
        - action: nuki_ble.delete_keypad_code
          data:
            code_id: "{{ repeat.item }}"
```

Only `HA-` codes are considered (`managed`), and the integration would
refuse the others anyway.

### React when a code is used

The `nuki_ble_keypad_action` event is described in the
[README](../README.md#event). For example, delete a one-time code as soon as
it has been used:

```yaml
triggers:
  - trigger: event
    event_type: nuki_ble_keypad_action
    event_data:
      result: SUCCESS
      managed: true
conditions:
  - condition: template
    value_template: "{{ trigger.event.data.code_name.startswith('HA-Once') }}"
actions:
  - action: nuki_ble.delete_keypad_code
    data:
      code_id: "{{ trigger.event.data.code_id }}"
```

The event arrives with the next read of the lock: from a few seconds up to
the poll interval.

## Error messages

| Message | Cause and fix |
| --- | --- |
| "Refused: … was not created by this integration" | The code's name does not start with `HA-`. On purpose: manage it in the Nuki app. |
| "Invalid request: A keypad code has exactly 6 digits" (or "no 0", "must not start with "12"") | The code breaks the rules. |
| "Invalid request: The name is limited to 20 bytes" | Shorten the name (the `HA-` prefix counts). |
| "Give both the start and the end of the daily time window" | `window_from` and `window_until` go together. |
| "Nothing to change" | `update_keypad_code` without any field to change. |
| "Communication with the lock failed" | Lock out of range or busy (Nuki app open nearby), already tried again several times. Improve the signal, or try again later. If the error came after the connection, list the codes first: the change may have reached the lock. |
| "The lock is not reachable over Bluetooth right now" | No adapter or proxy that can connect hears the lock, already tried again several times. |
| "The lock did not confirm the change" | The read-back does not show the change. List the codes to see the real state before trying again. |
| "Several locks are set up: choose one" | Fill in `config_entry_id`. |
