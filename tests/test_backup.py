"""
Backup / restore: what each data scope carries, the warnings a staged restore
shows, the configs-only restore, and the config-secrets keys.
"""
import json
import sqlite3
import tarfile
from pathlib import Path

import pytest
import yaml

from netlapse.backup import (
    apply_pending_restore, create_backup, list_backups, resolve_state_paths, stage_restore,
)
from netlapse.redact.sealed import init_keys

PW = "correct horse battery"


@pytest.fixture
def inst(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = tmp_path / "nl"
    data = root / "data"
    dev = data / "den1" / "leaf1"
    (dev / "_history").mkdir(parents=True)
    (dev / "config.txt").write_text("hostname leaf1 v3\n")
    (dev / "config.sealed").write_text('{"v": 1}\n')
    (dev / "_history" / "config.20261101T000000Z.txt").write_text("hostname leaf1 v2\n")
    (dev / "_history" / "config.20261101T000000Z.sealed").write_text('{"v": 1}\n')
    (dev / "arp.txt").write_text("arp now\n")
    (dev / "_history" / "arp.20261101T000000Z.txt").write_text("arp then\n")
    db = root / "netlapse.db"
    sqlite3.connect(db).execute("create table t(x)").connection.commit()
    kid = init_keys(root / "restore", PW)
    (root / "secrets_token.key").write_bytes(b"k" * 32)
    cfg = {"dcim_db": str(db), "storage": {"path": str(data)},
           "secrets": {"mode": "precise", "public_key": str(root / "restore" / "restore_public.pem"),
                       "token_key": str(root / "secrets_token.key")}}
    conf = root / "config.yaml"
    conf.write_text(yaml.safe_dump(cfg))
    monkeypatch.setenv("NETLAPSE_CONFIG", str(conf))
    return root, conf, cfg, kid


def members(archive):
    with tarfile.open(archive) as t:
        return sorted(m.name for m in t.getmembers() if m.isfile())


def test_settings_only_has_no_configs_but_has_public_and_token_keys(inst):
    root, conf, _, kid = inst
    res = create_backup(resolve_state_paths(conf), "none")
    names = members(res["path"])
    assert not any(n.startswith("data/") for n in names)
    assert "state/secrets/restore_public.pem" in names
    assert "state/secrets/secrets_token.key" in names
    assert not any("private" in n for n in names)
    sec = res["manifest"]["components"]["secrets"]
    assert sec == {"mode": "precise", "restore_key_id": kid, "public_key": True,
                   "token_key": True, "private_key": False}


def test_configs_scope_is_configs_and_history_only(inst):
    root, conf, _, _ = inst
    res = create_backup(resolve_state_paths(conf), "configs")
    data = [n for n in members(res["path"]) if n.startswith("data/")]
    assert data == sorted([
        "data/den1/leaf1/config.txt", "data/den1/leaf1/config.sealed",
        "data/den1/leaf1/_history/config.20261101T000000Z.txt",
        "data/den1/leaf1/_history/config.20261101T000000Z.sealed"])
    assert res["manifest"]["data"]["sealed"] == 2
    row = list_backups(root / "backups")[0]
    assert row["data_scope"] == "configs" and row["data_sealed"] == 2
    assert row["secrets"]["mode"] == "precise"


def test_restore_warnings(inst):
    root, conf, cfg, kid = inst
    paths = resolve_state_paths(conf)
    plain = create_backup(paths, "none", label="plain")
    # an archive from before scrubbing was turned on
    conf.write_text(yaml.safe_dump({k: v for k, v in cfg.items() if k != "secrets"}))
    old = create_backup(resolve_state_paths(conf), "none", label="old")
    conf.write_text(yaml.safe_dump(cfg))
    w = stage_restore(Path(old["path"]), paths)["warnings"]
    assert any("no device configs" in x for x in w)
    assert any("ON now and OFF" in x for x in w)
    w = stage_restore(Path(plain["path"]), paths)["warnings"]
    assert not any("ON now and OFF" in x for x in w)
    w = stage_restore(Path(create_backup(paths, "configs")["path"]), paths)["warnings"]
    assert any("other capture" in x for x in w)
    assert any(kid in x and "private key" in x for x in w)


def test_configs_restore_replaces_configs_only_and_keeps_an_undo(inst):
    root, conf, _, _ = inst
    paths = resolve_state_paths(conf)
    arch = create_backup(paths, "configs", label="good")
    dev = root / "data" / "den1" / "leaf1"
    (dev / "config.txt").write_text("hostname leaf1 BROKEN\n")
    (dev / "_history" / "config.20261201T000000Z.txt").write_text("hostname leaf1 later\n")
    (dev / "arp.txt").write_text("arp newer\n")
    other = root / "data" / "den1" / "leaf9"
    other.mkdir()
    (other / "config.txt").write_text("hostname leaf9\n")
    stage_restore(Path(arch["path"]), paths)
    res = apply_pending_restore(conf)
    assert "error" not in res, res
    assert (dev / "config.txt").read_text() == "hostname leaf1 v3\n"
    assert (dev / "_history" / "config.20261101T000000Z.sealed").exists()
    assert not (dev / "_history" / "config.20261201T000000Z.txt").exists()
    assert not (other / "config.txt").exists()
    assert (dev / "arp.txt").read_text() == "arp newer\n"                 # untouched
    assert (dev / "_history" / "arp.20261101T000000Z.txt").exists()
    undo = root / "backups" / res["pre_restore_backup"]
    assert "-configs" in undo.name
    assert "data/den1/leaf1/_history/config.20261201T000000Z.txt" in members(undo)


def test_restore_places_keys_and_old_archives_leave_them(inst):
    root, conf, cfg, _ = inst
    paths = resolve_state_paths(conf)
    pub = root / "restore" / "restore_public.pem"
    token = root / "secrets_token.key"
    with_keys = create_backup(paths, "none", label="keys")
    original_pub = pub.read_bytes()
    pub.write_text("replaced\n")
    stage_restore(Path(with_keys["path"]), paths)
    apply_pending_restore(conf)
    assert pub.read_bytes() == original_pub
    assert oct(token.stat().st_mode & 0o777) in ("0o600", "0o644")
    # an archive made before keys were archived leaves the current ones alone
    arch = Path(with_keys["path"])
    stripped = arch.with_name("netlapse-20260101T000000Z-old-none.tar.gz")
    with tarfile.open(arch) as src, tarfile.open(stripped, "w:gz") as dst:
        for m in src.getmembers():
            if "secrets/" in m.name:
                continue
            if m.name == "manifest.json":
                man = json.load(src.extractfile(m))
                for k in ("state/secrets/restore_public.pem", "state/secrets/secrets_token.key"):
                    man["sha256"].pop(k, None)
                blob = json.dumps(man).encode()
                m.size = len(blob)
                dst.addfile(m, __import__("io").BytesIO(blob))
            else:
                dst.addfile(m, src.extractfile(m) if m.isfile() else None)
    stage_restore(stripped, paths)
    apply_pending_restore(conf)
    assert pub.read_bytes() == original_pub and token.exists()


def test_forwarding_yaml_is_backed_up_and_older_archives_leave_it(inst):
    root, conf, cfg, _ = inst
    paths = resolve_state_paths(conf)
    before = create_backup(paths, "none", label="before")
    fwd = root / "forwarding.yaml"
    fwd.write_text("forwarding: {vrf: BLUE}\n")
    arch = Path(create_backup(paths, "none", label="with")["path"])
    assert "state/definitions/forwarding.yaml" in members(arch)

    fwd.write_text("changed\n")
    stage_restore(arch, paths)
    apply_pending_restore(conf)
    assert fwd.read_text() == "forwarding: {vrf: BLUE}\n"

    # an archive from before netlapse backed the file up says nothing about it
    old = arch.with_name("netlapse-20260101T000000Z-legacy-none.tar.gz")
    with tarfile.open(before["path"]) as src, tarfile.open(old, "w:gz") as dst:
        for m in src.getmembers():
            if m.name == "manifest.json":
                man = json.load(src.extractfile(m))
                del man["components"]["definitions_covered"]
                blob = json.dumps(man).encode()
                m.size = len(blob)
                dst.addfile(m, __import__("io").BytesIO(blob))
            else:
                dst.addfile(m, src.extractfile(m) if m.isfile() else None)
    stage_restore(old, paths)
    apply_pending_restore(conf)
    assert fwd.is_file()

    # one that covers it and had none restores to having none
    stage_restore(Path(before["path"]), paths)
    apply_pending_restore(conf)
    assert not fwd.exists()
