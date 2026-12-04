from __future__ import annotations

import pyNukiBT.nuki
import pytest
from bleak.backends.device import BLEDevice

from nuki_ble_lib import Credentials

from .fake_lock import FakeClient, FakeUltraLock

ADDRESS = "AA:BB:CC:DD:EE:01"


@pytest.fixture
def lock() -> FakeUltraLock:
    return FakeUltraLock()


@pytest.fixture
def fake_ble(monkeypatch: pytest.MonkeyPatch, lock: FakeUltraLock) -> list[FakeClient]:
    """Route pyNukiBT connections to the simulated lock."""
    clients: list[FakeClient] = []

    async def _establish_connection(_client_cls, _device, _name, *args, **kwargs):
        client = FakeClient(lock)
        clients.append(client)
        return client

    monkeypatch.setattr(pyNukiBT.nuki, "establish_connection", _establish_connection)
    return clients


@pytest.fixture
def ble_device() -> BLEDevice:
    return BLEDevice(ADDRESS, "Nuki_TEST", None)


@pytest.fixture
async def paired(fake_ble, lock, ble_device) -> Credentials:
    """Credentials of a client already paired with the simulated lock."""
    creds = Credentials.new(ADDRESS, "Test client")
    device = creds.device(ble_device=ble_device)
    result = await device.pair(security_pin=lock.security_pin)
    creds.update_from_pairing(result, device)
    return creds
