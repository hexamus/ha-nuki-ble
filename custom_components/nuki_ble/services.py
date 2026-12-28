"""Keypad code actions.

Only codes whose name starts with ``HA-`` can be changed or deleted; the
prefix is added to the name of new codes when missing. Codes are never
logged; a code is only returned in the action response when the integration
generated it. All actions require an administrator.
"""

from __future__ import annotations

import logging
from datetime import datetime, time
from typing import Any

import voluptuous as vol
from bleak import BleakError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util
from pyNukiBT import NukiErrorException

from .const import DOMAIN
from .coordinator import NukiBleConfigEntry, NukiBleCoordinator
from .nuki_ble_lib import IncompleteListError, KeypadCode
from .nuki_ble_lib.device import WriteNotConfirmedError
from .nuki_ble_lib.keypad import MANAGED_PREFIX, KeypadCodeError, UnmanagedCodeError, is_managed_name

_LOGGER = logging.getLogger(__name__)

ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_CODE_ID = "code_id"
ATTR_NAME = "name"
ATTR_CODE = "code"
ATTR_VALID_FROM = "valid_from"
ATTR_VALID_UNTIL = "valid_until"
ATTR_WEEKDAYS = "weekdays"
ATTR_WINDOW_FROM = "window_from"
ATTR_WINDOW_UNTIL = "window_until"
ATTR_CLEAR_DATES = "clear_dates"
ATTR_CLEAR_WEEKDAYS = "clear_weekdays"
ATTR_CLEAR_WINDOW = "clear_window"
ATTR_REFRESH = "refresh"

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

SERVICE_ADD = "add_keypad_code"
SERVICE_UPDATE = "update_keypad_code"
SERVICE_ENABLE = "enable_keypad_code"
SERVICE_DISABLE = "disable_keypad_code"
SERVICE_DELETE = "delete_keypad_code"
SERVICE_LIST = "list_keypad_codes"

_ENTRY = {vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string}
_VALIDITY = {
    vol.Optional(ATTR_VALID_FROM): cv.datetime,
    vol.Optional(ATTR_VALID_UNTIL): cv.datetime,
    vol.Optional(ATTR_WEEKDAYS): vol.All(cv.ensure_list, [vol.In(WEEKDAYS)]),
    vol.Optional(ATTR_WINDOW_FROM): cv.time,
    vol.Optional(ATTR_WINDOW_UNTIL): cv.time,
}
_CODE = vol.All(cv.string, vol.Match(r"^\d{6}$"), vol.Coerce(int))

ADD_SCHEMA = vol.Schema(
    {
        **_ENTRY,
        vol.Required(ATTR_NAME): vol.All(cv.string, vol.Length(min=1)),
        vol.Optional(ATTR_CODE): _CODE,
        **_VALIDITY,
    }
)
UPDATE_SCHEMA = vol.Schema(
    {
        **_ENTRY,
        vol.Required(ATTR_CODE_ID): vol.Coerce(int),
        vol.Optional(ATTR_NAME): vol.All(cv.string, vol.Length(min=1)),
        vol.Optional(ATTR_CODE): _CODE,
        **_VALIDITY,
        vol.Optional(ATTR_CLEAR_DATES, default=False): cv.boolean,
        vol.Optional(ATTR_CLEAR_WEEKDAYS, default=False): cv.boolean,
        vol.Optional(ATTR_CLEAR_WINDOW, default=False): cv.boolean,
    }
)
ID_SCHEMA = vol.Schema({**_ENTRY, vol.Required(ATTR_CODE_ID): vol.Coerce(int)})
LIST_SCHEMA = vol.Schema({**_ENTRY, vol.Optional(ATTR_REFRESH, default=True): cv.boolean})


def _coordinator(hass: HomeAssistant, call: ServiceCall) -> NukiBleCoordinator:
    entry_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
    entries: list[NukiBleConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    if entry_id:
        entries = [e for e in entries if e.entry_id == entry_id]
        if not entries:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="entry_not_found")
    elif len(entries) != 1:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="entry_required")
    entry = entries[0]
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="entry_not_found")
    return entry.runtime_data


def _aware(value: datetime) -> datetime:
    """Dates without a timezone are in Home Assistant's timezone."""
    if value.tzinfo is None:
        return value.replace(tzinfo=dt_util.get_default_time_zone())
    return value


