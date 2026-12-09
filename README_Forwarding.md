# Forwarding

The forwarding model answers "how does A reach B" from stored captures. It reads the route table, LLDP and interface addresses netlapse already collects, does a longest-prefix match on every device, and follows the next hops. Nothing is collected for it and no device is contacted: if the route, LLDP and address jobs run, the model exists. It can also be built for any past point in time the storage backend can reconstruct.

Two uses:

- **trace**: an offline fibtrace from one device to an address, prefix or endpoint.
- **matrix**: every endpoint to every other endpoint, both directions, with an HTML heatmap, CSV and JSON. Endpoints are leaf/TOR switches by default; pick any DCIM role (edges, cores, spines) per build.

Both are in the web UI under **Forwarding** (next to Topology), in the API, and on the CLI.

![Forwarding view: site picker and as-of time, the den1 and den2 sites selected, summary cards (36 endpoints, 1260 directed pairs, 1225 delivered, 35 failed, 908 asymmetric) and the endpoint matrix colored by status and hop count](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_overview.png)

The screenshots on this page come from the synthetic demo network in `tools/demo_lab.py` (the two Denver sites, 36 leafs, a handful of deliberate faults), regenerated with `tools/screenshots.py`. None of it is a real network.

## Web view

`#/forwarding` builds the matrix for the selected sites, latest or as of a UTC time. Nothing is built until a site is picked: a model over every site reads every route table and is rarely the question. A build that takes more than a moment shows a dialog with its scope and elapsed time; **Cancel** stops waiting, while the server finishes the build and caches it, so the next Build returns at once. Changing a site, role or filter after a build doesn't rebuild on its own: the hint line says *selection changed* until you press Build.

**Endpoints** are picked from the DCIM roles present in the selected sites (with device counts), optionally narrowed to one platform or manufacturer: the same slugs as Admin > Reference Data. The default selection is `forwarding.yaml` (role `leaf`). **Destination** is each endpoint's own subnet (leafs/TORs) or its **loopback /32** (routers, edges, cores, spines: their connected subnets are /30–/31 links or public transit, so subnet mode finds nothing for them and they land under *Endpoints without a destination*). For edge-to-edge, pick the edges' role and Destination: loopback /32. When some selected endpoints end up without a destination, or with one shared with another endpoint (a subnet on both aggs of a pair shows up as *elsewhere*), a note above the matrix names them, and the Endpoints card reads *N of M selected*. A build with different sites, endpoints, destination or time clears the selected pair and the trace.

Sites, endpoint roles, platform, manufacturer, destination, time, color mode, selected pair and trace are in the URL, so any view below can be bookmarked or shared; a link that names a site builds when opened.

![Walkthrough: switching the matrix between status, asymmetry and fanout coloring, opening a cross-site pair, then tracing into a black hole](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_walkthrough.gif)

**A pair, both directions.** Click a cell. Each hop shows the device, the prefix it matched and whether that was **specific**, an **aggregate** or the **default**, and each next hop with how it was tied to a device. Here a DEN2 leaf reaches a DEN1 leaf through both DEN1 edges, because core1 only carries DEN1 as an aggregate learned from them; the return path goes straight from the DEN1 spines to core1 and never touches an edge.

![Pair view leaf05.den2 to leaf03.den1: forward six hops through core2, core1, both edges and both spines; reverse five hops through the spines and core1 with no edge; marked asymmetric, only forward: edge1.den1, edge2.den1](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_pair.png)

**First-hop fanout.** Colored by fanout, every leaf that forwards on a single uplink to every destination stands out. In the demo that's three different causes: leaf07/08.den1 lost their spine2 adjacency, the Junos pod (leaf21–26) lists both uplinks in the RIB but installs one, and leaf20.den2 hangs off a single SVI.

![Matrix colored by first-hop fanout: rows for leaf07.den1, leaf08.den1, leaf21 through leaf26.den1 and leaf20.den2 in orange, every other leaf blue](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_fanout.png)

