"""The integration end to end, against the simulated lock (real protocol)."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timedelta
from unittest.mock import patch

import pyNukiBT.nuki
import pytest
from bleak import BleakError
from bleak.backends.device import BLEDevice
from homeassistant.config_entries import SOURCE_BLUETOOTH, ConfigEntryState
from homeassistant.core import Context, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.components.diagnostics import get_diagnostics_for_config_entry

from custom_components.nuki_ble.const import (
    CONF_CREDENTIALS,
    CONF_SECURITY_PIN,
    DOMAIN,
    EVENT_KEYPAD_ACTION,
    OPT_TRIGGER_ENTITY,
)
from custom_components.nuki_ble.coordinator import SAVE_DELAY
from tests.fake_lock import FakeUltraLock, keypad_code

from .conftest import ADDRESS, PIN, inject, service_info

# ----------------------------------------------------------------- config flow


@pytest.fixture(autouse=True)
def no_setup_after_flow(request: pytest.FixtureRequest):
    """In config flow tests, do not set up the created entry."""
    if "pairing" not in request.node.name and "leading_zero" not in request.node.name:
        yield
        return
    with patch("custom_components.nuki_ble.async_setup_entry", return_value=True):
        yield


async def _discovered_flow(hass: HomeAssistant) -> dict:
    """The lock in pairing mode is seen: Home Assistant starts the flow."""
    inject(hass, service_info(pairing=True))
    await hass.async_block_till_done(wait_background_tasks=True)
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_BLUETOOTH
    return await hass.config_entries.flow.async_configure(flows[0]["flow_id"])


async def test_pairing_from_bluetooth_discovery(hass: HomeAssistant, fake_ble, lock: FakeUltraLock) -> None:
    result = await _discovered_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pair"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_SECURITY_PIN: "12a"})
    assert result["errors"] == {CONF_SECURITY_PIN: "invalid_pin_format"}
    assert not fake_ble  # nothing sent for a malformed PIN

    lock.pairing_mode = False
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_SECURITY_PIN: PIN})
    assert result["errors"] == {"base": "not_pairing_mode"}

    lock.pairing_mode = True
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_SECURITY_PIN: PIN})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == ADDRESS
    assert result["data"][CONF_SECURITY_PIN] == PIN
    creds = result["data"][CONF_CREDENTIALS]
    assert creds["auth_id"] and creds["nuki_public_key"]
    assert lock.paired_name == "Home Assistant"
    assert len(lock.clients) == 1  # one authorization added, nothing else


async def test_pairing_wrong_pin_then_right_pin_pairs_once(hass: HomeAssistant, fake_ble, lock: FakeUltraLock) -> None:
    result = await _discovered_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_SECURITY_PIN: "999999"})
    assert result["errors"] == {"base": "invalid_pin"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_SECURITY_PIN: PIN})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(lock.clients) <= 1


async def test_pin_with_leading_zero(hass: HomeAssistant, fake_ble, lock: FakeUltraLock) -> None:
    lock.security_pin = 12345
    result = await _discovered_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_SECURITY_PIN: "012345"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SECURITY_PIN] == "012345"


async def test_already_configured(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=service_info(pairing=True)
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


# ----------------------------------------------------------- setup and entities


async def test_setup_reads_state(hass: HomeAssistant, loaded_entry: MockConfigEntry, lock: FakeUltraLock) -> None:
    assert loaded_entry.state is ConfigEntryState.LOADED
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{ADDRESS}_lock_state")
    assert hass.states.get(entity_id).state == "locked"
    battery = registry.async_get_entity_id("sensor", DOMAIN, f"{ADDRESS}_battery")
    assert hass.states.get(battery).state.isdigit()
    assert lock.lock_actions == []


async def test_signal_sensor(hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_ble: list) -> None:
    """Disabled by default; once enabled it follows the advertisements without connecting."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{ADDRESS}_rssi")
    assert registry.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION

    registry.async_update_entity(entity_id, disabled_by=None)
    await hass.config_entries.async_reload(loaded_entry.entry_id)
    inject(hass, service_info(rssi=-61))  # first read after the reload
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == "-61"
    # Let the reads started by the reload finish (poll cool-down).
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).attributes["unit_of_measurement"] == "dBm"

    connections = len(fake_ble)
    inject(hass, service_info(rssi=-78))
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == "-78"
    assert len(fake_ble) == connections


