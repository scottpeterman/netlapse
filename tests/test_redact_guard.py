"""
Step 3: configs scrubbed and sealed at write time, through the real storage
backends, and restored from storage.
"""
import json
import os
import time
from datetime import datetime
from pathlib import Path

import pytest

from netlapse.redact.cli import main as cli
from netlapse.redact.guard import GuardedStorage, SecretsGuard
from netlapse.redact.sealed import init_keys, load_private, restore_config
from netlapse.storage.backend import Snapshot
from netlapse.storage.file_backend import FileBackend
from tests.test_redact import EOS, JUNOS

PW = "correct horse battery"


def snap(raw, device="leaf1", site="den1", ct="config"):
    return Snapshot(device=device, site=site, capture_type=ct, command="show running-config",
                    raw_text=raw, collected_at=datetime.utcnow())


def all_text(root: Path) -> str:
    return "".join(p.read_text(errors="replace") for p in root.rglob("*") if p.is_file() and ".git" not in p.parts)


def age(path: Path, seconds: int) -> None:
    """Backdate a file: history names come from mtime (1 s resolution)."""
    t = time.time() - seconds
    os.utime(path, (t, t))


@pytest.fixture
def env(tmp_path):
    keydir = tmp_path / "restore"
    init_keys(keydir, PW)
    cfg = {"mode": "precise", "public_key": str(keydir / "restore_public.pem"),
           "token_key": str(tmp_path / "token.key")}
    platforms = {("den1", "leaf1"): "arista_eos", ("iad1", "edge01"): "juniper_junos"}
    return tmp_path, keydir, cfg, (lambda s, d: platforms.get((s, d)))


def file_store(tmp_path, cfg, lookup, max_versions=50):
    backend = FileBackend(base_path=tmp_path / "data", max_versions=max_versions)
    backend.initialize()
    return GuardedStorage(backend, SecretsGuard(cfg, lookup))


def test_stored_config_has_no_secrets_and_restores(env):
    tmp, keydir, cfg, lookup = env
    st = file_store(tmp, cfg, lookup)
    st.store_batch([snap(EOS), snap("arp table\n", ct="arp")])
    ddir = tmp / "data" / "den1" / "leaf1"
    assert (ddir / "config.sealed").exists()
    assert "SEKRET" not in all_text(tmp / "data")
    assert (ddir / "arp.txt").read_text() == "arp table\n"      # other captures untouched
    envelope = json.loads((ddir / "config.sealed").read_text())
    assert envelope["mode"] == "precise"
    assert restore_config((ddir / "config.txt").read_text(), envelope,
                          load_private(keydir / "restore_private.pem", PW)) == EOS


def test_unchanged_config_is_not_a_new_version(env):
    tmp, _, cfg, lookup = env
    st = file_store(tmp, cfg, lookup)
    ddir = tmp / "data" / "den1" / "leaf1"
    st.store_batch([snap(EOS)])
    sealed_before = (ddir / "config.sealed").read_text()
    age(ddir / "config.txt", 120)
    st.store_batch([snap(EOS)])
    assert (ddir / "config.sealed").read_text() == sealed_before
    assert not (ddir / "_history").exists()


def test_history_versions_restore_with_their_own_secrets(env, monkeypatch):
    tmp, keydir, cfg, lookup = env
    st = file_store(tmp, cfg, lookup)
    ddir = tmp / "data" / "den1" / "leaf1"
    v1 = EOS
    v2 = EOS.replace("bgpSEKRET==", "rotatedSEKRET==").replace("hostname leaf1", "hostname leaf1\n! v2")
    st.store_batch([snap(v1)])
    age(ddir / "config.txt", 300)
    age(ddir / "config.sealed", 300)
    st.store_batch([snap(v2)])
    hist = sorted((ddir / "_history").iterdir())
    names = [p.name for p in hist]
    ts = names[0].split(".")[1]
    assert names == [f"config.{ts}.sealed", f"config.{ts}.txt"]
    monkeypatch.setenv("PW", PW)
    out_old, out_new = tmp / "old.cfg", tmp / "new.cfg"
    base = ["--dir", str(keydir), "restore-stored", "--data", str(tmp / "data"), "--site", "den1",
            "--device", "leaf1", "--passphrase-env", "PW"]
    assert cli(base + ["--version", ts, "--out", str(out_old)]) == 0
    assert cli(base + ["--out", str(out_new)]) == 0
    assert out_old.read_text() == v1 and out_new.read_text() == v2


def test_rotated_secret_changes_one_line(env):
    tmp, _, cfg, lookup = env
    st = file_store(tmp, cfg, lookup)
    ddir = tmp / "data" / "den1" / "leaf1"
    st.store_batch([snap(EOS)])
    first = (ddir / "config.txt").read_text().splitlines()
    age(ddir / "config.txt", 120)
    st.store_batch([snap(EOS.replace("bgpSEKRET==", "rotatedSEKRET=="))])
    second = (ddir / "config.txt").read_text().splitlines()
    changed = [b for a, b in zip(first, second) if a != b]
    assert len(changed) == 1 and changed[0].startswith("   neighbor SPINE password 7 <<nl:s:")


