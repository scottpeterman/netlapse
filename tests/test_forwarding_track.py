"""Forwarding saved as versioned captures after collection, and the hop-by-hop export."""
import csv
import io
from datetime import datetime

import pytest

from netlapse.forwarding.config import ForwardingConfig
from netlapse.forwarding.model import ForwardingModel
from netlapse.forwarding.track import DECISIONS, PATHS, SETTLE_SECONDS, ForwardingTracker
from netlapse.forwarding.walk import HOP_COLUMNS, build_matrix, hop_rows
from netlapse.storage.backend import Snapshot
from netlapse.storage.diff import diff_records
from netlapse.storage.file_backend import FileBackend
from netlapse.storage.git_backend import GitBackend
from netlapse.topology.history import CaptureReader

LEAFS, SPINES = ["leaf1.dc1", "leaf2.dc1", "leaf3.dc1"], ["spine1.dc1", "spine2.dc1"]
DEVICES = [{"id": i, "name": n, "site_slug": "dc1", "platform_slug": "arista_eos",
            "role_slug": "leaf" if n in LEAFS else "spine", "primary_ip4": None, "status": "active"}
           for i, n in enumerate(LEAFS + SPINES, 1)]


def link(leaf, spine):
    k = 2 * (LEAFS.index(leaf) * 2 + SPINES.index(spine))
    return f"10.255.0.{k}", f"10.255.0.{k + 1}"


class Lab:
    def __init__(self, storage):
        self.st, self.n = storage, 0
        storage.initialize()
        for lf in LEAFS:
            self.leaf(lf)
            self.put(lf, "ip_interfaces", [{"INTERFACE": f"Ethernet{SPINES.index(s) + 1}",
                                            "IP_ADDRESS": link(lf, s)[0] + "/31"} for s in SPINES])
        for s in SPINES:
            self.put(s, "routes", [self.rec(f"10.{LEAFS.index(lf) + 1}.0.0/24", [link(lf, s)[0]],
                                            [f"Ethernet{LEAFS.index(lf) + 1}"]) for lf in LEAFS]
                     + [self.rec(f"{link(LEAFS[0], s)[1]}/32", ["connected"], ["Ethernet1"])])
            self.put(s, "ip_interfaces", [{"INTERFACE": f"Ethernet{LEAFS.index(lf) + 1}",
                                           "IP_ADDRESS": link(lf, s)[1] + "/31"} for lf in LEAFS])
        self.jobs = []
        self.now = 0.0
        self.tr = ForwardingTracker(storage, lambda: DEVICES, {"forwarding": {}}, jobs_fn=lambda: self.jobs,
                                    clock=lambda: self.now)
        self.tr.config = lambda: self.cfg
        self.cfg = ForwardingConfig.from_dict({})

    @staticmethod
    def rec(prefix, nhs, ifs):
        return {"VRF": "default", "PREFIX": prefix, "PROTOCOL": "C" if nhs == ["connected"] else "B E",
                "ADMIN_DIST": "", "METRIC": "", "NEXT_HOP": nhs, "INTERFACE": ifs}

    def put(self, name, capture, recs, raw=None):
        self.n += 1
        self.st.store(Snapshot(device=name, site="dc1", capture_type=capture, command="x",
                               raw_text=raw or f"{self.n}\n{recs!r}",      # the raw text always moves, like route ages do
                               parsed_data={"records": recs}, collected_at=datetime.utcnow()))

    def leaf(self, lf, up=SPINES):
        self.put(lf, "routes", [self.rec(f"10.{LEAFS.index(lf) + 1}.0.0/24", ["connected"], ["Vlan10"]),
                                self.rec("0.0.0.0/0", [link(lf, s)[1] for s in up],
                                         [f"Ethernet{SPINES.index(s) + 1}" for s in up])])

    def changed(self):
        r = self.tr.run()
        assert r["ok"], r
        return {(c["device"], c["capture_type"]) for c in r["changed"]}


