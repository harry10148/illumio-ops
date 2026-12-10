"""The plain-language meaning of the words a report uses that a reader new to Illumio does not know (6.19.0).

Which words a report explains is read from what it rendered, never from which builder made it: a word is explained
when it is on the page, and only then. The closing part's "Terms" section lists every one on the page; the first
page's box lists those of a short list that are on the first page itself. Each word has one meaning, written once
(the i18n keys below), so the box, the section and anything else that explains a word say the same thing.

A word is found by its forms in the report's language. Latin forms match whole words only — never "port" in
"report" — and the longest form wins where two overlap, so "Blocked" inside "Potentially Blocked" is not a second
word. A meaning that uses another listed word brings that word's meaning with it."""
from __future__ import annotations

import html
import re
from collections.abc import Iterable
from dataclasses import dataclass

from illumio_ops.domain.values import Language, ReportType
from illumio_ops.i18n import translate


@dataclass(frozen=True)
class Term:
    id: str
    name: str  # the i18n key of the word as reports write it
    meaning: str  # the i18n key of its one-sentence meaning
    zh: tuple[str, ...]  # its forms in Chinese reports (regular expressions)
    en: tuple[str, ...]  # its forms in English reports
    case: bool = True  # forms match in their case only (the modes: "Full", not "full")


# In the order a reader meets them: the product, the decisions, the modes, policy, the records, the analyses.
TERMS: tuple[Term, ...] = (
    Term("ven", "rpt_gl_ven", "rpt_gl_ven_def", ("VEN",), ("VENs?",)),
    Term("pce", "rpt_gl_pce", "rpt_gl_pce_def", ("PCE",), ("PCEs?",)),
    Term("workload", "rpt_gl_workload", "rpt_gl_workload_def", ("Workloads?",), ("workloads?",), case=False),
    Term("label", "rpt_gl_label", "rpt_gl_label_def", ("Labels?",), ("labels?",), case=False),
    Term("port", "rpt_gl_port", "rpt_gl_port_def", ("ports?",), ("ports?",), case=False),
    Term("potentially_blocked", "rpt_gl_potentially_blocked", "rpt_gl_potentially_blocked_def",
         ("Potentially Blocked",), ("Potentially Blocked",), case=False),
    Term("allowed", "rpt_gl_allowed", "rpt_gl_allowed_def", ("Allowed",), ("Allowed",)),
    Term("blocked", "rpt_gl_blocked", "rpt_gl_blocked_def", ("Blocked",), ("Blocked",)),
    Term("full", "rpt_gl_full", "rpt_gl_full_def", ("Full",), ("Full",)),
    Term("selective", "rpt_gl_selective", "rpt_gl_selective_def", ("Selective",), ("Selective",)),
    Term("idle", "rpt_gl_idle", "rpt_gl_idle_def", ("Idle",), ("Idle",)),
    Term("visibility_only", "rpt_gl_visibility_only", "rpt_gl_visibility_only_def", ("Visibility Only",),
         ("Visibility Only",), case=False),
    Term("deny_rule", "rpt_gl_deny_rule", "rpt_gl_deny_rule_def", ("Deny Rules?", "Override Deny"),
         ("Deny Rules?", "Override Deny"), case=False),
    Term("provision", "rpt_gl_provision", "rpt_gl_provision_def", ("Provision(?:ed|ing|s)?",),
         ("provision(?:ed|ing|s)?",), case=False),
    Term("ruleset", "rpt_gl_ruleset", "rpt_gl_ruleset_def", ("Rulesets?",), ("rulesets?",), case=False),
    Term("ip_list", "rpt_gl_ip_list", "rpt_gl_ip_list_def", ("IP Lists?",), ("IP lists?",), case=False),
    Term("netflow", "rpt_gl_netflow", "rpt_gl_netflow_def", ("NetFlow",), ("NetFlow",), case=False),
    Term("echo", "rpt_gl_echo", "rpt_gl_echo_def", ("回聲",), ("echo(?:es)?",), case=False),
    Term("unmanaged", "rpt_gl_unmanaged", "rpt_gl_unmanaged_def", ("非受管",), ("unmanaged",), case=False),
    Term("baseline", "rpt_gl_baseline", "rpt_gl_baseline_def", ("基準期",), ("baseline(?: period)?",), case=False),
    Term("lateral", "rpt_gl_lateral", "rpt_gl_lateral_def", ("橫向移動",), ("lateral movement",), case=False),
    Term("pivot_host", "rpt_gl_pivot_host", "rpt_gl_pivot_host_def", ("樞紐主機",), ("pivot hosts?",), case=False),
    Term("blast_radius", "rpt_gl_blast_radius", "rpt_gl_blast_radius_def", ("擴散半徑",), ("blast radius",),
         case=False),
    Term("account_fanout", "rpt_gl_account_fanout", "rpt_gl_account_fanout_def", ("帳號扇出",),
         ("account fan-?outs?",), case=False),
    Term("pivot_chain", "rpt_gl_pivot_chain", "rpt_gl_pivot_chain_def", ("跳板鏈",), ("pivot chains?",),
         case=False),
    Term("directory_server", "rpt_gl_directory_server", "rpt_gl_directory_server_def", ("目錄伺服器",),
         ("directory servers?",), case=False),
    Term("alert", "rpt_gl_alert", "rpt_gl_alert_def", ("告警",), ("alerts?",), case=False),
    Term("detection", "rpt_gl_detection", "rpt_gl_detection_def", ("偵測",), ("detections?",), case=False),
    Term("finding", "rpt_gl_finding", "rpt_gl_finding_def", ("發現",), ("findings?",), case=False),
)
BY_ID = {t.id: t for t in TERMS}

