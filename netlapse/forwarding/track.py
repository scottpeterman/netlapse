"""
Forwarding change tracking: the model, versioned like any other capture.

After a collection run settles, the model is built once over the latest
captures and what it says is stored per device:

  forwarding        one record per destination: what this device does with it
                    (route matched, next hops, where they lead). A change here
                    is on the device that changed.
  forwarding-paths  endpoints only, one record per destination: the whole path
                    the traffic takes. A change here is what the change did.

They go through the normal storage backend, so versions, the change feed, the
semantic diff and as-of all work on them with no special case. Nothing is
stored when the text is the same as last time.

The text holds only what decides forwarding: no route ages, metrics or
capture times, and next hops in a fixed order. A route that flapped and came
back the same is not a change.

A device whose route table suddenly can't be read (a failed parse, a template
edit) would look like a device that lost every route, and an endpoint's subnet
would vanish from every other device. Its last readable table is used instead.
If history no longer has one, the device keeps its last version, and so do the
paths that cross it. A device that never could be modeled is just part of the
picture and holds nothing back.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from typing import Callable, Dict, Iterable, List, Optional, Set

from netlapse.forwarding.config import ForwardingConfig, load_forwarding_config
from netlapse.forwarding.model import ForwardingModel
from netlapse.forwarding.normalize import ip2int, normalize_routes
from netlapse.forwarding.walk import _status, _walk, path_layers
from netlapse.storage.backend import Snapshot
from netlapse.topology.history import CaptureReader
from netlapse.topology.lldp import records_from_envelope

logger = logging.getLogger(__name__)

DECISIONS, PATHS = "forwarding", "forwarding-paths"
COMMAND = "netlapse forwarding track"
VERB = {"fwd": "forward", "delivers": "deliver"}

SETTLE_SECONDS = 30         # after the last relevant job, before building
MAX_WAIT_SECONDS = 3600     # don't wait longer than this on LLDP/address/config jobs
LOOK_BACK = 600             # versions searched for a readable route table


class LastReadable(CaptureReader):
    """Latest captures, except that a tracked device whose route table can't
    be read gets its newest one that can."""

    def __init__(self, storage, routes_capture: str):
        super().__init__(storage)
        self.routes_capture = routes_capture
        self.fallback: Dict[str, str] = {}      # device -> when its table was collected

    @staticmethod
    def _readable(env) -> bool:
        return not normalize_routes(records_from_envelope(env) if env else [])[1]["problem"]

    def parsed(self, site, device, capture_type):
        env, when = super().parsed(site, device, capture_type)
        if (capture_type != self.routes_capture or self._readable(env)
                or self.storage.fetch_latest_raw(device, site, DECISIONS) is None):
            return env, when
        for v in self.storage.list_versions(device, site, limit=LOOK_BACK):
            if v.version_id == "current" or (v.capture_types and capture_type not in v.capture_types):
                continue
            snap = self.storage.fetch_version(device, site, v.version_id, capture_type)
            if snap and self._readable(snap.parsed_data):
                self.fallback[device] = snap.collected_at.isoformat(timespec="seconds")
                return snap.parsed_data, snap.collected_at
        return env, when


def _hop(x: dict) -> str:
    to = x["n"] if x["k"] == "dev" else f"EXIT {x['n']}"
    return " ".join(p for p in (x.get("nh") or "", x.get("if") or "", "->", to) if p)


def decision_record(dest, a: dict) -> dict:
    return {
        "DESTINATION": dest.subnet, "ENDPOINT": dest.endpoint,
        "DECISION": VERB.get(a["t"], a["t"]), "ROUTE": a.get("p", ""), "MATCH": a.get("c", ""),
        "PROTOCOL": a.get("proto", ""),
        "NEXT_HOPS": sorted(dict.fromkeys(_hop(x) for x in a.get("x", []))) or ([a["if"]] if a.get("if") else []),
    }


def path_record(model: ForwardingModel, dest, src: str, actions: Dict[str, dict], w: dict) -> dict:
    delivered = [n for n in w["reach"] if actions.get(n, {}).get("t") == "delivers"]
    first = actions[src]
    return {
        "DESTINATION": dest.subnet, "ENDPOINT": dest.endpoint,
        "STATUS": _status(w["terms"], delivered, model.members(dest.endpoint)),
        "ENDS": sorted(w["terms"]),
        "HOPS": str(w["maxh"]) if w["minh"] == w["maxh"] else f"{w['minh']}-{w['maxh']}",
        "FANOUT": str(len({(x["k"], x["n"]) for x in first.get("x", [])})),
        "ECMP_PATHS": str(w["np"]),
        "PATH": [f"{i}: {', '.join(sorted(layer))}" for i, layer in enumerate(path_layers(actions, [src])) if i],
        "EXITS": sorted(w["exits"]),
    }


def _text(records: List[dict], head: Iterable[str], items: Iterable[str]) -> str:
    """One line per destination, its next hops or hops indented below it.
    Fixed field order and no alignment to other rows, so one changed record
    is one changed block."""
    out = []
    for r in records:
        out.append(f"{r['DESTINATION']} {r['ENDPOINT']}: "
                   + " ".join(", ".join(v) if isinstance(v, list) else v
                              for v in (r[k] for k in head) if v))
        for k in items:
            out.extend(f"    {v}" for v in r[k])
    return "\n".join(out) + "\n"


def decisions_text(records):
    return _text(records, ("DECISION", "ROUTE", "MATCH", "PROTOCOL"), ("NEXT_HOPS",))


def paths_text(records):
    rows = [{**r, "HOPS": f"hops {r['HOPS']}", "FANOUT": f"fanout {r['FANOUT']}",
             "ECMP_PATHS": f"paths {r['ECMP_PATHS']}", "EXITS": [f"exit {e}" for e in r["EXITS"]]} for r in records]
    return _text(rows, ("STATUS", "ENDS", "HOPS", "FANOUT", "ECMP_PATHS"), ("PATH", "EXITS"))


def build_captures(model: ForwardingModel, lost: Set[str] = frozenset(), paths: bool = True) -> Dict[str, dict]:
    """{node: {capture type: records}} for every device the model can speak for.

    lost: devices whose routes were readable before and aren't now.
    """
    out: Dict[str, dict] = {n: {DECISIONS: []} for n in model.by_node
                            if n not in lost and n not in model.problems}
    dests = sorted(model.destinations.values(), key=lambda d: (d.net, d.plen, d.endpoint))
    sources = [n for n, st in model.by_node.items() if st.endpoint and n in out] if paths else []
    held: Set[str] = set()
    for n in sources:
        out[n][PATHS] = []
    for d in dests:
        dint = ip2int(d.host)
        actions: Dict[str, dict] = {}

        def act(n, dint=dint, plen=d.plen):
            return model.action(n, dint, plen)

        for n in out:
            actions[n] = act(n)
            out[n][DECISIONS].append(decision_record(d, actions[n]))
        for src in sources:
            if src in model.members(d.endpoint):
                continue
            w = _walk(actions, src, act)
            if lost & w["reach"]:
                held.add(src)
            else:
                out[src][PATHS].append(path_record(model, d, src, actions, w))
    for src in held:
        # Part of its paths can't be told apart from an outage: keep the last version.
        del out[src][PATHS]
    return out


class ForwardingTracker:
    """Builds and stores the two captures, and decides when it's time to."""

    def __init__(self, storage, devices_fn: Callable[[], List[dict]], app_config: Optional[dict] = None,
                 jobs_fn: Optional[Callable[[], List[dict]]] = None, config_path: Optional[str] = None,
                 clock: Callable[[], float] = time.monotonic):
        self.storage, self.devices_fn, self.jobs_fn = storage, devices_fn, jobs_fn
        self.app_config, self.config_path, self.clock = app_config or {}, config_path, clock
        self._lock = threading.Lock()       # one run at a time
        self._state = threading.Lock()
        self._first = self._last = None     # first and latest unhandled collection
        self.last_run: Optional[dict] = None

    def config(self) -> ForwardingConfig:
        return load_forwarding_config(self.config_path, self.app_config)

    @staticmethod
    def inputs(cfg: ForwardingConfig) -> Set[str]:
        """Capture types the model is built from."""
        return {cfg.routes_capture, cfg.lldp_capture, cfg.config_capture, *cfg.address_captures}

    # ── when ─────────────────────────────────────────────────────────────

    def collected(self, capture_types: Iterable[str]) -> None:
        """A job or Collect Now finished storing these capture types."""
        try:
            cfg = self.config()
        except Exception as e:
            logger.error("Forwarding tracking: %s", e)
            return
        if not cfg.track_enabled or not self.inputs(cfg) & set(capture_types):
            return
        with self._state:
            self._last = self.clock()
            if self._first is None:
                self._first = self._last

    def due(self, active_slugs: Iterable[str]) -> bool:
        """Time to build? Not while a job that feeds the model is running or
        waiting: half-collected tables show changes that never happened. LLDP,
        address and config jobs hold it for an hour at most; a route job
        holds it until it's done."""
        with self._state:
            first, last = self._first, self._last
        if first is None or self.clock() - last < SETTLE_SECONDS:
            return False
        active = set(active_slugs)
        if not active:
            return True
        cfg = self.config()
        types = {j["capture_type"] for j in (self.jobs_fn() if self.jobs_fn else []) if j["slug"] in active}
        if cfg.routes_capture in types:
            return False
        return not (types & self.inputs(cfg)) or self.clock() - first >= MAX_WAIT_SECONDS

    # ── run ──────────────────────────────────────────────────────────────

    def run(self, trigger: str = "scheduled") -> dict:
        """Build from the latest captures and store what changed."""
        with self._lock:
            with self._state:
                self._first = self._last = None
            t0 = time.monotonic()
            result = self._run(trigger)
            result.update(at=datetime.utcnow().isoformat(timespec="seconds") + "Z", trigger=trigger,
                          seconds=round(time.monotonic() - t0, 1))
            self.last_run = result
            return result

    def _run(self, trigger: str) -> dict:
        cfg = self.config()
        clash = {j["capture_type"] for j in (self.jobs_fn() if self.jobs_fn else [])} & {DECISIONS, PATHS}
        if clash:
            msg = (f"a job already collects capture type {', '.join(sorted(clash))}: rename it in captures.yaml "
                   f"to track forwarding changes")
            logger.error("Forwarding tracking: %s", msg)
            return {"ok": False, "error": msg, "changed": []}
        reader = LastReadable(self.storage, cfg.routes_capture)
        model = ForwardingModel(self.devices_fn(), reader, cfg, sites=cfg.track_sites or None)
        if reader.fallback:
            logger.warning("Forwarding tracking: route table unreadable, used the last good one: %s",
                           ", ".join(f"{d} ({t})" for d, t in sorted(reader.fallback.items())))
        if not model.destinations:
            return {"ok": True, "devices": 0, "endpoints": 0, "changed": [], "held": [],
                    "note": "no endpoints with a destination"}

        def stored(node, capture):
            d = model.by_node[node].device
            return self.storage.fetch_latest_raw(d["name"], d["site_slug"], capture)

        lost = {n for n in model.problems if stored(n, DECISIONS) is not None}
        paths = cfg.track_paths and len(model.endpoints) <= cfg.track_max_endpoints
        if cfg.track_paths and not paths:
            logger.warning("Forwarding tracking: %d endpoints is over track.max_endpoints (%d), paths not stored",
                           len(model.endpoints), cfg.track_max_endpoints)
        captures = build_captures(model, lost, paths)
        now, changed = datetime.utcnow(), []
        for node, by_type in sorted(captures.items()):
            d = model.by_node[node].device
            snaps, kinds = [], []
            for capture, records in by_type.items():
                text = decisions_text(records) if capture == DECISIONS else paths_text(records)
                before = stored(node, capture)
                if before == text:
                    continue
                snaps.append(Snapshot(device=d["name"], site=d["site_slug"], capture_type=capture, command=COMMAND,
                                      raw_text=text, parsed_data={"records": records}, collected_at=now))
                kinds.append({"device": node, "capture_type": capture, "new": before is None})
            if snaps:
                try:
                    self.storage.store_batch(snaps, trigger=trigger)
                except Exception as e:      # still differs next run, so it isn't lost
                    logger.error("Forwarding tracking: storing %s failed: %s", node, e)
                    continue
                changed.extend(kinds)
        held = sorted(lost | {n for n, st in model.by_node.items() if paths and st.endpoint and n in captures
                              and PATHS not in captures[n]})
        if held:
            logger.warning("Forwarding tracking: kept the last version for %d device(s), route tables unreadable on %s",
                           len(held), ", ".join(sorted(lost)))
        logger.info("Forwarding tracking: %d devices, %d changed", len(captures), len({c["device"] for c in changed}))
        return {"ok": True, "devices": len(captures), "endpoints": len(model.destinations), "paths": paths,
                "changed": changed, "held": held, "unreadable": sorted(lost | set(reader.fallback))}