@pytest.fixture(params=[FileBackend, GitBackend])
def lab(request, tmp_path):
    return Lab(request.param(tmp_path / "data"))


def test_first_run_stores_everything_then_nothing(lab):
    assert lab.changed() == {(d, DECISIONS) for d in LEAFS + SPINES} | {(d, PATHS) for d in LEAFS}
    lab.leaf("leaf1.dc1")           # collected again, same routes
    assert lab.changed() == set()


def test_a_lost_uplink_is_one_change_on_that_device(lab):
    lab.changed()
    lab.leaf("leaf1.dc1", up=SPINES[:1])
    assert lab.changed() == {("leaf1.dc1", DECISIONS), ("leaf1.dc1", PATHS)}
    new = lab.st.fetch_latest("leaf1.dc1", "dc1", DECISIONS).parsed_data["records"]
    to2 = next(r for r in new if r["DESTINATION"] == "10.2.0.0/24")
    assert to2["NEXT_HOPS"] == ["10.255.0.1 Ethernet1 -> spine1.dc1"]


def test_a_spine_that_drops_a_route_shows_cause_and_effect(lab):
    lab.changed()
    s = "spine1.dc1"
    lab.put(s, "routes", [lab.rec(f"10.{LEAFS.index(lf) + 1}.0.0/24", [link(lf, s)[0]],
                                  [f"Ethernet{LEAFS.index(lf) + 1}"]) for lf in LEAFS[:2]]
            + [lab.rec(f"{link(LEAFS[0], s)[1]}/32", ["connected"], ["Ethernet1"])])
    # leaf3's own paths don't cross the missing route
    assert lab.changed() == {(s, DECISIONS), ("leaf1.dc1", PATHS), ("leaf2.dc1", PATHS)}
    recs = lab.st.fetch_latest("leaf1.dc1", "dc1", PATHS).parsed_data["records"]
    assert {r["ENDPOINT"]: r["STATUS"] for r in recs} == {"leaf2.dc1": "ok", "leaf3.dc1": "partial"}


def test_an_unreadable_route_table_is_not_a_change(lab):
    lab.changed()
    lab.put("leaf2.dc1", "routes", [])      # a destination to everyone else
    lab.put("spine1.dc1", "routes", [])     # on everyone's path
    r = lab.tr.run()
    assert r["changed"] == [] and r["unreadable"] == ["leaf2.dc1", "spine1.dc1"]
    lab.leaf("leaf2.dc1", up=SPINES[1:])    # reads again, and did change
    assert ("leaf2.dc1", DECISIONS) in lab.changed()


def test_a_transit_table_with_no_readable_history_holds_the_paths_across_it(lab, monkeypatch):
    lab.changed()
    lab.put("spine1.dc1", "routes", [])
    monkeypatch.setattr(lab.st, "list_versions", lambda *a, **k: [])
    r = lab.tr.run()
    assert r["changed"] == [] and r["held"] == LEAFS + ["spine1.dc1"]


def test_semantic_diff_names_the_destinations(lab):
    lab.changed()
    old = lab.st.fetch_latest("leaf1.dc1", "dc1", DECISIONS).parsed_data["records"]
    lab.leaf("leaf1.dc1", up=SPINES[:1])
    lab.changed()
    new = lab.st.fetch_latest("leaf1.dc1", "dc1", DECISIONS).parsed_data["records"]
    added, removed, changed = diff_records(DECISIONS, old, new)
    assert not added and not removed
    assert len(changed) == 2 and "10.2.0.0/24" in str(changed) and "spine2.dc1" in str(changed)


def test_paths_can_be_off_or_too_many(lab):
    for track in ({"paths": False}, {"max_endpoints": 2}):
        lab.cfg = ForwardingConfig.from_dict({"forwarding": {"track": track}})
        lab.changed()
        assert lab.st.fetch_latest_raw("leaf1.dc1", "dc1", PATHS) is None


