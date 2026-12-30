# Config Secrets

Netlapse can store device configs with their secrets removed and still
restore them byte for byte. Each secret in a config is replaced by a token,
and the secrets themselves are sealed to a restore key whose private half
you keep offline. A stored config is safe to read, diff, search and back up;
getting the secrets back needs the private key and its passphrase.

A backup that cannot be restored is not a backup, so nothing here throws a
secret away: every token has its value sealed beside it, and every write is
checked to restore before it is kept.

## What a scrubbed config looks like

```
set system root-authentication encrypted-password "<<nl:s:1dba77a4cd009f06>>"
set snmp community <<nl:s:1cccaa2e7771f0db>> authorization read-only
snmp-server host 10.1.1.33 vrf mgmt version 2c <<nl:s:1cccaa2e7771f0db>>
username admin privilege 15 role network-admin secret sha512 <<nl:s:b711383093d8ccc7>>
```

Only the secret is replaced; the rest of the line stays readable, diffable
and searchable. Tokens are a keyed hash of the value they replace:

- the same secret gives the same token in every version, so an unchanged
  config does not show as changed;
- a rotated secret gives a new token, so the diff shows the one line that
  changed, never the value;
- the same secret on several devices gives the same token. Searching a token
  in Config Search lists every device that uses that secret (a reused root
  password, the one switch whose SNMP community differs) without showing it.
  Anyone who can read stored configs can therefore tell which devices share a
  secret, but not what it is.

## Modes

```yaml
secrets:
  mode: precise          # off (default) | precise | aggressive
  platforms:             # optional per-platform override (DCIM platform slug)
    cisco_nxos: aggressive
  public_key: ~/.netlapse/restore/restore_public.pem
  token_key: ~/.netlapse/secrets_token.key
```

| Mode | What is replaced |
|---|---|
| `off` | nothing; configs are stored as collected |
| `precise` | the secret value matched by a rule; the rest of the line is kept |
| `aggressive` | every line that looks sensitive, whole (`<<nl:l:…>>`, indentation kept); precise rules still run on the other lines |

### Platforms

| Platform | Rules | Checked against |
|---|---|---|
| Junos, Arista EOS | `junos`, `ios_like` | configs from real networks |
| Cisco IOS, IOS-XE, NX-OS | `ios_like` | synthetic configs |
| Aruba AOS-CX | `aoscx` | sample captures from real switches in Oxidized's test data |
| ArubaOS-Switch (ProCurve) | `procurve` | the same, with `include-credentials` and `encrypt-credentials` |
| HPE Comware 5 and 7 | `comware` | command references only; no real config yet |
| anything else | `ios_like` | nothing: treat it as not covered |

Whatever the platform, run the survey below on your own configs before
relying on this. On Comware and any platform not listed, use `aggressive` as
well and read through a few scrubbed configs: a line no pattern recognizes is
neither scrubbed nor reported.

Rules live in `netlapse/definitions/secrets.yaml`, one regex per rule, by
family. For Junos and the IOS-like platforms, precise mode
covers Junos `$N$` secrets and hashes, set-form SNMP communities and URL
credentials; on the IOS-like side typed and plain secrets/passwords, SNMP
communities and v3 auth/priv keys, TACACS/RADIUS keys, key-strings,
OSPF/IS-IS/NTP keys, IKE and keyring pre-shared keys, VRRP/HSRP, PPP,
`server-key`, `wpa-psk` and EOS transceiver license keys. On the HPE platforms
it covers local user passwords, SNMP communities and v3 keys, RADIUS and
TACACS+ keys, and OSPF, BGP, NTP and key-chain keys, plus 802.1X supplicant
and MACsec keys and the credentials pre-shared key on ArubaOS-Switch. Coverage was
cross-checked against Oxidized's model secret patterns (Apache-2.0); unlike
Oxidized, nothing is discarded.

`sensitive` and `not_secret` in the same file, with per-platform additions
in `family_sensitive` and `family_not_secret`, drive aggressive mode and the
leak check: a line that looks sensitive and was left without a token in
precise mode is reported, by line number and only up to its sensitive
keyword. Junos BGP community references (`from community`, `route …
community 6169:…`) and `set security authentication-key-chains` metadata are
not secrets and are excluded.

## Setting it up

1. **Survey first.** Read-only; prints nothing past a line's sensitive
   keyword.

   ```
   python -m netlapse.redact.survey --data ~/.netlapse/data --db ~/.netlapse/netlapse.db --summary
   ```

   Aim for `leaks 0` and an empty "aggr lines by kind" list. A leak is a
   missing rule; an aggr-only line is a missing rule or a `not_secret` entry.

