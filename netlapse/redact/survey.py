"""
Read-only survey: what would secret scrubbing do to the configs already stored?

    python -m netlapse.redact.survey --data ~/.netlapse/data --db ~/.netlapse/netlapse.db

Walks {data}/{site}/{device}/config.txt (and _history/config.*.txt with
--history), runs precise and aggressive scrub on each, and reports per device:
values tokenized, lines aggressive mode takes whole, leaks (sensitive-looking
lines precise mode left alone), and whether each restores byte for byte.

Writes nothing. Never prints a secret: leak and aggressive-only lines are
shown as their first words. --show-lines prints them whole (your terminal,
your call). Platform comes from the DCIM db when --db is given, otherwise it
is guessed from the config text.
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, Iterator, Optional, Tuple

from netlapse.redact.engine import ScrubError, load_rules, restore, scrub


def _guess_platform(text: str) -> str:
    head = text[:4000]
    if "\nset " in head or head.startswith("set ") or "## Last commit" in head or "version " in head and "{" in head:
        return "juniper_junos"
    return "arista_eos"


def _platforms_from_db(db_path: Path) -> Dict[Tuple[str, str], str]:
    from netlapse.dcim.db_schema import NetlapseDB
    db = NetlapseDB(db_path)
    return {(d["site_slug"], d["name"]): d.get("platform_slug") or "" for d in db.list_devices(status=None)}


def _configs(data: Path, history: bool) -> Iterator[Tuple[str, str, Path]]:
    for site in sorted(p for p in data.iterdir() if p.is_dir() and not p.name.startswith(".")):
        for dev in sorted(p for p in site.iterdir() if p.is_dir()):
            cur = dev / "config.txt"
            if cur.exists():
                yield site.name, dev.name, cur
            if history and (dev / "_history").is_dir():
                for h in sorted((dev / "_history").glob("config.*.txt")):
                    yield site.name, dev.name, h


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description="Survey stored configs for secret scrubbing (read-only)")
    ap.add_argument("--data", default="~/.netlapse/data", help="storage path (config storage.path)")
    ap.add_argument("--db", help="netlapse.db, for each device's platform")
    ap.add_argument("--rules", help="secrets.yaml to use instead of the shipped one")
    ap.add_argument("--history", action="store_true", help="include _history versions")
    ap.add_argument("--show-lines", action="store_true", help="print flagged lines whole (may print secrets)")
    args = ap.parse_args(argv)

    data = Path(args.data).expanduser()
    if not data.is_dir():
        print(f"no storage at {data}", file=sys.stderr)
        return 1
    rules = load_rules(Path(args.rules).expanduser() if args.rules else None)
    plats = _platforms_from_db(Path(args.db).expanduser()) if args.db else {}
    key = os.urandom(32)   # tokens are throwaway here

    totals: Counter = Counter()
    rule_hits: Counter = Counter()
    failures = []
    print(f"{'device':40} {'family':9} {'values':>6} {'aggr':>5} {'leaks':>5}  restore")
    for site, dev, path in _configs(data, args.history):
        text = path.read_text(encoding="utf-8", errors="surrogateescape")
        platform = plats.get((site, dev)) or _guess_platform(text)
        name = f"{site}/{dev}" + ("" if path.name == "config.txt" else f" [{path.name.split('.')[1]}]")
        try:
            p = scrub(text, platform, "precise", key, rules)
            a = scrub(text, platform, "aggressive", key, rules)
            ok = restore(p.text, p.secrets) == text and restore(a.text, a.secrets) == text
        except (ScrubError, KeyError) as e:
            failures.append((name, str(e)))
            print(f"{name:40} {'':9} {'':>6} {'':>5} {'':>5}  FAILED: {e}")
            continue
        totals.update(configs=1, values=p.value_tokens, aggr=a.line_tokens, leaks=len(p.leaks))
        rule_hits.update(p.rule_hits)
        print(f"{name:40} {p.family:9} {p.value_tokens:>6} {a.line_tokens:>5} {len(p.leaks):>5}  {'ok' if ok else 'MISMATCH'}")
        if not ok:
            failures.append((name, "restore mismatch"))

        # Lines aggressive takes whole that precise left untouched, minus the
        # ones already reported as leaks: the candidates for new rules or for
        # not_secret.
        lines = text.splitlines()
        p_lines, a_lines = p.text.splitlines(), a.text.splitlines()
        leak_nos = {l.line_no for l in p.leaks}
        for l in p.leaks:
            shown = lines[l.line_no - 1].strip() if args.show_lines else l.head + " …"
            print(f"    leak  {l.line_no:>5}: {shown}")
        for n, (orig, pl, al) in enumerate(zip(lines, p_lines, a_lines), 1):
            if n in leak_nos or "<<nl:l:" not in al or pl != orig:
                continue
            words = orig.split()
            shown = orig.strip() if args.show_lines else " ".join(words[:3]) + " …"
            print(f"    aggr  {n:>5}: {shown}")

    print()
    print(f"configs {totals['configs']}  values tokenized {totals['values']}  "
          f"aggressive lines {totals['aggr']}  leaks {totals['leaks']}  failures {len(failures)}")
    if rule_hits:
        print("rule hits: " + ", ".join(f"{k} {v}" for k, v in rule_hits.most_common()))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