async def test_lock_entity_disabled_by_default(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    entry = er.async_get(hass).async_get(er.async_get(hass).async_get_entity_id("lock", DOMAIN, f"{ADDRESS}_lock"))
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_not_reachable_retries_setup(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


# ------------------------------------------------------------- keypad actions


async def test_keypad_code_lifecycle(hass: HomeAssistant, loaded_entry: MockConfigEntry, lock: FakeUltraLock) -> None:
    lock.keypad_codes = [keypad_code(8192, 382915, "Family")]

    created = await hass.services.async_call(
        DOMAIN,
        "add_keypad_code",
        {
            "name": "Delivery",
            "valid_from": datetime(2027, 1, 10, 8, 0),
            "valid_until": datetime(2027, 1, 11, 19, 0),
            "weekdays": ["saturday", "sunday"],
            "window_from": "08:00",
            "window_until": "09:00",
        },
        blocking=True,
        return_response=True,
    )
    assert created["name"] == "HA-Delivery"
    code = str(created["code"])
    assert len(code) == 6 and "0" not in code and not code.startswith("12")
    assert created["weekdays"] == ["saturday", "sunday"]
    assert created["from_time"] == "08:00"
    code_id = created["code_id"]

    listed = await hass.services.async_call(DOMAIN, "list_keypad_codes", {}, blocking=True, return_response=True)
    rows = {row["code_id"]: row for row in listed["codes"]}
    assert set(rows) == {8192, code_id}
    assert all("code" not in row for row in rows.values())
    assert rows[8192]["managed"] is False and rows[code_id]["managed"] is True

    disabled = await hass.services.async_call(
        DOMAIN, "disable_keypad_code", {"code_id": code_id}, blocking=True, return_response=True
    )
    assert disabled["enabled"] is False
    updated = await hass.services.async_call(
        DOMAIN,
        "update_keypad_code",
        {"code_id": code_id, "name": "HA-Delivery2", "clear_window": True},
        blocking=True,
        return_response=True,
    )
    assert updated["name"] == "HA-Delivery2"
    assert updated["from_time"] is None
    assert "code" not in updated

    await hass.services.async_call(DOMAIN, "delete_keypad_code", {"code_id": code_id}, blocking=True)
    assert [c["code_id"] for c in lock.keypad_codes] == [8192]
    assert lock.keypad_codes[0]["enabled"] == 1
    assert lock.lock_actions == []


@pytest.mark.parametrize("service", ["disable_keypad_code", "enable_keypad_code", "delete_keypad_code"])
async def test_unmanaged_codes_are_refused(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, lock: FakeUltraLock, service: str
) -> None:
    lock.keypad_codes = [keypad_code(8192, 382915, "Family")]
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, service, {"code_id": 8192}, blocking=True)
    assert lock.keypad_codes == [keypad_code(8192, 382915, "Family")]


async def test_invalid_code_is_refused_without_echo(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, lock: FakeUltraLock
) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "add_keypad_code", {"name": "HA-X", "code": "123456"}, blocking=True, return_response=True
        )
    assert "123456" not in str(err.value)
    assert lock.keypad_codes == []


async def test_supplied_code_is_not_returned(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, lock: FakeUltraLock
) -> None:
    created = await hass.services.async_call(
        DOMAIN, "add_keypad_code", {"name": "Cleaner", "code": "385729"}, blocking=True, return_response=True
    )
    assert "code" not in created
    assert lock.keypad_codes[0]["code"] == 385729

    updated = await hass.services.async_call(
        DOMAIN,
        "update_keypad_code",
        {"code_id": created["code_id"], "code": "947318"},
        blocking=True,
        return_response=True,
    )
    assert "code" not in updated
    assert lock.keypad_codes[0]["code"] == 947318


