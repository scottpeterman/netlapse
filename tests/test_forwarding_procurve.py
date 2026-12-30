"""ArubaOS-Switch (ProCurve) in the forwarding model, from CLI text through the shipped templates."""
from datetime import datetime
from pathlib import Path

import pytest

from netlapse.forwarding.config import ForwardingConfig
from netlapse.forwarding.model import ForwardingModel
from netlapse.forwarding.normalize import int2ip, normalize_routes
from netlapse.forwarding.walk import build_matrix
from netlapse.parser.engine import ParseEngine
from netlapse.storage.backend import Snapshot
from netlapse.storage.file_backend import FileBackend
from netlapse.topology.history import CaptureReader

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "hpe" / "hp_procurve_show_ip_route.txt"
ROUTE_HEAD = """
                                IP Route Entries

  Destination        Gateway         VLAN Type      Sub-Type   Metric     Dist.
  ------------------ --------------- ---- --------- ---------- ---------- -----
"""
IP_HEAD = """
 Internet (IP) Service

  IP Routing : Enabled

  Default TTL     : 64
  Arp Age        : 20
  Domain Suffix   :
  DNS server      :

  VLAN                 | IP Config  IP Address      Subnet Mask     Proxy ARP
  -------------------- + ---------- --------------- --------------- ---------
"""


@pytest.fixture(scope="module")
def parse():
    engine = ParseEngine(str(ROOT / "tfsm_templates.db"))

    def run(text, command="show ip route"):
        r = engine.parse(text, "hp_procurve", command)
        assert r.success and r.template == "hp_procurve_" + command.replace(" ", "_")
        return r.records
    return run


def routes_text(rows):
    return ROUTE_HEAD + "".join(f"  {d:<18} {g:<15} {v:<4} {t:<9} {s:<10} {m:<10} {p}\n" for d, g, v, t, s, m, p in rows)


def by_prefix(records):
    by_vrf, info = normalize_routes(records)
    assert info["family"] == "procurve" and not info["problem"]
    return {f"{int2ip(r[0])}/{r[1]}": r[2:] for r in by_vrf["default"]}


def test_sample_output(parse):
    assert by_prefix(parse(FIXTURE.read_text())) == {
        "0.0.0.0/0": ("fwd", "static", (("10.11.11.254", "Vlan1111"),)),
        "10.11.11.0/24": ("conn", "connected", ((None, "Vlan1111"),))}


def test_vlan_names_with_spaces_and_other_gateways(parse):
    r = by_prefix(parse(routes_text([
        ("10.1.0.0/24", "USER VLAN", "10", "connected", "", 1, 0),
        ("10.2.0.0/24", "LAB 5", "20", "connected", "", 1, 0),
        ("10.3.0.0/24", "FIFTEEN CHARS X", "30", "connected", "", 1, 0),
        ("10.4.0.0/16", "10.0.0.2", "99", "ospf", "IntraArea", 2, 110),
        ("10.4.0.0/16", "10.0.1.2", "98", "ospf", "IntraArea", 2, 110),
        ("10.5.0.0/16", "blackhole", "", "static", "", 1, 1),
        ("10.9.9.9/32", "lo1", "", "connected", "", 1, 0)])))
    assert r["10.1.0.0/24"] == ("conn", "connected", ((None, "Vlan10"),))
    assert r["10.2.0.0/24"][2] == ((None, "Vlan20"),)
    assert r["10.3.0.0/24"][2] == ((None, "Vlan30"),)
    assert r["10.4.0.0/16"] == ("fwd", "ospf", (("10.0.0.2", "Vlan99"), ("10.0.1.2", "Vlan98")))
    assert r["10.5.0.0/16"][0] == "drop"
    assert r["10.9.9.9/32"] == ("conn", "connected", ((None, "lo1"),))


def test_two_switches_through_a_core(parse, tmp_path):
    st = FileBackend(tmp_path / "data")
    st.initialize()

    def put(name, capture, recs):
        st.store(Snapshot(device=name, site="hq", capture_type=capture, command="x", raw_text=repr(recs),
                          parsed_data={"records": recs}, collected_at=datetime.utcnow()))

    def device(name, routes, addrs):
        put(name, "routes", parse(routes_text(routes)))
        put(name, "ip_interfaces", parse(IP_HEAD + "".join(
            f"  {n:<20} | Manual     {a:<15} 255.255.255.0   No  No\n" for n, a in addrs), "show ip"))

    for n, (vid, net) in {"sw1.hq": (10, "10.1.0"), "sw2.hq": (20, "10.2.0")}.items():
        up = f"172.16.{vid}"
        device(n, [("0.0.0.0/0", f"{up}.1", str(vid + 100), "static", "", 1, 1),
                   (f"{net}.0/24", "USER VLAN", str(vid), "connected", "", 1, 0),
                   (f"{up}.0/30", "UPLINK", str(vid + 100), "connected", "", 1, 0)],
               [("USER VLAN", f"{net}.1"), ("UPLINK", f"{up}.2")])
    device("core.hq", [("10.1.0.0/24", "172.16.10.2", "110", "static", "", 1, 1),
                       ("10.2.0.0/24", "172.16.20.2", "120", "static", "", 1, 1)],
           [("TO SW1", "172.16.10.1"), ("TO SW2", "172.16.20.1")])
    devs = [{"id": i, "name": n, "site_slug": "hq", "platform_slug": "hp_procurve", "primary_ip4": None,
             "role_slug": "core" if n == "core.hq" else "leaf", "status": "active"}
            for i, n in enumerate(["sw1.hq", "sw2.hq", "core.hq"], 1)]
    m = ForwardingModel(devs, CaptureReader(st), ForwardingConfig.from_dict({}))
    r = build_matrix(m)
    assert m.problems == {} and r.meta["status"] == {"ok": 2} and r.meta["asymmetric"] == 0
    assert m.destinations["sw1.hq"].interface == "Vlan10"
    assert r.pairs[("sw1.hq", "sw2.hq")]["reach"] == ["core.hq", "sw1.hq", "sw2.hq"]