def test_fail_closed_without_public_key(env):
    tmp, _, cfg, lookup = env
    st = file_store(tmp, dict(cfg, public_key=str(tmp / "missing.pem")), lookup)
    st.store_batch([snap(EOS), snap("arp table\n", ct="arp")])
    ddir = tmp / "data" / "den1" / "leaf1"
    assert not (ddir / "config.txt").exists()
    assert (ddir / "arp.txt").exists()
    assert "SEKRET" not in all_text(tmp / "data")


def test_config_without_secrets_has_no_sealed_file(env):
    tmp, _, cfg, lookup = env
    st = file_store(tmp, cfg, lookup)
    st.store_batch([snap("hostname leaf1\n!\nend\n")])
    ddir = tmp / "data" / "den1" / "leaf1"
    assert (ddir / "config.txt").read_text() == "hostname leaf1\n!\nend\n"
    assert not (ddir / "config.sealed").exists()


def test_turning_off_stores_plain_and_drops_stale_sealed(env):
    tmp, keydir, cfg, lookup = env
    st = file_store(tmp, cfg, lookup)
    ddir = tmp / "data" / "den1" / "leaf1"
    st.store_batch([snap(EOS)])
    age(ddir / "config.txt", 120)
    age(ddir / "config.sealed", 120)
    off = GuardedStorage(st.backend, SecretsGuard(dict(cfg, mode="off"), lookup))
    off.store_batch([snap(EOS + "! changed\n")])
    assert (ddir / "config.txt").read_text() == EOS + "! changed\n"
    assert not (ddir / "config.sealed").exists()
    # the scrubbed version in history still has its envelope
    assert len(list((ddir / "_history").glob("config.*.sealed"))) == 1


def test_platform_override(env):
    tmp, _, cfg, lookup = env
    st = file_store(tmp, dict(cfg, mode="off", platforms={"juniper_junos": "aggressive"}), lookup)
    st.store_batch([snap(EOS)])
    st.store_batch([snap(JUNOS, device="edge01", site="iad1")])
    assert (tmp / "data" / "den1" / "leaf1" / "config.txt").read_text() == EOS
    junos = (tmp / "data" / "iad1" / "edge01" / "config.txt").read_text()
    assert "<<nl:l:" in junos and "SEKRET" not in junos


def test_prune_never_orphans_a_kept_version(env):
    tmp, _, cfg, lookup = env
    st = file_store(tmp, cfg, lookup, max_versions=2)
    ddir = tmp / "data" / "den1" / "leaf1"
    for i in range(8):
        st.store_batch([snap(EOS + f"! rev {i}\n")])
        for f in ("config.txt", "config.sealed"):
            age(ddir / f, 1000 - i * 100)
    hist = ddir / "_history"
    txts = {p.name[:-4] for p in hist.glob("config.*.txt")}
    seals = {p.name[:-7] for p in hist.glob("config.*.sealed")}
    assert len(txts) == 4          # unchanged retention: max_versions * 2 files
    assert txts == seals


def test_git_backend_no_churn_and_sealed_committed(env):
    pytest.importorskip("git")
    from netlapse.storage.git_backend import GitBackend
    tmp, keydir, cfg, lookup = env
    backend = GitBackend(base_path=tmp / "repo")
    backend.initialize()
    st = GuardedStorage(backend, SecretsGuard(cfg, lookup))
    c1 = st.store_batch([snap(EOS)])
    c2 = st.store_batch([snap(EOS)])
    assert c1 == c2                                  # unchanged: no new commit
    files = backend.repo.git.ls_tree("-r", "--name-only", c1).split()
    assert "den1/leaf1/config.sealed" in files
    assert "SEKRET" not in all_text(tmp / "repo")
    v2 = EOS + "! v2\n"
    c3 = st.store_batch([snap(v2)])
    assert c3 != c1
    out = tmp / "old.cfg"
    os.environ["PW_GIT"] = PW
    assert cli(["--dir", str(keydir), "restore-stored", "--data", str(tmp / "repo"), "--site", "den1",
                "--device", "leaf1", "--version", c1, "--out", str(out), "--passphrase-env", "PW_GIT"]) == 0
    assert out.read_text() == EOS


def test_as_of_reads_git_history_through_the_guard(env):
    from datetime import datetime, timedelta

    from netlapse.storage.git_backend import GitBackend
    from netlapse.topology.history import CaptureReader
    tmp, _keydir, cfg, lookup = env
    backend = GitBackend(tmp / "git")
    backend.initialize()
    st = GuardedStorage(backend, SecretsGuard(cfg, lookup))
    st.store_batch([snap("v1\n", ct="arp")])
    later = datetime.utcnow() + timedelta(minutes=1)
    assert CaptureReader(st, later).raw("den1", "leaf1", "arp")[0] == "v1\n"
    (backend.base_path / "den1" / "leaf1" / "arp.txt").unlink()     # history, not the working file
    assert CaptureReader(st, later).raw("den1", "leaf1", "arp")[0] == "v1\n"