def _validity_changes(data: dict[str, Any]) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    if data.get(ATTR_CLEAR_DATES):
        changes.update(valid_from=None, valid_until=None)
    if ATTR_VALID_FROM in data:
        changes["valid_from"] = _aware(data[ATTR_VALID_FROM])
    if ATTR_VALID_UNTIL in data:
        changes["valid_until"] = _aware(data[ATTR_VALID_UNTIL])
    if data.get(ATTR_CLEAR_WEEKDAYS):
        changes["weekdays"] = None
    if ATTR_WEEKDAYS in data:
        changes["weekdays"] = list(data[ATTR_WEEKDAYS]) or None
    if data.get(ATTR_CLEAR_WINDOW):
        changes.update(window_from=None, window_until=None)
    has_from, has_until = ATTR_WINDOW_FROM in data, ATTR_WINDOW_UNTIL in data
    if has_from != has_until:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="window_incomplete")
    if has_from:
        window_from: time = data[ATTR_WINDOW_FROM]
        window_until: time = data[ATTR_WINDOW_UNTIL]
        changes.update(window_from=window_from, window_until=window_until)
    return changes


def _managed(name: str) -> str:
    return name if is_managed_name(name) else f"{MANAGED_PREFIX}{name}"


async def _guarded[T](coro: Any) -> T:
    """Turn library errors into Home Assistant errors (no code or PIN in them)."""
    try:
        return await coro
    except UnmanagedCodeError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="unmanaged_code", translation_placeholders={"error": str(err)}
        ) from err
    except (KeypadCodeError, ValueError, LookupError) as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="invalid_request", translation_placeholders={"error": str(err)}
        ) from err
    except WriteNotConfirmedError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="not_confirmed", translation_placeholders={"error": str(err)}
        ) from err
    except NukiErrorException as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="lock_error",
            translation_placeholders={"error": str(err.error_code)},
        ) from err
    except (BleakError, TimeoutError, IncompleteListError) as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="communication_error",
            translation_placeholders={"error": err.__class__.__name__},
        ) from err


def _code_response(code: KeypadCode | None, include_code: bool = False) -> dict[str, Any]:
    return code.as_dict(include_code=include_code) if code else {}


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the keypad code actions."""

    async def add_code(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        name = _managed(call.data[ATTR_NAME])
        code = call.data.get(ATTR_CODE)
        changes = _validity_changes(call.data)
        created = await _guarded(
            coordinator.async_change_code(lambda device, pin: device.add_keypad_code(pin, name, code, **changes))
        )
        _LOGGER.info("Keypad code %s added (%s)", created.code_id if created else "?", name)
        # Only a generated code is returned: the caller already knows its own.
        return _code_response(created, include_code=code is None)

    async def update_code(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        code_id = call.data[ATTR_CODE_ID]
        changes = _validity_changes(call.data)
        if ATTR_NAME in call.data:
            changes["name"] = _managed(call.data[ATTR_NAME])
        if ATTR_CODE in call.data:
            changes["code"] = call.data[ATTR_CODE]
        if not changes:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="nothing_to_change")
        updated = await _guarded(
            coordinator.async_change_code(
                lambda device, pin: device.update_keypad_code(pin, code_id, **changes), code_id=code_id
            )
        )
        _LOGGER.info("Keypad code %s updated", code_id)
        return _code_response(updated)

    def _set_enabled(enabled: bool):
        async def handler(call: ServiceCall) -> ServiceResponse:
            coordinator = _coordinator(hass, call)
            code_id = call.data[ATTR_CODE_ID]
            updated = await _guarded(
                coordinator.async_change_code(
                    lambda device, pin: device.set_keypad_code_enabled(pin, code_id, enabled), code_id=code_id
                )
            )
            _LOGGER.info("Keypad code %s %s", code_id, "enabled" if enabled else "disabled")
            return _code_response(updated)

        return handler

    async def delete_code(call: ServiceCall) -> None:
        coordinator = _coordinator(hass, call)
        code_id = call.data[ATTR_CODE_ID]
        await _guarded(
            coordinator.async_change_code(lambda device, pin: device.delete_keypad_code(pin, code_id), code_id=code_id)
        )
        _LOGGER.info("Keypad code %s deleted", code_id)

    async def list_codes(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        codes = await _guarded(coordinator.async_list_codes(refresh=call.data[ATTR_REFRESH]))
        return {
            "codes": [{**code.as_dict(include_code=False), "managed": is_managed_name(code.name)} for code in codes]
        }

    async_register_admin_service(hass, DOMAIN, SERVICE_ADD, add_code, ADD_SCHEMA, SupportsResponse.OPTIONAL)
    async_register_admin_service(hass, DOMAIN, SERVICE_UPDATE, update_code, UPDATE_SCHEMA, SupportsResponse.OPTIONAL)
    async_register_admin_service(hass, DOMAIN, SERVICE_ENABLE, _set_enabled(True), ID_SCHEMA, SupportsResponse.OPTIONAL)
    async_register_admin_service(
        hass, DOMAIN, SERVICE_DISABLE, _set_enabled(False), ID_SCHEMA, SupportsResponse.OPTIONAL
    )
    async_register_admin_service(hass, DOMAIN, SERVICE_DELETE, delete_code, ID_SCHEMA)
    async_register_admin_service(hass, DOMAIN, SERVICE_LIST, list_codes, LIST_SCHEMA, SupportsResponse.ONLY)
