"""Constants of the Nuki BLE integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "nuki_ble"

CONF_CREDENTIALS: Final = "credentials"
CONF_SECURITY_PIN: Final = "security_pin"

OPT_POLL_INTERVAL: Final = "poll_interval"
# A lock entity (e.g. the same lock in Matter) whose state changes trigger a read.
OPT_TRIGGER_ENTITY: Final = "trigger_entity"
TRIGGER_DELAY: Final = 5  # seconds
DEFAULT_POLL_INTERVAL: Final = 60  # minutes
MIN_POLL_INTERVAL: Final = 15
MAX_POLL_INTERVAL: Final = 1440

# Seconds between two connections triggered by advertisements, so that a
# "state changed" flag that stays set cannot drain the lock battery.
MIN_SECONDS_BETWEEN_POLLS: Final = 30
# After a failed read: retry after 1, then 2, then every 5 minutes until one works.
RETRY_DELAYS: Final = (60, 120, 300)  # seconds
# Keypad code actions only: when the connection fails, connect again after
# these delays (seconds). bleak-retry-connector already makes up to 4 attempts
# of 20 s each, so one connection can take about 85 s before it fails. No new
# connection starts once CONNECT_RETRY_MAX_TIME seconds have passed: an
# action gives up after about 3.5 minutes at worst.
CONNECT_RETRY_DELAYS: Final = (5, 15, 30)
CONNECT_RETRY_MAX_TIME: Final = 120

# Log entries read at each poll to find new keypad actions.
LOG_ENTRIES_PER_POLL: Final = 10

CLIENT_NAME: Final = "Home Assistant"

EVENT_KEYPAD_ACTION: Final = "nuki_ble_keypad_action"
