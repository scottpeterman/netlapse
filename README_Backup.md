# Backup and Restore

A netlapse backup is a `.tar.gz` archive of the install: netlapse's own
settings, and the collected data you choose. What an archive contains is in
its name, in the backup list, and in its `manifest.json`.

## What is in an archive

**Settings, always:**

| File | What it is |
|---|---|
| `config.yaml` | netlapse's configuration (not a device config) |
| `captures.yaml`, `jobs.yaml`, `roles.yaml`, `volatility.yaml`, `forwarding.yaml` | definitions |
| `netlapse.db` | devices, jobs, job history, users and sessions |
| `vault.db` | SSH and SNMP credentials, still encrypted under the vault password |
| `tfsm_templates.db` | TextFSM templates, including Template Lab edits |
| `restore_public.pem`, `secrets_token.key` | config-secrets keys, when scrubbing is used ([README_Secrets.md](README_Secrets.md)) |

**Collected data, by scope:**

| Scope | UI label | Contains | Restoring it |
|---|---|---|---|
| `configs` | Settings + device configs & history | every device config version, current and `_history`, with its `.sealed` secrets; no other capture | replaces config files only; every other capture is left as it is |
| `all` | Settings + every capture & history (large) | the whole data directory, or the git repository | replaces the data directory; the current one is kept beside it |
| `current` | Settings + every capture, no history | current file of every capture, no `_history` | replaces the data directory; the current one is kept beside it |
| `none` | Settings only — NO device configs | no collected data | leaves the data directory as it is |

`configs` is the default in the UI and the one to schedule: it is what an
Oxidized replacement has to keep, and it stays small because route tables,
ARP and MAC tables are left out. The file name ends in the scope:
`netlapse-20261204T223847Z-scrubbed-baseline-configs.tar.gz`.

`configs` and `current` are file-backend only; with the git backend, use
`all` (the history is inside `.git`) or `none`.

**Never in an archive:** the restore private key. When configs are scrubbed,
their secrets come back only with that key and its passphrase, kept offline.

## Taking a backup

UI: Settings → **Backup & Restore**, pick the scope, **Back up now**. A
settings-only backup asks for confirmation, since it holds no device configs.

CLI:

```
python -m netlapse backup --data configs --label nightly
python -m netlapse backup list
```

The CLI default is `--data none`; it says so in its output (`data: NONE —
this archive has no device configs`). With scrubbing on it also prints the
restore key id the archived configs need.

Backups are safe while the daemon runs: SQLite files are copied with the
online backup API. Archives go to `~/.netlapse/backups` (`backup.dir` in
`config.yaml`). They contain the encrypted vault and user password hashes,
and, unless configs are scrubbed, every device secret in clear; store them
accordingly.

## Restoring

Restores are two-phase because the databases cannot be swapped under a
running daemon.

1. **Stage.** UI: **Restore…** on a backup, type `RESTORE`. CLI:
   `python -m netlapse restore ARCHIVE`. The archive is checked (member
   paths, SHA-256 of every state file, SQLite integrity, data file count)
   and extracted to `.restore-staging`.
2. **Apply.** On the next daemon start, or immediately from the CLI when no
   daemon is running. A pre-restore backup of the current settings is taken
   first; for a `configs` restore it also carries the configs being replaced,
   so the restore can be undone. Files are swapped and rolled back if any
   step fails.

A staged restore shows what it will do in the banner, before you restart:

- whether device configs are in the archive, and what is replaced;
- the archived `config.yaml` turning config-secret scrubbing off (new
  collections would store secrets in clear) or on;
- how many archived config versions are sealed, and which restore key they
  need;
- the restore public key being replaced.

**Cancel restore** discards a staged restore. Restarting is what applies it.

A restore reproduces the archived settings exactly: definition files that
exist now but are not in the archive are removed. A `forwarding.yaml` is kept
when the archive is from a version that didn't back it up. An archive without the
config-secrets keys (older, or from before scrubbing) leaves the current keys
in place.

After applying, the banner names the pre-restore backup to undo with, and,
for `all`/`current`, where the previous data directory was kept
(`data.pre-restore-<timestamp>`; delete it when satisfied).
