"""Pairing credentials: creation, storage (mode 0600) and loading.

The file holds the client private key and the auth id: whoever has it can
talk to the lock as this client. It never holds the security PIN.
"""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from nacl.public import PrivateKey
from pyNukiBT import NukiConst

from .device import NukiBleDevice

DEFAULT_DIR = Path(os.environ.get("NUKI_BLE_HOME", Path.home() / ".config" / "nuki-ble"))
DEFAULT_CLIENT_NAME = "Home Assistant"


@dataclass
class Credentials:
    """Everything needed to talk to a paired lock, except the security PIN."""

    address: str
    client_name: str
    app_id: int
    client_public_key: str
    client_private_key: str
    auth_id: str | None = None
    nuki_public_key: str | None = None
    device_type: str | None = None

    @classmethod
    def new(cls, address: str, client_name: str = DEFAULT_CLIENT_NAME) -> Credentials:
        """Generate a fresh key pair and app id for a new pairing."""
        if len(client_name.encode("utf-8")) > 32:
            raise ValueError("The client name is limited to 32 bytes")
        key = PrivateKey.generate()
        return cls(
            address=address.upper(),
            client_name=client_name,
            # Random non-zero 32-bit id, as the Nuki app does.
            app_id=secrets.randbelow(0xFFFFFFFE) + 1,
            client_public_key=bytes(key.public_key).hex(),
            client_private_key=bytes(key).hex(),
        )

    @property
    def paired(self) -> bool:
        return bool(self.auth_id and self.nuki_public_key)

    def device(self, allow_lock_actions: bool = False, **kwargs: Any) -> NukiBleDevice:
        """Create the device object for these credentials."""
        return NukiBleDevice(
            self.address,
            bytes.fromhex(self.auth_id) if self.auth_id else None,
            bytes.fromhex(self.nuki_public_key) if self.nuki_public_key else None,
            bytes.fromhex(self.client_public_key),
            bytes.fromhex(self.client_private_key),
            self.app_id,
            self.client_name,
            # Never BRIDGE: on locks that have this type, pairing a new bridge
            # replaces the existing one. Ultra locks ignore the type.
            client_type=NukiConst.NukiClientType.APP,
            allow_lock_actions=allow_lock_actions,
            **kwargs,
        )

    def update_from_pairing(self, result: dict[str, bytes], device: NukiBleDevice) -> None:
        self.auth_id = result["auth_id"].hex()
        self.nuki_public_key = result["nuki_public_key"].hex()
        self.device_type = str(device.device_type) if device.device_type is not None else None

    # ----------------------------------------------------------------- files

    @staticmethod
    def default_path(address: str) -> Path:
        return DEFAULT_DIR / f"{address.upper().replace(':', '')}.json"

    def save(self, path: Path | None = None) -> Path:
        path = path or self.default_path(self.address)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(asdict(self), handle, indent=2)
        os.replace(tmp, path)
        os.chmod(path, 0o600)
        return path

    @classmethod
    def load(cls, path: Path) -> Credentials:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return cls(**data)

    def redacted(self) -> dict[str, Any]:
        """Content safe to print: no private key, auth id shortened."""
        return {
            "address": self.address,
            "client_name": self.client_name,
            "app_id": self.app_id,
            "device_type": self.device_type,
            "paired": self.paired,
            "auth_id": f"{self.auth_id[:2]}…" if self.auth_id else None,
        }
