#!/usr/bin/env python3
"""
netlapse_route_probe.py — what netlapse stored for one route, per device.

Pulls the parsed `routes` capture records covering an address or prefix from a
running netlapse (same session-cookie login as netlapse_api_example.py),
without loading the whole table into the browser. For each device:

  * every stored route that covers the target, longest first (the default
    route included), as the template parsed it
  * the longest match, with its next hops and which ones Junos marked ">"
  * if the netlapse package is importable here, what the forwarding model
    makes of that record with Junos next hops "installed (>)" and
    "all active-path" (fib_only true / false)

The server filters the records (a regex on the prefix field), so one request
per device covers a 48k-route table.

Usage:
    export NETLAPSE_USER=admin NETLAPSE_PASS=...
    python tools/netlapse_route_probe.py 10.7.6.1 qfx.iad1 qfx.iad2 agg351.iad1
    python tools/netlapse_route_probe.py 10.7.6.0/24 qfx.iad1 --json
    python tools/netlapse_route_probe.py 10.7.6.1 qfx.iad1 --base http://jump:8888 --table inet.0

Stdlib only; the model comparison needs netlapse importable (run it from the
repo or the netlapse venv) and is skipped otherwise.
"""

import argparse
import getpass
import http.cookiejar
import ipaddress
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request


def make_opener():
    jar = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def request(opener, method, url, body=None, token=None, timeout=120):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        resp = opener.open(req, timeout=timeout)
        return resp.getcode(), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except urllib.error.URLError as e:
        print(f"connection error: {e.reason}", file=sys.stderr)
        sys.exit(2)


def get_json(opener, base, path, token, params=None):
    url = f"{base}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    code, body = request(opener, "GET", url, token=token)
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        data = {"detail": body[:300]}
    return code, data


def login(opener, base, user, password):
    code, body = request(opener, "POST", f"{base}/api/v1/auth/login",
                         body={"username": user, "password": password})
    if code != 200:
        print(f"login failed (HTTP {code}): {body}", file=sys.stderr)
        sys.exit(1)


# ── target ────────────────────────────────────────────────────────────────

def covering(target: str):
    """Every IPv4 network that contains the target, /0 to the target's length."""
    net = ipaddress.ip_network(target if "/" in target else f"{target}/32", strict=False)
    return [net.supernet(new_prefix=p) if p < net.prefixlen else net for p in range(net.prefixlen + 1)]


def find_device(devices, name):
    exact = [d for d in devices if d.get("name") == name]
    if exact:
        return exact[0]
    short = [d for d in devices if (d.get("name") or "").split(".")[0] == name.split(".")[0]
             and (d.get("name") or "").startswith(name)]
    return short[0] if len(short) == 1 else None


def route_key(rec):
    """(network, plen) of a parsed route record, whatever the template's field names."""
    p = rec.get("PREFIX")
    p = p[0] if isinstance(p, list) and p else p
    if p and "/" in str(p):
        n, _, l = str(p).partition("/")
        return n, l
    n = rec.get("NETWORK")
    l = rec.get("PREFIX_LENGTH") or ("32" if n else "")
    return (str(n) if n else None), str(l)


def as_list(v):
    if v is None or v == "":
        return []
    return v if isinstance(v, list) else [v]


# ── model view (optional) ───────────────────────────────────────────────────

def model_view(records):
    try:
        from netlapse.forwarding.normalize import fmt_prefix, normalize_routes
    except Exception:
        return None
    out = {}
    for label, fib_only in (("installed (>)", True), ("all active-path", False)):
        by_vrf, _info = normalize_routes(records, fib_only=fib_only)
        rows = []
        for vrf, routes in sorted(by_vrf.items()):
            for net, plen, kind, proto, hops in sorted(routes, key=lambda r: -r[1]):
                rows.append({"vrf": vrf, "prefix": fmt_prefix(net, plen), "kind": kind, "proto": proto,
                             "next_hops": [f"{h or ''} {i or ''}".strip() for h, i in hops]})
        out[label] = rows
    return out


# ── main ──────────────────────────────────────────────────────────────────

