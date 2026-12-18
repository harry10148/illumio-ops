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


NOUNS = {
    "accounts", "addresses", "alerts", "apps", "attempts", "causes", "changes", "channels", "characters",
    "checks", "connections", "days", "destinations", "detections", "events", "flows", "gaps", "groups",
    "hops", "hosts", "hours", "items", "lines", "lists", "machines", "matches", "minutes", "ones", "pairs",
    "parts", "points", "ports", "queries", "records", "reports", "rows", "rules", "rulesets", "schedules",
    "seconds", "sections", "servers", "services", "sources", "stretches", "times", "values", "VENs", "weeks",
    "windows", "workloads",
}

# The syntax alone cannot distinguish a count from a name or a decimal quantity.
EXEMPT = {
    "focus_title_account_new_source": "user names the account that started connections",
    "focus_title_direction_reversal": "target names the host that had started connections",
    "beyond_account_sources": "user names the account that had started connections",
    "detector_partial_users_none_from": "kinds lists host types",
    "detector_partial_process_none_from": "kinds lists host types",
    "detector_partial_processes_none_from": "kinds lists host types",
    "rpt_caveat_gaps_brief": "least is the fixed threshold 0.1 hours",
    "rpt_caveat_gaps": "hours is formatted to one decimal place, including 1.0",
    "rpt_inv_env_mix": "key names a label dimension",
    "rpt_det_set_aside": "version identifies a release",
    "rpt_det_set_aside_detector": "version identifies a release",
    "rpt_lat_reach_earlier": "total is the denominator in 'of the {total} rows'",
}

# Prepositions start a separate phrase, as in "{n} of the records".
BARE_COUNT = re.compile(
    r"(?<!(?i:of) )\{\w+\} "
    r"(?:(?!(?:of|by|from|the)\b)[A-Za-z][A-Za-z→/-]* ){0,2}"
    r"(?:" + "|".join(sorted(NOUNS)) + r")\b"
)


def test_en_counts_take_the_plural_form():
    bad = [key for key, value in EN.items()
           if not key.startswith("evdesc_") and key not in EXEMPT and BARE_COUNT.search(value)]
    assert bad == []


def test_bare_count_detection():
    assert BARE_COUNT.search("Delete {n} reports")
    assert BARE_COUNT.search("{count} hosts do not report")
    assert BARE_COUNT.search("{n_flows} Potentially Blocked flows")
    assert not BARE_COUNT.search("Delete {n} {n|report|reports}")
    assert not BARE_COUNT.search("{covered} of {total} connections")
