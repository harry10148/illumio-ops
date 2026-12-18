"""English counts take their noun's number from {name|one|other} (illumio_ops/i18n/__init__.py and
web/src/i18n/index.ts read the same syntax): "Purge all 1 lines?" read wrong in 6.20.11."""
import json
import re
from pathlib import Path

from illumio_ops.i18n import PLURAL, plural_forms

ROOT = Path(__file__).resolve().parents[2]
EN = json.loads((ROOT / "illumio_ops" / "i18n" / "en.json").read_text())
ZH = json.loads((ROOT / "illumio_ops" / "i18n" / "zh_TW.json").read_text())
PH = re.compile(r"\{(\w+)\}")


def test_plural_forms_pick_by_the_value():
    text = "Purge all {n} {n|line|lines}?"
    assert plural_forms(text, {"n": "1"}).replace("{n}", "1") == "Purge all 1 line?"
    assert plural_forms(text, {"n": "2"}).replace("{n}", "2") == "Purge all 2 lines?"
    assert plural_forms(text, {"n": "0"}) == "Purge all {n} lines?"
    assert plural_forms(text, {}) == "Purge all {n} lines?"  # no value: the plural
    assert plural_forms("{n} {n|host does|hosts do} not report", {"n": "1"}) == "{n} host does not report"


def test_frontend_reads_the_same_syntax():
    ts = (ROOT / "web" / "src" / "i18n" / "index.ts").read_text()
    assert PLURAL.pattern in ts.replace("\\\\", "\\")


def test_plural_names_a_real_placeholder_and_stays_english():
    bad = [k for k, v in EN.items() for m in PLURAL.finditer(v) if m.group(1) not in PH.findall(ZH.get(k, ""))]
    assert bad == [], "a {name|one|other} must name a placeholder the string has in both languages"
    assert [k for k, v in ZH.items() if PLURAL.search(v)] == []
