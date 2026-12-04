"""Find Nuki devices from their BLE advertisements (passive, no connection).

A Nuki device advertises an Apple iBeacon (manufacturer id 76, type 0x02)
whose last byte is the signal power; bit 0 of that byte is set when the lock
state changed and not yet been read ("state changed" flag). In pairing mode
it also advertises its pairing service: ``a92ee100-…`` for generations 1 to 4,
``a92ee300-…`` for the Smart Lock Ultra / 5th generation.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from pyNukiBT import NukiLockConst, NukiOpenerConst, NukiUltraConst

APPLE_MANUFACTURER_ID = 76
IBEACON_TYPE = 0x02

PAIRING_SERVICES = {
    NukiLockConst.BLE_PAIRING_SERVICE: "smart lock (gen 1-4)",
    NukiUltraConst.BLE_PAIRING_SERVICE: "smart lock ultra / 5th gen",
    NukiOpenerConst.BLE_PAIRING_SERVICE: "opener",
}
KEYTURNER_UUIDS = {
    NukiLockConst.BLE_SERVICE.replace("-", ""),
    NukiOpenerConst.BLE_SERVICE.replace("-", ""),
}


@dataclass(frozen=True)
class NukiAdvertisement:
    address: str
    name: str | None
    rssi: int | None
    pairing_mode: bool
    kind: str | None
    state_changed: bool | None


def parse_beacon(manufacturer_data: dict[int, bytes]) -> tuple[bool, bool | None]:
    """Return (is_nuki_beacon, state_changed) from manufacturer data."""
    data = manufacturer_data.get(APPLE_MANUFACTURER_ID)
    if not data or data[0] != IBEACON_TYPE or len(data) < 23:
        return False, None
    uuid_hex = data[2:18].hex()
    is_nuki = uuid_hex in KEYTURNER_UUIDS
    return is_nuki, bool(data[-1] & 0x01)


def parse_advertisement(address: str, name: str | None, adv: Any) -> NukiAdvertisement | None:
    """Turn a bleak advertisement into a :class:`NukiAdvertisement`, or None if not a Nuki."""
    uuids = {u.lower() for u in (adv.service_uuids or [])} | {u.lower() for u in (adv.service_data or {})}
    kind = None
    for service, label in PAIRING_SERVICES.items():
        if service in uuids:
            kind = label
    is_beacon, state_changed = parse_beacon(adv.manufacturer_data or {})
    looks_like_nuki = bool(name and name.lower().startswith("nuki"))
    if not (kind or is_beacon or looks_like_nuki):
        return None
    return NukiAdvertisement(
        address=address,
        name=name,
        rssi=getattr(adv, "rssi", None),
        pairing_mode=kind is not None,
        kind=kind,
        state_changed=state_changed,
    )


async def discover(timeout: float = 10.0) -> list[NukiAdvertisement]:
    """Scan for ``timeout`` seconds and return the Nuki devices seen."""
    from bleak import BleakScanner

    found: dict[str, NukiAdvertisement] = {}

    def _callback(device: Any, adv: Any) -> None:
        parsed = parse_advertisement(device.address, adv.local_name or device.name, adv)
        if parsed is None:
            return
        previous = found.get(device.address)
        if previous and previous.pairing_mode and not parsed.pairing_mode:
            parsed = NukiAdvertisement(**{**parsed.__dict__, "pairing_mode": True, "kind": previous.kind})
        found[device.address] = parsed

    async with BleakScanner(detection_callback=_callback):
        await asyncio.sleep(timeout)
    return sorted(found.values(), key=lambda a: (a.rssi is None, -(a.rssi or 0)))


async def find_ble_device(address: str, timeout: float = 20.0) -> Any:
    """Return the bleak ``BLEDevice`` for ``address`` (scan stopped afterwards).

    On BlueZ, prefer :func:`ble_device_session`: once the scan stops, BlueZ
    forgets unpaired devices and connecting fails with "device disappeared".
    """
    from bleak import BleakScanner

    device = await BleakScanner.find_device_by_address(address, timeout=timeout)
    if device is None:
        raise LookupError(f"Device {address} not seen within {timeout:.0f} s")
    return device


@contextlib.asynccontextmanager
async def ble_device_session(address: str, timeout: float = 20.0) -> AsyncIterator[Any]:
    """Scan until ``address`` is seen and keep scanning while the block runs.

    Yields the bleak ``BLEDevice``. Keeping the scanner running is what Home
    Assistant does too: BlueZ then keeps the device known while the
    connection is being established.
    """
    from bleak import BleakScanner

    wanted = address.upper()
    seen: asyncio.Future[Any] = asyncio.get_running_loop().create_future()

    def _callback(device: Any, _adv: Any) -> None:
        if device.address.upper() == wanted and not seen.done():
            seen.set_result(device)

    async with BleakScanner(detection_callback=_callback):
        try:
            device = await asyncio.wait_for(seen, timeout)
        except TimeoutError as exc:
            raise LookupError(f"Device {address} not seen within {timeout:.0f} s") from exc
        yield device
