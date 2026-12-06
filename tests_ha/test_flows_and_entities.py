"""Config flow paths, options, reauth, the lock entity and service checks (simulated lock)."""

from __future__ import annotations

from unittest.mock import patch

import pyNukiBT.nuki
import pytest
from bleak import BleakError
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nuki_ble import async_setup_entry
from custom_components.nuki_ble.const import (
    CONF_SECURITY_PIN,
    DOMAIN,
    OPT_POLL_INTERVAL,
    OPT_TRIGGER_ENTITY,
)
from tests.fake_lock import FakeUltraLock, keypad_code

from .conftest import ADDRESS, PIN, inject, service_info

SETUP_ENTRY = "custom_components.nuki_ble.async_setup_entry"

# ------------------------------------------------------------- user step


async def test_user_step_lists_seen_locks_then_pairs(hass: HomeAssistant, fake_ble, lock: FakeUltraLock) -> None:
    inject(hass, service_info(pairing=True))
    await hass.async_block_till_done(wait_background_tasks=True)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ADDRESS: ADDRESS})
    assert result["step_id"] == "pair"
    with patch(SETUP_ENTRY, return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_SECURITY_PIN: PIN})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(lock.clients) == 1


async def test_user_step_without_locks_aborts(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_pairing_connection_failure(
    hass: HomeAssistant, fake_ble, lock: FakeUltraLock, monkeypatch: pytest.MonkeyPatch
) -> None:
    inject(hass, service_info(pairing=True))
    await hass.async_block_till_done(wait_background_tasks=True)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ADDRESS: ADDRESS})

    async def _fail(*args, **kwargs):
        raise BleakError("out of range")

    monkeypatch.setattr(pyNukiBT.nuki, "establish_connection", _fail)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_SECURITY_PIN: PIN})
    assert result["errors"] == {"base": "cannot_connect"}
    assert lock.clients == {}


# ----------------------------------------------------------------- reauth


async def test_reauth_with_new_pin(hass: HomeAssistant, loaded_entry: MockConfigEntry, lock: FakeUltraLock) -> None:
    clients_before = len(lock.clients)
    lock.security_pin = 654321  # the PIN was changed in the Nuki app
    result = await loaded_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_SECURITY_PIN: PIN})
    assert result["errors"] == {"base": "invalid_pin"}

    with patch(SETUP_ENTRY, wraps=async_setup_entry) as setup:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_SECURITY_PIN: "654321"})
        await hass.async_block_till_done(wait_background_tasks=True)
    # Reloaded once: two coordinators would talk to the lock at the same time.
    assert setup.call_count == 1
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert loaded_entry.data[CONF_SECURITY_PIN] == "654321"
    assert len(lock.clients) == clients_before  # no new authorization


# ---------------------------------------------------------------- options


async def test_options_poll_interval_and_linked_entity(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    hass.states.async_set("lock.other_door", "locked")
    result = await hass.config_entries.options.async_init(loaded_entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {OPT_POLL_INTERVAL: 30, OPT_TRIGGER_ENTITY: "lock.other_door"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert loaded_entry.options == {OPT_POLL_INTERVAL: 30, OPT_TRIGGER_ENTITY: "lock.other_door"}
    assert loaded_entry.state is ConfigEntryState.LOADED

    # The form shows the linked entity; leaving it empty removes it.
    result = await hass.config_entries.options.async_init(loaded_entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {OPT_POLL_INTERVAL: 30})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert loaded_entry.options == {OPT_POLL_INTERVAL: 30}


# ------------------------------------------------------------ lock entity


async def test_lock_entity_actions_on_simulated_lock(
    hass: HomeAssistant, config_entry: MockConfigEntry, lock: FakeUltraLock
) -> None:
    """The optional lock entity, enabled by the user (simulated lock only)."""
    registry = er.async_get(hass)
    registry.async_get_or_create("lock", DOMAIN, f"{ADDRESS}_lock", config_entry=config_entry)
    inject(hass, service_info())
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = registry.async_get_entity_id("lock", DOMAIN, f"{ADDRESS}_lock")
    assert hass.states.get(entity_id).state == "locked"

    for service in ("unlock", "lock", "open"):
        await hass.services.async_call("lock", service, {"entity_id": entity_id}, blocking=True)
    assert [str(a) for a in lock.lock_actions] == ["UNLOCK", "LOCK", "UNLATCH"]


async def test_lock_actions_are_off_outside_the_entity(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, lock: FakeUltraLock
) -> None:
    """Keypad actions and polls never send a lock action."""
    lock.keypad_codes = [keypad_code(8192, 382915, "Family")]
    await loaded_entry.runtime_data.async_list_codes()
    await loaded_entry.runtime_data.async_request_poll()
    assert lock.lock_actions == []


# ---------------------------------------------------------- service checks


async def test_update_without_changes_is_refused(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "update_keypad_code", {"code_id": 8197}, blocking=True, return_response=True
        )
    assert err.value.translation_key == "nothing_to_change"


async def test_half_time_window_is_refused(hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_ble) -> None:
    connections = len(fake_ble)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "add_keypad_code",
            {"name": "Guest", "window_from": "08:00"},
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "window_incomplete"
    assert len(fake_ble) == connections


async def test_unknown_entry_is_refused(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "list_keypad_codes", {"config_entry_id": "nope"}, blocking=True, return_response=True
        )
    assert err.value.translation_key == "entry_not_found"
