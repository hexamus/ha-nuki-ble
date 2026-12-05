"""Constants of the Nuki BLE integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "nuki_ble"

CONF_CREDENTIALS: Final = "credentials"
CONF_SECURITY_PIN: Final = "security_pin"

OPT_POLL_INTERVAL: Final = "poll_interval"
DEFAULT_POLL_INTERVAL: Final = 60  # minutes
MIN_POLL_INTERVAL: Final = 15
MAX_POLL_INTERVAL: Final = 1440

# Seconds between two connections triggered by advertisements, so that a
# "state changed" flag that stays set cannot drain the lock battery.
MIN_SECONDS_BETWEEN_POLLS: Final = 30

# Log entries read at each poll to find new keypad actions.
LOG_ENTRIES_PER_POLL: Final = 10

CLIENT_NAME: Final = "Home Assistant"

EVENT_KEYPAD_ACTION: Final = "nuki_ble_keypad_action"
