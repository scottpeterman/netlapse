# Forwarding

The forwarding model answers "how does A reach B" from stored captures. It reads the route table, LLDP and interface addresses netlapse already collects, does a longest-prefix match on every device, and follows the next hops. Nothing is collected for it and no device is contacted: if the route, LLDP and address jobs run, the model exists. It can also be built for any past point in time the storage backend can reconstruct.

Two uses:

- **trace**: an offline fibtrace from one device to an address, prefix or endpoint.
- **matrix**: every endpoint (leaf/TOR) to every other endpoint, both directions, with an HTML heatmap, CSV and JSON.

By default a path runs from one TOR's data VLAN to another's, and its reverse runs back: data to data, not loopback to loopback.

Both are in the web UI under **Forwarding** (next to Topology), in the API, and on the CLI.

![Forwarding view: site picker and as-of time, the den1 and den2 sites selected, endpoint roles with leaf picked, the platform, manufacturer, path and Junos next-hop menus, summary cards (35 endpoints including 1 MLAG pair, 1190 directed pairs, 1156 delivered, 34 failed, 858 asymmetric) and the endpoint matrix colored by status and hop count](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_overview.png)

The screenshots on this page come from the synthetic demo network in `tools/demo_lab.py` (the two Denver sites, 36 leafs, a handful of deliberate faults), regenerated with `tools/screenshots.py`. None of it is a real network.

## Web view

`#/forwarding` builds the matrix for the sites you pick, latest or as of a UTC time. Nothing is built until a site is picked. The other controls:

| Control | |
|---|---|
| Endpoints | the DCIM roles whose devices are the rows and columns. Default from `forwarding.yaml` (`leaf`) |
| Platform, manufacturer | narrow the endpoints further |
| Path | what each endpoint is at both ends: **data VLAN to data VLAN** (default), **subnet to subnet**, or **loopback to loopback** for routers, cores and spines |
| Junos NH | which Junos next hops count: **auto** from each device's config (default), **only (>)**, or **all active-path** |

They apply to that build only; `forwarding.yaml` is not changed. Sites, scope, time, color mode, selected pair and trace are in the URL, so any view below can be bookmarked or shared.

![Walkthrough: switching the matrix between status, asymmetry and fanout coloring, opening a cross-site pair, then tracing into a black hole](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_walkthrough.gif)

**A pair, both directions.** Click a cell. The heading names both ends, and hop 0 shows the data VLAN the path starts from. Each hop shows the device, the route it matched for the destination and whether that was **specific**, an **aggregate** or the **default**, and each next hop with how it was tied to a device. The addresses in a hop are its next hops, not the ends of the path. Here a DEN2 leaf reaches a DEN1 leaf through both DEN1 edges, because core1 only carries DEN1 as an aggregate learned from them; the return path goes straight from the DEN1 spines to core1 and never touches an edge.

![Pair view leaf05.den2 Vlan500 10.20.5.0/24 to leaf03.den1 Vlan500 10.10.3.0/24: forward six hops through core2, core1, both edges and both spines; reverse five hops through the spines and core1 with no edge; marked asymmetric, only forward: edge1.den1, edge2.den1](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_pair.png)

**An MLAG pair is one endpoint.** leaf10 and leaf11 serve the same VLAN, so at layer 3 they are one place: a path can start on either and either can deliver.

![Pair view leaf10+leaf11.den2 to leaf01.den2: both members at hop 0 with source Vlan500 10.20.10.0/24, two spines, delivered on leaf01; the reverse path is delivered on leaf10 and leaf11; symmetric](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_mlag.png)

**First-hop fanout.** Colored by fanout, every leaf that forwards on a single uplink to every destination stands out. In the demo that's three different causes: leaf07/08.den1 lost their spine2 adjacency, the Junos pod (leaf21–26) lists both uplinks in the RIB but has no forwarding-table export policy, so it installs one, and leaf20.den2 hangs off a single SVI.

