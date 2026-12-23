"""Diagnostics: no key, PIN, code, address or name of a person."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_CREDENTIALS, CONF_SECURITY_PIN
from .coordinator import NukiBleConfigEntry
from .nuki_ble_lib.keypad import is_managed_name

REDACTED = "**REDACTED**"
TO_REDACT = {
    CONF_SECURITY_PIN,
    "address",
    "app_id",
    "auth_id",
    "client_private_key",
    "client_public_key",
    "nuki_public_key",
    "client_name",
    "name",
    "unique_id",
    "title",
    "mac_address",
    "nuki_id",
    "latitude",
    "longitude",
}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: NukiBleConfigEntry) -> dict[str, Any]:
    coordinator = entry.runtime_data
    data = coordinator.data
    codes = [
        {
            **code.as_dict(include_code=False),
            # Names are often people's names: keep only whether the code is managed.
            "name": REDACTED,
            "managed": is_managed_name(code.name),
        }
        for code in data.codes.values()
    ]
    last_log = data.last_log.as_dict() if data.last_log else None
    return {
        "entry": {
            "data": async_redact_data(
                {**entry.data, CONF_CREDENTIALS: dict(entry.data.get(CONF_CREDENTIALS, {}))}, TO_REDACT
            ),
            "options": dict(entry.options),
        },
        "available": coordinator.available,
        "last_poll_successful": coordinator.last_poll_successful,
        "last_poll": data.last_poll.isoformat() if data.last_poll else None,
        "last_read": data.last_read.isoformat() if data.last_read else None,
        "status": data.status.as_dict() if data.status else None,
        "config": async_redact_data(_plain(data.config), TO_REDACT),
        "keypad_codes": codes,
        "last_log_entry": async_redact_data(last_log, TO_REDACT) if last_log else None,
    }


def _plain(value: Any) -> Any:
    """Make construct containers and enums JSON friendly."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items() if not str(k).startswith("_")}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)
