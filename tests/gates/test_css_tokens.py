"""The web stylesheet takes its spacing, type, radii, weights, motion and lines from tokens.css (2026-12 design-system
review: 31 weights, 5 durations and a dozen spacings and sizes were written as numbers, each a little different).

A hairline (1px) and the drawn 16px checkbox geometry are not tokens; anything else in these properties is."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "web" / "src" / "styles" / "base.css"
TOKENS = ROOT / "web" / "src" / "styles" / "tokens.css"

_PROPS = r"margin[a-z-]*|padding[a-z-]*|gap|row-gap|column-gap|font-size|border-radius|letter-spacing|transition|animation|outline|box-shadow"
_DECL = re.compile(rf"(?<![\w-])({_PROPS}|font-weight)\s*:\s*([^;}}]*)")
_LITERAL = re.compile(r"(?<![\w.-])\d*\.?\d+(?:px|em|rem|s|ms)\b")
_ALLOWED = re.compile(r"(?<![\w.-])1px\b|1lh - 16px")


def _declarations(css: str) -> list[tuple[str, str]]:
    return _DECL.findall(re.sub(r"/\*[\s\S]*?\*/", "", css))


def _hard_coded(css: str) -> list[str]:
    bad = []
    for prop, value in _declarations(css):
        if prop == "font-weight":
            if re.search(r"\d", value):
                bad.append(f"{prop}: {value.strip()}")
        elif _LITERAL.search(_ALLOWED.sub("", value)):
            bad.append(f"{prop}: {value.strip()}")
    return bad


def test_base_css_takes_its_values_from_tokens():
    assert _hard_coded(BASE.read_text(encoding="utf-8")) == []


def test_every_token_base_css_uses_is_declared():
    declared = set(re.findall(r"(--[a-z0-9-]+)\s*:", TOKENS.read_text(encoding="utf-8")))
    declared |= {"--mark", "--ink", "--fill"}  # the tone carrier's, set per data-tone
    base = BASE.read_text(encoding="utf-8")
    declared |= set(re.findall(r"(--[a-z0-9-]+)\s*:", base))
    used = set(re.findall(r"var\((--[a-z0-9-]+)", base))
    assert sorted(used - declared) == []


def test_the_gate_catches_a_number():
    assert _hard_coded(".a { padding: 7px var(--space-4); }") == ["padding: 7px var(--space-4)"]
    assert _hard_coded(".a { font-weight: 600; }") == ["font-weight: 600"]
    assert _hard_coded(".a { transition: opacity .1s; }") == ["transition: opacity .1s"]
    assert _hard_coded(".a { border: 1px solid; margin: 0; font-weight: var(--fw-strong); }") == []
    assert _hard_coded(".a { margin-top: calc((1lh - 16px) / 2); box-shadow: inset 0 0 0 1px var(--x); }") == []