2. **Create the restore key.** Prompts twice for a passphrase (12 characters
   minimum).

   ```
   python -m netlapse.redact.cli init
   ```

   This writes `~/.netlapse/restore/restore_public.pem` and the
   passphrase-encrypted `restore_private.pem`, and prints the key id. Copy
   `restore_private.pem` to at least two places off this host now, keep the
   passphrase in a password manager, and prove the offline copy works (step
   6). The daemon only ever needs the public key; the private key on this
   host can be removed once copies exist.

3. **Turn it on.** Add the `secrets:` block to `config.yaml` and restart.
   The startup log shows `Config secrets: mode=precise, sealed to …`.

4. **Migrate what is already stored.** Collection only scrubs what it
   writes; history already on disk stays in clear until migrated, and on a
   stable network it never ages out. Dry run first:

   ```
   python -m netlapse.redact.cli migrate
   ```

   Then, with netlapse stopped:

   ```
   python -m netlapse.redact.cli migrate --apply
   ```

   `--apply` asks for the restore passphrase. Each version is scrubbed,
   sealed, opened again with the private key and restored, and only rewritten
   if that matches the original byte for byte. File times are kept (history
   names and the change feed depend on them), tokens use the live token key
   (the next collection of an unchanged config is not a new version), and a
   second run is a no-op. It refuses while netlapse is running and on the git
   backend.

5. **Back up.** `python -m netlapse backup --data configs` (see
   [README_Backup.md](README_Backup.md)). Older backups and any copies of
   the data directory still hold every secret in clear: keep them offline or
   delete them.

6. **Restore one version** from the offline key copy to prove the chain:

   ```
   python -m netlapse.redact.cli restore-stored --site iad2 --device agg469.iad2 --key /Volumes/offline/netlapse-restore.pem --out /tmp/agg469.cfg
   ```

## How it is stored

Beside each scrubbed `config.txt` is `config.sealed`: the token map sealed to
the restore public key (X25519, HKDF-SHA256, AES-256-GCM). It is versioned
with its config: on the file backend it rotates into `_history/` under the
same timestamp, on the git backend it is committed with it. A `.sealed` file
is bound to its snapshot (site, device, capture type and the SHA-256 of the
original text are authenticated with it), so one moved onto another version
fails to open rather than restoring the wrong secrets.

Pruning keeps exactly the retention it had before scrubbing and never removes
a `.sealed` without its config. A config with no secrets has no `.sealed`.

Every storage write passes through one wrapper (scheduled jobs, Collect Now,
`netlapse collect`), and only `config` captures are scrubbed.

**Fails closed.** When scrubbing is on and a config cannot be sealed (public
key missing, a config already containing token-shaped text), that config is
not stored and an error is logged (`secrets: NOT storing …`); the device's
other captures are stored. A missed config version is visible and
recoverable; a secret written in clear is neither. Collect Now does not yet
show a refused config; check the log.

**The token key** (`secrets_token.key`, mode 600, created on first use) only
keeps tokens stable. Losing it changes every token once; restores never need
it. Anyone holding it can test a guessed secret against a token, so treat it
like the vault.

## Restoring

```
python -m netlapse.redact.cli restore-stored --site SITE --device DEVICE --out FILE
python -m netlapse.redact.cli restore-stored --site SITE --device DEVICE --version 20261101T000000Z --out FILE
```

`--version` is a `_history` timestamp on the file backend or a commit on the
git backend; without it the current version is restored. The output is
written mode 600 and checked against the hash recorded at capture. A version
stored before scrubbing was turned on is written as is.

## Key management

| Command | Does |
|---|---|
| `python -m netlapse.redact.cli init` | create the keypair (never overwrites one) |
| `python -m netlapse.redact.cli info` | show the key id and whether the private key is on this host |
| `python -m netlapse.redact.cli passwd` | change the passphrase; existing `.sealed` files stay openable |

The private key is a standard passphrase-encrypted PKCS#8 PEM; `openssl pkey
-in restore_private.pem` opens it, so recovery does not depend on netlapse.

Losing the private key or its passphrase loses every sealed secret for good.
That is the trade this feature makes; there is no recovery path around it.

## What changes when it is on

- The first collection after turning it on is a new version for every device
  (plaintext to scrubbed); Changes shows it once.
- LibreNMS (through the Oxidized endpoint) and Config Search see tokens.
  Secret values are no longer searchable; tokens are.
- Backups carry scrubbed configs and the public and token keys, never the
  private key.

## Not covered yet

- AOS-CX, ArubaOS-Switch and Comware configs scrubbed before these platforms
  had their own rules: `migrate` skips a version that is already scrubbed, so
  those versions can still hold secrets in clear. Delete them, or keep that
  data directory as private as an unscrubbed one.
- Migrating a **git** storage backend: its plaintext lives in commit history,
  which `migrate` does not rewrite.
- Collect Now reporting a refused config in the UI.
- Capture types other than `config` (`secrets.capture_types` exists, but only
  `config` has been tested).