@pytest.mark.parametrize(
    ("service", "data"),
    [
        ("add_keypad_code", {"name": "Guest"}),
        ("update_keypad_code", {"code_id": 8192, "name": "Guest"}),
        ("enable_keypad_code", {"code_id": 8192}),
        ("disable_keypad_code", {"code_id": 8192}),
        ("delete_keypad_code", {"code_id": 8192}),
        ("list_keypad_codes", {}),
    ],
)
async def test_keypad_actions_require_an_administrator(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    lock: FakeUltraLock,
    hass_admin_user,
    hass_read_only_user,
    service: str,
    data: dict,
) -> None:
    lock.keypad_codes = [keypad_code(8192, 382915, "HA-Test")]
    before = [dict(c) for c in lock.keypad_codes]
    response = service == "list_keypad_codes"
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            service,
            data,
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
            return_response=response,
        )
    assert lock.keypad_codes == before

    await hass.services.async_call(
        DOMAIN, service, data, blocking=True, context=Context(user_id=hass_admin_user.id), return_response=response
    )


# ------------------------------------------------------------- keypad event


async def test_keypad_action_event(hass: HomeAssistant, loaded_entry: MockConfigEntry, lock: FakeUltraLock) -> None:
    events = async_capture_events(hass, EVENT_KEYPAD_ACTION)
    lock.keypad_codes = [keypad_code(8200, 385729, "HA-Delivery")]
    lock.log_entries = [
        {
            "index": 42,
            "timestamp": datetime(2026, 12, 5, 9, 30),
            "auth_id": (0x22).to_bytes(4, "little"),
            "name": "Keypad",
            "type": "KEYPAD_ACTION",
            "data": {"lock_action": "UNLOCK", "source": 0, "completion_status": "SUCCESS", "code_id": 8200},
        }
    ]
    coordinator = loaded_entry.runtime_data
    coordinator._last_log_index = 41
    await coordinator.async_request_poll()
    await hass.async_block_till_done()

    assert len(events) == 1
    data = events[0].data
    assert data["code_id"] == 8200
    assert data["code_name"] == "HA-Delivery"
    assert data["result"] == "SUCCESS"
    assert data["managed"] is True
    assert "385729" not in str(data)

    # Same entry again: no second event.
    await coordinator.async_request_poll()
    await hass.async_block_till_done()
    assert len(events) == 1


async def test_first_poll_fires_no_event_for_old_entries(
    hass: HomeAssistant, config_entry: MockConfigEntry, lock: FakeUltraLock
) -> None:
    events = async_capture_events(hass, EVENT_KEYPAD_ACTION)
    lock.log_entries = [
        {
            "index": 7,
            "timestamp": datetime(2026, 12, 1, 9, 30),
            "auth_id": (0x22).to_bytes(4, "little"),
            "name": "Keypad",
            "type": "KEYPAD_ACTION",
            "data": {"lock_action": "UNLOCK", "source": 0, "completion_status": "SUCCESS", "code_id": 8192},
        }
    ]
    inject(hass, service_info())
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert events == []
    assert config_entry.runtime_data._last_log_index == 7


# ---------------------------------------------------------------- diagnostics


async def test_diagnostics_hide_secrets(
    hass: HomeAssistant, hass_client, loaded_entry: MockConfigEntry, lock: FakeUltraLock
) -> None:
    lock.keypad_codes = [keypad_code(8192, 382915, "Family")]
    await loaded_entry.runtime_data.async_list_codes()
    diag = await get_diagnostics_for_config_entry(hass, hass_client, loaded_entry)
    text = str(diag)
    creds = loaded_entry.data[CONF_CREDENTIALS]
    for secret in (PIN, creds["client_private_key"], creds["auth_id"], creds["nuki_public_key"], "382915", "Family"):
        assert secret not in text
    assert ADDRESS not in text
    assert diag["status"]["lock_state"] == "LOCKED"


async def test_door_sensor_states(hass: HomeAssistant, loaded_entry: MockConfigEntry, lock: FakeUltraLock) -> None:
    registry = er.async_get(hass)
    sensor = registry.async_get_entity_id("sensor", DOMAIN, f"{ADDRESS}_door_sensor_state")
    door = registry.async_get_entity_id("binary_sensor", DOMAIN, f"{ADDRESS}_door")
    assert hass.states.get(sensor).state == "door_closed"
    assert hass.states.get(door).state == "off"

    # No door sensor paired with the lock (as reported by a real 5th gen lock).
    lock.door_sensor_state = "UNAVAILABLE"
    await loaded_entry.runtime_data.async_request_poll()
    await hass.async_block_till_done()
    assert hass.states.get(sensor).state == "unavailable"
    assert hass.states.get(door).state == "unavailable"


