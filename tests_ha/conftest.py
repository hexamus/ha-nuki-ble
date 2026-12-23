"""Home Assistant tests: the integration against the simulated lock."""

from __future__ import annotations

import time
from dataclasses import asdict

import pyNukiBT.nuki
import pytest
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak, async_get_advertisement_callback
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nuki_ble.const import CONF_CREDENTIALS, CONF_SECURITY_PIN, DOMAIN
from custom_components.nuki_ble.nuki_ble_lib import Credentials
from tests.fake_lock import FakeClient, FakeUltraLock

ADDRESS = "AA:BB:CC:DD:EE:01"
NAME = "Nuki_TEST"
PIN = "123456"
ULTRA_PAIRING_SERVICE = "a92ee300-5501-11e4-916c-0800200c9a66"
KEYTURNER_UUID = bytes.fromhex("a92ee200550111e4916c0800200c9a66")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load the integration from custom_components."""


@pytest.fixture(autouse=True)
async def bluetooth_mocked(hass: HomeAssistant, mock_bluetooth: None) -> None:
    """Home Assistant's Bluetooth, without adapters or scanner."""
    assert await async_setup_component(hass, "bluetooth", {})
    await hass.async_block_till_done()


@pytest.fixture
def lock() -> FakeUltraLock:
    return FakeUltraLock()


@pytest.fixture
def fake_ble(monkeypatch: pytest.MonkeyPatch, lock: FakeUltraLock) -> list[FakeClient]:
    clients: list[FakeClient] = []

    async def _establish_connection(_client_cls, _device, _name, *args, **kwargs):
        client = FakeClient(lock)
        clients.append(client)
        return client

    monkeypatch.setattr(pyNukiBT.nuki, "establish_connection", _establish_connection)
    return clients


def service_info(
    *,
    pairing: bool = False,
    state_changed: bool = False,
    address: str = ADDRESS,
    rssi: int = -60,
    connectable: bool = True,
    source: str = "local",
) -> BluetoothServiceInfoBleak:
    beacon = bytes([0x02, 0x15]) + KEYTURNER_UUID + b"\x00\x01\x00\x02" + bytes([0xC4 | int(state_changed)])
    manufacturer_data = {76: beacon}
    service_data = {ULTRA_PAIRING_SERVICE: b"\x00"} if pairing else {}
    advertisement = AdvertisementData(
        local_name=NAME,
        manufacturer_data=manufacturer_data,
        service_data=service_data,
        service_uuids=[],
        tx_power=None,
        rssi=rssi,
        platform_data=(),
    )
    return BluetoothServiceInfoBleak(
        name=NAME,
        address=address,
        rssi=rssi,
        manufacturer_data=manufacturer_data,
        service_data=service_data,
        service_uuids=[],
        source=source,
        device=BLEDevice(address, NAME, None),
        advertisement=advertisement,
        connectable=connectable,
        time=time.monotonic(),
        tx_power=None,
    )


def inject(hass: HomeAssistant, info: BluetoothServiceInfoBleak) -> None:
    async_get_advertisement_callback(hass)(info)


@pytest.fixture
async def credentials(hass: HomeAssistant, fake_ble, lock: FakeUltraLock) -> Credentials:
    """Credentials of Home Assistant already paired with the simulated lock."""
    creds = Credentials.new(ADDRESS, "Home Assistant")
    device = creds.device(ble_device=BLEDevice(ADDRESS, NAME, None))
    result = await device.pair(security_pin=lock.security_pin)
    creds.update_from_pairing(result, device)
    await device.disconnect()
    return creds


@pytest.fixture
def config_entry(hass: HomeAssistant, credentials: Credentials) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="Front door",
        data={CONF_CREDENTIALS: asdict(credentials), CONF_SECURITY_PIN: PIN},
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def loaded_entry(hass: HomeAssistant, config_entry: MockConfigEntry) -> MockConfigEntry:
    """Entry set up, first poll done."""
    inject(hass, service_info())
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return config_entry
