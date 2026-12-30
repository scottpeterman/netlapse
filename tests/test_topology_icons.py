from pathlib import Path

import pytest

import netlapse
from netlapse.topology import icons
from netlapse.topology.icons import MODEL_ICONS, PLATFORM_ICONS, ROLE_ICONS, UNKNOWN, icon_for

ICON_DIR = Path(netlapse.__file__).parent / "web" / "static" / "topology" / "icons"


def test_every_icon_ships():
    used = {i for t in (MODEL_ICONS, ROLE_ICONS, PLATFORM_ICONS) for _, i in t} | {UNKNOWN}
    assert not [i for i in used if not (ICON_DIR / i).is_file()]


@pytest.mark.parametrize("model,role,platform,want", [
    ("DCS-7050CX3-32S", "leaf", "Arista EOS", icons.FABRIC),
    ("DCS-7280CR3-32P4", "edge", "Arista EOS", icons.CHASSIS),
    ("qfx5120-48y", "tor", "Juniper Junos", icons.FABRIC),
    ("qfx10002-36q", "core", "Juniper Junos", icons.CHASSIS),
    ("mx204", "edge", "Juniper Junos", icons.ROUTER),
    ("mx10003", "edge", "Juniper Junos", icons.BIG_ROUTER),
    ("ex3400-48t", "", "Juniper Junos", icons.L3),
    ("srx345", "", "Juniper Junos", icons.FIREWALL),
    ("N9K-C9300v", "", "Cisco NX-OS", icons.N7K),
    ("Nexus9000 C93180YC-FX", "", "Cisco NX-OS", icons.N7K),
    ("C9300-48P", "", "Cisco IOS-XE", icons.L3),
    ("", "edge-router", "Arista EOS", icons.ROUTER),        # no version capture: the role decides
    ("", "tor_switch", "Juniper Junos", icons.FABRIC),
    ("", "", "Juniper Junos", icons.FABRIC),
    ("", "storage", "Cisco IOS-XR", icons.BIG_ROUTER),      # "storage" holds "tor", not as a word
    ("", "", "", UNKNOWN),
])
def test_icon_for(model, role, platform, want):
    assert icon_for(model, role, platform) == want
