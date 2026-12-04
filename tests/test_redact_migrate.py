"""
migrate: scrub configs already stored (current + _history) in place,
verified against the restore key before anything is written.
"""
import os
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from netlapse.redact.cli import main as cli
from netlapse.redact.engine import load_rules
from netlapse.redact.guard import GuardedStorage, SecretsGuard, load_token_key
from netlapse.redact.migrate import migrate
from netlapse.redact.sealed import SealError, init_keys, load_private, load_public
from netlapse.storage.backend import Snapshot
from netlapse.storage.file_backend import FileBackend
from tests.test_redact import EOS, JUNOS

PW = "correct horse battery"
CLEAN = "hostname quiet\n!\nend\n"


@pytest.fixture
def lab(tmp_path):
    data = tmp_path / "data"
    leaf = data / "den1" / "leaf1"
    edge = data / "iad1" / "edge01"
    quiet = data / "den1" / "quiet1"
    for d in (leaf / "_history", edge, quiet):
        d.mkdir(parents=True)
    (leaf / "config.txt").write_text(EOS)
    (leaf / "_history" / "config.20261101T000000Z.txt").write_text(EOS.replace("bgpSEKRET==", "oldSEKRET=="))
    (leaf / "_history" / "config.20261001T000000Z.txt").write_text(EOS.replace("bgpSEKRET==", "olderSEKRET=="))
    (leaf / "arp.txt").write_text("arp\n")
    (edge / "config.txt").write_text(JUNOS)
    (quiet / "config.txt").write_text(CLEAN)
    t = datetime(2026, 11, 15).timestamp()
    os.utime(leaf / "config.txt", (t, t))
    keydir = tmp_path / "restore"
    init_keys(keydir, PW)
    platforms = {("den1", "leaf1"): "arista_eos", ("iad1", "edge01"): "juniper_junos",
                 ("den1", "quiet1"): "arista_eos"}
    return tmp_path, data, keydir, (lambda s, d: platforms.get((s, d)))


def run(lab, apply, private=True, mode="precise"):
    tmp, data, keydir, lookup = lab
    return migrate(data, mode_for=lambda p: mode, platform_for=lookup, rules=load_rules(),
                   token_key=load_token_key(tmp / "token.key"),
                   public=load_public(keydir / "restore_public.pem"),
                   private=load_private(keydir / "restore_private.pem", PW) if private else None,
                   apply=apply)


def snapshot_files(data):
    return {p: p.read_bytes() for p in data.rglob("*") if p.is_file()}


def test_dry_run_writes_nothing(lab):
    _, data, _, _ = lab
    before = snapshot_files(data)
    rep = run(lab, apply=False, private=False)
    assert snapshot_files(data) == before
    assert (rep.scanned, rep.scrubbed, rep.clean, len(rep.failed)) == (5, 4, 1, 0)


def test_apply_scrubs_every_version_and_each_restores(lab, monkeypatch):
    tmp, data, keydir, _ = lab
    originals = {p: p.read_text() for p in data.rglob("config*.txt")}
    mtimes = {p: p.stat().st_mtime for p in originals}
    rep = run(lab, apply=True)
    assert rep.scrubbed == 4 and not rep.failed
    assert "SEKRET" not in "".join(p.read_text() for p in data.rglob("*") if p.is_file())
    for p, m in mtimes.items():
        assert p.stat().st_mtime == m                     # timestamps untouched
    assert (data / "den1" / "quiet1" / "config.txt").read_text() == CLEAN
    assert not (data / "den1" / "quiet1" / "config.sealed").exists()
    assert (data / "den1" / "leaf1" / "arp.txt").read_text() == "arp\n"
    monkeypatch.setenv("PW", PW)
    for ver, orig in ((None, originals[data / "den1/leaf1/config.txt"]),
                      ("20261101T000000Z", originals[data / "den1/leaf1/_history/config.20261101T000000Z.txt"]),
                      ("20261001T000000Z", originals[data / "den1/leaf1/_history/config.20261001T000000Z.txt"])):
        out = tmp / f"r-{ver}.cfg"
        argv = ["--dir", str(keydir), "restore-stored", "--data", str(data), "--site", "den1",
                "--device", "leaf1", "--out", str(out), "--passphrase-env", "PW"]
        assert cli(argv + (["--version", ver] if ver else [])) == 0
        assert out.read_text() == orig


def test_second_run_is_a_no_op(lab):
    run(lab, apply=True)
    _, data, _, _ = lab
    before = snapshot_files(data)
    rep = run(lab, apply=True)
    assert rep.scrubbed == 0 and rep.already == 4
    assert snapshot_files(data) == before


def test_next_collection_of_unchanged_config_is_not_a_new_version(lab):
    tmp, data, keydir, lookup = lab
    run(lab, apply=True)
    backend = FileBackend(base_path=data)
    guard = SecretsGuard({"mode": "precise", "public_key": str(keydir / "restore_public.pem"),
                          "token_key": str(tmp / "token.key")}, lookup)
    GuardedStorage(backend, guard).store_batch([Snapshot(
        device="leaf1", site="den1", capture_type="config", command="show running-config",
        raw_text=EOS, collected_at=datetime.utcnow())])
    assert len(list((data / "den1" / "leaf1" / "_history").glob("config.*.txt"))) == 2


def test_apply_requires_matching_private_key(lab, tmp_path):
    with pytest.raises(SealError, match="needs the restore private key"):
        run(lab, apply=True, private=False)
    other = tmp_path / "other"
    init_keys(other, PW)
    tmp, data, keydir, lookup = lab
    with pytest.raises(SealError, match="does not match"):
        migrate(data, mode_for=lambda p: "precise", platform_for=lookup, rules=load_rules(),
                token_key=b"k", public=load_public(keydir / "restore_public.pem"),
                private=load_private(other / "restore_private.pem", PW), apply=True)


def test_tokens_without_sealed_reported(lab):
    _, data, _, _ = lab
    (data / "den1" / "quiet1" / "config.txt").write_text("hostname x\nsecret <<nl:s:0123456789abcdef>>\n")
    rep = run(lab, apply=False, private=False)
    assert any("no .sealed" in why for _, why in rep.failed)


def test_cli_migrate_dry_run_then_apply(lab, monkeypatch):
    tmp, data, keydir, _ = lab
    conf = tmp / "cfg" / "config.yaml"
    conf.parent.mkdir()
    conf.write_text(yaml.safe_dump({
        "storage": {"path": str(data)}, "dcim_db": str(tmp / "nl.db"),
        "listen": {"host": "127.0.0.1", "port": 1},
        "secrets": {"mode": "precise", "public_key": str(keydir / "restore_public.pem"),
                    "token_key": str(tmp / "token.key")}}))
    monkeypatch.setenv("NETLAPSE_CONFIG", str(conf))
    monkeypatch.setenv("PW", PW)
    import netlapse.redact.guard as guard_mod
    platforms = {("den1", "leaf1"): "arista_eos", ("iad1", "edge01"): "juniper_junos"}
    monkeypatch.setattr(guard_mod, "platform_lookup", lambda db: (lambda s, d: platforms.get((s, d))))
    before = snapshot_files(data)
    assert cli(["migrate"]) == 0
    assert snapshot_files(data) == before
    assert cli(["migrate", "--apply", "--passphrase-env", "PW"]) == 0
    assert "SEKRET" not in "".join(p.read_text() for p in data.rglob("*") if p.is_file())
