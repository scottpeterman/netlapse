"""
Restore vault: token maps sealed to a public key, opened only with the
passphrase-protected private key, bound to their snapshot.
"""
import json
import os

import pytest

from netlapse.redact import load_rules, scrub
from netlapse.redact.cli import main as cli
from netlapse.redact.sealed import (
    KeyPaths, SealError, change_passphrase, init_keys, load_private, load_public, open_sealed,
    restore_config, seal,
)

from tests.test_redact import EOS, JUNOS

PW = "correct horse battery"
RULES = load_rules()


@pytest.fixture
def keys(tmp_path):
    d = tmp_path / "restore"
    kid = init_keys(d, PW)
    return KeyPaths.in_dir(d), kid


def _sealed(text, platform, pub, **ctx):
    r = scrub(text, platform, "precise", b"k", RULES)
    c = {"site": "iad1", "device": "edge01", "capture_type": "config", "raw_sha256": r.raw_sha256, **ctx}
    return r, seal(r.secrets, pub, c), c


def test_round_trip_through_the_vault(keys):
    paths, kid = keys
    r, env, ctx = _sealed(JUNOS, "juniper_junos", load_public(paths.public))
    assert env["kid"] == kid
    assert "SEKRET" not in json.dumps(env)
    priv = load_private(paths.private, PW)
    assert restore_config(r.text, env, priv, expect_ctx=ctx) == JUNOS


def test_private_key_file_is_encrypted_and_owner_only(keys):
    paths, _ = keys
    assert b"ENCRYPTED PRIVATE KEY" in paths.private.read_bytes()
    assert oct(paths.private.stat().st_mode & 0o777) == "0o600"


def test_wrong_passphrase(keys):
    paths, _ = keys
    with pytest.raises(SealError, match="passphrase"):
        load_private(paths.private, "not the passphrase")


def test_short_passphrase_refused(tmp_path):
    with pytest.raises(SealError, match="at least"):
        init_keys(tmp_path / "k", "short")


def test_init_never_overwrites(keys):
    paths, _ = keys
    with pytest.raises(SealError, match="already exists"):
        init_keys(paths.public.parent, PW)


def test_envelope_moved_to_another_snapshot_fails(keys):
    paths, _ = keys
    pub, priv = load_public(paths.public), load_private(paths.private, PW)
    _, env, ctx = _sealed(EOS, "arista_eos", pub)
    moved = dict(env, ctx=dict(ctx, device="edge02"))
    with pytest.raises(SealError, match="authentication"):
        open_sealed(moved, priv)
    with pytest.raises(SealError, match="different snapshot"):
        open_sealed(env, priv, expect_ctx=dict(ctx, device="edge02"))


def test_tampered_ciphertext_fails(keys):
    paths, _ = keys
    _, env, _ = _sealed(EOS, "arista_eos", load_public(paths.public))
    ct = bytearray(__import__("base64").b64decode(env["ct"]))
    ct[0] ^= 1
    env["ct"] = __import__("base64").b64encode(bytes(ct)).decode()
    with pytest.raises(SealError):
        open_sealed(env, load_private(paths.private, PW))


def test_other_key_cannot_open(keys, tmp_path):
    paths, _ = keys
    _, env, _ = _sealed(EOS, "arista_eos", load_public(paths.public))
    init_keys(tmp_path / "other", PW)
    with pytest.raises(SealError, match="sealed to key"):
        open_sealed(env, load_private(tmp_path / "other" / "restore_private.pem", PW))


def test_restore_detects_edited_redacted_text(keys):
    paths, _ = keys
    r, env, _ = _sealed(EOS, "arista_eos", load_public(paths.public))
    with pytest.raises(SealError, match="hash"):
        restore_config(r.text.replace("hostname leaf1", "hostname leaf9"), env,
                       load_private(paths.private, PW))


def test_passphrase_change_keeps_envelopes_openable(keys):
    paths, _ = keys
    r, env, _ = _sealed(EOS, "arista_eos", load_public(paths.public))
    change_passphrase(paths.private, PW, "a brand new passphrase")
    with pytest.raises(SealError):
        load_private(paths.private, PW)
    assert restore_config(r.text, env, load_private(paths.private, "a brand new passphrase")) == EOS


def test_cli_seal_file_then_restore(tmp_path, monkeypatch):
    monkeypatch.setenv("NL_RESTORE_PW", PW)
    d = tmp_path / "restore"
    cfg = tmp_path / "data" / "iad1" / "edge01" / "config.txt"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(JUNOS)
    out = tmp_path / "out"
    assert cli(["--dir", str(d), "init", "--passphrase-env", "NL_RESTORE_PW"]) == 0
    assert cli(["--dir", str(d), "seal-file", "--config", str(cfg), "--platform", "juniper_junos",
                "--out-dir", str(out)]) == 0
    assert "SEKRET" not in (out / "config.redacted.txt").read_text()
    assert "SEKRET" not in (out / "config.sealed.json").read_text()
    assert json.loads((out / "config.sealed.json").read_text())["ctx"]["device"] == "edge01"
    restored = out / "config.restored.txt"
    assert cli(["--dir", str(d), "restore", "--config", str(out / "config.redacted.txt"),
                "--sealed", str(out / "config.sealed.json"), "--out", str(restored),
                "--passphrase-env", "NL_RESTORE_PW"]) == 0
    assert restored.read_text() == JUNOS
    assert oct(restored.stat().st_mode & 0o777) == "0o600"


def test_cli_wrong_passphrase_exit_code(tmp_path, monkeypatch, keys):
    paths, _ = keys
    _, env, _ = _sealed(EOS, "arista_eos", load_public(paths.public))
    (tmp_path / "s.json").write_text(json.dumps(env))
    (tmp_path / "c.txt").write_text("x\n")
    monkeypatch.setenv("BAD", "definitely the wrong one")
    assert cli(["--dir", str(paths.public.parent), "restore", "--config", str(tmp_path / "c.txt"),
                "--sealed", str(tmp_path / "s.json"), "--out", str(tmp_path / "o.txt"),
                "--passphrase-env", "BAD"]) == 2
    assert not (tmp_path / "o.txt").exists()
