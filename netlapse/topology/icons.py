"""
Which icon a device gets on the map.

The icons and most of the pattern table come from Secure Cartography. The
order is what the device is, then what it's used for, then who made it:

  1. model    from its version or inventory capture (DCS-7280, QFX5120, MX204)
  2. role     DCIM role (router, spine, leaf, firewall, ...)
  3. platform DCIM platform (EOS, Junos, IOS-XE, ...)

First match in a table wins, so specific patterns come before general ones.
Files are in web/static/topology/icons.
"""

from __future__ import annotations

import re

CHASSIS, L3, L2 = "mulitswitch_device.jpg", "layer_3_switch.jpg", "workgroup_switch.jpg"
FABRIC = "virtual_layer_switch.jpg"
ROUTER, BIG_ROUTER, OLD_ROUTER = "router.jpg", "carrier_routing_system.jpg", "7500ars_(7513).jpg"
FIREWALL, PIX = "firewall.jpg", "pix_firewall.jpg"
N7K, N5K, N2K = "Nexus_7000.jpg", "Nexus_5000.jpg", "Nexus_2000.jpg"
WLC, AP, VOICE, PHONE, ATA = "wlan_controller.jpg", "accesspoint.jpg", "voice_router.jpg", "ip_phone.jpg", "ata.jpg"
SERVER, UNIX, TOWER = "server_switch.jpg", "sun_workstation.jpg", "ibm_tower.jpg"
UNKNOWN = "generic_processor.jpg"

# Case-insensitive substrings of the model.
MODEL_ICONS = (
    # Nexus first: N9K-C9300v also reads as a Catalyst 9300
    ("Nexus 9", N7K), ("Nexus9", N7K), ("N9K", N7K), ("Nexus 7", N7K), ("Nexus7", N7K), ("N7K", N7K),
    ("Nexus 5", N5K), ("Nexus5", N5K), ("N5K", N5K), ("Nexus 3", N5K), ("Nexus3", N5K), ("N3K", N5K),
    ("Nexus 2", N2K), ("Nexus2", N2K), ("N2K", N2K),

    ("C9800", WLC), ("AIR-CT", WLC), ("WLC", WLC), ("AIR-AP", AP), ("AIR-CAP", AP), ("Aironet", AP),
    ("C9600", CHASSIS), ("C9500", CHASSIS), ("C9400", L3), ("C9300", L3), ("C9200", L2),
    ("C3850", L3), ("C3750", L3), ("C3650", L3), ("C3560", L3), ("C2960", L2),
    ("C6509", CHASSIS), ("C6500", CHASSIS), ("C4500", L3),
    ("VG202", VOICE), ("VG310", VOICE), ("VG400", VOICE), ("VG450", VOICE), ("CP-", PHONE), ("ATA19", ATA),
    ("UCS", SERVER),
    ("ISR4", ROUTER), ("ISR 4", ROUTER), ("ASR1", BIG_ROUTER), ("ASR 1", BIG_ROUTER), ("ASR9", BIG_ROUTER),
    ("ASR 9", BIG_ROUTER), ("CSR1000", ROUTER), ("C8000V", ROUTER), ("CISCO2", ROUTER), ("CISCO3", ROUTER),
    ("7206", OLD_ROUTER), ("vios_l2", L3), ("IOSvL2", L3), ("IOSv", ROUTER),
    ("ASA55", PIX), ("ASA 55", PIX), ("ASAv", PIX), ("Firepower", FIREWALL), ("FTD", FIREWALL),

    ("DCS-7800", CHASSIS), ("DCS-7500", CHASSIS), ("DCS-7300", CHASSIS), ("DCS-7280", CHASSIS),
    ("DCS-7", FABRIC), ("CCS-7", FABRIC), ("vEOS", FABRIC), ("cEOS", FABRIC),

    ("QFX10", CHASSIS), ("QFX", FABRIC), ("EX9", CHASSIS), ("EX4", FABRIC), ("EX3", L3), ("EX2", L2),
    ("MX960", BIG_ROUTER), ("MX480", BIG_ROUTER), ("MX240", BIG_ROUTER), ("MX2010", BIG_ROUTER),
    ("MX2020", BIG_ROUTER), ("MX10", BIG_ROUTER), ("PTX", BIG_ROUTER), ("MX", ROUTER), ("ACX", ROUTER),
    ("SRX", FIREWALL),

    ("PA-", FIREWALL), ("FortiGate", FIREWALL), ("FGT", FIREWALL),
    ("ProCurve", L2),
)

# Whole words of the role: "leaf", "edge-router", "oob_switch".
ROLE_ICONS = (
    ({"firewall", "fw"}, FIREWALL),
    ({"ap", "wireless", "wifi", "accesspoint"}, AP),
    ({"wlc"}, WLC),
    ({"router", "rtr", "edge", "wan", "border", "peering", "transit", "pe", "ce", "cpe"}, ROUTER),
    ({"core", "spine", "superspine"}, CHASSIS),
    ({"leaf", "tor", "agg", "aggregation"}, FABRIC),
    ({"distribution", "dist"}, L3),
    ({"access", "oob", "mgmt", "management"}, L2),
    ({"server", "hypervisor"}, SERVER),
    ({"console", "ts"}, UNKNOWN),
    ({"switch"}, L3),
)

PLATFORM_ICONS = (
    ("NX-OS", N5K), ("NXOS", N5K), ("IOS-XR", BIG_ROUTER), ("IOS XR", BIG_ROUTER), ("IOSXR", BIG_ROUTER),
    ("IOS-XE", ROUTER), ("IOS XE", ROUTER), ("IOSXE", ROUTER), ("AIREOS", WLC),
    ("ASA", PIX), ("FTD", FIREWALL), ("PAN-OS", FIREWALL), ("PANOS", FIREWALL), ("Palo Alto", FIREWALL),
    ("Forti", FIREWALL), ("EOS", FABRIC), ("Arista", FABRIC), ("Junos", FABRIC), ("Juniper", FABRIC),
    ("ProCurve", L2), ("Aruba", L3), ("AOS-CX", L3), ("Comware", L3), ("IOS", L3), ("Cisco", L3),
    ("ESXi", SERVER), ("VMware", SERVER), ("Windows", TOWER), ("Linux", UNIX), ("Ubuntu", UNIX), ("Debian", UNIX),
)


def _match(text: str, table) -> str:
    low = (text or "").lower()
    return next((icon for pat, icon in table if pat.lower() in low), "") if low else ""


def icon_for(model: str = "", role: str = "", platform: str = "") -> str:
    """File name of the icon for a device. Always returns one."""
    words = set(re.split(r"[^a-z0-9]+", (role or "").lower()))
    return (_match(model, MODEL_ICONS)
            or next((icon for names, icon in ROLE_ICONS if names & words), "")
            or _match(platform, PLATFORM_ICONS)
            or UNKNOWN)
