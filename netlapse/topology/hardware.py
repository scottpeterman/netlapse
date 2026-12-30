"""What a device is, from its own captures: hardware fields and model."""

from __future__ import annotations

from netlapse.topology.lldp import records_from_envelope

# Captures searched for hardware facts, best first (substring of the capture type).
HW_CAPTURE_ORDER = ("version", "inventory", "hardware", "chassis")

HW_KEYS = {
    "model": ("MODEL", "HARDWARE", "PLATFORM", "CHASSIS_DESCRIPTION", "PID", "DESCR"),
    "serial": ("SERIAL_NUMBER", "SERIAL", "CHASSIS_SERIAL_NUMBER", "SN"),
    "os_version": ("SOFTWARE_VERSION", "JUNOS_VERSION", "VERSION", "OS_VERSION", "IMAGE_VERSION"),
    "uptime": ("UPTIME",),
    "hw_rev": ("HW_VERSION", "HARDWARE_REV", "VID"),
}


def first_field(rec: dict, keys) -> str:
    for k in keys:
        v = rec.get(k)
        if isinstance(v, list):
            v = ",".join(str(x) for x in v if x)
        if v:
            return str(v).strip()
    return ""


def device_model(reader, site: str, name: str) -> str:
    """The model the device dialog shows, without reading its other captures."""
    types = reader.list_captures(site, name)
    for want in HW_CAPTURE_ORDER:
        for ct in (c for c in types if want in c):
            recs = records_from_envelope(reader.parsed(site, name, ct)[0])
            model = first_field(recs[0], HW_KEYS["model"]) if recs else ""
            if model:
                return model
    return ""
