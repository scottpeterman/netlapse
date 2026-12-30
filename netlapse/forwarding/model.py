"""
Forwarding model: what every device would do with a packet, from stored captures.

Built from DCIM devices plus a CaptureReader, so it works on "latest" or on any
point in time the storage backend can reconstruct (as_of).

Loading happens in two passes to keep memory flat:

  1. Endpoints: their connected routes give the destinations (a data VLAN
     of their own, a unique connected subnet, or a loopback /32 when edges
     or cores are the endpoints). Tables up to KEEP_ENDPOINT_ROUTES are held for pass 2;
     bigger ones (an edge with a full table) are read again there instead of
     being held, so a set of full-table endpoints never sits in memory at once.
  2. Every device, endpoints included: only routes that could be the longest
     match for one of the destinations (every (plen, masked dest) pair goes in
     a cover set; a route is kept if it's in the set). Addresses a device owns
     come from its full table before filtering. A 300k-route edge becomes a few
     dozen routes.

An MLAG pair is one endpoint. At layer 3 two TORs with the same data VLAN are
one place: a host's traffic can enter on either and either delivers it. The pair
is a logical node ("leaf01+leaf02.dc1") in `groups`; by_node still holds the two
real devices, and walks start from both.

A device's next hop becomes a device by, in order:
  ip        the next-hop address is owned by exactly one other device
  ip+lldp   owned by several; the LLDP neighbor on the egress port picks one
  lldp      not owned by anyone known; the LLDP neighbor on the egress port
Anything else is an exit: the packet leaves the modeled network (transit,
unmanaged gear) or ownership data is missing — the report lists which.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from netlapse.forwarding.config import ForwardingConfig
from netlapse.forwarding.normalize import (
    MASKS, Route, fmt_prefix, int2ip, ip2int, junos_load_balances, normalize_routes,
    owned_from_records, owned_from_routes, parse_prefix,
)
from netlapse.topology.history import CaptureReader
from netlapse.topology.lldp import normalize_records, records_from_envelope
from netlapse.topology.names import NameResolver, interface_key

logger = logging.getLogger(__name__)

# Endpoint tables up to this size are kept between pass 1 and pass 2; larger
# ones are read twice rather than held (memory over time for full tables).
KEEP_ENDPOINT_ROUTES = 50_000

_SKIP_SUBNET_IFS = ("loopback", "lo0", "management", "mgmt", "em", "fxp", "me0", "null")


class LPM:
    """Longest-prefix match: one dict per prefix length, longest first."""

    def __init__(self, routes: Iterable[Route]):
        self.by_len: Dict[int, Dict[int, Route]] = defaultdict(dict)
        for r in routes:
            self.by_len[r[1]].setdefault(r[0], r)
        self.lens = sorted(self.by_len, reverse=True)
        self.count = sum(len(v) for v in self.by_len.values())

    def lookup(self, addr: int) -> Optional[Route]:
        for p in self.lens:
            hit = self.by_len[p].get(addr & MASKS[p])
            if hit is not None:
                return hit
        return None


@dataclass
class DeviceState:
    node: str                       # NameResolver node id (name, or name@site if reused)
    device: dict
    endpoint: bool
    lpm: LPM
    owned: Set[str]
    lldp: Dict[str, str]            # interface_key(local port) -> neighbor node
    lldp_unmodeled: Dict[str, str]  # interface_key(local port) -> raw neighbor name
    routes_at: Optional[datetime]
    route_info: dict
    routes_total: int = 0
    loopbacks: List[str] = field(default_factory=list)   # /32s on loopback interfaces, from the full table


@dataclass
class Destination:
    endpoint: str       # node id
    subnet: str
    net: int
    plen: int
    host: str
    interface: str
    unique: bool
    candidates: List[str] = field(default_factory=list)


class ForwardingModel:
    def __init__(self, devices: Iterable[dict], reader: CaptureReader, cfg: ForwardingConfig,
                 sites: Optional[Iterable[str]] = None,
                 progress: Optional[Callable[[str], None]] = None,
                 extra_destinations: Optional[Iterable[str]] = None):
        self.cfg = cfg
        self.reader = reader
        self.sites = sorted(set(sites)) if sites else []
        self.progress = progress or (lambda msg: None)
        # Addresses a trace will ask about beyond the endpoint subnets; transit
        # tables keep the routes that could match them too.
        self.extra_destinations = [ip for ip in (extra_destinations or []) if ip]

        # The caller chooses the device set (the CLI passes status=active).
        all_devs = list(devices)
        self.resolver = NameResolver(all_devs)
        scope = [d for d in all_devs if not self.sites or d.get("site_slug") in self.sites]
        self.excluded = sorted(d["name"] for d in scope if cfg.is_excluded(d))
        self.devices = [d for d in scope if not cfg.is_excluded(d)]
        self.by_node: Dict[str, DeviceState] = {}
        self.destinations: Dict[str, Destination] = {}
        self.problems: Dict[str, str] = {}
        self.owners: Dict[str, Set[str]] = defaultdict(set)
        # data_vlan mode: endpoints left without a destination because every
        # data VLAN they have is also connected elsewhere -> {node: [why, ...]}
        self.shared_vlans: Dict[str, List[str]] = {}
        self.groups: Dict[str, Tuple[str, str]] = {}    # logical endpoint -> its two devices
        self.member_of: Dict[str, str] = {}             # device -> logical endpoint
        self.mlag_notes: List[str] = []                 # configured pairs that couldn't be used
        self._load()

    # ── loading ──────────────────────────────────────────────────────────

    def _routes(self, d: dict):
        env, when = self.reader.parsed(d["site_slug"], d["name"], self.cfg.routes_capture)
        # As of a past time, a capture whose raw text hasn't changed since is
        # served from the current file, whose envelope carries the latest
        # collection time. It was already true at as_of: report it as such.
        as_of = self.reader.as_of
        if as_of is not None and when is not None:
            try:
                if when.replace(tzinfo=None) > as_of.replace(tzinfo=None):
                    when = as_of.replace(tzinfo=None)
            except (TypeError, AttributeError):
                pass
        recs = records_from_envelope(env) if env else []
        fib_only, nh_note = self._junos_fib_only(d, recs)
        by_vrf, info = normalize_routes(recs, fib_only=fib_only)
        if nh_note:
            info = {**info, "junos_nh": nh_note}
        return by_vrf.get(self.cfg.vrf, []), info, when, len(recs)

    def _junos_fib_only(self, d: dict, recs: List[dict]) -> Tuple[bool, str]:
        """Which Junos next hops count for this device, and why ("" when not Junos).

        `show route` marks one next hop ">" per route even when a
        forwarding-table export load-balances across all of them, so in auto
        mode the stored config decides; without one, only ">" counts.
        """
        if not recs or not any(k in recs[0] for k in ("ACTIVE", "TABLE")):
            return True, ""
        mode = self.cfg.junos_nh
        if mode == "fib":
            return True, "installed (>): forced"
        if mode == "rib":
            return False, "all active-path: forced"
        text, _ = self.reader.raw(d["site_slug"], d["name"], self.cfg.config_capture)
        lb, why = junos_load_balances(text, self.cfg.vrf)
        if lb:
            return False, f"all active-path: {why}"
        return True, f"installed (>): {why}"

    def _owned_ifaces(self, d: dict) -> Set[str]:
        owned: Set[str] = set()
        for ct in self.cfg.address_captures:
            env, _ = self.reader.parsed(d["site_slug"], d["name"], ct)
            if env:
                owned.update(owned_from_records(records_from_envelope(env)))
        return owned

    def _lldp(self, d: dict) -> Tuple[Dict[str, str], Dict[str, str]]:
        env, _ = self.reader.parsed(d["site_slug"], d["name"], self.cfg.lldp_capture)
        mapped, unmodeled = {}, {}
        if not env:
            return mapped, unmodeled
        for claim in normalize_records(records_from_envelope(env)):
            hit, _how = self.resolver.resolve_ex(claim.remote_name, claim.remote_ip,
                                                 from_site=d.get("site_slug"), exclude_id=d["id"])
            for port in (claim.local_port, claim.parent_port):
                k = interface_key(port)
                if not k:
                    continue
                if hit is not None:
                    mapped.setdefault(k, self.resolver.node_id_for(hit))
                elif claim.remote_name:
                    unmodeled.setdefault(k, claim.remote_name)
        return mapped, unmodeled

    def _loopbacks(self, routes: List[Route]) -> List[str]:
        rx = self.cfg.loopback_if_re
        out = set()
        for net, plen, kind, _proto, hops in routes:
            if plen == 32 and kind in ("conn", "local") and (net >> 24) != 127:
                ifname = (hops[0][1] if hops else "") or ""
                if rx and rx.search(ifname):
                    out.add(net)
        return [int2ip(n) for n in sorted(out)]

    def _add(self, d: dict, routes: List[Route], info: dict, when, total: int, endpoint: bool,
             owned_hosts: Set[str], loopbacks: Optional[List[str]] = None):
        node = self.resolver.node_id_for(d)
        owned = set(owned_hosts) | self._owned_ifaces(d)
        lldp, unmodeled = self._lldp(d)
        st = DeviceState(node=node, device=d, endpoint=endpoint, lpm=LPM(routes), owned=owned,
                         lldp=lldp, lldp_unmodeled=unmodeled, routes_at=when, route_info=info,
                         routes_total=total, loopbacks=list(loopbacks or []))
        self.by_node[node] = st
        for ip in owned:
            self.owners[ip].add(node)
        if info.get("problem"):
            self.problems[node] = info["problem"]

    def _load(self):
        cfg = self.cfg
        order = lambda x: (x.get("site_slug") or "", x["name"])
        endpoints = sorted((d for d in self.devices if cfg.is_endpoint(d)), key=order)
        others = sorted((d for d in self.devices if not cfg.is_endpoint(d)), key=order)
        total = len(self.devices)
        done = 0

        # Pass 1: endpoints -> destination candidates and owned host routes
        held: Dict[str, tuple] = {}
        cands: Dict[str, List[Tuple[int, int, str]]] = {}
        for d in endpoints:
            routes, info, when, n = self._routes(d)
            node = self.resolver.node_id_for(d)
            cands[node] = self._candidates(d, routes)
            keep = routes if len(routes) <= KEEP_ENDPOINT_ROUTES else None
            held[node] = (d, keep, info, when, n, set(owned_from_routes(routes)), self._loopbacks(routes))
            del routes
            done += 1
            self.progress(f"[{done}/{total}] {d['name']}: {n} routes (endpoint"
                          + (")" if keep is not None else ", read again after destinations)"))

        self._pick_destinations(cands, held)

        # Pass 2: every device, filtered to routes that can matter
        dest_ints = [ip2int(x.host) for x in self.destinations.values()]
        for extra in self.extra_destinations:
            pp = parse_prefix(extra if "/" in extra else f"{extra}/32")
            if pp:
                dest_ints.append(pp[0] + (1 if pp[1] < 32 else 0))
        cover = {(p, di & MASKS[p]) for di in dest_ints for p in range(33)}
        # Routes more specific than an endpoint subnet and inside it (a /32 to
        # one server, a /25 split) are kept too, so a trace to any address in
        # an endpoint subnet is exact without reloading the tables.
        inside = {(d.plen, d.net) for d in self.destinations.values()}
        inside_lens = sorted({p for p, _ in inside})

        def keep(routes: List[Route]) -> List[Route]:
            return [r for r in routes if (r[1], r[0]) in cover
                    or any(r[1] > p and (p, r[0] & MASKS[p]) in inside for p in inside_lens)]

        for node, (d, routes, info, when, n, owned, loops) in held.items():
            if routes is None:
                routes = self._routes(d)[0]
            kept = keep(routes)
            del routes
            self._add(d, kept, info, when, n, endpoint=True, owned_hosts=owned, loopbacks=loops)
        held.clear()

        for d in others:
            routes, info, when, n = self._routes(d)
            kept = keep(routes)
            self._add(d, kept, info, when, n, endpoint=False, owned_hosts=set(owned_from_routes(routes)),
                      loopbacks=self._loopbacks(routes))
            del routes
            done += 1
            self.progress(f"[{done}/{total}] {d['name']}: {n} routes -> {len(kept)} kept")

        if cfg.dest_source == "data_vlan":
            self._drop_shared_vlans()

    def _connected_on(self, net: int, plen: int, exclude: Iterable[str]) -> List[str]:
        """Modeled devices not in `exclude` with net/plen as a connected route."""
        out = []
        for node, st in self.by_node.items():
            if node in exclude:
                continue
            r = st.lpm.by_len.get(plen, {}).get(net)
            if r is not None and r[2] in ("conn", "local"):
                out.append(node)
        return sorted(out)

    def _drop_shared_vlans(self):
        """A data VLAN connected on any other modeled device (an agg carrying the
        SVI, an anycast gateway) isn't one endpoint's own: drop it. The two
        devices of an MLAG pair are one endpoint, so they don't count.
        Pass 1 only saw endpoints; this sees every device's kept table, which
        always holds the exact route for each destination."""
        for node, d in list(self.destinations.items()):
            members = self.members(node)
            others = self._connected_on(d.net, d.plen, members)
            if others:
                del self.destinations[node]
                self.groups.pop(node, None)
                for m in members:
                    self.member_of.pop(m, None)
                    also = sorted(others + [x for x in members if x != m])
                    self.shared_vlans.setdefault(m, []).append(
                        f"{d.subnet} ({d.interface}) also on {', '.join(also)}")

    def _candidates(self, d: dict, routes: List[Route]) -> List[Tuple[int, int, str]]:
        """(plen, net, interface) an endpoint could be reached on, best first."""
        cfg = self.cfg
        c = []
        if cfg.dest_source == "loopback":
            primary = ip2int((d.get("primary_ip4") or "").split("/")[0]) if d.get("primary_ip4") else None
            for net, plen, kind, proto, hops in routes:
                if plen != 32 or kind not in ("conn", "local") or (net >> 24) == 127:
                    continue
                ifname = (hops[0][1] if hops else "") or ""
                if not (cfg.loopback_if_re and cfg.loopback_if_re.search(ifname)):
                    continue
                c.append((plen, net, ifname))
            # The device's primary address when it is a loopback, then the
            # lowest-numbered loopback interface, then the lowest address.
            return sorted(set(c), key=lambda x: (x[1] != primary, x[2].lower(), x[1]))
        if cfg.dest_source not in ("unique_connected", "data_vlan"):
            return []
        vlan = cfg.dest_source == "data_vlan"
        for net, plen, kind, proto, hops in routes:
            if kind != "conn" or not (cfg.min_plen <= plen <= cfg.max_plen):
                continue
            ifname = (hops[0][1] if hops else "") or ""
            if ifname.lower().startswith(_SKIP_SUBNET_IFS):
                continue
            if vlan and not (cfg.vlan_if_re and cfg.vlan_if_re.search(ifname)):
                continue
            if cfg.dest_if_re and not cfg.dest_if_re.search(ifname):
                continue
            if not any((net & MASKS[dp]) == dn and plen >= dp for dn, dp in cfg.dest_within):
                continue
            c.append((plen, net, ifname))
        return sorted(set(c))

    # ── MLAG pairs ───────────────────────────────────────────────────────

    def members(self, node: str) -> Tuple[str, ...]:
        """The real devices behind an endpoint: both of a pair, else itself."""
        return self.groups.get(node, (node,))

    def endpoint_of(self, node: Optional[str]) -> Optional[str]:
        """The endpoint a device belongs to: its MLAG pair, else itself."""
        return self.member_of.get(node, node)

    def _group(self, a: str, b: str) -> str:
        """Register a pair. 'leaf01.dc1' + 'leaf02.dc1' -> 'leaf01+leaf02.dc1'."""
        a, b = sorted((a, b))
        (sa, da, ra), (sb, db, rb) = a.partition("."), b.partition(".")
        name = f"{sa}+{sb}{da}{ra}" if (da, ra) == (db, rb) else f"{a}+{b}"
        self.groups[name] = (a, b)
        self.member_of[a] = self.member_of[b] = name
        return name

    def _configured_pairs(self, held: Dict[str, tuple]) -> List[Tuple[str, str]]:
        """mlag_pairs whose two devices are both endpoints of this model."""
        def find(name):
            return next((n for n, h in held.items() if n == name or h[0]["name"] == name), None)
        found = [(find(x), find(y)) for x, y in self.cfg.mlag_pairs]
        return [(a, b) for a, b in found if a and b]

    def _pair_endpoints(self, cands: Dict[str, List[Tuple[int, int, str]]], held: Dict[str, tuple]):
        """Join endpoints that serve the same data VLANs into MLAG pairs.

        Configured pairs first. In auto mode, then: two endpoints in one site,
        neither with a VLAN of its own, and at least one VLAN on exactly those
        two. A device takes the partner it shares most VLANs with. A VLAN on
        three or more endpoints never pairs anything.
        """
        cfg = self.cfg
        if cfg.dest_source not in ("data_vlan", "unique_connected"):
            return
        holders: Dict[Tuple[int, int], Set[str]] = defaultdict(set)
        for node, c in cands.items():
            for plen, net, _ in c:
                holders[(plen, net)].add(node)

        def common(a, b):
            return [x for x in cands[a] if holders[(x[0], x[1])] == {a, b}]

        def join(a, b, vlans):
            name = self._group(a, b)
            plen, net, ifname = vlans[0]
            self.destinations[name] = self._dest(name, net, plen, ifname, True,
                                                 [f"{fmt_prefix(n, p)} ({i})" for p, n, i in vlans])

        for a, b in self._configured_pairs(held):
            vlans = common(a, b)
            if a in self.member_of or b in self.member_of:
                self.mlag_notes.append(f"{a} + {b}: a device can be in one pair only")
            elif not vlans:
                self.mlag_notes.append(f"{a} + {b}: no data VLAN on exactly these two devices")
            else:
                join(a, b, vlans)
        if cfg.mlag != "auto":
            return
        own = {n for h in holders.values() if len(h) == 1 for n in h}
        free = [n for n in cands if n not in own and n not in self.member_of]
        options = {tuple(sorted(h)) for h in holders.values() if len(h) == 2 and h <= set(free)}
        ranked = []
        for a, b in options:
            if held[a][0].get("site_slug") == held[b][0].get("site_slug"):
                vlans = common(a, b)
                ranked.append((-len(vlans), vlans[0][0], a, b, vlans))
        for _n, _plen, a, b, vlans in sorted(ranked):
            if a not in self.member_of and b not in self.member_of:
                join(a, b, vlans)

    def _pair_listed(self, held: Dict[str, tuple]):
        """list mode: a prefix given to exactly two devices in a site is a pair."""
        by_prefix: Dict[Tuple[int, int], List[str]] = defaultdict(list)
        for node, d in self.destinations.items():
            by_prefix[(d.net, d.plen)].append(node)
        configured = {tuple(sorted(p)) for p in self._configured_pairs(held)}
        for nodes in by_prefix.values():
            if len(nodes) != 2:
                continue
            a, b = sorted(nodes)
            same_site = held[a][0].get("site_slug") == held[b][0].get("site_slug")
            if (a, b) in configured or (self.cfg.mlag == "auto" and same_site):
                d = self.destinations.pop(a)
                self.destinations.pop(b)
                name = self._group(a, b)
                d.endpoint = name
                self.destinations[name] = d

    def _pick_destinations(self, cands: Dict[str, List[Tuple[int, int, str]]], held: Dict[str, tuple]):
        cfg = self.cfg
        if cfg.dest_source == "list":
            for item in cfg.dest_list:
                dev, pfx = item.get("device"), item.get("prefix")
                node = next((n for n, h in held.items() if h[0]["name"] == dev or n == dev), None)
                pp = parse_prefix(pfx)
                if node and pp:
                    self.destinations[node] = self._dest(node, pp[0], pp[1], item.get("interface", ""), True, [pfx])
            self._pair_listed(held)
            return

        self._pair_endpoints(cands, held)
        # A subnet (or anycast loopback) on several endpoints isn't any one
        # endpoint's own: shared mgmt/OOB segment. Unique candidates win.
        count = defaultdict(int)
        for c in cands.values():
            for plen, net, _ in c:
                count[(net, plen)] += 1
        for node, c in cands.items():
            if node in self.member_of:
                continue
            uniq = [x for x in c if count[(x[1], x[0])] == 1]
            if cfg.dest_source == "data_vlan" and not uniq:
                # Only shared VLANs (or none): no destination. Say which were shared.
                if c:
                    holders = {(n_, p_): sorted(o for o, oc in cands.items() if o != node and
                                                any(x[1] == n_ and x[0] == p_ for x in oc))
                               for p_, n_, _i in c}
                    self.shared_vlans[node] = [f"{fmt_prefix(n_, p_)} ({i_}) also on "
                                               f"{', '.join(holders[(n_, p_)])}" for p_, n_, i_ in c]
                continue
            pick = (uniq or c or [None])[0]
            if pick is None:
                continue
            plen, net, ifname = pick
            self.destinations[node] = self._dest(node, net, plen, ifname, bool(uniq),
                                                 [f"{fmt_prefix(n, p)} ({i})" for p, n, i in c])

    def _dest(self, node, net, plen, ifname, unique, cands) -> Destination:
        size = 1 << (32 - plen)
        host = net + min(self.cfg.host_offset, max(size - 2, 0))
        return Destination(endpoint=node, subnet=fmt_prefix(net, plen), net=net, plen=plen,
                           host=int2ip(host), interface=ifname, unique=unique, candidates=cands)

    # ── queries ──────────────────────────────────────────────────────────

    @property
    def endpoints(self) -> List[str]:
        """Logical endpoints: an MLAG pair is one."""
        return sorted({self.endpoint_of(n) for n, s in self.by_node.items() if s.endpoint},
                      key=lambda n: (self.site_of(n), n))

    def site_of(self, node: str) -> str:
        st = self.by_node.get(self.members(node)[0])
        return (st.device.get("site_slug") or "") if st else ""

    def ambiguous_ips(self) -> Dict[str, List[str]]:
        return {ip: sorted(o) for ip, o in self.owners.items() if len(o) > 1}

    def capture_skew(self) -> dict:
        times = {n: s.routes_at for n, s in self.by_node.items() if s.routes_at}
        if not times:
            return {"newest": None, "oldest": None, "stale": []}
        newest = max(times.values())
        limit = self.cfg.stale_minutes * 60
        stale = sorted(((n, int((newest - t).total_seconds() // 60)) for n, t in times.items()
                        if (newest - t).total_seconds() > limit), key=lambda x: -x[1])
        return {"newest": newest.isoformat(timespec="seconds"),
                "oldest": min(times.values()).isoformat(timespec="seconds"),
                "stale": [{"device": n, "minutes_behind": m} for n, m in stale]}

    def resolve(self, node: str, nh_ip: Optional[str], ifname: str) -> Tuple[str, str, str]:
        """Next hop -> (kind 'dev'|'exit', target, how)."""
        st = self.by_node[node]
        k = interface_key(ifname) if ifname else ""
        lldp_node = st.lldp.get(k) if k else None
        if lldp_node is not None and lldp_node not in self.by_node:
            lldp_node = None    # resolved to a DCIM device outside the modeled scope
        if nh_ip:
            own = self.owners.get(nh_ip, set()) - {node}
            if len(own) == 1:
                return "dev", next(iter(own)), "ip"
            if len(own) > 1:
                if lldp_node in own:
                    return "dev", lldp_node, "ip+lldp"
                return "dev", sorted(own)[0], "ip-ambiguous"
        if lldp_node and lldp_node != node:
            return "dev", lldp_node, "lldp"
        if k and st.lldp.get(k):
            return "exit", f"{st.lldp[k]} ({nh_ip or ifname})", "out-of-scope"
        if k and st.lldp_unmodeled.get(k):
            return "exit", f"{st.lldp_unmodeled[k]} ({nh_ip or ifname})", "lldp-unmodeled"
        return "exit", f"{nh_ip or '?'} via {ifname or '?'}", "unresolved"

    def action(self, node: str, dest_int: int, dest_plen: int) -> dict:
        """What `node` does with a packet for dest_int. JSON-ready."""
        st = self.by_node[node]
        # An address the device owns is received there whatever the route
        # table shows (EOS/IOS list the connected /31, not a local /32).
        if st.owned and int2ip(dest_int) in st.owned:
            return {"t": "delivers", "p": f"{int2ip(dest_int)}/32", "c": "specific", "proto": "owned", "if": ""}
        r = st.lpm.lookup(dest_int)
        if r is None:
            return {"t": "noroute"}
        net, plen, kind, proto, hops = r
        cls = "default" if plen == 0 else ("specific" if plen >= dest_plen else "aggregate")
        base = {"p": fmt_prefix(net, plen), "c": cls, "proto": proto}
        if kind == "drop":
            return {"t": "blackhole", **base}
        if kind in ("conn", "local"):
            return {"t": "delivers", **base, "if": (hops[0][1] if hops else "")}
        if kind == "overlay":
            return {"t": "overlay", **base, "if": ", ".join(i for _, i in hops)}
        if kind == "unk":
            return {"t": "unknown", **base}
        targets = []
        for nh_ip, ifname in hops:
            k, name, how = self.resolve(node, nh_ip, ifname)
            targets.append({"k": k, "n": name, "nh": nh_ip, "if": ifname, "how": how})
        return {"t": "fwd", **base, "x": targets}

    def covers(self, ip: str) -> bool:
        """True when a trace to `ip` is exact on this model without reloading tables."""
        pp = parse_prefix(ip if "/" in ip else f"{ip}/32")
        if pp is None:
            return False
        a = pp[0]
        if any((a & MASKS[d.plen]) == d.net for d in self.destinations.values()):
            return True
        return ip in self.extra_destinations

    def address_for(self, name: str) -> Optional[str]:
        """An address a modeled device owns, for tracing to it by name: its
        primary IPv4 when it owns it, else its first loopback /32, else its
        lowest owned address. None when the name isn't a modeled device or it
        owns nothing."""
        node = self.node_for_name(name)
        if node is None:
            return None
        st = self.by_node[node]
        primary = (st.device.get("primary_ip4") or "").split("/")[0]
        if primary and primary in st.owned:
            return primary
        if st.loopbacks:
            return st.loopbacks[0]
        return min(st.owned, key=ip2int) if st.owned else None

    def no_destination_reason(self, node: str) -> Optional[str]:
        """Why an endpoint has no destination in data_vlan mode (None when it has
        one, isn't an endpoint, or another mode is in use). Used instead of
        falling back to an address the device owns: a TOR's loopback is routed
        under different policy than its data VLAN, so the answer would mislead."""
        st = self.by_node.get(node)
        if (st is None or not st.endpoint or self.endpoint_of(node) in self.destinations
                or self.cfg.dest_source != "data_vlan"):
            return None
        if node in self.shared_vlans:
            return (f"{node} has no data VLAN of its own: " + "; ".join(self.shared_vlans[node])
                    + " (shared VLANs are left out)")
        return (f"{node} has no data VLAN: no connected subnet on a VLAN/irb interface "
                f"inside the forwarding.yaml limits")

    def node_for_name(self, name: str) -> Optional[str]:
        if name in self.by_node or name in self.groups:
            return name
        hit = self.resolver.resolve(name)
        if hit is not None:
            n = self.resolver.node_id_for(hit)
            return n if n in self.by_node else None
        return None
