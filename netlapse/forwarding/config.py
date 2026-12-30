"""
forwarding.yaml loading.

Lookup order: an explicit path, then forwarding.yaml in the definitions
directory (next to captures.yaml), then the packaged default. Missing keys
fall back to DEFAULTS, so a user file only needs the settings it changes.
"""

from __future__ import annotations

import copy
import dataclasses
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

import yaml

from netlapse.forwarding.normalize import parse_prefix

DEST_SOURCES = ("data_vlan", "unique_connected", "loopback", "list")

# Junos next hops: auto (per device, from the stored config's
# forwarding-table export), fib (only ">"), rib (every next hop of the active path).
JUNOS_NH = ("auto", "fib", "rib")

# UI/API names for destinations.source.
DEST_MODES = {"vlan": "data_vlan", "subnet": "unique_connected", "loopback": "loopback", "list": "list"}

DEFAULTS = {
    "endpoints": {"roles": ["leaf"], "match": None, "platforms": [], "manufacturers": []},
    "exclude": {"roles": [], "match": r"^(oob|c\d+[a-z]?\.)|-lab\."},
    "destinations": {
        "source": "data_vlan",
        "within": ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"],
        "min_plen": 16, "max_plen": 29, "interface": None, "host_offset": 10, "list": [],
        "loopback_interface": r"^(lo\d*(\.\d+)?|loopback\d+)$",
        "vlan_interface": r"^(vlan(-interface|\.)?\d+|irb\.\d+|bvi\d+)$",
        "mlag": "auto", "mlag_pairs": [],
    },
    "vrf": "default",
    "junos_nh": "auto",
    "captures": {"routes": "routes", "lldp": "lldp", "addresses": ["ip_interfaces", "interfaces"],
                 "config": "config"},
    "stale_minutes": 120,
    "track": {"enabled": True, "sites": [], "paths": True, "max_endpoints": 300},
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _rx(value: Optional[str]):
    return re.compile(value, re.I) if value else None


def _slugs(values: Optional[Iterable[str]]) -> List[str]:
    out = []
    for v in values or []:
        out.extend(x.strip().lower() for x in str(v).split(",") if x.strip())
    return sorted(set(out))


@dataclass
class ForwardingConfig:
    endpoint_roles: List[str]
    endpoint_re: Optional[re.Pattern]
    endpoint_platforms: List[str]
    endpoint_manufacturers: List[str]
    exclude_roles: List[str]
    exclude_re: Optional[re.Pattern]
    dest_source: str
    dest_within: List[Tuple[int, int]]
    min_plen: int
    max_plen: int
    dest_if_re: Optional[re.Pattern]
    host_offset: int
    dest_list: List[dict]
    loopback_if_re: Optional[re.Pattern]
    vlan_if_re: Optional[re.Pattern]
    mlag: str                          # auto | off
    mlag_pairs: List[Tuple[str, str]]  # explicit pairs, by device name
    vrf: str
    junos_nh: str             # auto | fib | rib
    config_capture: str
    routes_capture: str
    lldp_capture: str
    address_captures: List[str]
    stale_minutes: int
    track_enabled: bool
    track_sites: List[str]
    track_paths: bool
    track_max_endpoints: int
    source_path: str = ""
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Optional[dict], source_path: str = "") -> "ForwardingConfig":
        user = (data or {}).get("forwarding", data or {}) or {}
        d = _merge(DEFAULTS, user)
        # fib_only (before junos_nh) still works: true = fib, false = rib.
        if "junos_nh" not in user and isinstance(user.get("fib_only"), bool):
            d["junos_nh"] = "fib" if user["fib_only"] else "rib"
        if str(d["junos_nh"]).lower() not in JUNOS_NH:
            raise ValueError("forwarding.junos_nh must be one of: " + ", ".join(JUNOS_NH))
        within = [parse_prefix(p) for p in d["destinations"]["within"]]
        bad = [p for p, w in zip(d["destinations"]["within"], within) if w is None]
        if bad:
            raise ValueError(f"forwarding.destinations.within: not IPv4 prefixes: {bad}")
        if d["destinations"]["source"] not in DEST_SOURCES:
            raise ValueError("forwarding.destinations.source must be one of: " + ", ".join(DEST_SOURCES))
        # YAML reads a bare off as false (and on as true).
        mlag = d["destinations"].get("mlag")
        mlag = {False: "off", True: "auto"}.get(mlag, str(mlag).lower()) if mlag is not None else "auto"
        if mlag not in ("auto", "off"):
            raise ValueError("forwarding.destinations.mlag must be auto or off")
        mlag_pairs = []
        for item in d["destinations"].get("mlag_pairs") or []:
            if not (isinstance(item, (list, tuple)) and len(item) == 2 and item[0] != item[1]
                    and all(isinstance(x, str) and x for x in item)):
                raise ValueError(f"forwarding.destinations.mlag_pairs: each entry is [device, device], got {item!r}")
            mlag_pairs.append((item[0], item[1]))
        return cls(
            endpoint_roles=_slugs(d["endpoints"].get("roles")),
            endpoint_re=_rx(d["endpoints"].get("match")),
            endpoint_platforms=_slugs(d["endpoints"].get("platforms")),
            endpoint_manufacturers=_slugs(d["endpoints"].get("manufacturers")),
            exclude_roles=[r.lower() for r in d["exclude"].get("roles") or []],
            exclude_re=_rx(d["exclude"].get("match")),
            dest_source=d["destinations"]["source"],
            dest_within=within,
            min_plen=int(d["destinations"]["min_plen"]),
            max_plen=int(d["destinations"]["max_plen"]),
            dest_if_re=_rx(d["destinations"].get("interface")),
            host_offset=int(d["destinations"]["host_offset"]),
            dest_list=list(d["destinations"].get("list") or []),
            loopback_if_re=_rx(d["destinations"].get("loopback_interface")),
            vlan_if_re=_rx(d["destinations"].get("vlan_interface")),
            mlag=mlag, mlag_pairs=mlag_pairs,
            vrf=str(d["vrf"]),
            junos_nh=str(d["junos_nh"]).lower(),
            config_capture=d["captures"].get("config") or "config",
            routes_capture=d["captures"]["routes"],
            lldp_capture=d["captures"]["lldp"],
            address_captures=list(d["captures"]["addresses"] or []),
            stale_minutes=int(d["stale_minutes"]),
            track_enabled=bool(d["track"]["enabled"]), track_sites=list(d["track"].get("sites") or []),
            track_paths=bool(d["track"]["paths"]), track_max_endpoints=int(d["track"]["max_endpoints"]),
            source_path=source_path,
            raw=d,
        )

    def scoped(self, roles: Optional[Iterable[str]] = None, platforms: Optional[Iterable[str]] = None,
               manufacturers: Optional[Iterable[str]] = None, dest: Optional[str] = None,
               junos_nh: Optional[str] = None) -> "ForwardingConfig":
        """A copy with the endpoint scope chosen per request (web UI, API, CLI).

        roles replaces both endpoints.roles and endpoints.match: the caller
        picked the endpoint set explicitly. platforms and manufacturers narrow
        it. dest is vlan | subnet | loopback | list. junos_nh is auto (per device from
        its config), fib (only next hops marked ">") or rib (every next hop of
        the active path). exclude always applies.
        """
        changes = {}
        roles = _slugs(roles)
        if roles:
            changes.update(endpoint_roles=roles, endpoint_re=None)
        if platforms is not None and _slugs(platforms):
            changes["endpoint_platforms"] = _slugs(platforms)
        if manufacturers is not None and _slugs(manufacturers):
            changes["endpoint_manufacturers"] = _slugs(manufacturers)
        if dest:
            src = DEST_MODES.get(dest.strip().lower())
            if src is None:
                raise ValueError(f"dest must be one of: {', '.join(DEST_MODES)}")
            changes["dest_source"] = src
        if junos_nh:
            v = junos_nh.strip().lower()
            if v not in JUNOS_NH:
                raise ValueError("junos_nh must be one of: " + ", ".join(JUNOS_NH))
            changes["junos_nh"] = v
        return dataclasses.replace(self, **changes) if changes else self

    def scope(self) -> dict:
        """The endpoint scope in effect, for reports and the UI."""
        mode = {v: k for k, v in DEST_MODES.items()}[self.dest_source]
        return {"roles": list(self.endpoint_roles),
                "match": self.endpoint_re.pattern if self.endpoint_re else None,
                "platforms": list(self.endpoint_platforms),
                "manufacturers": list(self.endpoint_manufacturers), "dest": mode,
                "junos_nh": self.junos_nh}

    def is_endpoint(self, device: dict) -> bool:
        if self.endpoint_platforms and (device.get("platform_slug") or "").lower() not in self.endpoint_platforms:
            return False
        if (self.endpoint_manufacturers
                and (device.get("manufacturer_slug") or "").lower() not in self.endpoint_manufacturers):
            return False
        if not self.endpoint_roles and not self.endpoint_re:
            # No role or name rule: a platform/manufacturer filter alone picks the set.
            return bool(self.endpoint_platforms or self.endpoint_manufacturers)
        role = (device.get("role_slug") or "").lower()
        if self.endpoint_roles and role in self.endpoint_roles:
            return True
        return bool(self.endpoint_re and self.endpoint_re.search(device.get("name") or ""))

    def is_excluded(self, device: dict) -> bool:
        role = (device.get("role_slug") or "").lower()
        if role and role in self.exclude_roles:
            return True
        return bool(self.exclude_re and self.exclude_re.search(device.get("name") or ""))


def _packaged() -> Path:
    return Path(__file__).resolve().parent.parent / "definitions" / "forwarding.yaml"


def load_forwarding_config(path: Optional[str] = None, app_config: Optional[dict] = None) -> ForwardingConfig:
    candidates = []
    if path:
        candidates.append(Path(path).expanduser())
    else:
        try:
            from netlapse.registry.service import resolve_definitions_dir
            candidates.append(resolve_definitions_dir(app_config) / "forwarding.yaml")
        except Exception:
            pass
        candidates.append(_packaged())
    for p in candidates:
        if p.is_file():
            with open(p, encoding="utf-8") as fh:
                return ForwardingConfig.from_dict(yaml.safe_load(fh) or {}, str(p))
        if path:
            raise FileNotFoundError(f"forwarding config not found: {p}")
    return ForwardingConfig.from_dict({}, "built-in defaults")