def test_a_job_with_the_same_capture_name_is_not_overwritten(lab):
    lab.jobs = [{"slug": "f", "capture_type": DECISIONS}]
    r = lab.tr.run()
    assert not r["ok"] and "captures.yaml" in r["error"]
    assert lab.st.fetch_latest_raw("leaf1.dc1", "dc1", DECISIONS) is None


def test_when_it_runs(lab):
    lab.jobs = [{"slug": "bgp", "capture_type": "bgp_summary"}, {"slug": "rt", "capture_type": "routes"},
                {"slug": "lldp", "capture_type": "lldp"}]
    lab.tr.collected(["bgp_summary"])
    lab.now = 1000
    assert not lab.tr.due([])                       # nothing the model reads
    lab.tr.collected(["routes"])
    assert not lab.tr.due([])                       # settling
    lab.now += SETTLE_SECONDS
    assert lab.tr.due([]) and lab.tr.due(["bgp"])
    assert not lab.tr.due(["rt"]) and not lab.tr.due(["lldp"])
    lab.now += 3600
    assert lab.tr.due(["lldp"]) and not lab.tr.due(["rt"])
    lab.tr.run()
    assert not lab.tr.due([])
    lab.cfg = ForwardingConfig.from_dict({"forwarding": {"track": {"enabled": False}}})
    lab.tr.collected(["routes"])
    lab.now += 1000
    assert not lab.tr.due([])


def test_one_search_skips_the_derived_captures(lab):
    lab.changed()
    import re
    hits = lab.st.search_all(re.compile(r"10\.2\.0\.0"))
    assert hits and not {h["capture_type"] for h in hits} & {DECISIONS, PATHS}


def _hops(lab):
    m = ForwardingModel(DEVICES, CaptureReader(lab.st), lab.cfg)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(HOP_COLUMNS)
    w.writerows(hop_rows(build_matrix(m).to_dict(m)))
    return buf.getvalue()


def test_hop_export_diffs_to_what_changed(lab):
    before = _hops(lab)
    rows = [r for r in csv.DictReader(io.StringIO(before)) if (r["src"], r["dst"]) == ("leaf1.dc1", "leaf3.dc1")]
    assert [(r["hop"], r["device"], r["decision"], r["next_device"]) for r in rows] == [
        ("0", "leaf1.dc1", "forward", "spine1.dc1"), ("0", "leaf1.dc1", "forward", "spine2.dc1"),
        ("1", "spine1.dc1", "forward", "leaf3.dc1"), ("1", "spine2.dc1", "forward", "leaf3.dc1"),
        ("2", "leaf3.dc1", "deliver", "")]
    for lf in LEAFS:
        lab.leaf(lf)
    assert _hops(lab) == before
    lab.leaf("leaf1.dc1", up=SPINES[:1])
    gone = set(before.splitlines()) - set(_hops(lab).splitlines())
    assert len(gone) == 4 and all("spine2.dc1" in g and g.startswith("leaf1.dc1,") for g in gone)


class _Tracker:
    def __init__(self):
        self.seen, self.runs = [], 0

    def collected(self, types):
        self.seen.append(set(types))

    def due(self, active):
        return not active

    def run(self):
        self.runs += 1
        return {"ok": True, "changed": [{"device": "a", "capture_type": DECISIONS}, {"device": "a", "capture_type": PATHS}]}


def test_scheduler_runs_it_when_no_job_is_active():
    from netlapse.scheduler import Scheduler
    s = Scheduler.__new__(Scheduler)
    s.forwarding_tracker, s._active_jobs, sent = _Tracker(), {"routes": 1}, []
    s._broadcast = lambda kind, data: sent.append((kind, data))
    s._collected(["routes"])
    s._track_if_due()
    assert s.forwarding_tracker.runs == 0 and s.forwarding_tracker.seen == [{"routes"}]
    s._active_jobs.clear()
    s._track_if_due()
    assert s.forwarding_tracker.runs == 1 and sent == [("forwarding_tracked", {"ok": True, "changed": 1})]
