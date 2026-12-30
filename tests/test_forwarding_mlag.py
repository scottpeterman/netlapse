"""MLAG pairs as one layer 3 endpoint, and the interface names data VLANs live on."""
from datetime import datetime

import pytest

from netlapse.forwarding.config import ForwardingConfig
from netlapse.forwarding.model import ForwardingModel
from netlapse.forwarding.normalize import normalize_routes
from netlapse.forwarding.report import render_html
from netlapse.forwarding.walk import build_matrix, trace_both
from netlapse.storage.backend import Snapshot
from netlapse.storage.file_backend import FileBackend
from netlapse.topology.history import CaptureReader

LEAFS = ["leaf1.dc1", "leaf2.dc1", "leaf3.dc1", "leaf4.dc1", "solo.dc1"]
SPINES = ["spine1.dc1", "spine2.dc1"]
PAIR12, PAIR34 = "leaf1+leaf2.dc1", "leaf3+leaf4.dc1"
VLANS = {
    "leaf1.dc1": ["10.1.0.0/24", "10.1.1.0/25"], "leaf2.dc1": ["10.1.0.0/24", "10.1.1.0/25"],
    "leaf3.dc1": ["10.3.0.0/24"], "leaf4.dc1": ["10.3.0.0/24"], "solo.dc1": ["10.5.0.0/24"],
}


def _devices(sites=None):
    return [{"id": i, "name": n, "site_slug": (sites or {}).get(n, "dc1"), "platform_slug": "arista_eos",
             "role_slug": "leaf" if n in LEAFS else "spine", "primary_ip4": None, "status": "active"}
            for i, n in enumerate(LEAFS + SPINES, 1)]


def _link(leaf, spine):
    k = 2 * (LEAFS.index(leaf) * 2 + SPINES.index(spine))
    return f"10.255.0.{k}", f"10.255.0.{k + 1}"      # leaf side, spine side


def _model(tmp_path, vlans=VLANS, dest=None, down=(), sites=None, spine_vlans=()):
    """down: (leaf, spine) links missing from both route tables."""
    st = FileBackend(tmp_path / "data")
    st.initialize()

    def put(name, capture, recs):
        st.store(Snapshot(device=name, site=(sites or {}).get(name, "dc1"), capture_type=capture, command="x",
                          raw_text=repr(recs), parsed_data={"records": recs}, collected_at=datetime.utcnow()))

    def rec(prefix, nhs, ifs):
        return {"VRF": "default", "PREFIX": prefix, "PROTOCOL": "C" if nhs == ["connected"] else "B E",
                "ADMIN_DIST": "", "METRIC": "", "NEXT_HOP": nhs, "INTERFACE": ifs}

    for lf in LEAFS:
        ups = [s for s in SPINES if (lf, s) not in down]
        put(lf, "routes", [rec(p, ["connected"], [f"Vlan{10 + i}"]) for i, p in enumerate(vlans[lf])]
            + [rec("0.0.0.0/0", [_link(lf, s)[1] for s in ups], [f"Ethernet{SPINES.index(s) + 1}" for s in ups])])
        put(lf, "ip_interfaces", [{"INTERFACE": f"Ethernet{SPINES.index(s) + 1}", "IP_ADDRESS": _link(lf, s)[0] + "/31"}
                                  for s in SPINES])
    for s in SPINES:
        rows = [rec(p, ["connected"], ["Vlan99"]) for p in spine_vlans]
        for p in sorted({p for v in vlans.values() for p in v} - set(spine_vlans)):
            via = [lf for lf in LEAFS if p in vlans[lf] and (lf, s) not in down]
            rows.append(rec(p, [_link(lf, s)[0] for lf in via], [f"Ethernet{LEAFS.index(lf) + 1}" for lf in via]))
        put(s, "routes", rows)
        put(s, "ip_interfaces", [{"INTERFACE": f"Ethernet{LEAFS.index(lf) + 1}", "IP_ADDRESS": _link(lf, s)[1] + "/31"}
                                 for lf in LEAFS])
    cfg = ForwardingConfig.from_dict({"forwarding": {"destinations": dest or {}}})
    return ForwardingModel(_devices(sites), CaptureReader(st), cfg)


def test_pairs_are_one_endpoint(tmp_path):
    m = _model(tmp_path)
    assert m.endpoints == [PAIR12, PAIR34, "solo.dc1"]
    assert m.destinations[PAIR12].subnet == "10.1.0.0/24"
    assert m.shared_vlans == {}
    r = build_matrix(m)
    assert len(r.pairs) == 6 and r.meta["status"] == {"ok": 6} and r.meta["asymmetric"] == 0
    p = r.pairs[(PAIR12, PAIR34)]
    assert p["delivered_at"] == ["leaf3.dc1", "leaf4.dc1"]
    assert p["fanout"] == 2 and p["np"] == 8        # 2 members x 2 spines x 2 members
    d = r.to_dict(m)
    assert d["meta"]["mlag_pairs"][PAIR12] == ["leaf1.dc1", "leaf2.dc1"]
    assert d["tors"][0]["members"] == ["leaf1.dc1", "leaf2.dc1"] and d["tors"][0]["site"] == "dc1"
    assert PAIR12 in render_html(d)


def test_member_losing_an_uplink_shows_in_fanout(tmp_path):
    m = _model(tmp_path, down={("leaf2.dc1", "spine2.dc1")})
    r = build_matrix(m)
    assert r.pairs[(PAIR12, "solo.dc1")]["fanout"] == 1
    assert r.pairs[("solo.dc1", PAIR12)]["status"] == "ok"


