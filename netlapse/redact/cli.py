"""
Restore vault CLI.

    python -m netlapse.redact.cli init
    python -m netlapse.redact.cli info
    python -m netlapse.redact.cli passwd
    python -m netlapse.redact.cli seal-file --config ~/.netlapse/data/iad1/edge01.iad1/config.txt --platform juniper_junos --out-dir /tmp/sealtest
    python -m netlapse.redact.cli restore --config /tmp/sealtest/config.redacted.txt --sealed /tmp/sealtest/config.sealed.json --out /tmp/sealtest/config.restored.txt
    python -m netlapse.redact.cli restore-stored --site iad1 --device edge01.iad1 --out /tmp/edge01.cfg
    python -m netlapse.redact.cli restore-stored --site iad1 --device edge01.iad1 --version 20261204T150000Z --out /tmp/edge01.cfg
    python -m netlapse.redact.cli migrate              (dry run: what would be scrubbed)
    python -m netlapse.redact.cli migrate --apply      (netlapse stopped; restore passphrase prompted)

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


def _stored_pair(data: Path, site: str, device: str, capture: str, version):
    """(scrubbed text, envelope or None) for the current or a past version.
    File backend: version is a _history timestamp. Git backend: a commit."""
    ddir = data / site / device
    if not ddir.is_dir():
        raise SealError(f"no stored device {site}/{device} under {data}")
    if (data / ".git").exists() and version:
        import subprocess
        rel = f"{site}/{device}/{capture}"
        def show(ext):
            r = subprocess.run(["git", "-C", str(data), "show", f"{version}:{rel}.{ext}"],
                               capture_output=True)
            return r.stdout.decode("utf-8", "surrogateescape") if r.returncode == 0 else None
        text = show("txt")
        if text is None:
            raise SealError(f"{rel}.txt not in commit {version}")
        sealed = show("sealed")
    else:
        base = ddir / "_history" / f"{capture}.{version}" if version else ddir / capture
        txt, sl = Path(f"{base}.txt"), Path(f"{base}.sealed")
        if not txt.exists():
            raise SealError(f"no {txt}")
        text = txt.read_text(encoding="utf-8", errors="surrogateescape")
        sealed = sl.read_text() if sl.exists() else None
    return text, (json.loads(sealed) if sealed else None)


def cmd_restore_stored(args) -> int:
    data = Path(args.data).expanduser()
    text, envelope = _stored_pair(data, args.site, args.device, args.capture, args.version)
    if envelope is None:
        if "<<nl:" in text:
            raise SealError("config has tokens but no sealed secrets beside it")
        _write_private(Path(args.out).expanduser(), text)
        print(f"{args.out}: this version was stored as collected (not scrubbed); written as is")
        return 0
    key_path = Path(args.key).expanduser() if args.key else KeyPaths.in_dir(Path(args.dir)).private
    private = load_private(key_path, _passphrase(args, "restore passphrase: "))
    expect = {"site": args.site, "device": args.device, "capture_type": args.capture,
              "raw_sha256": envelope.get("ctx", {}).get("raw_sha256")}
    restored = restore_config(text, envelope, private, expect_ctx=expect)
    _write_private(Path(args.out).expanduser(), restored)
    print(f"restored {args.site}/{args.device} {args.version or 'current'} -> {args.out}"
          f"  ({envelope.get('mode', '?')} mode, hash verified)")
    return 0


def _netlapse_config() -> dict:
    import yaml
    path = Path(os.environ.get("NETLAPSE_CONFIG", "~/.netlapse/config.yaml")).expanduser()
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text()) or {}


def cmd_migrate(args) -> int:
    import time
    from netlapse.backup import daemon_running
    from netlapse.redact.guard import SecretsGuard, load_token_key, platform_lookup
    from netlapse.redact.migrate import migrate, versions

    cfg = _netlapse_config()
    data = Path(args.data or (cfg.get("storage") or {}).get("path") or "~/.netlapse/data").expanduser()
    if (data / ".git").exists():
        raise SealError("git backend: plaintext is in commit history, which migrate does not rewrite. "
                        "Scrub a fresh repo from migrated files instead (not automated yet).")
    secrets_cfg = dict(cfg.get("secrets") or {})
    if args.mode:
        secrets_cfg["mode"] = args.mode
    db_path = Path(args.db or cfg.get("dcim_db") or "~/.netlapse/netlapse.db").expanduser()
    from netlapse.dcim.db_schema import NetlapseDB
    guard = SecretsGuard(secrets_cfg, platform_lookup(NetlapseDB(db_path)))
    if not guard.enabled:
        raise SealError("secrets mode is off in config.yaml; set secrets.mode or pass --mode")
    public = load_public(guard.public_key_path)
    private = None
    if args.apply:
        cfg_dir = Path(os.environ.get("NETLAPSE_CONFIG", "~/.netlapse/config.yaml")).expanduser().parent
        if daemon_running(cfg_dir, cfg.get("listen")):
            raise SealError("netlapse is running: stop it before --apply (a collection could write "
                            "the same files mid-migration)")
        key_path = Path(args.key).expanduser() if args.key else KeyPaths.in_dir(guard.public_key_path.parent).private
        private = load_private(key_path, _passphrase(args, "restore passphrase: "))

    total = sum(1 for _ in versions(data, args.capture, args.site, args.device))
    print(f"{'APPLY' if args.apply else 'DRY RUN'}: {total} {args.capture} versions under {data}, "
          f"mode {guard.mode}{f' (overrides {guard.overrides})' if guard.overrides else ''}, "
          f"sealed to {key_id(public)}")
    t0, seen = time.monotonic(), [0]

    def progress(v, status):
        seen[0] += 1
        if args.verbose or status.startswith("FAILED"):
            print(f"  {v.site}/{v.device} {v.label}: {status}")
        if seen[0] % 250 == 0 or seen[0] == total:
            el = time.monotonic() - t0
            eta = el / seen[0] * (total - seen[0])
            print(f"  {seen[0]}/{total} versions  {el:.0f}s elapsed  ~{eta:.0f}s left", flush=True)

    rep = migrate(data, mode_for=guard.mode_for, platform_for=guard.platform_for, rules=guard.rules,
                  token_key=load_token_key(guard.token_key_path), public=public, private=private,
                  apply=args.apply, capture=args.capture, site=args.site, device=args.device,
                  progress=progress)
    verb = "scrubbed" if args.apply else "would scrub"
    print(f"\n{rep.scanned} versions: {verb} {rep.scrubbed} on {len(rep.devices)} devices, "
          f"already scrubbed {rep.already}, no secrets {rep.clean}, mode off {rep.off}, "
          f"failed {len(rep.failed)}, sensitive lines left {rep.leaks}")
    for name, why in rep.failed:
        print(f"  FAILED {name}: {why}")
    if not args.apply and rep.scrubbed:
        print("Nothing was written. --apply (netlapse stopped) verifies each version against the "
              "restore key and rewrites it.")
    return 1 if rep.failed else 0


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

    p = sub.add_parser("restore-stored", help="restore a config from netlapse storage")
    p.add_argument("--data", default="~/.netlapse/data", help="storage path (config storage.path)")
    p.add_argument("--site", required=True)
    p.add_argument("--device", required=True)
    p.add_argument("--capture", default="config")
    p.add_argument("--version", help="_history timestamp (file backend) or commit (git); default current")
    p.add_argument("--key", help=f"private key file (default <dir>/{PRIVATE_NAME})")
    p.add_argument("--out", required=True, help="where to write the restored config (mode 600)")
    p.add_argument("--passphrase-env")
    p.set_defaults(fn=cmd_restore_stored)

    p = sub.add_parser("migrate", help="scrub configs already in storage (dry run unless --apply)")
    p.add_argument("--data", help="storage path (default: config.yaml storage.path)")
    p.add_argument("--db", help="netlapse.db (default: config.yaml dcim_db)")
    p.add_argument("--mode", choices=[m for m in MODES if m != "off"],
                   help="override secrets.mode from config.yaml")
    p.add_argument("--capture", default="config")
    p.add_argument("--site")
    p.add_argument("--device")
    p.add_argument("--apply", action="store_true", help="rewrite files (netlapse must be stopped)")
    p.add_argument("--key", help=f"private key file (default <public key dir>/{PRIVATE_NAME})")
    p.add_argument("--passphrase-env")
    p.add_argument("--verbose", action="store_true", help="one line per version")
    p.set_defaults(fn=cmd_migrate)

    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except SealError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except (FileNotFoundError, IsADirectoryError, PermissionError) as e:
        print(f"error: {e.strerror}: {e.filename}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