# The types whose pages explain their words (6.19.0: the four most read first; the rest after the reader test).
GLOSSARY_TYPES = frozenset({ReportType.WEEKLY_OVERVIEW, ReportType.TRAFFIC, ReportType.SECURITY_RISK,
                            ReportType.LATERAL_POSTURE, ReportType.NEW_CONNECTIONS})
# The words the first page's box explains when the first page uses them: those its sentences hang on (the cover
# names the PCE on every report; the 6.19.0 baseline reader test stopped at it and at lateral movement). A word a
# lead number is named by is left to that number's cell, which says what it counts (render_html._first_page).
# Alerts and findings: the weekly overview leads with both, and readers took one for the other (6.19.0 reader test).
FIRST_PAGE = ("ven", "pce", "port", "potentially_blocked", "full", "selective", "deny_rule", "provision", "lateral",
              "pivot_host", "alert", "finding")

_LATIN = re.compile(r"[A-Za-z]")


def _pattern(form: str, case: bool) -> re.Pattern[str]:
    # A Latin form is a whole word: not inside a longer one ("port" in "report"); \b would not do, since Python
    # counts a Chinese character as a word character and "VEN" stands right against them.
    body = f"(?<![A-Za-z0-9_])(?:{form})(?![A-Za-z0-9_])" if _LATIN.search(form) else form
    return re.compile(body, 0 if case else re.IGNORECASE)


_PATTERNS: dict[Language, tuple[tuple[str, re.Pattern[str]], ...]] = {
    lang: tuple((t.id, _pattern(f, t.case)) for t in TERMS for f in (t.zh if lang is Language.ZH_TW else t.en))
    for lang in Language
}


def found(text: str, lang: Language) -> set[str]:
    """The ids of the words in `text`. Where two forms overlap the longer one is the word ("Potentially Blocked",
    not "Blocked"; "Deny Rule", not a lone "Rule")."""
    hits = sorted(((m.end() - m.start(), m.start(), m.end(), tid) for tid, p in _PATTERNS[lang]
                   for m in p.finditer(text)), key=lambda h: (-h[0], h[1]))
    taken = bytearray(len(text))
    out: set[str] = set()
    for _, start, end, tid in hits:
        if any(taken[start:end]):
            continue
        taken[start:end] = b"\x01" * (end - start)
        out.add(tid)
    return out


def meaning(tid: str, lang: Language) -> str:
    return translate(lang, BY_ID[tid].meaning, {})


def name(tid: str, lang: Language) -> str:
    return translate(lang, BY_ID[tid].name, {})


def explained(ids: Iterable[str], lang: Language, *, within: Iterable[str] | None = None) -> list[str]:
    """`ids` and every word their meanings use (from `within` only, when given), in the list's order."""
    allowed = set(BY_ID) if within is None else set(within)
    got = {i for i in ids if i in allowed}
    todo = list(got)
    while todo:
        more = found(meaning(todo.pop(), lang), lang) & allowed
        todo += sorted(more - got)
        got |= more
    return [t.id for t in TERMS if t.id in got]


_DROP = re.compile(r"<(style|script)\b[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")


def page_text(page: str) -> str:
    """The text a reader sees in a piece of rendered HTML (styles and scripts are not text)."""
    return html.unescape(_TAG.sub(" ", _DROP.sub(" ", page)))
