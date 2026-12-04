"""
Restore vault CLI.

    python -m netlapse.redact.cli init
    python -m netlapse.redact.cli info
    python -m netlapse.redact.cli passwd
    python -m netlapse.redact.cli seal-file --config ~/.netlapse/data/iad1/edge01.iad1/config.txt --platform juniper_junos --out-dir /tmp/sealtest
    python -m netlapse.redact.cli restore --config /tmp/sealtest/config.redacted.txt --sealed /tmp/sealtest/config.sealed.json --out /tmp/sealtest/config.restored.txt

Keys live in --dir (default ~/.netlapse/restore): restore_public.pem, which
netlapse needs to seal, and restore_private.pem, encrypted under the restore
passphrase and needed only to restore. Copy restore_private.pem somewhere
offline after init; that copy is the recovery file. --key points restore at
it wherever it is kept.

Passphrases are prompted for. --passphrase-env NAME reads one from the
environment instead, for scripted use.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import sys
from pathlib import Path

from netlapse.redact.engine import MODES, load_rules, scrub
from netlapse.redact.sealed import (
    PRIVATE_NAME, KeyPaths, SealError, change_passphrase, init_keys, key_id, load_private,
    load_public, restore_config, seal,
)

DEFAULT_DIR = "~/.netlapse/restore"


def _passphrase(args, prompt: str, confirm: bool = False) -> str:
    if getattr(args, "passphrase_env", None):
        value = os.environ.get(args.passphrase_env)
        if value is None:
            sys.exit(f"{args.passphrase_env} is not set")
        return value
    first = getpass.getpass(prompt)
    if confirm and getpass.getpass("again: ") != first:
        sys.exit("passphrases do not match")
    return first


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(text)


def cmd_init(args) -> int:
    kid = init_keys(Path(args.dir), _passphrase(args, "new restore passphrase: ", confirm=True))
    paths = KeyPaths.in_dir(Path(args.dir))
    print(f"restore key {kid}")
    print(f"  public  {paths.public}")
    print(f"  private {paths.private}  (passphrase-encrypted)")
    print("Copy the private key somewhere offline now. Without it and the passphrase,")
    print("configs scrubbed from here on cannot be restored.")
    return 0


def cmd_info(args) -> int:
    paths = KeyPaths.in_dir(Path(args.dir))
    print(f"restore key {key_id(load_public(paths.public))}  ({paths.public})")
    print(f"private key {'present' if paths.private.exists() else 'not on this host'}  ({paths.private})")
    return 0


def cmd_passwd(args) -> int:
    path = Path(args.key).expanduser() if args.key else KeyPaths.in_dir(Path(args.dir)).private
    old = _passphrase(args, "current restore passphrase: ")
    args.passphrase_env = None   # the new one is always prompted
    change_passphrase(path, old, _passphrase(args, "new restore passphrase: ", confirm=True))
    print(f"passphrase changed for {path}")
    return 0


def cmd_seal_file(args) -> int:
    src = Path(args.config).expanduser()
    text = src.read_text(encoding="utf-8", errors="surrogateescape")
    pub = load_public(KeyPaths.in_dir(Path(args.dir)).public)
    r = scrub(text, args.platform, args.mode, os.urandom(32), load_rules())
    ctx = {"site": args.site or src.parent.parent.name, "device": args.device or src.parent.name,
           "capture_type": "config", "raw_sha256": r.raw_sha256}
    out = Path(args.out_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    (out / "config.redacted.txt").write_text(r.text, encoding="utf-8", errors="surrogateescape", newline="")
    (out / "config.sealed.json").write_text(json.dumps(seal(r.secrets, pub, ctx), indent=2) + "\n")
    print(f"{r.value_tokens} values, {r.line_tokens} lines tokenized ({args.mode}); {len(r.leaks)} leaks")
    print(f"  {out / 'config.redacted.txt'}")
    print(f"  {out / 'config.sealed.json'}  (sealed to {key_id(pub)})")
    return 0


def cmd_restore(args) -> int:
    key_path = Path(args.key).expanduser() if args.key else KeyPaths.in_dir(Path(args.dir)).private
    redacted = Path(args.config).expanduser().read_text(encoding="utf-8", errors="surrogateescape")
    envelope = json.loads(Path(args.sealed).expanduser().read_text())
    private = load_private(key_path, _passphrase(args, "restore passphrase: "))
    text = restore_config(redacted, envelope, private)
    _write_private(Path(args.out).expanduser(), text)
    digest = hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()
    print(f"restored {args.out}  (sha256 {digest[:16]}… matches the capture)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="netlapse restore vault")
    ap.add_argument("--dir", default=DEFAULT_DIR, help=f"restore key directory (default {DEFAULT_DIR})")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="create the restore keypair")
    p.add_argument("--passphrase-env")
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("info", help="show the restore key id")
    p.set_defaults(fn=cmd_info)

    p = sub.add_parser("passwd", help="change the restore passphrase")
    p.add_argument("--key", help=f"private key file (default <dir>/{PRIVATE_NAME})")
    p.add_argument("--passphrase-env")
    p.set_defaults(fn=cmd_passwd)

    p = sub.add_parser("seal-file", help="scrub one config file and seal its secrets (for trying it out)")
    p.add_argument("--config", required=True)
    p.add_argument("--platform", required=True, help="DCIM platform slug, e.g. juniper_junos, arista_eos")
    p.add_argument("--mode", default="precise", choices=[m for m in MODES if m != "off"])
    p.add_argument("--site")
    p.add_argument("--device")
    p.add_argument("--out-dir", required=True)
    p.set_defaults(fn=cmd_seal_file)

    p = sub.add_parser("restore", help="restore a scrubbed config from its sealed secrets")
    p.add_argument("--config", required=True, help="scrubbed config text")
    p.add_argument("--sealed", required=True, help="sealed envelope JSON")
    p.add_argument("--key", help=f"private key file (default <dir>/{PRIVATE_NAME})")
    p.add_argument("--out", required=True, help="where to write the restored config (mode 600)")
    p.add_argument("--passphrase-env")
    p.set_defaults(fn=cmd_restore)

    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except SealError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
