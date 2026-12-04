"""Keep security PINs and keypad codes out of log records.

pyNukiBT logs whole command payloads (``logger.info`` in
``_send_encrypted_command`` and ``logger.debug`` of received entries). Those
payloads hold the security PIN and keypad codes. :func:`install_log_redaction`
adds a filter to the pyNukiBT loggers and to this library's loggers that
rewrites such values to ``***`` before any handler sees them.
"""

from __future__ import annotations

import logging
import re

REDACTED = "***"

# Field names whose numeric value must never be logged.
_SECRET_FIELDS = ("security_pin", "code", "pin", "new_pin")
_SECRET_RE = re.compile(r"(?P<prefix>\b(?:" + "|".join(_SECRET_FIELDS) + r")\b['\"]?\s*[=:]\s*['\"]?)(?P<value>\d+)")
# Raw key material that pyNukiBT may print in hex.
_KEY_RE = re.compile(r"(?P<prefix>\b(?:shared_key|private_key|bridge_private_key)\b['\"]?\s*[=:]\s*)(?P<value>\S+)")

LOGGER_NAMES = ("pyNukiBT", "pyNukiBT.nuki", "pyNukiBT.const", "nuki_ble_lib")


def redact(text: str) -> str:
    """Return ``text`` with PINs, keypad codes and private keys masked."""
    text = _SECRET_RE.sub(lambda m: m.group("prefix") + REDACTED, text)
    return _KEY_RE.sub(lambda m: m.group("prefix") + REDACTED, text)


class RedactingFilter(logging.Filter):
    """Logging filter that masks secrets in the formatted message."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - never break logging
            return True
        cleaned = redact(message)
        if cleaned != message:
            record.msg = cleaned
            record.args = None
        return True


_FILTER = RedactingFilter()


def install_log_redaction() -> None:
    """Attach the redacting filter to the relevant loggers (idempotent).

    A filter on a logger only sees records created by that very logger, so it
    is attached to each module logger by name.
    """
    for name in LOGGER_NAMES:
        logger = logging.getLogger(name)
        if _FILTER not in logger.filters:
            logger.addFilter(_FILTER)
