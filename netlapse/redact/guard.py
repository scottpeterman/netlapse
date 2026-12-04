"""
Collection-time scrubbing: wrap the storage backend so every config written
is scrubbed and its secrets sealed to the restore key.

    secrets:
      mode: precise                 # off | precise | aggressive (default off)
      platforms:                    # optional per-platform override
        cisco_nxos: aggressive
      capture_types: [config]       # captures that are scrubbed
      public_key: ~/.netlapse/restore/restore_public.pem
      token_key: ~/.netlapse/secrets_token.key

Every storage write goes through GuardedStorage.store_batch(), whatever the
caller (scheduled job, Collect Now, API), so there is one place this happens.

Fails closed: when scrubbing is on and a config cannot be scrubbed and sealed
(no public key, ScrubError), that config snapshot is NOT stored and an error
is logged. The other captures of the batch are stored. A missed config backup
is visible and recoverable; a secret written in clear is neither.

token_key is the HMAC key that makes tokens stable across snapshots (no diff
churn when nothing changed). It is created on first use, mode 600. Losing it
only changes every token once; restores never need it. Anyone holding it can
test a guessed secret against a token, so it gets the care the vault does.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import replace
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from netlapse.redact.engine import MODES, ScrubError, load_rules, scrub
from netlapse.redact.sealed import SealError, load_public, seal

logger = logging.getLogger(__name__)

DEFAULT_PUBLIC_KEY = "~/.netlapse/restore/restore_public.pem"
DEFAULT_TOKEN_KEY = "~/.netlapse/secrets_token.key"


def load_token_key(path: Path) -> bytes:
    path = Path(path).expanduser()
    if path.exists():
        return path.read_bytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = os.urandom(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:            # created concurrently
        return path.read_bytes()
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    logger.info("secrets: created token key %s", path)
    return key


class SecretsGuard:
    def __init__(self, cfg: Optional[dict], platform_for: Callable[[str, str], Optional[str]],
                 rules_path: Optional[Path] = None):
        cfg = cfg or {}
        self.mode = cfg.get("mode", "off") or "off"
        self.overrides: Dict[str, str] = dict(cfg.get("platforms") or {})
        for m in [self.mode, *self.overrides.values()]:
            if m not in MODES:
                raise ValueError(f"secrets mode must be one of {MODES}, got {m!r}")
        self.capture_types = set(cfg.get("capture_types") or ["config"])
        self.public_key_path = Path(cfg.get("public_key") or DEFAULT_PUBLIC_KEY).expanduser()
        self.token_key_path = Path(cfg.get("token_key") or DEFAULT_TOKEN_KEY).expanduser()
        self.platform_for = platform_for
        self.rules = load_rules(rules_path) if self.enabled else None
        self._public = None
        self._token_key: Optional[bytes] = None

    @property
    def enabled(self) -> bool:
        return self.mode != "off" or any(m != "off" for m in self.overrides.values())

    def mode_for(self, platform: Optional[str]) -> str:
        return self.overrides.get(platform or "", self.mode)

    def check(self) -> Optional[str]:
        """Startup check. None when ready (or off), else why configs will not be stored."""
        if not self.enabled:
            return None
        try:
            self._load_keys()
        except (OSError, SealError, ValueError) as e:
            return f"restore public key {self.public_key_path}: {e}"
        return None

    def _load_keys(self) -> Tuple[object, bytes]:
        if self._public is None:
            self._public = load_public(self.public_key_path)
        if self._token_key is None:
            self._token_key = load_token_key(self.token_key_path)
        return self._public, self._token_key

    def apply(self, snapshots: Iterable) -> List:
        """Snapshots to store: scrubbed and sealed where configured; a config
        that cannot be sealed is dropped (fail closed)."""
        out = []
        for snap in snapshots:
            if snap.capture_type not in self.capture_types or not snap.raw_text:
                out.append(snap)
                continue
            platform = self.platform_for(snap.site, snap.device)
            mode = self.mode_for(platform)
            if mode == "off":
                out.append(replace(snap, sealed=None))
                continue
            try:
                public, token_key = self._load_keys()
                r = scrub(snap.raw_text, platform, mode, token_key, self.rules)
            except (OSError, SealError, ValueError, ScrubError) as e:
                logger.error("secrets: NOT storing %s/%s/%s: %s",
                             snap.site, snap.device, snap.capture_type, e)
                continue
            for leak in r.leaks:
                logger.warning("secrets: %s/%s/%s line %d looks sensitive and was not scrubbed: %s",
                               snap.site, snap.device, snap.capture_type, leak.line_no, leak.head)
            if not r.secrets:
                out.append(replace(snap, sealed=None))
                continue
            ctx = {"site": snap.site, "device": snap.device, "capture_type": snap.capture_type,
                   "raw_sha256": r.raw_sha256}
            envelope = seal(r.secrets, public, ctx)
            envelope["mode"] = mode
            envelope["family"] = r.family
            out.append(replace(snap, raw_text=r.text, sealed=json.dumps(envelope, indent=2) + "\n"))
        return out


class GuardedStorage:
    """Storage backend wrapper: writes pass through SecretsGuard, everything
    else goes straight to the backend."""

    def __init__(self, backend, guard: SecretsGuard):
        self._backend = backend
        self._guard = guard

    def store(self, snapshot, trigger: str = "scheduled") -> str:
        return self.store_batch([snapshot], trigger=trigger)

    def store_batch(self, snapshots, trigger: str = "scheduled") -> str:
        kept = self._guard.apply(snapshots)
        if not kept:
            return ""
        return self._backend.store_batch(kept, trigger=trigger)

    @property
    def backend(self):
        return self._backend

    def __getattr__(self, name):
        return getattr(self._backend, name)


def platform_lookup(db) -> Callable[[str, str], Optional[str]]:
    """(site, device) -> DCIM platform slug, refreshed from the db on a miss."""
    cache: Dict[Tuple[str, str], Optional[str]] = {}

    def lookup(site: str, device: str) -> Optional[str]:
        key = (site, device)
        if key not in cache:
            try:
                for d in db.list_devices(status=None):
                    cache[(d.get("site_slug"), d.get("name"))] = d.get("platform_slug")
            except Exception as e:     # never block a store on a lookup
                logger.warning("secrets: platform lookup failed: %s", e)
            cache.setdefault(key, None)
        return cache[key]

    return lookup
