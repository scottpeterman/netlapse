"""
HPE / Aruba support: ArubaOS-CX (aruba_aoscx), ArubaOS-Switch / ProCurve
(hp_procurve) and Comware (hp_comware).

Commands come from the shipped captures.yaml through the resolver, which is
where the built-in dialects (registry/dialects.py) apply. Each one is run
through ParseEngine the same way the scheduler does it (platform + command
filter, then vendor fallback) against the shipped tfsm_templates.db, and must
land on the intended template. Fixtures: tests/fixtures/hpe (see its README).
"""

from pathlib import Path

import pytest

from netlapse.dcim import NetlapseDB
from netlapse.dcim.map_importer import parse_platform
from netlapse.parser.engine import ParseEngine
from netlapse.registry.loader import load_catalog
from netlapse.registry.resolver import resolve_commands
from netlapse.ssh.client import filter_ansi_sequences
from netlapse.topology.lldp import normalize_records

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).resolve().parent / "fixtures" / "hpe"
DB = ROOT / "tfsm_templates.db"

pytestmark = pytest.mark.skipif(not DB.exists(), reason="tfsm_templates.db not in repo root")


@pytest.fixture(scope="module")
def engine():
    return ParseEngine(db_path=str(DB))


@pytest.fixture(scope="module")
def catalog():
    return load_catalog(ROOT / "netlapse" / "definitions")


def parse(engine, profile, command, text):
    """Scheduler path: specific filter first, vendor fallback second."""
    r = engine.parse(text, profile, command)
    if not r.success:
        r = engine.parse_vendor_fallback(text, profile)
    return r


# (platform, capture slug, fixture, expected template, min records)
CASES = [
    ("hp_comware", "arp-table", "hp_comware_display_arp", "hp_comware_display_arp", 3),
    ("hp_comware", "bgp-summary", "hp_comware_display_bgp_peer_ipv4", "hp_comware_display_bgp_peer_ipv4", 5),
    ("hp_comware", "interface-status", "hp_comware_display_interface", "hp_comware_display_interface", 4),
    ("hp_comware", "route-table", "hp_comware_display_ip_routing-table", "hp_comware_display_ip_routing-table", 31),
    ("hp_comware", "mac-table", "hp_comware_display_mac-address", "hp_comware_display_mac-address", 4),
    ("hp_comware", "ip-interfaces", "hp_comware_display_ip_interface", "hp_comware_display_ip_interface", 5),
    ("hp_comware", "lldp-neighbors", "hp_comware_display_lldp_neighbor-information_verbose",
     "hp_comware_display_lldp_neighbor-information_verbose", 4),
    ("hp_comware", "lldp-neighbors", "hp_comware_lldp_comware5_live",
     "hp_comware_display_lldp_neighbor-information_verbose", 2),
    ("hp_comware", "lldp-neighbors", "hp_comware_lldp_comware7_verbose_live",
     "hp_comware_display_lldp_neighbor-information_verbose", 1),
    ("hp_procurve", "arp-table", "hp_procurve_show_arp", "hp_procurve_show_arp", 3),
    ("hp_procurve", "interface-status", "hp_procurve_show_interfaces", "hp_procurve_show_interfaces", 24),
    ("hp_procurve", "route-table", "hp_procurve_show_ip_route", "hp_procurve_show_ip_route", 4),
    ("hp_procurve", "mac-table", "hp_procurve_show_mac-address", "hp_procurve_show_mac-address", 4),
    ("hp_procurve", "ip-interfaces", "hp_procurve_show_ip", "hp_procurve_show_ip", 3),
    ("hp_procurve", "lldp-neighbors", "hp_procurve_show_lldp_info_remote-device_detail",
     "hp_procurve_show_lldp_info_remote-device_detail", 5),
    ("hp_procurve", "lldp-neighbors", "hp_procurve_lldp_all802_live",
     "hp_procurve_show_lldp_info_remote-device_detail", 1),
    ("aruba_aoscx", "arp-table", "aruba_aoscx_show_arp_all-vrfs", "aruba_aoscx_show_arp_all-vrfs", 2),
    ("aruba_aoscx", "bgp-summary", "aruba_aoscx_show_bgp_all-vrfs_all_summary",
     "aruba_aoscx_show_bgp_all-vrfs_all_summary", 4),
    ("aruba_aoscx", "interface-status", "aruba_aoscx_show_interface", "aruba_aoscx_show_interface", 2),
    ("aruba_aoscx", "route-table", "aruba_aoscx_show_ip_route_all-vrfs", "aruba_aoscx_show_ip_route_all-vrfs", 14),
    ("aruba_aoscx", "mac-table", "aruba_aoscx_show_mac-address-table", "aruba_aoscx_show_mac-address-table", 6),
    ("aruba_aoscx", "lldp-neighbors", "aruba_aoscx_show_lldp_neighbor-info_detail",
     "aruba_aoscx_show_lldp_neighbors-info_detail", 6),
    ("aruba_aoscx", "lldp-neighbors", "aruba_aoscx_lldp_empty_mgmt_live",
     "aruba_aoscx_show_lldp_neighbors-info_detail", 1),
]


