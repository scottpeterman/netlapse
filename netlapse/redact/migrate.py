"""
Scrub configs already in storage (file backend): current and _history.

Collection only scrubs what it writes. A device whose config never changes
never rotates its plaintext history out, so stored history stays in clear
until migrated.

Dry run (default): reads everything, scrubs in memory, reports. Writes nothing.
--apply: for each version that has secrets and is not yet scrubbed:
    1. scrub with the live token key (tokens match what collection writes now)
    2. seal to the restore public key
    3. open that envelope with the restore PRIVATE key (passphrase prompted),
       restore, and compare to the original byte for byte
    4. only then write {capture}.sealed beside it and replace the text,
       keeping the original file's mtime (history and change-feed timestamps
       are derived from names and mtimes)
A version that fails any step is left untouched and reported.

Refuses to --apply while netlapse is running, and on a git backend (its
plaintext is in commit history; scrubbing the working tree would not remove it).
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Tuple

from netlapse.redact.engine import TOKEN_RE, Rules, ScrubError, restore, scrub
from netlapse.redact.sealed import SealError, key_id, open_sealed, seal

logger = logging.getLogger(__name__)
_HIST = re.compile(r"^(?P<cap>.+?)\.(?P<ts>\d{8}T\d{6}Z)\.txt$")


@dataclass
class Version:
    site: str
    device: str
    capture: str
    txt: Path
    sealed: Path
    label: str          # "current" or the history timestamp


@dataclass
class Report:
    scanned: int = 0
    scrubbed: int = 0            # written (apply) / would be written (dry run)
    already: int = 0             # had tokens and a .sealed beside them
    clean: int = 0               # no secrets found, nothing to do
    off: int = 0                 # platform's mode is off
    leaks: int = 0               # sensitive-looking lines left (precise mode)
    failed: List[Tuple[str, str]] = field(default_factory=list)
    devices: Dict[str, int] = field(default_factory=dict)   # site/device -> versions scrubbed


def versions(data: Path, capture: str = "config", site: Optional[str] = None,
             device: Optional[str] = None) -> Iterator[Version]:
    for sdir in sorted(p for p in data.iterdir() if p.is_dir() and not p.name.startswith(".")):
        if site and sdir.name != site:
            continue
        for ddir in sorted(p for p in sdir.iterdir() if p.is_dir()):
            if device and ddir.name != device:
                continue
            cur = ddir / f"{capture}.txt"
            if cur.exists():
                yield Version(sdir.name, ddir.name, capture, cur, ddir / f"{capture}.sealed", "current")
            hdir = ddir / "_history"
            if hdir.is_dir():
                for f in sorted(hdir.iterdir()):
                    m = _HIST.match(f.name)
                    if m and m.group("cap") == capture:
                        yield Version(sdir.name, ddir.name, capture, f,
                                      hdir / f"{capture}.{m.group('ts')}.sealed", m.group("ts"))


def _atomic_write(path: Path, text: str, mtime: float) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".partial")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.utime(tmp, (mtime, mtime))
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def migrate(data: Path, *, mode_for: Callable[[Optional[str]], str],
            platform_for: Callable[[str, str], Optional[str]], rules: Rules, token_key: bytes,
            public, private=None, apply: bool = False, capture: str = "config",
            site: Optional[str] = None, device: Optional[str] = None,
            progress: Optional[Callable[[Version, str], None]] = None) -> Report:
    if apply and private is None:
        raise SealError("--apply needs the restore private key to verify every version")
    if private is not None and key_id(private.public_key()) != key_id(public):
        raise SealError(f"private key {key_id(private.public_key())} does not match "
                        f"public key {key_id(public)}")
    rep = Report()
    for v in versions(data, capture, site, device):
        rep.scanned += 1
        name = f"{v.site}/{v.device} {v.label}"
        try:
            text = v.txt.read_text(encoding="utf-8", errors="surrogateescape")
            if TOKEN_RE.search(text):
                if v.sealed.exists():
                    rep.already += 1
                    status = "already"
                else:
                    rep.failed.append((name, "has tokens but no .sealed beside it"))
                    status = "FAILED"
                if progress:
                    progress(v, status)
                continue
            platform = platform_for(v.site, v.device)
            mode = mode_for(platform)
            if mode == "off":
                rep.off += 1
                if progress:
                    progress(v, "off")
                continue
            r = scrub(text, platform, mode, token_key, rules)
            rep.leaks += len(r.leaks)
            if not r.secrets:
                rep.clean += 1
                if progress:
                    progress(v, "clean")
                continue
            ctx = {"site": v.site, "device": v.device, "capture_type": v.capture,
                   "raw_sha256": r.raw_sha256}
            envelope = seal(r.secrets, public, ctx)
            envelope["mode"] = mode
            envelope["family"] = r.family
            if private is not None:
                opened = open_sealed(json.loads(json.dumps(envelope)), private, expect_ctx=ctx)
                if restore(r.text, opened) != text:
                    raise SealError("sealed secrets did not restore the original")
            if apply:
                mtime = v.txt.stat().st_mtime
                _atomic_write(v.sealed, json.dumps(envelope, indent=2) + "\n", mtime)
                _atomic_write(v.txt, r.text, mtime)
            rep.scrubbed += 1
            key = f"{v.site}/{v.device}"
            rep.devices[key] = rep.devices.get(key, 0) + 1
            if progress:
                progress(v, "scrubbed" if apply else "would scrub")
        except (OSError, ScrubError, SealError, KeyError, ValueError) as e:
            rep.failed.append((name, str(e)))
            if progress:
                progress(v, f"FAILED: {e}")
    return rep
