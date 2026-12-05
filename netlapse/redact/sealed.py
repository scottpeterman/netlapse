"""
Restore vault: seal a snapshot's token map so only the restore key opens it.

netlapse runs with the credential vault unlocked (collection needs it), so
secrets kept there would always be readable by the running daemon. The
token maps go elsewhere: each is sealed to an X25519 public key. The daemon
holds only the public key; it can seal, it cannot open. The private key is
a passphrase-encrypted PKCS#8 PEM, normally kept offline, needed only to
restore.

Envelope (JSON, safe to store next to the snapshot or commit to git):

    {"v": 1, "alg": "x25519-hkdf-sha256-aes256gcm", "kid": "<key id>",
     "epk": "<ephemeral public key>", "nonce": "...", "ct": "...",
     "ctx": {"site": ..., "device": ..., "capture_type": ..., "raw_sha256": ...}}

ctx is authenticated (AES-GCM associated data): an envelope moved onto
another snapshot fails to open instead of restoring the wrong secrets.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from netlapse.redact.engine import restore as _substitute

ALG = "x25519-hkdf-sha256-aes256gcm"
VERSION = 1
PUBLIC_NAME = "restore_public.pem"
PRIVATE_NAME = "restore_private.pem"
MIN_PASSPHRASE = 12
_INFO = b"netlapse restore vault v1"


class SealError(Exception):
    """An envelope could not be opened, or a key could not be used."""


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _unb64(s: str) -> bytes:
    return base64.b64decode(s.encode("ascii"))


def _raw_public(pub: X25519PublicKey) -> bytes:
    return pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def key_id(pub: X25519PublicKey) -> str:
    """Short fingerprint naming the key in envelopes and on screen."""
    return hashlib.sha256(_raw_public(pub)).hexdigest()[:16]


def _context_bytes(ctx: Dict[str, str]) -> bytes:
    return json.dumps(ctx, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _derive(shared: bytes, epk: bytes, rpk: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=epk + rpk, info=_INFO).derive(shared)


# ── keys ────────────────────────────────────────────────────────────────

@dataclass
class KeyPaths:
    public: Path
    private: Path

    @classmethod
    def in_dir(cls, d: Path) -> "KeyPaths":
        d = Path(d).expanduser()
        return cls(d / PUBLIC_NAME, d / PRIVATE_NAME)


def _check_passphrase(passphrase: str) -> bytes:
    if len(passphrase or "") < MIN_PASSPHRASE:
        raise SealError(f"restore passphrase must be at least {MIN_PASSPHRASE} characters")
    return passphrase.encode("utf-8")


def _write_private_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def init_keys(directory: Path, passphrase: str) -> str:
    """Create the restore keypair. Refuses to overwrite: replacing the key
    would leave every existing envelope unopenable. Returns the key id."""
    paths = KeyPaths.in_dir(directory)
    if paths.public.exists() or paths.private.exists():
        raise SealError(f"restore key already exists in {paths.public.parent}")
    pw = _check_passphrase(passphrase)
    priv = X25519PrivateKey.generate()
    pem = priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.BestAvailableEncryption(pw))
    _write_private_file(paths.private, pem)
    paths.public.write_bytes(priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    return key_id(priv.public_key())


def load_public(path: Path) -> X25519PublicKey:
    key = serialization.load_pem_public_key(Path(path).expanduser().read_bytes())
    if not isinstance(key, X25519PublicKey):
        raise SealError(f"{path} is not an X25519 public key")
    return key


def load_private(path: Path, passphrase: str) -> X25519PrivateKey:
    try:
        key = serialization.load_pem_private_key(Path(path).expanduser().read_bytes(),
                                                 passphrase.encode("utf-8"))
    except (ValueError, TypeError):
        raise SealError("wrong restore passphrase, or not a netlapse restore key") from None
    if not isinstance(key, X25519PrivateKey):
        raise SealError(f"{path} is not an X25519 private key")
    return key


def change_passphrase(path: Path, old: str, new: str) -> None:
    """Re-encrypt the private key in place. Envelopes are unaffected: the
    key is the same, only its wrapping changes."""
    path = Path(path).expanduser()
    priv = load_private(path, old)
    pem = priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.BestAvailableEncryption(_check_passphrase(new)))
    tmp = path.with_suffix(".tmp")
    if tmp.exists():
        tmp.unlink()
    _write_private_file(tmp, pem)
    os.replace(tmp, path)


# ── seal / open ─────────────────────────────────────────────────────────

def seal(secrets: Dict[str, str], public: X25519PublicKey, ctx: Dict[str, str]) -> dict:
    """Encrypt a token map to the restore key, bound to ``ctx``."""
    eph = X25519PrivateKey.generate()
    epk = _raw_public(eph.public_key())
    rpk = _raw_public(public)
    key = _derive(eph.exchange(public), epk, rpk)
    nonce = os.urandom(12)
    body = json.dumps({"secrets": secrets}, sort_keys=True).encode("utf-8")
    ct = AESGCM(key).encrypt(nonce, body, _context_bytes(ctx))
    return {"v": VERSION, "alg": ALG, "kid": key_id(public), "epk": _b64(epk),
            "nonce": _b64(nonce), "ct": _b64(ct), "ctx": dict(ctx)}


def open_sealed(envelope: dict, private: X25519PrivateKey,
                expect_ctx: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    if envelope.get("v") != VERSION or envelope.get("alg") != ALG:
        raise SealError(f"unsupported envelope {envelope.get('v')}/{envelope.get('alg')}")
    kid = key_id(private.public_key())
    if envelope.get("kid") != kid:
        raise SealError(f"envelope was sealed to key {envelope.get('kid')}, this key is {kid}")
    ctx = envelope.get("ctx") or {}
    if expect_ctx is not None and ctx != expect_ctx:
        raise SealError("envelope belongs to a different snapshot")
    epk = _unb64(envelope["epk"])
    key = _derive(private.exchange(X25519PublicKey.from_public_bytes(epk)), epk,
                  _raw_public(private.public_key()))
    try:
        body = AESGCM(key).decrypt(_unb64(envelope["nonce"]), _unb64(envelope["ct"]), _context_bytes(ctx))
    except InvalidTag:
        raise SealError("envelope failed authentication (altered, or moved to another snapshot)") from None
    return json.loads(body)["secrets"]


def restore_config(redacted: str, envelope: dict, private: X25519PrivateKey,
                   expect_ctx: Optional[Dict[str, str]] = None) -> str:
    """Original config text, verified against the raw hash recorded at capture."""
    text = _substitute(redacted, open_sealed(envelope, private, expect_ctx))
    want = (envelope.get("ctx") or {}).get("raw_sha256")
    got = hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()
    if want and got != want:
        raise SealError("restored config does not match the hash recorded at capture")
    return text