def probe(opener, base, token, dev, cover, table):
    code, first = get_json(opener, base, f"/api/v1/devices/{dev['id']}/captures/routes/records", token,
                           {"limit": 1})
    if code != 200:
        return {"device": dev["name"], "error": f"HTTP {code}: {first.get('detail')}"}
    schema = first.get("schema") or []
    nets = {(str(n.network_address), str(n.prefixlen)) for n in cover}
    if "PREFIX" in schema:
        rx = "^(" + "|".join(re.escape(f"{n}/{l}") for n, l in sorted(nets)) + ")$"
        where = [f"PREFIX~{rx}"]
    elif "NETWORK" in schema:
        rx = "^(" + "|".join(sorted({re.escape(n) for n, _ in nets})) + ")$"
        where = [f"NETWORK~{rx}"]
    else:
        return {"device": dev["name"], "error": f"no PREFIX or NETWORK field in the route records: {schema}"}
    if table and "TABLE" in schema:
        where.append(f"TABLE={table}")
    elif table and "VRF" in schema:
        where.append(f"VRF={table}")
    code, data = get_json(opener, base, f"/api/v1/devices/{dev['id']}/captures/routes/records", token,
                          {"where": where, "limit": 500})
    if code != 200:
        return {"device": dev["name"], "error": f"HTTP {code}: {data.get('detail')}"}
    recs = [r for r in data.get("records") or [] if route_key(r) in nets]
    recs.sort(key=lambda r: -int(route_key(r)[1] or 0))
    return {"device": dev["name"], "platform": dev.get("platform_slug") or dev.get("platform"),
            "template": data.get("template"), "collected_at": data.get("collected_at"),
            "command": data.get("command"), "total_routes": data.get("total"),
            "records": recs, "model": model_view(recs) if recs else None}


def show(res, target):
    print(f"\n━━ {res['device']}  {res.get('platform') or ''}")
    if res.get("error"):
        print(f"  {res['error']}")
        return
    print(f"  routes capture: {res['total_routes']} records · {res['template']} · collected {res['collected_at']}")
    if not res["records"]:
        print(f"  no stored route covers {target} (not even a default)")
        return
    for i, r in enumerate(res["records"]):
        n, l = route_key(r)
        tag = "longest match" if i == 0 else "covering"
        where = r.get("TABLE") or r.get("VRF") or ""
        proto = r.get("PROTOCOL") or ""
        nhs, ifs, sel = as_list(r.get("NEXT_HOP")), as_list(r.get("INTERFACE")), as_list(r.get("SELECTED"))
        print(f"  {n}/{l}  {proto}  {where}  [{tag}]")
        for j, nh in enumerate(nhs or [""]):
            mark = sel[j] if j < len(sel) else ""
            print(f"      {'>' if mark == '>' else ' '} {nh or ''} {ifs[j] if j < len(ifs) else ''}".rstrip())
        if r.get("NH_TYPE"):
            print(f"      {r['NH_TYPE']}")
        if len(nhs) > 1 and sel and sum(1 for s in sel if s == ">") == 1:
            print(f"      ↳ {len(nhs)} next hops, one marked '>': Junos marks one even when it load-balances; "
                  f"the config's forwarding-table export decides (or: show route forwarding-table destination {target.split('/')[0]})")
    m = res.get("model")
    if m:
        top = route_key(res["records"][0])
        top_p = f"{top[0]}/{top[1]}"
        print("  forwarding model, longest match:")
        for label, rows in m.items():
            hit = next((x for x in rows if x["prefix"] == top_p), None)
            if hit:
                print(f"    {label:16} {hit['kind']:5} {', '.join(hit['next_hops']) or '-'}")
    elif m is None:
        print("  (netlapse not importable here: model comparison skipped)")


def main():
    ap = argparse.ArgumentParser(description="Show the stored, parsed routes covering an address on given devices")
    ap.add_argument("target", help="address or prefix, e.g. 10.7.6.1 or 10.7.6.0/24")
    ap.add_argument("devices", nargs="+", help="device names (full, or short when unique)")
    ap.add_argument("--base", default=os.environ.get("NETLAPSE_BASE", "http://localhost:8888"))
    ap.add_argument("-u", "--user", default=os.environ.get("NETLAPSE_USER"))
    ap.add_argument("-p", "--password", default=os.environ.get("NETLAPSE_PASS"))
    ap.add_argument("--token", help="API token (Bearer) — skips session login")
    ap.add_argument("--table", help="only this routing table / VRF (Junos inet.0, EOS default)")
    ap.add_argument("--json", action="store_true", help="print the results as JSON")
    args = ap.parse_args()

    try:
        cover = covering(args.target)
    except ValueError as e:
        ap.error(f"not an IPv4 address or prefix: {e}")

    opener = make_opener()
    if not args.token:
        user = args.user or input("username: ")
        password = args.password or getpass.getpass("password: ")
        login(opener, args.base, user, password)

    code, devices = get_json(opener, args.base, "/api/v1/devices", args.token)
    if code != 200:
        print(f"could not list devices (HTTP {code}): {devices}", file=sys.stderr)
        sys.exit(1)
    devices = devices if isinstance(devices, list) else devices.get("devices", [])

    results = []
    for name in args.devices:
        dev = find_device(devices, name)
        if dev is None:
            results.append({"device": name, "error": "no such device (or the short name isn't unique)"})
            continue
        results.append(probe(opener, args.base, args.token, dev, cover, args.table))

    if args.json:
        print(json.dumps(results, indent=2, default=str))
        return
    for r in results:
        show(r, args.target)


if __name__ == "__main__":
    main()