# ------------------------------------------------------------------ polling


async def test_timer_polls_without_advertisements(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_ble: list
) -> None:
    """Home Assistant forwards only changed advertisements: a timer reads the lock."""
    connections = len(fake_ble)
    # The lock keeps advertising in real life; here the test advertisement
    # would have expired after an hour.
    with patch(
        "custom_components.nuki_ble.coordinator.bluetooth.async_ble_device_from_address",
        return_value=BLEDevice(ADDRESS, "Nuki_TEST", None),
    ):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=61))
        await hass.async_block_till_done(wait_background_tasks=True)
    assert len(fake_ble) == connections + 1
    assert fake_ble[-1].is_connected is False


async def test_beacon_flag_rising_edge_polls(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_ble: list
) -> None:
    inject(hass, service_info(state_changed=False))
    await hass.async_block_till_done(wait_background_tasks=True)
    connections = len(fake_ble)
    # Past the cooldown between two reads.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=40))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(fake_ble) == connections
    inject(hass, service_info(state_changed=True))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(fake_ble) == connections + 1


async def test_linked_entity_change_triggers_poll(hass: HomeAssistant, credentials, fake_ble: list) -> None:
    hass.states.async_set("lock.matter_door", "locked")
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Front door",
        data={CONF_CREDENTIALS: asdict(credentials), CONF_SECURITY_PIN: PIN},
        options={OPT_TRIGGER_ENTITY: "lock.matter_door"},
    )
    entry.add_to_hass(hass)
    inject(hass, service_info())
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    connections = len(fake_ble)

    # Attributes only: no read.
    hass.states.async_set("lock.matter_door", "locked", {"changed_by": "x"})
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(fake_ble) == connections

    hass.states.async_set("lock.matter_door", "unlocked")
    await hass.async_block_till_done()
    assert len(fake_ble) == connections  # waits for the lock to log the action
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=40))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(fake_ble) == connections + 1


async def test_known_unmanaged_code_refused_without_connecting(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, lock: FakeUltraLock, fake_ble: list
) -> None:
    lock.keypad_codes = [keypad_code(8192, 382915, "Family")]
    await loaded_entry.runtime_data.async_list_codes()
    connections = len(fake_ble)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "disable_keypad_code", {"code_id": 8192}, blocking=True, return_response=True
        )
    assert len(fake_ble) == connections
    assert lock.keypad_codes[0]["enabled"] == 1


