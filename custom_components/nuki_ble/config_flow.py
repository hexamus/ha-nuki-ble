"""Config flow: find the lock, pair with it, check the security PIN.

Pairing adds exactly one authorization (type "app", named "Home Assistant")
to the lock and changes nothing else.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import asdict
from typing import Any

import voluptuous as vol
from bleak import BleakError
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from pyNukiBT import NukiErrorException

from .const import (
    CLIENT_NAME,
    CONF_CREDENTIALS,
    CONF_SECURITY_PIN,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    MAX_POLL_INTERVAL,
    MIN_POLL_INTERVAL,
    OPT_POLL_INTERVAL,
    OPT_TRIGGER_ENTITY,
)
from .coordinator import NukiBleConfigEntry
from .nuki_ble_lib import Credentials, NukiBleDevice, validate_security_pin
from .nuki_ble_lib.scanner import parse_advertisement

_LOGGER = logging.getLogger(__name__)

PIN_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def _pin_format_ok(pin: str) -> bool:
    pin = pin.strip()
    return pin.isdigit() and 4 <= len(pin) <= 6


def _is_ultra(device: NukiBleDevice) -> bool:
    return str(device.device_type) == "SMARTLOCK_ULTRA"


class NukiBleConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Nuki BLE."""

    VERSION = 1

    def __init__(self) -> None:
        self._address: str | None = None
        self._name: str | None = None
        self._discovered: dict[str, str] = {}
        # Kept between attempts: if pairing worked but the PIN was wrong, the
        # next attempt only checks the PIN and does not add a second
        # authorization to the lock.
        self._credentials: Credentials | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: NukiBleConfigEntry) -> NukiBleOptionsFlow:
        return NukiBleOptionsFlow()

    # ------------------------------------------------------------- discovery

    async def async_step_bluetooth(self, discovery_info: bluetooth.BluetoothServiceInfoBleak) -> ConfigFlowResult:
        """A Nuki device was seen by Home Assistant's Bluetooth."""
        if parse_advertisement(discovery_info.address, discovery_info.name, discovery_info.advertisement) is None:
            return self.async_abort(reason="not_supported")
        await self.async_set_unique_id(discovery_info.address.upper())
        self._abort_if_unique_id_configured()
        self._address = discovery_info.address.upper()
        self._name = discovery_info.name or self._address
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_pair()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick a lock among the Nuki devices seen."""
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            self._address = address
            self._name = self._discovered.get(address, address)
            return await self.async_step_pair()

        configured = self._async_current_ids(include_ignore=False)
        for info in bluetooth.async_discovered_service_info(self.hass, connectable=True):
            address = info.address.upper()
            if address in configured or address in self._discovered:
                continue
            if parse_advertisement(info.address, info.name, info.advertisement) is not None:
                self._discovered[address] = info.name or address
        if not self._discovered:
            return self.async_abort(reason="no_devices_found")
        options = [SelectOptionDict(value=a, label=f"{n} ({a})") for a, n in self._discovered.items()]
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): SelectSelector(SelectSelectorConfig(options=options))}),
        )

    # --------------------------------------------------------------- pairing

    async def async_step_pair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the security PIN, then pair (the lock must be in pairing mode)."""
        assert self._address
        errors: dict[str, str] = {}
        if user_input is not None:
            pin_text = user_input[CONF_SECURITY_PIN].strip()
            if not _pin_format_ok(pin_text):
                errors[CONF_SECURITY_PIN] = "invalid_pin_format"
            else:
                error = await self._async_pair_and_check(pin_text)
                if error is None:
                    assert self._credentials
                    return self.async_create_entry(
                        title=self._name or self._address,
                        data={
                            CONF_CREDENTIALS: asdict(self._credentials),
                            CONF_SECURITY_PIN: pin_text,
                        },
                    )
                errors["base"] = error

        return self.async_show_form(
            step_id="pair",
            data_schema=vol.Schema({vol.Required(CONF_SECURITY_PIN): PIN_SELECTOR}),
            description_placeholders={"name": self._name or self._address},
            errors=errors,
        )

    async def _async_pair_and_check(self, pin_text: str) -> str | None:
        """Pair if needed and check the PIN. Return an error key, or None."""
        assert self._address
        ble_device = bluetooth.async_ble_device_from_address(self.hass, self._address, connectable=True)
        if ble_device is None:
            return "not_found"
        credentials = self._credentials or Credentials.new(self._address, CLIENT_NAME)
        device = credentials.device(ble_device=ble_device)
        try:
            await device.connect()
            ultra = _is_ultra(device)
            try:
                pin = validate_security_pin(pin_text, ultra=ultra)
            except ValueError:
                return "invalid_pin_format"
            if not credentials.paired:
                result = await device.pair(security_pin=pin if ultra else None)
                credentials.update_from_pairing(result, device)
                self._credentials = credentials
            if not await device.verify_security_pin(pin):
                return "invalid_pin"
        except NukiErrorException as err:
            code = str(err.error_code)
            _LOGGER.debug("Pairing failed: %s", code)
            if code == "P_ERROR_NOT_PAIRING":
                return "not_pairing_mode"
            if code in ("K_ERROR_BAD_PIN", "P_ERROR_BAD_PIN"):
                return "invalid_pin"
            return "pairing_failed"
        except (BleakError, TimeoutError) as err:
            _LOGGER.debug("Connection failed: %s", err)
            return "cannot_connect"
        finally:
            await device.disconnect()
        return None

    # ---------------------------------------------------------------- reauth

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """The lock refused the stored security PIN."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            pin_text = user_input[CONF_SECURITY_PIN].strip()
            if not _pin_format_ok(pin_text):
                errors[CONF_SECURITY_PIN] = "invalid_pin_format"
            else:
                self._address = entry.unique_id
                self._credentials = Credentials(**entry.data[CONF_CREDENTIALS])
                error = await self._async_pair_and_check(pin_text)
                if error is None:
                    return self.async_update_reload_and_abort(entry, data_updates={CONF_SECURITY_PIN: pin_text})
                errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_SECURITY_PIN): PIN_SELECTOR}),
            description_placeholders={"name": entry.title},
            errors=errors,
        )


class NukiBleOptionsFlow(OptionsFlowWithReload):
    """Poll interval, and a lock entity whose changes trigger a read.

    Home Assistant reloads the entry when the options change. There is no
    update listener: with one, a reauth would reload the entry twice and two
    coordinators would talk to the lock at the same time.
    """

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            data: dict[str, Any] = {OPT_POLL_INTERVAL: int(user_input[OPT_POLL_INTERVAL])}
            if trigger := user_input.get(OPT_TRIGGER_ENTITY):
                data[OPT_TRIGGER_ENTITY] = trigger
            return self.async_create_entry(data=data)
        options = self.config_entry.options
        trigger_key = (
            vol.Optional(OPT_TRIGGER_ENTITY, description={"suggested_value": options[OPT_TRIGGER_ENTITY]})
            if options.get(OPT_TRIGGER_ENTITY)
            else vol.Optional(OPT_TRIGGER_ENTITY)
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        OPT_POLL_INTERVAL, default=options.get(OPT_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_POLL_INTERVAL,
                            max=MAX_POLL_INTERVAL,
                            step=1,
                            mode=NumberSelectorMode.BOX,
                            unit_of_measurement="min",
                        )
                    ),
                    trigger_key: EntitySelector(EntitySelectorConfig(domain="lock")),
                }
            ),
        )