@pytest.mark.parametrize("platform,capture,fixture,template,min_records", CASES,
                         ids=[f"{c[0]}-{c[2]}" for c in CASES])
def test_capture_command_parses_with_intended_template(engine, catalog, platform, capture,
                                                       fixture, template, min_records):
    cap = catalog.captures[capture]
    command = resolve_commands(cap.command["default"], cap.command_map_json(), platform)[0]
    r = engine.parse((FIX / f"{fixture}.txt").read_text(), platform, command)
    assert r.success, f"{command!r} on {platform}: no parse (best {r.template}, {r.score})"
    assert r.template == template
    assert r.record_count >= min_records


def test_comware_prompts_are_stripped_before_parsing(engine):
    body = (FIX / "hp_comware_display_arp.txt").read_text().strip("\n")
    bare = engine.parse(body, "hp_comware", "display arp")
    for wrapped in (f"<lab-core1>display arp\n{body}\n<lab-core1>\n",
                    f"[lab-core1]display arp\n{body}\n[lab-core1]\n"):
        r = engine.parse(wrapped, "hp_comware", "display arp")
        assert r.success and r.records == bare.records


def test_clean_output_strips_comware_prompts_and_keeps_existing_shapes():
    clean = ParseEngine._clean_output
    assert clean("<lab-core1>display arp\nrow\n<lab-core1>\n") == "row"
    assert clean("[lab-core1]display arp\nrow\n[lab-core1]\n") == "row"
    assert clean("lab-sw01#show arp\nrow\nlab-sw01#\n") == "row"
    assert clean("user@lab-r1> show arp\nrow\n\nuser@lab-r1> \n") == "row"


def test_vendor_fallback_for_hp_stays_inside_the_family(engine):
    # "hp" is too short for the filter (terms <= 2 chars are dropped); the
    # fallback used to score every template in the DB and pick e.g. a
    # broadcom template for ProCurve output.
    text = (FIX / "hp_procurve_show_mac-address.txt").read_text()
    r = engine.parse_vendor_fallback(text, "hp_procurve")
    assert r.success and r.template.startswith("hp_procurve_")
    r = engine.parse_vendor_fallback((FIX / "hp_comware_display_arp.txt").read_text(), "hp_comware")
    assert r.success and r.template.startswith("hp_comware_")


def _claims(engine, platform, command, fixture):
    r = engine.parse((FIX / f"{fixture}.txt").read_text(), platform, command)
    assert r.success
    return {c.local_port: c for c in normalize_records(r.records)}


def test_comware5_lldp_keeps_every_neighbor(engine):
    # The ntc template recorded only on "Maximum frame size"; the first
    # neighbor here has none and was swallowed by the second.
    c = _claims(engine, "hp_comware", "display lldp neighbor-information verbose",
                "hp_comware_lldp_comware5_live")
    assert set(c) == {"GigabitEthernet1/0/47", "GigabitEthernet1/0/48"}
    assert (c["GigabitEthernet1/0/47"].remote_name, c["GigabitEthernet1/0/47"].remote_ip) == ("lab-sw01", "192.0.2.74")
    assert (c["GigabitEthernet1/0/48"].remote_name, c["GigabitEthernet1/0/48"].remote_port) == ("lab-sw2", "1/1/2")


def test_procurve_all802_mgmt_address_is_not_an_ip(engine):
    c = _claims(engine, "hp_procurve", "show lldp info remote-device detail", "hp_procurve_lldp_all802_live")
    assert c["48"].remote_name == "lab-exos1"
    assert c["48"].remote_port == "3:8"
    assert c["48"].remote_ip == ""


def test_procurve_ipv4_mgmt_address_still_captured(engine):
    c = _claims(engine, "hp_procurve", "show lldp info remote-device detail",
                "hp_procurve_show_lldp_info_remote-device_detail")
    assert (c["A9"].remote_name, c["A9"].remote_port, c["A9"].remote_ip) == ("SWITCH-1", "1/1/12", "192.0.2.12")


def test_aoscx_lldp_remote_port_is_port_id_not_description(engine):
    c = _claims(engine, "aruba_aoscx", "show lldp neighbor-info detail",
                "aruba_aoscx_show_lldp_neighbor-info_detail")
    assert (c["1/1/52"].remote_name, c["1/1/52"].remote_port) == ("rtr-agg-0620-a", "1/1/1")
    # AP: Port-ID is its MAC, Port-Desc "eth0" is kept as the description
    assert c["1/1/1"].remote_port == "70:3a:0e:cd:41:fe"
    assert c["1/1/1"].remote_port_desc == "eth0"