async def test_failed_connection_does_not_leave_a_stale_client(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_ble: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a failed connection, the next exchange starts from a fresh device."""
    coordinator = loaded_entry.runtime_data
    real = pyNukiBT.nuki.establish_connection
    failures = [BleakError("link lost")]

    async def flaky(*args, **kwargs):
        if failures:
            raise failures.pop()
        return await real(*args, **kwargs)

    monkeypatch.setattr(pyNukiBT.nuki, "establish_connection", flaky)
    with pytest.raises(BleakError):
        await coordinator.async_request_poll()
    await coordinator.async_request_poll()
    assert coordinator.data.status is not None


# ---------------------------------------------------------------- retries


async def test_failed_first_read_is_retried(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_ble: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read that fails at startup is retried after 1, then 2 minutes, not after the poll interval."""
    real = pyNukiBT.nuki.establish_connection
    failures = [TimeoutError(), TimeoutError()]

    async def flaky(*args, **kwargs):
        if failures:
            raise failures.pop()
        return await real(*args, **kwargs)

    monkeypatch.setattr(pyNukiBT.nuki, "establish_connection", flaky)
    inject(hass, service_info())
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    state_entity = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{ADDRESS}_lock_state")
    assert hass.states.get(state_entity).state == "unavailable"
    assert len(failures) == 1

    now = dt_util.utcnow()
    async_fire_time_changed(hass, now + timedelta(seconds=61))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert failures == []  # second attempt, failed too
    assert hass.states.get(state_entity).state == "unavailable"

    async_fire_time_changed(hass, now + timedelta(seconds=61 + 121))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(state_entity).state == "locked"

    # Once a read works, no more retries.
    connections = len(fake_ble)
    async_fire_time_changed(hass, now + timedelta(minutes=20))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(fake_ble) == connections


async def test_code_action_reads_the_state_when_it_is_stale(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_ble: list
) -> None:
    """The lock answered a keypad action although the last read failed: read the state right away."""
    coordinator = loaded_entry.runtime_data
    coordinator.data.status = None
    await hass.services.async_call(DOMAIN, "list_keypad_codes", {}, blocking=True, return_response=True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.data.status is not None


async def test_code_action_does_not_read_again_when_fresh(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, fake_ble: list
) -> None:
    connections = len(fake_ble)
    await hass.services.async_call(DOMAIN, "list_keypad_codes", {}, blocking=True, return_response=True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(fake_ble) == connections + 1


# ------------------------------------------------- listen-only receivers, saved state

LISTEN_ONLY = {"connectable": False, "source": "AA:BB:CC:DD:EE:99"}


async def test_state_is_saved_without_secrets(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, hass_storage: dict
) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=SAVE_DELAY + 1))
    await hass.async_block_till_done()
    saved = hass_storage[f"{DOMAIN}.{loaded_entry.entry_id}"]["data"]
    assert saved["status"]["lock_state"] == "LOCKED"
    assert saved["last_read"]
    assert set(saved) == {"last_log_index", "status", "last_read", "last_author"}
    assert PIN not in json.dumps(saved)


async def test_listen_only_receiver_keeps_the_saved_state(
    hass: HomeAssistant, config_entry: MockConfigEntry, fake_ble: list, hass_storage: dict
) -> None:
    """Only a listen-only proxy hears the lock: no connection, last state shown."""
    hass_storage[f"{DOMAIN}.{config_entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{config_entry.entry_id}",
        "data": {
            "last_log_index": 3,
            "status": SAVED_STATUS,
            "last_read": "2026-12-16T20:00:00+00:00",
            "last_author": "Family",
        },
    }
    paired = len(fake_ble)  # the pairing done by the fixture
    inject(hass, service_info(rssi=-58, **LISTEN_ONLY))
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert config_entry.state is ConfigEntryState.LOADED
    assert len(fake_ble) == paired  # nothing can connect

    assert hass.states.get("sensor.front_door_lock_state").state == "locked"
    assert hass.states.get("sensor.front_door_battery").state == "80"
    assert hass.states.get("sensor.front_door_last_action_by").state == "Family"
    assert hass.states.get("sensor.front_door_last_read").state == "2026-12-16T20:00:00+00:00"

    registry = er.async_get(hass)
    rssi_id = registry.async_get_entity_id("sensor", DOMAIN, f"{ADDRESS}_rssi")
    registry.async_update_entity(rssi_id, disabled_by=None)
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    rssi = hass.states.get(rssi_id)
    assert rssi.state == "-58"
    assert rssi.attributes["connectable_rssi"] is None

    # A receiver that can connect hears it too: the retry reads the lock.
    inject(hass, service_info(rssi=-75))
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(fake_ble) > paired
    assert hass.states.get("sensor.front_door_last_read").state != "2026-12-16T20:00:00+00:00"


async def test_broken_saved_state_is_ignored(
    hass: HomeAssistant, config_entry: MockConfigEntry, hass_storage: dict
) -> None:
    hass_storage[f"{DOMAIN}.{config_entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{config_entry.entry_id}",
        "data": {"status": {"lock_state": "LOCKED", "unknown": 1}, "last_read": "not a date"},
    }
    inject(hass, service_info(**LISTEN_ONLY))
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.front_door_lock_state").state == "unavailable"


SAVED_STATUS = {
    "nuki_state": "DOOR_MODE",
    "lock_state": "LOCKED",
    "trigger": "MANUAL",
    "door_sensor_state": None,
    "battery_percentage": 80,
    "battery_critical": False,
    "battery_charging": False,
    "keypad_battery_critical": False,
    "door_sensor_battery_critical": None,
    "last_lock_action": "LOCK",
    "last_lock_action_trigger": "MANUAL",
    "last_lock_action_completion_status": "SUCCESS",
    "current_time": "2026-12-16T20:00:00+00:00",
}