![Matrix colored by first-hop fanout: rows for leaf07.den1, leaf08.den1, leaf21 through leaf26.den1 and leaf20.den2 in orange, every other leaf blue](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_fanout.png)

**As of a past time.** The same view two days earlier, before leaf07/08 lost their second uplink: their rows are blue. leaf17.den1 didn't exist yet, and the page says it was left out. Comparing two times is how a change shows up.

![Matrix colored by fanout as of two days earlier: leaf07.den1 and leaf08.den1 rows are blue, only the Junos pod and leaf20.den2 are orange; a note says leaf17.den1 has no destination](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_fanout_as_of.png)

**Trace.** An offline fibtrace from any modeled device to a device name, an address or a prefix, both directions. The reverse starts where the forward path was delivered and goes back to the source's data VLAN, or to an address it owns when it isn't an endpoint. When both ends are inside endpoint subnets the cached model answers; anything else loads the covering routes first.

![Trace from leaf03.den1 to 10.20.12.10: both spines and core1 forward on aggregates, core2 matches its 10.20.0.0/16 Reject aggregate and the forward path ends in blackhole; the reverse, from leaf12.den2, is delivered](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_trace_blackhole.png)

The long way round: spine2.den1 lost its port to leaf07, so it reaches it through core1, both edges and spine1. The way back, to spine2's loopback, skips the edges.