def test_member_that_cannot_reach_makes_the_pair_partial(tmp_path):
    m = _model(tmp_path)
    m.by_node["leaf2.dc1"].lpm = type(m.by_node["leaf2.dc1"].lpm)([])
    p = build_matrix(m).pairs[(PAIR12, "solo.dc1")]
    assert p["status"] == "partial" and "noroute" in p["terms"]


def test_vlan_on_three_devices_never_pairs(tmp_path):
    v = {**VLANS, "leaf1.dc1": ["10.1.0.0/24"], "leaf2.dc1": ["10.1.0.0/24"], "leaf3.dc1": ["10.1.0.0/24"],
         "leaf4.dc1": ["10.4.0.0/24"]}
    m = _model(tmp_path, v)
    assert m.groups == {} and set(m.shared_vlans) == {"leaf1.dc1", "leaf2.dc1", "leaf3.dc1"}


def test_vlan_also_on_a_spine_drops_the_pair(tmp_path):
    m = _model(tmp_path, spine_vlans=["10.1.0.0/24"])
    assert PAIR12 not in m.groups and PAIR34 in m.groups
    assert "spine1.dc1" in m.shared_vlans["leaf1.dc1"][0] and "leaf2.dc1" in m.shared_vlans["leaf1.dc1"][0]
    assert "leaf1.dc1" in m.endpoints


def test_own_vlans_stay_separate_unless_configured(tmp_path):
    v = {**VLANS, "leaf1.dc1": ["10.1.0.0/24", "10.8.0.0/24"], "leaf2.dc1": ["10.1.0.0/24", "10.9.0.0/24"]}
    m = _model(tmp_path / "a", v)
    assert PAIR12 not in m.groups
    assert m.destinations["leaf1.dc1"].subnet == "10.8.0.0/24"
    m = _model(tmp_path / "b", v, dest={"mlag_pairs": [["leaf2.dc1", "leaf1.dc1"]]})
    assert m.destinations[PAIR12].subnet == "10.1.0.0/24" and "leaf1.dc1" not in m.destinations


def test_off_other_site_and_unusable_pairs(tmp_path):
    m = _model(tmp_path / "a", dest={"mlag": False})      # YAML's bare off
    assert m.groups == {} and "leaf1.dc1" in m.shared_vlans
    m = _model(tmp_path / "b", sites={"leaf4.dc1": "dc2"})
    assert list(m.groups) == [PAIR12]
    m = _model(tmp_path / "c", dest={"mlag_pairs": [["leaf1.dc1", "solo.dc1"], ["leaf1.dc1", "gone"]]})
    assert len(m.mlag_notes) == 1 and PAIR12 in m.groups
    for bad in ({"mlag": "maybe"}, {"mlag_pairs": [["one"]]}, {"mlag_pairs": ["ab"]}):
        with pytest.raises(ValueError):
            ForwardingConfig.from_dict({"forwarding": {"destinations": bad}})


def test_list_mode_pairs_a_repeated_prefix(tmp_path):
    lst = [{"device": d, "prefix": "10.1.0.0/24", "interface": "Vlan10"} for d in ("leaf1.dc1", "leaf2.dc1")]
    m = _model(tmp_path, dest={"source": "list", "list": lst + [{"device": "solo.dc1", "prefix": "10.5.0.0/24"}]})
    assert set(m.destinations) == {PAIR12, "solo.dc1"}
    assert build_matrix(m).meta["status"] == {"ok": 2}


def test_trace_by_pair_member_and_address(tmp_path):
    m = _model(tmp_path)
    t = trace_both(m, PAIR12, "leaf4.dc1")                # a member names its pair
    assert t["dest_endpoint"] == PAIR34 and t["status"] == "ok" and t["sym"]
    assert [x["device"] for x in t["layers"][0]] == ["leaf1.dc1", "leaf2.dc1"]
    assert t["reverse"]["src"] == PAIR34 and not t["reverse"]["from_note"]
    t = trace_both(m, "leaf1.dc1", "10.5.0.10")           # one member alone
    assert [x["device"] for x in t["layers"][0]] == ["leaf1.dc1"]
    assert t["reverse"]["status"] == "ok" and t["sym"]


@pytest.mark.parametrize("ifname,ok", [
    ("Vlan500", True), ("irb.500", True), ("vlan.500", True), ("Vlan-interface10", True), ("BVI10", True),
    ("ae0.100", False), ("Ethernet1/1.100", False), ("Vlan", False)])
def test_default_vlan_interface_names(ifname, ok):
    assert bool(ForwardingConfig.from_dict({}).vlan_if_re.search(ifname)) is ok


def test_comware_direct_routes():
    def rec(net, plen, hop, ifn):
        return {"NETWORK": net, "PREFIX_LENGTH": plen, "PROTOCOL": "Direct", "DISTANCE": "0", "METRIC": "0",
                "NEXTHOP_IP": hop, "NEXTHOP_IF": ifn}
    by_vrf, _ = normalize_routes([
        rec("10.1.0.0", "24", "10.1.0.1", "Vlan10"), rec("10.1.0.0", "32", "10.1.0.1", "Vlan10"),
        rec("10.1.0.1", "32", "127.0.0.1", "InLoop0"), rec("10.1.0.255", "32", "10.1.0.1", "Vlan10"),
        rec("127.0.0.0", "8", "127.0.0.1", "InLoop0"), rec("255.255.255.255", "32", "127.0.0.1", "InLoop0")])
    assert [(r[1], r[2], r[4][0][1]) for r in by_vrf["default"]] == [(24, "conn", "Vlan10"), (32, "local", "InLoop0")]
