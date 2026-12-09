"""
Model cache for the API.

Building a model reads every in-scope device's route table, so it's done once
per (sites, endpoint scope, as_of) and reused until something it was built
from changes. The endpoint scope is the per-request choice of roles,
platforms, manufacturers and destination mode (ForwardingConfig.scoped); an
empty scope means forwarding.yaml as written.

  latest   the signature is the mtime of every in-scope device's route, LLDP
           and address capture, plus forwarding.yaml and the DCIM device set.
           A collection run that rewrites any of them invalidates the entry;
           stat() on a few hundred files is cheap next to reloading
           300k-route tables.
  as_of    the past doesn't change: keyed by the resolved timestamp only.

One build per key at a time (a second request waits for the first and gets
its result). A few entries are kept, least recently used evicted first.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from netlapse.forwarding.config import ForwardingConfig, load_forwarding_config
from netlapse.forwarding.model import ForwardingModel
from netlapse.forwarding.walk import build_matrix, return_address, trace, trace_both

logger = logging.getLogger(__name__)

MAX_ENTRIES = 4


class _Entry:
    __slots__ = ("signature", "model", "data", "built_at", "seconds")

    def __init__(self, signature, model, data, built_at, seconds):
        self.signature = signature
        self.model = model
        self.data = data
        self.built_at = built_at
        self.seconds = seconds


class ForwardingService:
    def __init__(self, storage, devices_fn: Callable[[], List[dict]],
                 app_config: Optional[dict] = None, config_path: Optional[str] = None):
        self.storage = storage
        self.devices_fn = devices_fn
        self.app_config = app_config or {}
        self.config_path = config_path
        self._entries: "OrderedDict[tuple, _Entry]" = OrderedDict()
        self._locks: Dict[tuple, threading.Lock] = {}
        self._guard = threading.Lock()

    # ── config / scope ───────────────────────────────────────────────────

    def config(self) -> ForwardingConfig:
        return load_forwarding_config(self.config_path, self.app_config)

    @staticmethod
    def norm_scope(scope: Optional[dict]) -> Tuple[Tuple[str, object], ...]:
        """Hashable, order-independent scope: (key, value) with empty values dropped."""
        out = []
        for k in ("roles", "platforms", "manufacturers"):
            vals = sorted({x.strip().lower() for v in (scope or {}).get(k) or []
                           for x in str(v).split(",") if x.strip()})
            if vals:
                out.append((k, tuple(vals)))
        for k in ("dest", "junos_nh"):
            v = ((scope or {}).get(k) or "").strip().lower()
            if v:
                out.append((k, v))
        return tuple(out)

    def scoped_config(self, scope_t: Tuple[Tuple[str, object], ...] = ()) -> ForwardingConfig:
        sc = dict(scope_t)
        return self.config().scoped(roles=sc.get("roles"), platforms=sc.get("platforms"),
                                    manufacturers=sc.get("manufacturers"), dest=sc.get("dest"),
                                    junos_nh=sc.get("junos_nh"))

    @staticmethod
    def _norm_sites(sites: Optional[Iterable[str]]) -> Tuple[str, ...]:
        out = set()
        for s in sites or []:
            out.update(x.strip() for x in str(s).split(",") if x.strip())
        return tuple(sorted(out))

    def _signature(self, devices: List[dict], sites: Tuple[str, ...], cfg: ForwardingConfig,
                   as_of: Optional[datetime]) -> tuple:
        dev_sig = tuple(sorted((d["id"], d["name"], d.get("site_slug"), d.get("role_slug"),
                                d.get("platform_slug"), d.get("manufacturer_slug"))
                               for d in devices if not sites or d.get("site_slug") in sites))
        cfg_mtime = 0.0
        if cfg.source_path and Path(cfg.source_path).is_file():
            cfg_mtime = Path(cfg.source_path).stat().st_mtime
        if as_of is not None:
            return ("as_of", as_of.isoformat(), dev_sig, cfg.source_path, cfg_mtime)
        base = Path(self.storage.base_path)
        caps = [cfg.routes_capture, cfg.lldp_capture] + list(cfg.address_captures)
        if cfg.junos_nh == "auto":
            caps.append(cfg.config_capture)
        mt = []
        for d in devices:
            if sites and d.get("site_slug") not in sites:
                continue
            ddir = base / (d.get("site_slug") or "") / d["name"]
            for c in caps:
                p = ddir / f"{c}.json"
                try:
                    mt.append(p.stat().st_mtime_ns)
                except OSError:
                    mt.append(0)
        return ("latest", tuple(mt), dev_sig, cfg.source_path, cfg_mtime)

    def _lock_for(self, key) -> threading.Lock:
        with self._guard:
            lk = self._locks.get(key)
            if lk is None:
                lk = self._locks[key] = threading.Lock()
            return lk

    # ── public ───────────────────────────────────────────────────────────

    def matrix(self, sites=None, as_of: Optional[datetime] = None, refresh: bool = False,
               scope: Optional[dict] = None) -> Tuple[dict, dict]:
        """(matrix dict, cache info). Builds or reuses the model for (sites, scope, as_of)."""
        entry, cached = self._get(sites, as_of, refresh, scope)
        info = {"cached": cached, "built_at": entry.built_at, "build_seconds": round(entry.seconds, 2)}
        return entry.data, info

    def model(self, sites=None, as_of: Optional[datetime] = None, scope: Optional[dict] = None) -> ForwardingModel:
        return self._get(sites, as_of, False, scope)[0].model

    def trace(self, src: str, dest: str, sites=None, as_of: Optional[datetime] = None,
              scope: Optional[dict] = None) -> dict:
        """Offline trace, both directions. Uses the cached model when it can
        answer exactly; else one one-off model covering both directions."""
        entry, cached = self._get(sites, as_of, False, scope)
        model = entry.model
        if model.node_for_name(src) is None:
            raise KeyError(f"unknown or excluded device: {src}")
        fwd_target = dest
        if model.node_for_name(dest) is not None and model.node_for_name(dest) not in model.destinations:
            fwd_target = model.address_for(dest) or dest     # non-endpoint device: its own address
        back_to = return_address(model, src)
        targets = [t for t in (fwd_target, back_to) if t]
        exact = all(model.node_for_name(t) in model.destinations or model.covers(t) for t in targets)
        one_off = None
        if not exact:
            from netlapse.topology.history import CaptureReader
            t0 = time.monotonic()
            model = ForwardingModel(self.devices_fn(), CaptureReader(self.storage, as_of),
                                    self.scoped_config(self.norm_scope(scope)),
                                    sites=self._norm_sites(sites), extra_destinations=targets)
            one_off = round(time.monotonic() - t0, 2)
        out = trace_both(model, src, dest)
        out["model"] = {"cached": cached and one_off is None, "one_off_build_seconds": one_off,
                        "built_at": entry.built_at}
        return out

    def options(self, sites=None) -> dict:
        """Roles, platforms and manufacturers present in the sites, for picking endpoints.

        Counted over active devices that forwarding.yaml doesn't exclude, so
        every choice offered can actually produce endpoints. Slugs are the DCIM
        reference slugs (Admin > Reference Data).
        """
        cfg = self.config()
        sites_t = self._norm_sites(sites)
        devs = [d for d in self.devices_fn()
                if (not sites_t or d.get("site_slug") in sites_t) and not cfg.is_excluded(d)]

        def tally(slug_key, name_key):
            acc: Dict[str, dict] = {}
            for d in devs:
                slug = (d.get(slug_key) or "").lower()
                if not slug:
                    continue
                row = acc.setdefault(slug, {"slug": slug, "name": d.get(name_key) or slug, "devices": 0})
                row["devices"] += 1
            return sorted(acc.values(), key=lambda r: r["slug"])

        return {
            "sites": list(sites_t),
            "devices": len(devs),
            "roles": tally("role_slug", "role_name"),
            "platforms": tally("platform_slug", "platform_name"),
            "manufacturers": tally("manufacturer_slug", "manufacturer_name"),
            "defaults": cfg.scope(),
            "default_endpoints": sum(1 for d in devs if cfg.is_endpoint(d)),
            "config": cfg.source_path,
        }

    def check(self, sites=None, as_of: Optional[datetime] = None, scope: Optional[dict] = None) -> dict:
        model = self.model(sites, as_of, scope)
        rows = []
        for node in sorted(model.by_node, key=lambda n: (model.site_of(n), n)):
            st = model.by_node[node]
            d = model.destinations.get(node)
            rows.append({
                "device": node, "id": st.device.get("id"), "site": model.site_of(node),
                "role": st.device.get("role_slug"), "platform": st.device.get("platform_slug"),
                "endpoint": st.endpoint, "routes": st.routes_total,
                "usable": st.route_info.get("usable", 0), "family": st.route_info.get("family"),
                "owned": len(st.owned), "lldp": len(st.lldp),
                "routes_at": st.routes_at.isoformat(timespec="seconds") if st.routes_at else None,
                "destination": ({"subnet": d.subnet, "interface": d.interface, "unique": d.unique}
                                if d else None),
                "problem": st.route_info.get("problem") or "",
                "junos_nh": st.route_info.get("junos_nh") or "",
            })
        return {"devices": rows, "excluded": model.excluded, "config": model.cfg.source_path}

    def invalidate(self):
        with self._guard:
            self._entries.clear()

    # ── internals ────────────────────────────────────────────────────────

    def _get(self, sites, as_of, refresh, scope=None) -> Tuple[_Entry, bool]:
        from netlapse.topology.history import CaptureReader

        sites_t = self._norm_sites(sites)
        scope_t = self.norm_scope(scope)
        key = (sites_t, scope_t, as_of.isoformat() if as_of else None)
        with self._lock_for(key):
            devices = self.devices_fn()
            cfg = self.scoped_config(scope_t)
            sig = self._signature(devices, sites_t, cfg, as_of)
            with self._guard:
                entry = self._entries.get(key)
                if entry is not None and entry.signature == sig and not refresh:
                    self._entries.move_to_end(key)
                    return entry, True
            t0 = time.monotonic()
            model = ForwardingModel(devices, CaptureReader(self.storage, as_of), cfg, sites=sites_t)
            result = build_matrix(model)
            built_at = datetime.now().isoformat(timespec="seconds")
            result.meta["built_at"] = built_at
            data = result.to_dict(model)
            entry = _Entry(sig, model, data, built_at, time.monotonic() - t0)
            logger.info("forwarding model built for sites=%s scope=%s as_of=%s in %.1fs (%d endpoints)",
                        ",".join(sites_t) or "all", dict(scope_t) or "forwarding.yaml", key[2] or "latest",
                        entry.seconds, len(result.endpoints))
            with self._guard:
                self._entries[key] = entry
                self._entries.move_to_end(key)
                while len(self._entries) > MAX_ENTRIES:
                    self._entries.popitem(last=False)
            return entry, False