![Trace from spine2.den1 to leaf07.den1: four hops via core1, edge1 and edge2, and spine1, delivered on leaf07's Vlan500; the reverse takes three hops via spine1 and core1](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_trace_long_way.png)

**Data quality and per-endpoint summary.** Stale route captures, route tables that can't be modeled, endpoints without a destination, data VLANs left out because they're shared, MLAG pairs, which next hops were used on each Junos device and why, addresses owned by more than one device, and what was excluded. The summary ranks endpoints by delivery, asymmetry and fanout; a highlighted row has something to look at.

![Data quality: edge2.den1 route capture 480 minutes behind the newest; one MLAG pair; 13 Junos devices using only the > next hop because their config has no forwarding-table export; excluded oob1.den1; capture time range; config path](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_quality.png)

![Per-endpoint summary table: subnet, delivered out and in, asymmetric count, fanout min and max, single-uplink destinations, max hops](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_summary.png)

The view follows the app theme:

![Forwarding view in the dark theme](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_dark.png)

**Report** opens the same matrix as one self-contained HTML file (light theme, data embedded, no external assets) for mail or a ticket; **CSV** downloads one row per directed pair.

![Standalone HTML report: header with sites and capture time, summary cards, the matrix and its legend](https://raw.githubusercontent.com/scottpeterman/netlapse/refs/heads/main/screenshots/forwarding/forwarding_report.png)

## API

| Endpoint | |
|---|---|
| `GET /api/v1/forwarding/matrix?site=a,b&as_of=&refresh=1` | matrix JSON plus `cache` info |
| `GET /api/v1/forwarding/trace?src=&dest=&site=&as_of=` | offline trace, both directions, with per-hop layers |
| `GET /api/v1/forwarding/options?site=` | roles, platforms and manufacturers in those sites, and the defaults |
| `GET /api/v1/forwarding/check?site=&as_of=` | per-device readiness |
| `GET /api/v1/forwarding/report?site=&as_of=` | the standalone HTML report |
| `GET /api/v1/forwarding/pairs.csv?site=&as_of=` | one row per directed pair |
| `GET /api/v1/forwarding/hops.csv?site=&as_of=` | one row per next hop of every path, see [Diffing exports](#diffing-exports) |
| `GET /api/v1/forwarding/tracking` | change tracking: on or off, last run |

All but `options` and `tracking` also take the endpoint scope: `roles`, `platforms` and `manufacturers` (comma-separated slugs), `dest_mode` (`vlan`, `subnet`, `loopback`, `list`) and `junos_nh` (`auto`, `fib`, `rib`). The CLI has the same as `--role`, `--platform`, `--manufacturer`, `--dest` and `--junos-nh`.

The model is built once per (sites, scope, as_of) and cached. For "latest" the cache key includes the modification time of every in-scope route, LLDP and address capture (and config, for `junos_nh: auto`), so the first request after a collection run rebuilds and the rest reuse it; `refresh=1` forces a rebuild. A trace between endpoint subnets uses the cached model. A trace to or from anything else (a transit prefix, an Internet address, a spine) loads that address's covering routes in a one-off model, which takes about as long as a cold build.

```
netlapse forwarding check --site iad1
netlapse forwarding trace tor424.iad2 10.7.22.10
netlapse forwarding matrix --site iad1 --site iad2 --out-dir forwarding_out
netlapse forwarding matrix --site iad1 --role core,router --dest loopback --out-dir cores
netlapse forwarding matrix --as-of 2026-11-20T12:00:00Z --out-dir before
```

## Change tracking

Forwarding is versioned like a config. After a collection run, netlapse builds the model over the latest captures and stores the result per device as two captures of its own:

| Capture | On | One record per destination |
|---|---|---|
| `forwarding` | every modeled device | decision, matching route, protocol, next hops and the device each leads to |
| `forwarding-paths` | endpoints | status, where it ends, hops, fanout, ECMP path count, devices at each hop |

`forwarding` changes on the device that changed, `forwarding-paths` on every endpoint whose path it moved. A spine that drops one route is one `forwarding` change and a `forwarding-paths` change per leaf that used it. An MLAG pair's paths are stored under each member.

They behave like any other capture: the Changes page, version history, semantic diff and as-of all work, and the dashboard counts devices whose `forwarding` changed in the last 48 hours. The first run stores a baseline, which the Changes page lists as new and the dashboard doesn't count. Route ages, metrics and capture times are left out, so a route that flapped and came back the same is not a change. Adding or renumbering an endpoint's subnet is a change on every device, because each now forwards to a new destination.

A run starts 30 seconds after the last job that feeds the model (`routes`, `lldp`, `ip_interfaces`, `interfaces`, `config`) and never while a `routes` job is running. Collect Now triggers one too. If a device's route table stops parsing, its last readable one is used and the log says so.

Settings are in `forwarding.yaml`. An existing deployment keeps its own copy of that file and gets these defaults without editing it:

```yaml
  track:
    enabled: true
    sites: []            # all
    paths: true          # forwarding-paths too
    max_endpoints: 300   # no forwarding-paths above this
```

### Diffing exports

`hops.csv` (**Hops CSV** on the page, and written by `netlapse forwarding matrix`) lists every path hop by hop: source, destination, hop number, device, decision, matching route, protocol, next hop, interface, next device and how the next hop was resolved. Rows are sorted and carry no timestamps, so two exports of the same forwarding are identical files:

```
netlapse forwarding matrix --site iad1 --as-of 2026-11-20T12:00:00Z --out-dir before
netlapse forwarding matrix --site iad1 --out-dir after
diff before/hops.csv after/hops.csv
```

## What the model needs

| Capture (capture_type) | Used for |
|---|---|
| `routes` | longest-prefix match, next hops, connected subnets |
| `lldp` | next hop → device when the address isn't owned by anyone known |
| `ip_interfaces`, then `interfaces` | which device owns which address |
| `config` | Junos only: does the forwarding table load-balance |

All are in the default job set. `ip_interfaces` (`show ip interface brief`, Junos `show interfaces terse`) is new: an existing deployment keeps its own captures.yaml and jobs.yaml, so copy the `ip-interfaces` capture and job from the packaged definitions into yours. Without it, SVI and LAG next hops fall back to LLDP, which often can't place them.

`netlapse forwarding check` lists every device with its route count, how many routes it could model, how many addresses it owns, LLDP neighbors resolved, and any problem. Run it first.

### Platforms

| Platform | Notes |
|---|---|
| Junos, Arista EOS | used on real networks |
| Cisco IOS, IOS-XE, NX-OS | built from sample output |
| Aruba AOS-CX | built from sample output. A next hop is printed without its port, which is filled in from the connected subnets |
| ArubaOS-Switch (ProCurve) | built from sample output. Needs `ip_interfaces` (`show ip`): the route table doesn't list the switch's own addresses, and LLDP can't stand in because routes name a VLAN, not a port |
| HPE Comware | built from sample output |

Anything else shows up as a route table that can't be modeled. If you run one of the platforms built from sample output, a report of what it gets wrong is welcome.

### Route templates

Three shipped route templates were unusable for forwarding and are fixed in the template database:

- `arista_eos_show_ip_route_v2` recorded each route before reading its ECMP `via` lines, so every row carried the previous route's last next hop: the first route had none, every route lost its first next hop, and connected routes weren't recorded. Fixed, and it now reads both the one-line `is directly connected` form and the two-line form newer EOS prints.
- `juniper_junos_show_route` captured no next hops. It now records the active path per prefix with its next hops, the `>` marker per next hop, the routing table, and Reject/Discard/Local.
- `hp_procurve_show_ip_route` failed the whole route table when one VLAN name had a space in it.

A fresh install gets the fixed database. An existing one keeps its own (it may hold your template edits), so patch it and reparse:

```
python tools/fix_route_templates.py ~/.netlapse/tfsm_templates.db
python tools/netlapse_reparse.py --capture-type routes
python tools/netlapse_reparse.py --capture-type routes --persist
```

The script replaces all three templates, so name the ones to fix if you've edited the others: `python tools/fix_route_templates.py ~/.netlapse/tfsm_templates.db hp_procurve_show_ip_route`. It writes a `.bak` copy of the database first.

The reparse tool is a dry run until `--persist`, works one device at a time with progress, and only rewrites parsed data, never the raw capture.

## How a next hop becomes a device

1. **ip**: the next-hop address is owned by exactly one other device (Junos Local /32s, connected /32s such as loopbacks, interface addresses).
2. **ip+lldp**: several devices own it (anycast, a reused link address); the LLDP neighbor on the egress port picks one.
3. **lldp**: nobody known owns it; the LLDP neighbor on the egress port is a modeled device. Names resolve the same way the Topology view resolves them.

Anything else is an **exit**: transit, unmanaged gear, a device outside the selected sites, or missing address data. Every pair lists its exits, so a gap shows up instead of hiding.

## Endpoints and data VLANs

Configured in `forwarding.yaml`. Netlapse uses the packaged copy, which documents every key, until you put your own next to captures.yaml in the definitions directory. Yours only needs the keys you change. It is included in backups. Defaults:

- **Endpoints**: DCIM role `leaf` (roles.yaml maps `tor*` and `leaf*` to it).
- **Excluded**: hostnames matching `^(oob|c\d+[a-z]?\.)|-lab\.` (OOB switches, console servers, lab gear). Only active devices are considered.
- **Each endpoint's end of a path** (`destinations.source`): `data_vlan`.

| `source` | The endpoint's end of the path |
|---|---|
| `data_vlan` | its largest connected subnet on a VLAN interface (`Vlan10`, `irb.10`, `vlan.10`, `Vlan-interface10`, `BVI10`), inside RFC 1918, /16 to /29, that no other modeled device has |
| `unique_connected` | the same on any interface but loopback and management |
| `loopback` | a /32 on a loopback interface, for routers, cores and spines |
| `list` | the prefixes you list per device |

The probed host is subnet + 10. An endpoint whose only VLANs are shared (an SVI also on an agg, a VLAN on three or more leafs, an anycast gateway) is left out, and the page says which VLAN is also where.

A network with its own conventions:

```yaml
forwarding:
  destinations:
    vlan_interface: '^(vlan(100|200)|irb\.500)$'
    within: [10.0.0.0/8, 100.64.0.0/10]
    min_plen: 20
    max_plen: 28
```

One where no pattern fits:

```yaml
forwarding:
  destinations:
    source: list
    list:
      - {device: leaf01.dc1, prefix: 10.1.10.0/24, interface: Vlan10}
      - {device: leaf05.dc1, prefix: 10.1.50.0/24, interface: Vlan50}
```

### MLAG pairs

Two TORs serving the same data VLAN are one endpoint, shown as `leaf01+leaf02.dc1`. As a source its path is both members' paths together; as a destination, delivery on either member counts. If one member can't reach the destination the pair is **partial**, and its fanout is that of the member with fewer first hops, so a lost uplink on one member still shows.

Pairs are found from the route tables: two endpoints in one site, neither with a data VLAN of its own, sharing a VLAN that no other endpoint has. When a member also has a VLAN of its own, name the pair:

```yaml
forwarding:
  destinations:
    mlag_pairs:
      - [leaf01.dc1, leaf02.dc1]
```

`mlag: off` turns the automatic pairing off and keeps the named pairs. In `list` mode, the same prefix on two devices in a site is a pair. Loopback paths are per device and never paired.

### Memory

Every device keeps only the routes that could be the longest match for some destination, so a 300k-route edge costs a few dozen routes in memory.

## Reading the results

| Terminal | Meaning |
|---|---|
| delivers | a connected/local route covers the destination, or the device owns the address |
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
- **Overlays** (VXLAN/EVPN, GRE) are terminals: the model has no VTEP-to-device mapping. A VLAN with an anycast gateway on many leafs has no single endpoint, so it is left out.
- **One data VLAN per endpoint**: the largest, or the one you list.
- **Junos ECMP**: `show route` marks one next hop `>` even on a device that load-balances. With `junos_nh: auto` (default) the stored config decides: a `routing-options forwarding-table export` policy with `then load-balance` means every next hop of the active path counts, otherwise only `>`. No stored config, or one not in `display set` form, means only `>`. `fib` and `rib` force one or the other. The older `fib_only: true|false` still works.
- **Capture skew**: devices are collected at different times. The report lists route captures more than `stale_minutes` behind the newest, because a model straddling a change window can show a half-finished state.

## Demo network and screenshots

`tools/demo_lab.py` builds a synthetic three-site network into a scratch directory: DCIM database, file storage with two days of history, definitions and a `config.yaml`. 54 devices (EOS and Junos, both EOS route template shapes), each with routes, LLDP, interface addresses, interfaces, ARP, MAC table (leafs), version and config captures. Forwarding's planted findings: two leafs that lost a spine adjacency, a Junos pod installing one of two uplinks, an SVI-attached leaf, an MLAG pair, a subnet hidden by a Reject aggregate, cross-site asymmetry through the edges, a stale capture and a shared management VLAN on every leaf. The Forwarding shots use den1 and den2; ams1 has no path to Denver and is there for Topology (see [README_Topology.md](README_Topology.md#demo-network-and-screenshots)).

```
python tools/demo_lab.py --out /tmp/netlapse-demo
NETLAPSE_CONFIG=/tmp/netlapse-demo/config.yaml NETLAPSE_ADMIN_PASSWORD=demo-pass-1 NETLAPSE_SKIP_TEMPLATE_DOWNLOAD=1 python -m netlapse serve
```

`tools/screenshots.py` builds the lab, starts netlapse on it, drives the UI in headless Chromium and rewrites `screenshots/forwarding/` and `screenshots/topology/` (`--only forwarding` or `--only topology` for one). It needs Playwright, and ffmpeg for `--gif`. Where Google Fonts can't be reached, `--fonts-dir` takes a fontsource folder with IBM Plex Sans and Mono so the page renders in its own fonts.

```
python tools/screenshots.py --gif
```
