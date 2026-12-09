"""
Forwarding endpoint scope: roles/platforms/manufacturers picked per request,
loopback /32 destinations for routers and cores, and endpoint tables trimmed
like transit tables.

Same two-site lab as test_forwarding.py, plus Junos lo0.0 loopbacks on the
three routers and the routes between them:

  edge1.iad1  10.0.0.1   router   reaches core lo0 via et-0/0/3, core2 only by default (transit)
  core.iad1   10.0.0.2   core     reaches both
  core2.iad2  10.0.0.3   core     reaches both via core.iad1
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from netlapse.api.forwarding import router
from netlapse.forwarding import ForwardingConfig, ForwardingModel, build_matrix, trace
from netlapse.forwarding import model as model_mod
from netlapse.storage.file_backend import FileBackend
from netlapse.topology.history import CaptureReader
from tests import test_forwarding as lab
from tests.test_forwarding import DEVICES, put, route_records, rt, seed, via

MFR = {"arista_eos": "arista", "juniper_junos": "juniper"}
DEVS = [{**d, "manufacturer_slug": MFR[d["platform_slug"]]} for d in DEVICES]


def seed_loopbacks(storage):
    seed(storage)
    rt("edge1.iad1", "10.0.0.1/32", kind="conn", proto="Direct", ifname="lo0.0")
    rt("edge1.iad1", "127.0.0.1/32", kind="conn", proto="Direct", ifname="lo0.0")
    rt("core.iad1", "10.0.0.2/32", kind="conn", proto="Direct", ifname="lo0.0")
    rt("core2.iad2", "10.0.0.3/32", kind="conn", proto="Direct", ifname="lo0.0")
    rt("edge1.iad1", "10.0.0.2/32", [via("edge1.iad1", "et-0/0/3")], proto="OSPF")
    rt("core.iad1", "10.0.0.1/32", [via("core.iad1", "xe-0/0/3")], proto="OSPF")
    rt("core.iad1", "10.0.0.3/32", [via("core.iad1", "xe-0/0/9")], proto="OSPF")
    rt("core2.iad2", "10.0.0.1/32", [via("core2.iad2", "xe-0/0/9")], proto="OSPF")
    rt("core2.iad2", "10.0.0.2/32", [via("core2.iad2", "xe-0/0/9")], proto="OSPF")
    for name, site in (("edge1.iad1", "iad1"), ("core.iad1", "iad1"), ("core2.iad2", "iad2")):
        put(storage, site, name, "routes", route_records(name))


@pytest.fixture
def storage(tmp_path):
    s = FileBackend(tmp_path / "data")
    s.initialize()
    seed_loopbacks(s)
    return s


# ── config ────────────────────────────────────────────────────────────────

def test_scoped_replaces_roles_and_match():
    base = ForwardingConfig.from_dict({"forwarding": {"endpoints": {"roles": ["leaf"], "match": "^tor"}}})
    sc = base.scoped(roles=["Router", "core,router"], dest="loopback")
    assert sc.endpoint_roles == ["core", "router"] and sc.endpoint_re is None
    assert sc.dest_source == "loopback" and base.dest_source == "unique_connected"
    assert base.scoped() is base
    assert sc.scope() == {"roles": ["core", "router"], "match": None, "platforms": [],
                          "manufacturers": [], "dest": "loopback", "junos_nh": "auto"}
    with pytest.raises(ValueError):
        base.scoped(dest="anycast")


def test_platform_and_manufacturer_narrow():
    cfg = ForwardingConfig.from_dict({}).scoped(roles=["leaf", "core"], manufacturers=["juniper"])
    by = {d["name"]: d for d in DEVS}
    assert cfg.is_endpoint(by["tor-x.iad2"]) and cfg.is_endpoint(by["core.iad1"])
    assert not cfg.is_endpoint(by["tor-a.iad1"])          # arista
    assert not cfg.is_endpoint(by["edge1.iad1"])          # role router
    only_pf = ForwardingConfig.from_dict({"forwarding": {"endpoints": {"roles": [], "platforms": ["juniper_junos"]}}})
    assert only_pf.is_endpoint(by["edge1.iad1"]) and not only_pf.is_endpoint(by["agg1.iad1"])
    nothing = ForwardingConfig.from_dict({"forwarding": {"endpoints": {"roles": []}}})
    assert not nothing.is_endpoint(by["tor-a.iad1"])


def test_yaml_accepts_loopback_source():
    cfg = ForwardingConfig.from_dict({"forwarding": {"destinations": {"source": "loopback"}}})
    assert cfg.dest_source == "loopback" and cfg.scope()["dest"] == "loopback"


# ── model ─────────────────────────────────────────────────────────────────

def test_routers_have_no_subnet_destination(storage):
    cfg = ForwardingConfig.from_dict({}).scoped(roles=["router", "core"])
    m = build_matrix(ForwardingModel(DEVS, CaptureReader(storage), cfg))
    # /31 links and a public transit address: nothing qualifies
    assert m.meta["tors"] == 0
    assert m.meta["no_dest_tors"] == ["core.iad1", "core2.iad2", "edge1.iad1"]


def test_loopback_destinations_router_to_router(storage):
    cfg = ForwardingConfig.from_dict({}).scoped(roles=["router", "core"], dest="loopback")
    model = ForwardingModel(DEVS, CaptureReader(storage), cfg)
    dest = {n: (d.subnet, d.interface) for n, d in model.destinations.items()}
    assert dest == {"edge1.iad1": ("10.0.0.1/32", "lo0.0"), "core.iad1": ("10.0.0.2/32", "lo0.0"),
                    "core2.iad2": ("10.0.0.3/32", "lo0.0")}
    m = build_matrix(model)
    p = m.pairs
    assert m.meta["tors"] == 3 and m.meta["scope"]["dest"] == "loopback"
    assert p[("edge1.iad1", "core.iad1")]["status"] == "ok"
    assert p[("core.iad1", "core2.iad2")]["status"] == "ok"
    assert p[("core2.iad2", "edge1.iad1")]["status"] == "ok"
    assert set(p[("core2.iad2", "edge1.iad1")]["reach"]) == {"core2.iad2", "core.iad1", "edge1.iad1"}
    assert p[("core2.iad2", "edge1.iad1")]["maxh"] == 2
    # edge1 has no route to core2's loopback but its default: leaves via transit
    assert p[("edge1.iad1", "core2.iad2")]["status"] == "fail"
    assert p[("edge1.iad1", "core2.iad2")]["terms"] == ["exit"]
    # leafs are transit now: their tables are trimmed
    assert model.by_node["tor-a.iad1"].endpoint is False


def test_loopback_prefers_primary_ip(storage):
    devs = [{**d, "primary_ip4": "10.0.0.9/32"} if d["name"] == "edge1.iad1" else d for d in DEVS]
    rt("edge1.iad1", "10.0.0.9/32", kind="conn", proto="Direct", ifname="lo0.0")
    put(storage, "iad1", "edge1.iad1", "routes", route_records("edge1.iad1"))
    cfg = ForwardingConfig.from_dict({}).scoped(roles=["router"], dest="loopback")
    model = ForwardingModel(devs, CaptureReader(storage), cfg)
    assert model.destinations["edge1.iad1"].subnet == "10.0.0.9/32"


def test_endpoint_tables_trimmed_and_big_ones_reread(storage, monkeypatch):
    cfg = ForwardingConfig.from_dict({}).scoped(roles=["router", "core"], dest="loopback")
    held = ForwardingModel(DEVS, CaptureReader(storage), cfg)
    monkeypatch.setattr(model_mod, "KEEP_ENDPOINT_ROUTES", 0)
    lines = []
    reread = ForwardingModel(DEVS, CaptureReader(storage), cfg, progress=lines.append)
    assert any("read again" in x for x in lines)
    edge = reread.by_node["edge1.iad1"]
    assert edge.endpoint and edge.lpm.count < edge.routes_total
    assert "10.0.0.1" in edge.owned
    # identical result either way
    a, b = build_matrix(held), build_matrix(reread)
    assert {k: v["status"] for k, v in a.pairs.items()} == {k: v["status"] for k, v in b.pairs.items()}


def test_default_leaf_matrix_unchanged(storage):
    m = build_matrix(ForwardingModel(DEVS, CaptureReader(storage), ForwardingConfig.from_dict({})))
    assert m.meta["tors"] == 5 and m.meta["status"] == {"ok": 16, "fail": 4}
    t = trace(ForwardingModel(DEVS, CaptureReader(storage), ForwardingConfig.from_dict({})),
              "tor-a.iad1", "10.1.2.77")
    assert t["status"] == "ok"


# ── API ───────────────────────────────────────────────────────────────────

class _DB:
    def list_devices(self, status=None):
        return [d for d in DEVS if status is None or d["status"] == status]


@pytest.fixture
def client(tmp_path, storage):
    app = FastAPI()
    app.include_router(router)
    app.state.storage = storage
    app.state.db = _DB()
    app.state.config = {"definitions_dir": str(tmp_path / "defs")}
    return TestClient(app)


def test_options(client):
    o = client.get("/api/v1/forwarding/options", params={"site": "iad1"}).json()
    roles = {r["slug"]: r["devices"] for r in o["roles"]}
    # oob1 is excluded by name, so leaf counts 3 not 4
    assert roles == {"core": 1, "distribution": 2, "leaf": 3, "router": 1}
    assert {r["slug"] for r in o["manufacturers"]} == {"arista", "juniper"}
    assert o["defaults"]["roles"] == ["leaf"] and o["defaults"]["dest"] == "subnet"
    assert o["default_endpoints"] == 3
    allsites = client.get("/api/v1/forwarding/options").json()
    assert allsites["default_endpoints"] == 5


def test_scope_params_and_cache_key(client):
    q = {"site": "iad1,iad2"}
    d = client.get("/api/v1/forwarding/matrix", params=q).json()
    assert d["meta"]["tors"] == 5 and d["meta"]["scope"]["roles"] == ["leaf"]
    r = client.get("/api/v1/forwarding/matrix",
                   params={**q, "roles": "router,core", "dest_mode": "loopback"}).json()
    assert r["cache"]["cached"] is False and r["meta"]["tors"] == 3
    assert [t["subnet"] for t in r["tors"]] == ["10.0.0.2/32", "10.0.0.1/32", "10.0.0.3/32"]
    # same scope, other order: same cache entry
    r2 = client.get("/api/v1/forwarding/matrix",
                    params={**q, "roles": "core,router", "dest_mode": "loopback"}).json()
    assert r2["cache"]["cached"] is True
    assert client.get("/api/v1/forwarding/matrix", params=q).json()["cache"]["cached"] is True
    # trace on the scoped model: target dest= and dest_mode= don't collide
    t = client.get("/api/v1/forwarding/trace", params={**q, "roles": "router,core", "dest_mode": "loopback",
                                                        "src": "core2.iad2", "dest": "10.0.0.1"}).json()
    assert t["status"] == "ok" and t["model"]["cached"] is True
    csv = client.get("/api/v1/forwarding/pairs.csv", params={**q, "roles": "router,core", "dest_mode": "loopback"})
    assert csv.text.count("\n") == 1 + 6
    rep = client.get("/api/v1/forwarding/report", params={**q, "roles": "router", "dest_mode": "loopback"})
    assert rep.status_code == 200 and "edge1.iad1" in rep.text
    assert client.get("/api/v1/forwarding/matrix", params={**q, "dest_mode": "bogus"}).status_code == 400


# ── aggs, and tracing to a device that isn't an endpoint ──────────────────

def test_aggs_without_a_subnet_are_reported(storage):
    cfg = ForwardingConfig.from_dict({}).scoped(roles=["distribution"])
    m = build_matrix(ForwardingModel(DEVS, CaptureReader(storage), cfg))
    # only /31 uplinks and an SVI /24 on agg9 that tor-x also owns: one shared dest at most
    assert m.meta["tors"] + len(m.meta["no_dest_tors"]) == 3
    assert "agg1.iad1" in m.meta["no_dest_tors"] and "agg2.iad1" in m.meta["no_dest_tors"]


def test_trace_to_device_name_that_is_not_an_endpoint(storage):
    model = ForwardingModel(DEVS, CaptureReader(storage), ForwardingConfig.from_dict({}))
    assert "core.iad1" not in model.destinations
    addr = model.address_for("core.iad1")
    assert addr == "10.0.0.2"                     # its loopback, not a /31 link address
    assert model.by_node["edge1.iad1"].loopbacks == ["10.0.0.1"]
    model2 = ForwardingModel(DEVS, CaptureReader(storage), ForwardingConfig.from_dict({}), extra_destinations=[addr])
    t = trace(model2, "tor-a.iad1", "core.iad1")
    assert t["terms"] == ["delivers"] and t["layers"][-1][0]["device"] == "core.iad1"
    assert t["dest"] == f"{addr} (core.iad1)"
    with pytest.raises(ValueError):
        trace(model2, "tor-a.iad1", "nosuch.iad1")


def test_api_trace_to_device_name(client):
    t = client.get("/api/v1/forwarding/trace", params={"site": "iad1,iad2", "src": "tor-a.iad1",
                                                       "dest": "agg1.iad1"})
    assert t.status_code == 200, t.text
    t = t.json()
    # ECMP: the agg1 branch delivers on agg1 itself; the agg2 branch rides default out to transit
    assert t["status"] == "partial" and "agg1.iad1" in t["dest"]
    assert set(t["terms"]) == {"delivers", "exit"} and t["model"]["one_off_build_seconds"] is not None


# ── both directions, match class, Junos next-hop source ───────────────────

def test_trace_both_directions_and_match_class(client):
    t = client.get("/api/v1/forwarding/trace", params={"site": "iad1,iad2", "src": "tor-a.iad1",
                                                       "dest": "10.1.3.10"}).json()
    assert t["status"] == "ok" and t["dest_endpoint"] == "tor-c.iad1"
    rev = t["reverse"]
    assert rev["src"] == "tor-c.iad1" and rev["dest_endpoint"] == "tor-a.iad1" and rev["status"] == "ok"
    # tor-a reaches tor-c over both aggs (agg2 the long way via edge1); tor-c comes back via agg1 only
    assert t["sym"] is False and t["only_fwd"] == ["agg2.iad1", "edge1.iad1"]

    # an address outside the endpoint subnets: its own prefix is the longest route anywhere,
    # so core's 10.0.0.1/32 match is specific, not an aggregate of a /32 host
    t = client.get("/api/v1/forwarding/trace", params={"site": "iad1,iad2", "src": "core2.iad2",
                                                       "dest": "10.0.0.1"}).json()
    classes = {a["device"]: a.get("c") for layer in t["layers"] for a in layer}
    assert classes["core2.iad2"] == "specific" and classes["core.iad1"] == "specific"
    assert t["reverse"]["src"] == "edge1.iad1" and t["reverse"]["dest"] == t["reverse"]["dest"]


def test_junos_nh_rib_keeps_every_active_path_next_hop(storage):
    fib = ForwardingModel(DEVS, CaptureReader(storage), ForwardingConfig.from_dict({}))
    rib = ForwardingModel(DEVS, CaptureReader(storage), ForwardingConfig.from_dict({}).scoped(junos_nh="rib"))
    # edge1's default lists two transit next hops, only one marked ">"
    assert len(fib.action("edge1.iad1", 0xC6336407, 32)["x"]) == 1
    assert len(rib.action("edge1.iad1", 0xC6336407, 32)["x"]) == 2
    assert rib.cfg.scope()["junos_nh"] == "rib"
    with pytest.raises(ValueError):
        ForwardingConfig.from_dict({}).scoped(junos_nh="both")


# qfx.iad1, 2026-12-09: show route marks ">" on one of two next hops while
# forwarding-table export balance installs both (ulst).
QFX_LB = """set routing-options forwarding-table export balance
set policy-options policy-statement balance then load-balance per-packet
set system host-name qfx
"""


def test_junos_load_balances_from_config():
    from netlapse.forwarding.normalize import junos_load_balances as lb
    assert lb(QFX_LB) == (True, "forwarding-table export balance (load-balance)")
    assert lb("set policy-options policy-statement balance then load-balance per-packet")[0] is False
    assert lb("set routing-options forwarding-table export [ cos balance ]\n"
              "set policy-options policy-statement balance term t1 then load-balance consistent-hash")[0] is True
    assert lb("set routing-options forwarding-table export cos\n"
              "set policy-options policy-statement cos then accept")[0] is False
    # a routing instance has its own export
    ri = "set routing-instances UseNAT routing-options forwarding-table export balance\n" + QFX_LB.splitlines()[1]
    assert lb(ri, "UseNAT")[0] is True and lb(ri)[0] is False
    # through a group: only when the group is applied
    grp = ("set groups G routing-options forwarding-table export balance\n"
           "set groups G policy-options policy-statement balance then load-balance per-packet\n")
    assert lb(grp)[0] is False and lb(grp + "set apply-groups G")[0] is True
    assert lb(None) == (None, "no stored config")
    assert lb("routing-options { forwarding-table { export balance; } }")[0] is None


def test_auto_reads_each_devices_config(storage):
    edge_default = 0xC6336407     # 198.51.100.7 rides edge1's two-next-hop default
    auto = ForwardingModel(DEVS, CaptureReader(storage), ForwardingConfig.from_dict({}))
    assert auto.cfg.junos_nh == "auto"
    assert len(auto.action("edge1.iad1", edge_default, 32)["x"]) == 1
    assert auto.by_node["edge1.iad1"].route_info["junos_nh"] == "installed (>): no stored config"
    storage.store(lab.Snapshot(device="edge1.iad1", site="iad1", capture_type="config", command="x",
                               raw_text=QFX_LB, parsed_data=None, collected_at=lab.datetime.utcnow()))
    auto = ForwardingModel(DEVS, CaptureReader(storage), ForwardingConfig.from_dict({}))
    assert len(auto.action("edge1.iad1", edge_default, 32)["x"]) == 2
    assert auto.by_node["edge1.iad1"].route_info["junos_nh"].startswith("all active-path: forwarding-table export balance")
    # EOS devices are untouched and carry no note
    assert "junos_nh" not in auto.by_node["tor-a.iad1"].route_info
    forced = ForwardingModel(DEVS, CaptureReader(storage), ForwardingConfig.from_dict({}).scoped(junos_nh="fib"))
    assert len(forced.action("edge1.iad1", edge_default, 32)["x"]) == 1
    m = build_matrix(auto)
    assert m.meta["junos_nh"]["edge1.iad1"].startswith("all active-path")


def test_old_fib_only_key_still_works():
    assert ForwardingConfig.from_dict({"forwarding": {"fib_only": True}}).junos_nh == "fib"
    assert ForwardingConfig.from_dict({"forwarding": {"fib_only": False}}).junos_nh == "rib"
    assert ForwardingConfig.from_dict({"forwarding": {"fib_only": True, "junos_nh": "auto"}}).junos_nh == "auto"
    with pytest.raises(ValueError):
        ForwardingConfig.from_dict({"forwarding": {"junos_nh": "maybe"}})
