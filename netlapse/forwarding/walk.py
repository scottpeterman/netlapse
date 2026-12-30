"""
Walks over the forwarding model.

For one destination, every device's action (longest match -> next hops) is
fixed, so the network is a graph per destination. A source's path is a walk
of that graph: ECMP branches fan out, branches can converge on a shared device
(normal, not a loop), and a device that reaches itself again is a loop.

Terminals:
  delivers   connected/local route covers the destination
  blackhole  Null0 / Reject / Discard (an aggregate with nothing behind it)
  noroute    no matching route at all
  overlay    route points into a tunnel/VXLAN interface the model can't follow
  unknown    a route with no usable next hop
  exit       next hop leaves the modeled devices (transit, unmanaged, out of scope)
  loop       forwarding returns to a device already on the path

Destinations come from forwarding.yaml: by default each endpoint's own data
VLAN (data_vlan), so a pair (A, B) walks from A to B's VLAN and its reverse
(B, A) from B back to A's VLAN.

An MLAG pair is one endpoint: as a source its walk is both devices' walks
together, as a destination either device delivers. Fanout is that of the device
with fewer first hops, so one member losing an uplink still shows.

Pair status:
  ok         every branch delivers at the destination endpoint
  elsewhere  every branch delivers, but on another device (shared L2 segment)
  partial    some branches deliver
  fail       none do

Symmetric: the two directions cross the same set of transit devices. ECMP is
compared as sets, so two directions sharing every device but using different
links are symmetric here.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from netlapse.forwarding.model import ForwardingModel
from netlapse.forwarding.normalize import ip2int, parse_prefix


def _walk(actions: Dict[str, dict], src: str, action_fn: Callable[[str], dict]) -> dict:
    memo: Dict[str, dict] = {}
    on_stack = set()

    def visit(n: str) -> dict:
        if n in memo:
            return memo[n]
        if n in on_stack:
            return {"terms": {"loop"}, "minh": 0, "maxh": 0, "np": 1, "reach": {n}, "dep": set(), "exits": set()}
        on_stack.add(n)
        a = actions.get(n)
        if a is None:
            a = actions[n] = action_fn(n)
        if a["t"] != "fwd":
            res = {"terms": {a["t"]}, "minh": 0, "maxh": 0, "np": 1, "reach": {n}, "dep": set(), "exits": set()}
        else:
            terms, mins, maxs, np_, reach, dep, exits = set(), [], [], 0, {n}, set(), set()
            if a["c"] in ("default", "aggregate"):
                dep.add(n)
            targets = list(dict.fromkeys((t["k"], t["n"]) for t in a["x"]))
            for k, name in targets:
                if k == "exit":
                    terms.add("exit")
                    exits.add(f"{n} -> {name}")
                    mins.append(1)
                    maxs.append(1)
                    np_ += 1
                    continue
                c = visit(name)
                terms |= c["terms"]
                mins.append(c["minh"] + 1)
                maxs.append(c["maxh"] + 1)
                np_ += c["np"]
                reach |= c["reach"]
                dep |= c["dep"]
                exits |= c["exits"]
            res = {"terms": terms or {"unknown"}, "minh": min(mins) if mins else 0,
                   "maxh": max(maxs) if maxs else 0, "np": np_ or 1, "reach": reach, "dep": dep, "exits": exits}
        on_stack.discard(n)
        if "loop" not in res["terms"]:
            memo[n] = res
        return res

    return visit(src)


def _walk_from(model: ForwardingModel, actions: Dict[str, dict], src: str,
               action_fn: Callable[[str], dict]) -> dict:
    """_walk from an endpoint: both devices of an MLAG pair, merged."""
    ws = [_walk(actions, m, action_fn) for m in model.members(src)]
    if len(ws) == 1:
        return ws[0]
    return {"minh": min(w["minh"] for w in ws), "maxh": max(w["maxh"] for w in ws),
            "np": sum(w["np"] for w in ws),
            **{k: set().union(*(w[k] for w in ws)) for k in ("terms", "reach", "dep", "exits")}}


def _status(terms: set, delivered_at: List[str], dst: Tuple[str, ...]) -> str:
    if terms == {"delivers"}:
        return "ok" if (not dst or set(dst) & set(delivered_at)) else "elsewhere"
    return "partial" if "delivers" in terms else "fail"


def _summary(model: ForwardingModel, actions: Dict[str, dict], src: str, dst: Optional[str], s: dict) -> dict:
    delivered_at = sorted(n for n in s["reach"] if actions.get(n, {}).get("t") == "delivers")
    fanout = min(len({(x["k"], x["n"]) for x in a.get("x", [])}) if a["t"] == "fwd" else 0
                 for a in (actions[m] for m in model.members(src)))
    return {
        "status": _status(s["terms"], delivered_at, model.members(dst) if dst else ()), "terms": sorted(s["terms"]),
        "minh": s["minh"], "maxh": s["maxh"], "np": s["np"], "reach": sorted(s["reach"]),
        "dep": len(s["dep"]), "dep_devs": sorted(s["dep"]), "exits": sorted(s["exits"]),
        "fanout": fanout, "delivered_at": delivered_at,
    }


@dataclass
class MatrixResult:
    endpoints: List[str]
    pairs: Dict[Tuple[str, str], dict]
    actions: Dict[str, Dict[str, dict]]
    endpoint_summary: List[dict]
    meta: dict

    def to_dict(self, model: ForwardingModel) -> dict:
        return {
            "meta": self.meta,
            "tors": [{"name": n, "site": model.site_of(n), "subnet": model.destinations[n].subnet,
                      "dest": model.destinations[n].host, "interface": model.destinations[n].interface,
                      "unique": model.destinations[n].unique, "members": list(model.members(n))} for n in self.endpoints],
            "tor_summary": self.endpoint_summary,
            "pairs": {f"{a}|{b}": p for (a, b), p in self.pairs.items()},
            "actions": self.actions,
            "devices": {n: {"id": s.device.get("id"), "site": model.site_of(n),
                            "platform": s.device.get("platform_slug"), "role": s.device.get("role_slug"),
                            "is_tor": s.endpoint} for n, s in model.by_node.items()},
        }


def build_matrix(model: ForwardingModel, progress: Optional[Callable[[str], None]] = None) -> MatrixResult:
    progress = progress or (lambda m: None)
    eps = [n for n in model.endpoints if n in model.destinations]
    pairs: Dict[Tuple[str, str], dict] = {}
    per_dest: Dict[str, Dict[str, dict]] = {}
    for i, dst in enumerate(eps, 1):
        d = model.destinations[dst]
        dint, dplen = ip2int(d.host), d.plen
        actions: Dict[str, dict] = {}

        def action_fn(n, dint=dint, dplen=dplen):
            return model.action(n, dint, dplen)

        for src in eps:
            if src == dst:
                continue
            pairs[(src, dst)] = _summary(model, actions, src, dst, _walk_from(model, actions, src, action_fn))
        per_dest[dst] = actions
        if i % 10 == 0 or i == len(eps):
            progress(f"destinations {i}/{len(eps)}")

    for (a, b), p in pairs.items():
        r = pairs.get((b, a))
        ends = {*model.members(a), *model.members(b)}
        fa, fb = set(p["reach"]) - ends, set(r["reach"]) - ends
        p["sym"] = fa == fb
        p["only_fwd"] = sorted(fa - fb)
        p["only_rev"] = sorted(fb - fa)

    summary = []
    for t in eps:
        outp = [pairs[(t, d)] for d in eps if d != t]
        inp = [pairs[(s, t)] for s in eps if s != t]
        fan = Counter(p["fanout"] for p in outp)
        summary.append({
            "tor": t, "site": model.site_of(t), "subnet": model.destinations[t].subnet,
            "out_ok": sum(p["status"] == "ok" for p in outp), "in_ok": sum(p["status"] == "ok" for p in inp),
            "asym": sum(p["sym"] is False for p in outp),
            "fanout_min": min(fan) if fan else 0, "fanout_max": max(fan) if fan else 0,
            "single_homed_pairs": fan.get(1, 0), "maxh": max((p["maxh"] for p in outp), default=0),
        })

    status = Counter(p["status"] for p in pairs.values())
    terms = Counter(t for p in pairs.values() for t in p["terms"])
    sigs = {tuple(p["reach"][1:]) for p in pairs.values()}
    meta = {
        "sites": model.sites, "as_of": model.reader.as_of.isoformat() if model.reader.as_of else None,
        "tors": len(eps), "pairs": len(pairs), "devices": len(model.by_node),
        "status": dict(status), "terminals": dict(terms),
        "asymmetric": sum(p["sym"] is False for p in pairs.values()), "signatures": len(sigs),
        "no_dest_tors": sorted(n for n in model.endpoints if n not in model.destinations),
        "shared_vlans": {n: v for n, v in sorted(model.shared_vlans.items())},
        "mlag_pairs": {n: list(m) for n, m in sorted(model.groups.items())}, "mlag_notes": model.mlag_notes,
        "excluded": model.excluded, "problems": model.problems,
        "ambiguous_ips": model.ambiguous_ips(), "skew": model.capture_skew(),
        "config": model.cfg.source_path, "scope": model.cfg.scope(),
        "junos_nh": {n: s.route_info["junos_nh"] for n, s in sorted(model.by_node.items())
                     if s.route_info.get("junos_nh")},
    }
    return MatrixResult(endpoints=eps, pairs=pairs, actions=per_dest, endpoint_summary=summary, meta=meta)


def _own_prefix_len(model: ForwardingModel, dint: int, fallback: int) -> int:
    best = -1
    for st in model.by_node.values():
        r = st.lpm.lookup(dint)
        if r is not None and r[1] > best and r[2] != "drop":
            best = r[1]
    return best if best > 0 else fallback


def return_address(model: ForwardingModel, src: str) -> Optional[str]:
    """Where the reverse of a trace from `src` goes: the source endpoint's own
    probe address when it has one, else an address the device owns. In
    data_vlan mode an endpoint without a data VLAN of its own gets no reverse
    (its loopback follows different policy than the data it would stand for)."""
    node = model.node_for_name(src)
    if node is None:
        return None
    d = model.destinations.get(model.endpoint_of(node))
    if d:
        return d.host
    if model.no_destination_reason(node):
        return None
    return model.address_for(node)


def device_target(model: ForwardingModel, dest: str) -> str:
    """The address a trace to `dest` aims at when `dest` names a device: an
    endpoint's destination host, else an address the device owns. Raises
    ValueError for a data_vlan endpoint without a data VLAN of its own."""
    node = model.node_for_name(dest)
    if node is None:
        return dest
    d = model.destinations.get(model.endpoint_of(node))
    if d:
        return d.host
    why = model.no_destination_reason(node)
    if why:
        raise ValueError(why)
    return model.address_for(dest) or dest


def trace_both(model: ForwardingModel, src: str, dest: str) -> dict:
    """Forward trace plus the reverse: from where the forward path delivered
    back to the source. With several delivering devices (anycast, a shared
    segment) the reverse starts at the first and says so."""
    out = trace(model, src, dest)
    origin = out.get("dest_endpoint") or (out.get("delivered_at") or [None])[0]
    back_to = return_address(model, src)
    rev = None
    src_ep = model.endpoint_of(out["src"])
    if origin and back_to and origin != src_ep:
        rev = trace(model, origin, back_to)
        rev["from_note"] = (f"from {origin}, one of {len(out['delivered_at'])} delivering devices"
                            if len(out.get("delivered_at") or []) > 1
                            and set(out["delivered_at"]) - set(model.members(origin)) else "")
        ends = {*model.members(src_ep), *model.members(model.endpoint_of(origin))}
        fa, fb = set(out["reach"]) - ends, set(rev["reach"]) - ends
        out["sym"] = fa == fb
        out["only_fwd"] = sorted(fa - fb)
        out["only_rev"] = sorted(fb - fa)
    elif not origin:
        out["reverse_note"] = "no reverse: the forward path didn't deliver anywhere"
    elif not back_to:
        why = model.no_destination_reason(out["src"])
        out["reverse_note"] = f"no reverse: {why}" if why else f"no reverse: {out['src']} owns no known address"
    out["reverse"] = rev
    return out


def path_layers(actions: Dict[str, dict], start: List[str]) -> List[List[str]]:
    """Devices by first hop count reached, from the starting devices on."""
    layers, seen, frontier = [list(start)], set(start), list(start)
    while frontier and len(layers) < 64:
        nxt = []
        for n in frontier:
            a = actions.get(n, {})
            for x in a.get("x", []) if a.get("t") == "fwd" else []:
                if x["k"] == "dev" and x["n"] not in seen:
                    seen.add(x["n"])
                    nxt.append(x["n"])
        if nxt:
            layers.append(nxt)
        frontier = nxt
    return layers


HOP_COLUMNS = ["src", "src_subnet", "dst", "dst_subnet", "hop", "device", "decision", "route", "match", "protocol",
               "next_hop", "interface", "next_device", "resolved_by"]


def hop_rows(data: dict):
    """The matrix hop by hop, one row per next hop, from MatrixResult.to_dict.

    Sorted, with no build or capture times, so exports of the same forwarding
    are the same file and two exports can be diffed line by line.
    """
    tors = {t["name"]: t for t in data["tors"]}
    for key in sorted(data["pairs"], key=lambda k: k.split("|", 1)):
        src, dst = key.split("|", 1)
        actions = data["actions"].get(dst, {})
        for hop, layer in enumerate(path_layers(actions, tors[src].get("members") or [src])):
            for dev in sorted(layer):
                a = actions[dev]
                base = [src, tors[src]["subnet"], dst, tors[dst]["subnet"], hop, dev,
                        {"fwd": "forward", "delivers": "deliver"}.get(a["t"], a["t"]),
                        a.get("p", ""), a.get("c", ""), a.get("proto", "")]
                if a["t"] != "fwd":
                    yield base + ["", a.get("if", ""), "", ""]
                    continue
                for nh, ifn, to, how in sorted({(x.get("nh") or "", x.get("if") or "",
                                                 x["n"] if x["k"] == "dev" else f"EXIT {x['n']}", x["how"])
                                                for x in a["x"]}):
                    yield base + [nh, ifn, to, how]


def trace(model: ForwardingModel, src: str, dest: str) -> dict:
    """
    Offline fibtrace: src device -> destination IP (or prefix, or endpoint name).
    Returns the summary plus the per-hop layers the walk took.
    """
    node = model.node_for_name(src)
    if node is None:
        raise KeyError(f"unknown or excluded device: {src}")
    dst_node = None
    if model.endpoint_of(model.node_for_name(dest)) in model.destinations:
        dst_node = model.endpoint_of(model.node_for_name(dest))
        d = model.destinations[dst_node]
        dint, dplen, label = ip2int(d.host), d.plen, f"{d.host} ({d.subnet} on {dst_node})"
    else:
        named = None
        if parse_prefix(dest if "/" in dest else f"{dest}/32") is None:
            # A modeled device that isn't an endpoint: trace to an address it owns
            # (data_vlan mode refuses an endpoint whose VLAN was left out).
            why = model.no_destination_reason(model.node_for_name(dest) or "")
            if why:
                raise ValueError(why)
            named = model.address_for(dest)
            if named is None and model.node_for_name(dest) is not None:
                raise ValueError(f"{dest} owns no known address (add the ip-interfaces capture)")
        target = named or dest
        pp = parse_prefix(target if "/" in target else f"{target}/32")
        if pp is None:
            raise ValueError(f"not an IPv4 address, prefix or device: {dest}")
        dint, dplen = pp
        if dplen < 32:
            dint += 1
        label = f"{named} ({model.node_for_name(dest)})" if named else dest
        for n, dd in model.destinations.items():
            if (dint & ((0xFFFFFFFF << (32 - dd.plen)) & 0xFFFFFFFF)) == dd.net:
                dst_node, dplen = n, dd.plen
                break
        else:
            # Not in an endpoint subnet: the destination's own prefix is the
            # longest route any modeled device has for it. A hop matching that
            # is "specific", a shorter one "aggregate", /0 "default".
            dplen = _own_prefix_len(model, dint, dplen)

    # Transit tables only hold routes that can match the endpoint subnets and
    # the model's extra_destinations; build the model with the traced address
    # in extra_destinations (the CLI does) to trace anything else.
    actions: Dict[str, dict] = {}
    s = _walk_from(model, actions, node, lambda n: model.action(n, dint, dplen))
    out = _summary(model, actions, node, dst_node, s)

    layers = path_layers(actions, list(model.members(node)))
    out.update({"src": node, "dest": label, "dest_endpoint": dst_node,
                "layers": [[{"device": n, "id": model.by_node[n].device.get("id"),
                             "site": model.site_of(n), **actions[n]} for n in layer] for layer in layers]})
    return out