def test_aoscx_lldp_empty_fields_do_not_fail_the_parse(engine):
    c = _claims(engine, "aruba_aoscx", "show lldp neighbor-info detail", "aruba_aoscx_lldp_empty_mgmt_live")
    assert c["1/1/7"].remote_name == "02:00:00:00:51:10"   # no sysname → chassis ID
    assert c["1/1/7"].remote_ip == ""


def test_procurve_cursor_addressed_prompt_becomes_its_own_line():
    # ArubaOS-Switch redraws the prompt with "\x1b[<row>;1H" and no newline
    raw = "no page\x1b[24;1H\x1b[2Klab-sw01# "
    assert filter_ansi_sequences(raw) == "no page\nlab-sw01# "
    # in-line cursor moves are not line breaks
    assert filter_ansi_sequences("lab-sw01# \x1b[24;11Hshow arp") == "lab-sw01# show arp"


@pytest.mark.parametrize("platform_str,slug", [
    ("Aruba JL726A  ML.10.13.1040", "aruba_aoscx"),
    ("Aruba ArubaOS-CX 10.13", "aruba_aoscx"),
    ("Aruba JL074A 3810M-48G-PoE+-1-slot Switch, revision KB.16.10.0024", "hp_procurve"),
    ("HP J9729A 2920-48G-POE+ Switch, revision WB.16.10.0019", "hp_procurve"),
    ("HPE Comware Platform Software, Software Version 7.1.070", "hp_comware"),
    ("H3C Comware Software, Version 5.20.99", "hp_comware"),
])
def test_map_import_splits_hpe_families(platform_str, slug):
    assert parse_platform(platform_str)[1] == slug


def _platform(db, slug):
    return db.conn.execute(
        "SELECT p.platform_profile, p.paging_disable_command, m.slug FROM dcim_platform p "
        "LEFT JOIN dcim_manufacturer m ON m.id = p.manufacturer_id WHERE p.slug = ?", (slug,)
    ).fetchone()


def test_fresh_database_seeds_aoscx_platform(tmp_path):
    db = NetlapseDB(tmp_path / "netlapse.db")
    db.init_schema(include_defaults=True)
    assert tuple(_platform(db, "aruba_aoscx")) == ("aruba_aoscx", "no page", "hp")
    db.close()


def test_v10_database_gains_aoscx_platform_on_upgrade(tmp_path):
    path = tmp_path / "netlapse.db"
    db = NetlapseDB(path)
    db.init_schema(include_defaults=True)
    db.conn.execute("DELETE FROM dcim_platform WHERE slug = 'aruba_aoscx'")
    db.conn.execute("DELETE FROM schema_version WHERE version > 10")
    db.conn.commit()
    db.close()

    db = NetlapseDB(path)
    db.init_schema(include_defaults=True)
    assert tuple(_platform(db, "aruba_aoscx")) == ("aruba_aoscx", "no page", "hp")
    db.close()


def test_hpe_capture_keys_match_seeded_platforms():
    from netlapse.dcim.db_schema import DEFAULT_PLATFORMS
    cat = load_catalog(ROOT / "netlapse" / "definitions", [p[1] for p in DEFAULT_PLATFORMS])
    assert not [w for w in cat.warnings if any(s in w for s in ("hp_", "aruba"))]


def test_hpe_platforms_need_no_captures_yaml_entries(catalog):
    for cap in catalog.captures.values():
        assert not {"hp_comware", "hp_procurve", "aruba_aoscx"} & set(cap.command)


@pytest.mark.parametrize("platform,expected", [
    ("hp_comware", "display arp"),
    ("hp_procurve", "show arp"),
    ("aruba_aoscx", "show arp all-vrfs"),
    ("cisco_ios", "show ip arp"),
    (None, "show ip arp"),
])
def test_dialect_translates_default_commands(platform, expected):
    assert resolve_commands(["show ip arp"], None, platform) == [expected]
    # alongside a command_map for other platforms
    assert resolve_commands(["show ip arp"], '{"juniper_junos": ["show arp no-resolve"]}', platform) == [expected]


def test_explicit_override_beats_dialect():
    cmap = {"hp_comware": ["display arp all"]}
    assert resolve_commands(["show ip arp"], cmap, "hp_comware") == ["display arp all"]


def test_unknown_commands_pass_through_dialect():
    assert resolve_commands(["show clock", "show  ip   arp"], None, "hp_comware") == ["show clock", "display arp"]
