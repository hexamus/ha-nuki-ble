"""Print the packages Home Assistant's Bluetooth needs in tests.

pytest-homeassistant-custom-component installs Home Assistant itself, but
not the requirements of its integrations. The integration tests load
``bluetooth`` (and ``ibeacon`` reacts to the lock's iBeacon), so install the
exact versions that this Home Assistant release declares.
"""

import json
from pathlib import Path

import homeassistant.components

COMPONENTS = ("bluetooth", "usb", "ibeacon")

root = Path(homeassistant.components.__file__).parent
requirements: list[str] = []
for name in COMPONENTS:
    requirements += json.loads((root / name / "manifest.json").read_text())["requirements"]
print("\n".join(requirements))
