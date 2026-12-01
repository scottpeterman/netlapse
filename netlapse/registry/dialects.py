"""
Built-in CLI dialects — platforms whose syntax differs from the default
(Cisco-style) commands, translated without any captures.yaml entry.

A capture's `default` command is looked up here for the device's platform
slug; a known command is swapped for that platform's equivalent and anything
else passes through unchanged. An explicit per-platform key in captures.yaml
(or a job's command_map) always wins over this table, so an operator can
still override any of it.

Translations are exact matches on the whitespace-normalized default command,
so a user-defined capture with its own command is never rewritten unless it
is one of these.
"""

from __future__ import annotations

from typing import Dict, List, Optional

DIALECTS: Dict[str, Dict[str, str]] = {
    # HPE Comware 5/7 (and H3C): display-verb CLI.
    "hp_comware": {
        "show running-config": "display current-configuration",
        "show version": "display version",
        "show ip arp": "display arp",
        "show ip bgp summary": "display bgp peer ipv4",
        "show interfaces": "display interface",
        "show ip route": "display ip routing-table",
        "show ip ospf neighbor": "display ospf peer",
        "show mac address-table": "display mac-address",
        "show ip interface brief": "display ip interface",
        # verbose: Comware 7's plain form is a terse summary. Comware 5's
        # plain form already has the detail; the template reads both shapes.
        "show lldp neighbors detail": "display lldp neighbor-information verbose",
    },
    # ArubaOS-Switch (ProCurve, ProVision). show running-config, show
    # interfaces, show ip route and show ip ospf neighbor run as-is.
    "hp_procurve": {
        "show ip arp": "show arp",
        "show mac address-table": "show mac-address",
        "show ip interface brief": "show ip",
        "show lldp neighbors detail": "show lldp info remote-device detail",
    },
    # ArubaOS-CX. The all-vrfs forms are what the templates are written for.
    # No ip-interfaces template: addresses come from `show interface`.
    "aruba_aoscx": {
        "show ip arp": "show arp all-vrfs",
        "show ip bgp summary": "show bgp all-vrfs all summary",
        "show interfaces": "show interface",
        "show ip route": "show ip route all-vrfs",
        "show ip ospf neighbor": "show ip ospf neighbors all-vrfs",
        "show mac address-table": "show mac-address-table",
        "show lldp neighbors detail": "show lldp neighbor-info detail",
    },
}


def translate(commands: List[str], platform_slug: Optional[str]) -> List[str]:
    """Default commands → this platform's dialect (unknown commands unchanged)."""
    table = DIALECTS.get(platform_slug or "")
    if not table:
        return commands
    return [table.get(" ".join(c.split()), c) for c in commands]
