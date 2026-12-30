"""
Config secret scrub / restore.

scrub() replaces secrets in a config with tokens and returns the token map;
restore() puts them back. The invariant everything else relies on:

    restore(scrub(text).text, scrub(text).secrets) == text      (byte for byte)

scrub() checks it before returning and raises if it does not hold, so a
config is never stored in a form that cannot be restored.

Tokens are keyed HMACs of what they replace: the same secret gives the same
token in every snapshot (no diff), a rotated secret gives a new one (the
diff shows which line changed, not the value).

    <<nl:s:0123456789abcdef>>   one secret value, rest of the line kept
    <<nl:l:0123456789abcdef>>   a whole line (aggressive mode)

Pure functions: no storage, no vault. The token map is what the caller
seals into the restore vault.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

MODES = ("off", "precise", "aggressive")
TOKEN_RE = re.compile(r"<<nl:[sl]:[0-9a-f]{16}>>")
DEFAULT_RULES_PATH = Path(__file__).resolve().parent.parent / "definitions" / "secrets.yaml"


class ScrubError(Exception):
    """The config could not be scrubbed into a restorable form."""


@dataclass(frozen=True)
class Rule:
    name: str
    regex: re.Pattern


@dataclass
class Rules:
    families: Dict[str, List[Rule]]
    platforms: Dict[str, str]
    default_family: str
    sensitive: re.Pattern
    not_secret: List[re.Pattern]
    # Extra patterns for one family only, on top of the shared two.
    family_sensitive: Dict[str, re.Pattern] = field(default_factory=dict)
    family_not_secret: Dict[str, List[re.Pattern]] = field(default_factory=dict)

    def for_platform(self, platform: Optional[str]) -> Tuple[str, List[Rule]]:
        fam = self.platforms.get(platform or "", self.default_family)
        return fam, self.families.get(fam, [])

    def sensitive_match(self, line: str, family: Optional[str] = None) -> Optional[re.Match]:
        """The first sensitive word on the line, by the shared or the family's pattern."""
        extra = self.family_sensitive.get(family or "")
        hits = [m for m in (self.sensitive.search(line), extra.search(line) if extra else None) if m]
        return min(hits, key=lambda m: m.end()) if hits else None

    def is_sensitive(self, line: str, family: Optional[str] = None) -> bool:
        if self.sensitive_match(line, family) is None:
            return False
        skip = self.not_secret + self.family_not_secret.get(family or "", [])
        return not any(p.search(line) for p in skip)


@dataclass
class Leak:
    """A line that looks sensitive but was left without a token (precise mode)."""
    line_no: int        # 1-based
    head: str           # first words of the line, never the secret part


@dataclass
class ScrubResult:
    text: str
    secrets: Dict[str, str]          # token -> original value or line
    mode: str
    family: str
    raw_sha256: str                  # of the original, to verify a restore
    value_tokens: int = 0
    line_tokens: int = 0
    rule_hits: Dict[str, int] = field(default_factory=dict)
    leaks: List[Leak] = field(default_factory=list)


def load_rules(path: Optional[Path] = None) -> Rules:
    data = yaml.safe_load(Path(path or DEFAULT_RULES_PATH).read_text())
    families: Dict[str, List[Rule]] = {}
    for fam, items in (data.get("families") or {}).items():
        rules = []
        for item in items or []:
            rx = re.compile(item["regex"])
            if "secret" not in rx.groupindex:
                raise ValueError(f"secrets rule {item['name']!r} has no (?P<secret>...) group")
            rules.append(Rule(item["name"], rx))
        families[fam] = rules
    return Rules(
        families=families,
        platforms=dict(data.get("platforms") or {}),
        default_family=data.get("default_family", "ios_like"),
        sensitive=re.compile(data["sensitive"]),
        not_secret=[re.compile(p) for p in data.get("not_secret") or []],
        family_sensitive={f: re.compile(p) for f, p in (data.get("family_sensitive") or {}).items()},
        family_not_secret={f: [re.compile(p) for p in ps or []]
                           for f, ps in (data.get("family_not_secret") or {}).items()},
    )


def _token(key: bytes, kind: str, value: str) -> str:
    digest = hmac.new(key, f"{kind}:{value}".encode("utf-8", "surrogateescape"), hashlib.sha256).hexdigest()
    return f"<<nl:{kind}:{digest[:16]}>>"


def _split_ending(line: str) -> Tuple[str, str]:
    body = line.rstrip("\r\n")
    return body, line[len(body):]


def head_of(body: str, rules: "Rules", max_words: int = 8, family: Optional[str] = None) -> str:
    """The line up to and including its first sensitive word: enough to see
    what kind of line it is, never what follows the keyword (the secret)."""
    m = rules.sensitive_match(body, family)
    cut = body[: m.end()] if m else body
    words = cut.split()
    if not m:
        words = words[:3]
    return " ".join(words[:max_words]) + " …"


def _value_spans(body: str, rules: List[Rule]) -> List[Tuple[int, int, str]]:
    """Non-overlapping (start, end, rule) spans, earlier rules win."""
    spans: List[Tuple[int, int, str]] = []
    for rule in rules:
        for m in rule.regex.finditer(body):
            s, e = m.span("secret")
            if s == e or s < 0:
                continue
            if any(s < pe and ps < e for ps, pe, _ in spans):
                continue
            spans.append((s, e, rule.name))
    return sorted(spans)


def scrub(text: str, platform: Optional[str], mode: str, key: bytes,
          rules: Optional[Rules] = None) -> ScrubResult:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
    rules = rules or load_rules()
    family, fam_rules = rules.for_platform(platform)
    raw_sha = hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()
    result = ScrubResult(text=text, secrets={}, mode=mode, family=family, raw_sha256=raw_sha)
    if mode == "off":
        return result
    if TOKEN_RE.search(text):
        # Something that already looks like a token could not be told apart
        # from a real one on restore.
        raise ScrubError("config already contains text in netlapse token form")

    out: List[str] = []
    for n, line in enumerate(text.splitlines(keepends=True), 1):
        body, ending = _split_ending(line)
        if mode == "aggressive" and rules.is_sensitive(body, family):
            indent = body[: len(body) - len(body.lstrip())]
            content = body[len(indent):]
            tok = _token(key, "l", content)
            result.secrets[tok] = content
            result.line_tokens += 1
            out.append(indent + tok + ending)
            continue
        spans = _value_spans(body, fam_rules)
        if spans:
            new = body
            for s, e, name in reversed(spans):
                value = body[s:e]
                tok = _token(key, "s", value)
                result.secrets[tok] = value
                result.value_tokens += 1
                result.rule_hits[name] = result.rule_hits.get(name, 0) + 1
                new = new[:s] + tok + new[e:]
            out.append(new + ending)
            continue
        if mode == "precise" and rules.is_sensitive(body, family):
            result.leaks.append(Leak(n, head_of(body, rules, family=family)))
        out.append(line)

    result.text = "".join(out)
    if restore(result.text, result.secrets) != text:
        raise ScrubError("scrubbed config does not restore to the original")
    return result


def restore(text: str, secrets: Dict[str, str]) -> str:
    """Put secrets back. Raises if a token in the text has no entry: a
    partial restore would look complete and be wrong."""
    def put(m: re.Match) -> str:
        tok = m.group(0)
        if tok not in secrets:
            raise KeyError(f"no secret for {tok}")
        return secrets[tok]
    return TOKEN_RE.sub(put, text)
