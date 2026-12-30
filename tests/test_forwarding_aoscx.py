"""AOS-CX in the forwarding model, from CLI text through the shipped template."""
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
FIXTURE = ROOT / "tests" / "fixtures" / "hpe" / "aruba_aoscx_show_ip_route_all-vrfs.txt"
HEAD = "Displaying ipv4 routes selected for forwarding\n\n'[x/y]' denotes [distance/metric]\n\n"


@pytest.fixture(scope="module")
def parse():
    engine = ParseEngine(str(ROOT / "tfsm_templates.db"))

    def run(text):
        r = engine.parse(text, "aruba_aoscx", "show ip route all-vrfs")
        assert r.success and r.template == "aruba_aoscx_show_ip_route_all-vrfs"
        return r.records
    return run


def test_sample_output(parse):
    by_vrf, info = normalize_routes(parse(FIXTURE.read_text()))
    assert info == {"family": "aoscx", "records": 14, "usable": 14, "problem": ""}
    routes = {f"{int2ip(r[0])}/{r[1]}": r for r in by_vrf["default"]}
    # ECMP next hops get their egress port from the connected /30s
    assert routes["0.0.0.0/0"][2:] == ("fwd", "bgp", (("172.25.0.189", "2/1/28"), ("172.25.0.185", "1/1/28")))
    assert routes["10.252.71.0/25"][2:] == ("conn", "connected", ((None, "vlan3561"),))
    assert routes["10.252.71.1/32"][2] == "local"


def _text(rows):
    return HEAD + "".join(f"{p}, vrf {vrf}\n" + "".join(f"\tvia  {v},  [{'0/0' if st in ('connected', 'local') else '20/0'}],  {st}\n"
                                                         for v in vias) for p, vrf, vias, st in rows)


@pytest.mark.parametrize("spine_known", [True, False])
def test_vsx_pair_to_leaf(parse, tmp_path, spine_known):
    """A VSX pair and a leaf behind one spine. With the spine's own addresses
    missing, next hops resolve by LLDP on the derived egress port."""
    links = {"cx1.dc1": 0, "cx2.dc1": 4, "cx3.dc1": 8}        # /30s: leaf .1, spine .2
    vlan = {"cx1.dc1": "10.1.0.0/24", "cx2.dc1": "10.1.0.0/24", "cx3.dc1": "10.3.0.0/24"}
    st = FileBackend(tmp_path / "data")
    st.initialize()

    def put(name, capture, recs):
        st.store(Snapshot(device=name, site="dc1", capture_type=capture, command="x", raw_text=repr(recs),
                          parsed_data={"records": recs}, collected_at=datetime.utcnow()))

    spine = []
    for i, (lf, k) in enumerate(links.items(), 1):
        put(lf, "routes", parse(_text([
            ("0.0.0.0/0", "default", [f"172.16.0.{k + 2}"], "bgp"),
            (vlan[lf], "default", ["vlan10"], "connected"),
            (f"172.16.0.{k}/30", "default", ["1/1/49"], "connected"),
            (f"172.16.0.{k + 1}/32", "default", ["1/1/49"], "local"),
            ("10.9.0.0/24", "BLUE", ["vlan90"], "connected")])))
        put(lf, "lldp", [{"LOCAL_INTERFACE": "1/1/49", "NEIGHBOR_NAME": "spine.dc1"}])
        spine += [(f"172.16.0.{k}/30", "default", [f"1/1/{i}"], "connected")]
        if spine_known:
            spine += [(f"172.16.0.{k + 2}/32", "default", [f"1/1/{i}"], "local")]
    spine += [("10.1.0.0/24", "default", ["172.16.0.1", "172.16.0.5"], "bgp"),
              ("10.3.0.0/24", "default", ["172.16.0.9"], "bgp")]
    put("spine.dc1", "routes", parse(_text(spine)))
    devs = [{"id": i, "name": n, "site_slug": "dc1", "platform_slug": "aruba_aoscx", "primary_ip4": None,
             "role_slug": "spine" if n.startswith("spine") else "leaf", "status": "active"}
            for i, n in enumerate([*links, "spine.dc1"], 1)]
    m = ForwardingModel(devs, CaptureReader(st), ForwardingConfig.from_dict({}))
    assert m.problems == {} and m.endpoints == ["cx1+cx2.dc1", "cx3.dc1"]
    r = build_matrix(m)
    assert r.meta["status"] == {"ok": 2} and r.meta["asymmetric"] == 0
    hop = r.actions["cx3.dc1"]["cx1.dc1"]["x"][0]
    assert (hop["n"], hop["if"], hop["how"]) == ("spine.dc1", "1/1/49", "ip" if spine_known else "lldp")