**As of a past time.** The same view two days earlier, before leaf07/08 lost their second uplink: their rows are blue. Comparing two times is how a change shows up.

![Matrix colored by fanout as of two days earlier: leaf07.den1 and leaf08.den1 rows are blue, only the Junos pod and leaf20.den2 are orange](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_fanout_as_of.png)

**Trace.** An offline fibtrace from any modeled device to an endpoint name, any other modeled device's name (traced to its primary address when it owns it, else its loopback), an address or a prefix. A device always accepts a packet addressed to itself, even when its route table only shows the connected /31. Every trace shows both directions: the reverse starts where the forward path delivered and goes back to the source's own probe address (an endpoint's subnet host) or, for any other device, its primary or loopback address. Asymmetry is called out the same way as in the pair view. For an address outside the endpoint subnets, *specific* means the hop matched the longest route any modeled device has for it. A trace to an endpoint, or to any address inside an endpoint subnet, answers from the cached model; anything else loads that address's covering routes first.

![Trace from leaf03.den1 to 10.20.12.10: both spines and core1 forward on aggregates, core2 matches its 10.20.0.0/16 Reject aggregate and the trace ends in blackhole](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_trace_blackhole.png)

The long way round: spine2.den1 lost its port to leaf07, so it reaches it through core1, both edges and spine1.

![Trace from spine2.den1 to leaf07.den1: four hops via core1, edge1 and edge2, and spine1, delivered on leaf07's Vlan500](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_trace_long_way.png)

**Data quality and per-endpoint summary.** Stale route captures, route tables that can't be modeled, endpoints without a destination, addresses owned by more than one device, and what was excluded. The summary ranks endpoints by delivery, asymmetry and fanout; a highlighted row has something to look at.

![Data quality: edge2.den1 route capture 480 minutes behind the newest; excluded oob1.den1; capture time range; config path](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_quality.png)

![Per-endpoint summary table: subnet, delivered out and in, asymmetric count, fanout min and max, single-uplink destinations, max hops](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_summary.png)

The view follows the app theme:

![Forwarding view in the dark theme](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_dark.png)

**Report** opens the same matrix as one self-contained HTML file (light theme, data embedded, no external assets) for mail or a ticket; **CSV** downloads one row per directed pair.

![Standalone HTML report: header with sites and capture time, summary cards, the matrix and its legend](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_report.png)

## API

| Endpoint | |
|---|---|
| `GET /api/v1/forwarding/options?site=a,b` | roles, platforms and manufacturers present (active, not excluded) with counts, plus the `forwarding.yaml` defaults |
| `GET /api/v1/forwarding/matrix?site=a,b&as_of=&refresh=1` | matrix JSON plus `cache` info |
| `GET /api/v1/forwarding/trace?src=&dest=&site=&as_of=` | offline trace with per-hop layers |
| `GET /api/v1/forwarding/check?site=&as_of=` | per-device readiness |
| `GET /api/v1/forwarding/report?site=&as_of=` | the standalone HTML report |
| `GET /api/v1/forwarding/pairs.csv?site=&as_of=` | one row per directed pair |

Every endpoint but `options` takes the endpoint scope: `roles=a,b`, `platforms=a,b`, `manufacturers=a,b`, `dest_mode=subnet|loopback|list`. Empty means `forwarding.yaml` as written; `roles` replaces both `endpoints.roles` and `endpoints.match`, platforms and manufacturers narrow. Without `site` the API still models every site (the CLI and MCP rely on it); only the web view requires one.

The model is built once per (sites, endpoint scope, as_of) and cached. For "latest" the cache key includes the modification time of every in-scope route, LLDP and address capture, so the first request after a collection run rebuilds and the rest reuse it; `refresh=1` forces a rebuild. A trace to an endpoint or any address inside an endpoint subnet uses the cached model. A trace to anything else (a transit prefix, an Internet address) loads that address's covering routes in a one-off model, which takes about as long as a cold build.

```
netlapse forwarding check --site iad1
netlapse forwarding trace tor424.iad2 10.7.22.10
netlapse forwarding matrix --site iad1 --site iad2 --out-dir forwarding_out
netlapse forwarding matrix --as-of 2026-11-20T12:00:00Z --out-dir before
netlapse forwarding matrix --site iad1 --role router --dest loopback --out-dir edges
netlapse forwarding check --site fra1 --role leaf --manufacturer arista
```

## What the model needs

| Capture (capture_type) | Used for |
|---|---|
| `routes` | longest-prefix match, next hops, connected subnets |
| `lldp` | next hop → device when the address isn't owned by anyone known |
| `ip_interfaces`, then `interfaces` | which device owns which address |

All three are in the default job set. `ip_interfaces` (`show ip interface brief`, Junos `show interfaces terse`) is new: an existing deployment keeps its own captures.yaml and jobs.yaml, so copy the `ip-interfaces` capture and job from the packaged definitions into yours. Without it, SVI and LAG next hops fall back to LLDP, which often can't place them.

`netlapse forwarding check` lists every device with its route count, how many routes it could model, how many addresses it owns, LLDP neighbors resolved, and any problem. Run it first.

### Route templates

Two shipped route templates were unusable for forwarding and are fixed in the template database:

- `arista_eos_show_ip_route_v2` recorded each route before reading its ECMP `via` lines, so every row carried the previous route's last next hop: the first route had none, every route lost its first next hop, and connected routes weren't recorded. Fixed, and it now reads both the one-line `is directly connected` form and the two-line form newer EOS prints.
- `juniper_junos_show_route` captured no next hops. It now records the active path per prefix with its next hops, the `>` marker per next hop, the routing table, and Reject/Discard/Local.

A fresh install gets the fixed database. An existing one keeps its own (it may hold your template edits), so patch it and reparse:

```
python tools/fix_route_templates.py ~/.netlapse/tfsm_templates.db
python tools/netlapse_reparse.py --capture-type routes
python tools/netlapse_reparse.py --capture-type routes --persist
```

The reparse tool is a dry run until `--persist`, works one device at a time with progress, and only rewrites parsed data, never the raw capture.

## How a next hop becomes a device

1. **ip**: the next-hop address is owned by exactly one other device (Junos Local /32s, connected /32s such as loopbacks, interface addresses).
2. **ip+lldp**: several devices own it (anycast, a reused link address); the LLDP neighbor on the egress port picks one.
3. **lldp**: nobody known owns it; the LLDP neighbor on the egress port is a modeled device. Names resolve the same way the Topology view resolves them.

Anything else is an **exit**: transit, unmanaged gear, a device outside the selected sites, or missing address data. Every pair lists its exits, so a gap shows up instead of hiding.

## Endpoints and destinations

Configured in `forwarding.yaml` (definitions directory, next to captures.yaml; the packaged copy documents every key). Defaults:

- **Endpoints**: DCIM role `leaf` (roles.yaml maps `tor*` and `leaf*` to it). `endpoints.platforms` / `endpoints.manufacturers` narrow it. The web UI, API and CLI override this per build.
- **Excluded**: hostnames matching `^(oob|c\d+[a-z]?\.)|-lab\.` (OOB switches, console servers, lab gear). Only active devices are considered.
- **Destination per endpoint**: its largest connected subnet inside RFC 1918, /16 to /29, that no other endpoint also has. A subnet on many endpoints is a shared management or OOB segment, not that endpoint's own. `interface: '^(irb\.500|Vlan500)$'` pins it to a naming convention; `source: list` takes an explicit list. The probed host is subnet + 10. `source: loopback` (or `--dest loopback`, Destination: loopback /32 in the UI) takes a /32 on a loopback interface instead (`loopback_interface`, default `lo0.0`, `Loopback0`, `loopback0` and the like), the device's primary address first when it's one of them; that's the mode for routers, edges, cores and spines.

Every device, endpoints included, keeps only the routes that could be the longest match for some destination, so a 300k-route edge costs a few dozen routes in memory. Endpoint route tables over 50,000 routes (an edge with a full table) are read a second time after destinations are picked rather than held, so several full-table endpoints are never in memory at once.

## Reading the results

| Terminal | Meaning |
|---|---|
| delivers | a connected/local route covers the destination |
| blackhole | Null0, Reject or Discard (usually an aggregate with nothing behind it) |
| noroute | no matching route |
| overlay | route into a VXLAN/tunnel interface the model can't follow |
| exit | next hop leaves the modeled devices |
| loop | forwarding returns to a device already on the path |

A pair is **ok** when every ECMP branch delivers at the destination endpoint, **elsewhere** when every branch delivers on another device, **partial** when some do, and **fail** when none do. It is **asymmetric** when the reverse direction crosses a different set of transit devices. ECMP is compared as sets.

Per hop, the match class says what the device forwarded on: **specific** (the destination's own prefix or longer), **aggregate** (a shorter covering prefix), or **default**. A path that rides default or aggregates for several hops looks healthy until the specific disappears upstream.

**Fanout** is the number of distinct first-hop devices an endpoint uses. An endpoint with a maximum fanout of 1 forwards on a single uplink to every destination: either single-homed by design or a lost adjacency.

## Limits

- **IPv4, one VRF** at a time (`vrf:` in forwarding.yaml, default `default`).
- **Routing, not policy**: PBR, filter-based forwarding and ACLs aren't modeled.
- **Overlays** (VXLAN/EVPN, GRE) are terminals: the model has no VTEP-to-device mapping.
- **Junos ECMP**: `show route` marks one next hop `>` per route even when the box installs every next hop of the active (`*`) path: with `routing-options forwarding-table export P` and `P` doing `then load-balance per-packet`, `show route forwarding-table` shows a `ulst` of all of them while `show route` still marks one. So the `>` can't say whether a box load-balances; its config can. `junos_nh: auto` (default; **Junos NH: auto from config** in the UI) reads each Junos device's stored `config` capture: a forwarding-table export whose policy load-balances means every next hop of the active path counts, otherwise only the `>` one (also when no config is stored). Routing instances use their own `forwarding-table export`; a policy applied through a configuration group counts when the group is applied. `fib` / `rib` force one or the other everywhere (`junos_nh=` in the API, `--junos-nh` on the CLI; `fib_only: true|false` in an older forwarding.yaml means the same). The Data quality card lists which mode each Junos device got and why, and `netlapse forwarding check` prints it.
- **Capture skew**: devices are collected at different times. The report lists route captures more than `stale_minutes` behind the newest, because a model straddling a change window can show a half-finished state.

## Demo network and screenshots

`tools/demo_lab.py` builds a synthetic three-site network into a scratch directory: DCIM database, file storage with two days of history, definitions and a `config.yaml`. 54 devices (EOS and Junos, both EOS route template shapes), each with routes, LLDP, interface addresses, interfaces, ARP, MAC table (leafs), version and config captures. Forwarding's planted findings: two leafs that lost a spine adjacency, a Junos pod installing one of two uplinks, an SVI-attached leaf, a subnet hidden by a Reject aggregate, cross-site asymmetry through the edges, a stale capture and a shared management VLAN on every leaf. The Forwarding shots use den1 and den2; ams1 has no path to Denver and is there for Topology (see [README_Topology.md](README_Topology.md#demo-network-and-screenshots)).

```
python tools/demo_lab.py --out /tmp/netlapse-demo
NETLAPSE_CONFIG=/tmp/netlapse-demo/config.yaml NETLAPSE_ADMIN_PASSWORD=demo-pass-1 NETLAPSE_SKIP_TEMPLATE_DOWNLOAD=1 python -m netlapse serve
```

`tools/screenshots.py` builds the lab, starts netlapse on it, drives the UI in headless Chromium and rewrites `screenshots/forwarding/` and `screenshots/topology/` (`--only forwarding` or `--only topology` for one). It needs Playwright, and ffmpeg for `--gif`. Where Google Fonts can't be reached, `--fonts-dir` takes a fontsource folder with IBM Plex Sans and Mono so the page renders in its own fonts.

```
python tools/screenshots.py --gif
```
