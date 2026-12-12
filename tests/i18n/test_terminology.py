"""Traditional Chinese terminology (spec §6.2 用語, user 2026-10-29; purpose-led UI spec §5.6, user 2026-11-12): general
prose is Chinese, and what the PCE console shows is written as the console shows it — it has no Chinese UI, so a
customer reading "可能被擋" cannot find it there. An enforcement mode name (a table cell, filter option, state, column,
number's name, chapter or table title) is just the console's mode name in both languages. A sentence that explains what
a mode does stays explanatory; inside it the console's mode name stands alone. Policy decision names still use plain
words with the console's word in brackets, except Potentially Blocked, which has one name everywhere (user 2026-11-14).
Each pattern is a spelling that must not appear in zh_TW, in a name or in a sentence; the comment names the one to use."""
import json
import re
from pathlib import Path

import pytest

ZH = json.loads((Path(__file__).resolve().parents[2] / "illumio_ops" / "i18n" / "zh_TW.json").read_text())

BANNED = {
    # policy decisions: the console's own words
    r"可能被擋|potentially[_ ]blocked|Potentially blocked": "Potentially Blocked（名稱與句子裡都一樣）",
    r"開始擋之後會被擋|切到 Full 後會被擋": "Potentially Blocked（名稱不加白話；解釋它的句子要寫 Full：「目的端切到 Full 之後就會被擋下」）",
    r"\bblocked\b|\bBlock\b": "Blocked（判定）或「擋下」（動作）",
    r"\ballowed\b|\bAllow\b|\ballow\b": "Allowed（判定）或「規則允許」",
    r"^允許$|^被擋$|^被擋（|允許$(?<=Deny Rule 允許)":
        "判定值當名稱時寫白話加括號原文（「有規則允許（Allowed）」「已被擋下（Blocked）」，term_decision_*）；句子裡寫 Allowed／Blocked",
    # enforcement modes and states
    r"\bfull\b|\bselective\b|\bidle\b|visibility[_ ]only|完全強制|選擇性強制|僅可見|僅可視|閒置|test 模式|測試模式": "Full／Selective／Idle／Visibility Only",
    r"\benforce[ds]?\b|\benforcement\b|\bEnforcement\b": "強制",
    # objects and products
    r"\bworkloads?\b|\bWorkloads\b|工作負載": "主機（一般）或 Workload（PCE 物件）",
    r"\blabels?\b|標籤": "Label",
    r"\bagent\b|(?<!Lost )\bAgent\b": "VEN（PCE 的事件名 Lost Agent 除外）",
    r"規則集|\brule-?sets?\b|\bRule[ -]?Sets?\b": "Ruleset",
    r"\b[Dd]eny 規則|\b[Dd]eny rules?\b|拒絕規則|\b[Oo]verride deny\b": "Deny Rule／Override Deny",
    r"\bboundary\b|enforcement boundary": "Deny Rule 或「邊界」",
    r"\b[Ss]ervices?\b": "服務",
    r"\b[Pp]olicy\b": "政策",
    r"\b[Uu]nmanaged\b|\b[Mm]anaged\b": "非受管／受管",
    r"\bManage\b": "管理",
    r"草稿|已佈署|佈署": "Draft／Active／Provision",
    r"可見度": "Visibility",
    r"連接埠|(?<!主)埠": "port",
    # a sentence states what was observed or a fixed rule, never a guess at the cause (user 2026-11-03)
    r"多半|可能代表|攻擊者已|人或腳本": "只寫觀察到的事實或固定規則，不寫推論",
}


# Taiwan usage, not the mainland's (user 2026-12-12: 用詞都要是台灣用詞用語). Each pattern is the mainland word; the comment
# names the Taiwan one. Words both sides use (設備, 多播, 告警, 公網, 日誌, 算法 as a way of counting) are not here.
MAINLAND = {
    r"在線(?!上)": "線上",
    r"客戶端": "用戶端",
    r"服務端": "目的端（流量的那一端）或伺服器端",
    r"安裝包": "安裝套件",
    r"時間戳(?!記)": "時間戳記",
    r"拉取|拉資料": "查詢、讀取",
    r"去重": "排除重複",
    r"批量": "批次",
    r"回退": "退回",
    r"入站|出站": "連入／連出",
    r"聚合": "彙總",
    r"下發": "送到",
    r"按需": "依需要",
    r"前綴": "前置、安裝目錄",
    r"安全策略|安全原則|安全性政策": "安全政策",
    r"本地": "本機",
    r"非活動": "非作用中",
    r"未受管": "非受管",
    r"審批": "核准",
    r"帶過(?![來去])": "遷移（「帶過」在台灣讀作略過；「帶過來」不算）",
}
ROOT = Path(__file__).resolve().parents[2]
ZH_DOCS = [ROOT / "README_zh.md", ROOT / "docs" / "INDEX.md", *sorted((ROOT / "docs" / "guide").glob("*.md")),
           ROOT / "docs" / "reference" / "v6-rest-api.md", ROOT / "scripts" / "gen_api_reference.py"]


@pytest.mark.parametrize("pattern", list(MAINLAND))
def test_zh_is_taiwan_usage(pattern):
    hits = sorted(k for k, v in ZH.items() if re.search(pattern, _words(v)))
    hits += [f"{d.relative_to(ROOT)}:{n}" for d in ZH_DOCS
             for n, line in enumerate(d.read_text(encoding="utf-8").splitlines(), 1) if re.search(pattern, line)]
    assert hits == [], f"use {MAINLAND[pattern]!r}: {hits}"


def test_taiwan_gate_catches_a_mainland_word():
    assert re.search(r"在線(?!上)", "{n} 台 VEN 在線") and not re.search(r"在線(?!上)", "這些主機在線上")
    assert re.search(r"時間戳(?!記)", "帶時間戳監看") and not re.search(r"時間戳(?!記)", "帶時間戳記監看")


_PAGE = re.compile(r"系統 › (.+?)(?=」|）| →|，|。|$)|「([^」›]+)」頁")


def _pages_named(text: str) -> set[str]:
    return {a or b for a, b in _PAGE.findall(text)}


def test_a_page_named_in_a_sentence_is_a_page_in_the_menu():
    """A sentence that sends the reader to a page names it as the menu does (「資料收集」頁 sent readers to a page the menu
    calls 模式與資料來源, user 2026-12-12)."""
    menu = {v for k, v in ZH.items() if k.startswith("nav_") and "{" not in v}
    named = sorted((k, name) for k, v in ZH.items() if not k.startswith("nav_") for name in _pages_named(v) if name not in menu)
    assert named == []
    assert _pages_named("請到「資料收集」頁切換") == {"資料收集"}
    assert _pages_named("（系統 › 模式與資料來源 → 保留）") == {"模式與資料來源"}


def _words(text: str) -> str:
    return re.sub(r"\{\w+\}", " ", text)  # placeholders ({service}, {full}) are names, not words


@pytest.mark.parametrize("pattern", list(BANNED))
def test_zh_terminology(pattern):
    hits = sorted(k for k, v in ZH.items() if re.search(pattern, _words(v)))
    assert hits == [], f"use {BANNED[pattern]!r}: {hits}"


def test_gate_catches_an_old_spelling():
    """The gate itself: a value written the old way is caught, a placeholder is not."""
    assert re.search(r"可能被擋|potentially[_ ]blocked", _words("{pb} 筆流量可能被擋"))
    assert not re.search(r"\b[Ss]ervices?\b", _words("新的 {service} 連線"))


def test_a_decision_name_is_plain_words_then_the_pce_word():
    """Where a decision is a name, the reader who does not know Illumio gets it in plain words and the one checking
    against the PCE console gets the console's word in brackets; Potentially Blocked is the console's word alone."""
    assert {k: ZH[k] for k in ZH if k.startswith("term_decision_")} == {
        "term_decision_allowed": "有規則允許（Allowed）",
        "term_decision_potentially_blocked": "Potentially Blocked",
        "term_decision_blocked": "已被擋下（Blocked）"}


EN = json.loads((Path(__file__).resolve().parents[2] / "illumio_ops" / "i18n" / "en.json").read_text())

zh_explicit = {
    "term_mode_idle": "Idle",
    "term_mode_visibility_only": "Visibility Only",
    "term_mode_selective": "Selective",
    "term_mode_full": "Full",
}


def test_mode_names_are_explicitly_the_same_in_both_languages():
    assert {key: ZH[key] for key in zh_explicit} == zh_explicit
    assert {key: EN[key] for key in zh_explicit} == zh_explicit


def test_potentially_blocked_is_written_one_way_in_both_languages():
    """One name (user 2026-11-14): never in another case, never with a gloss in brackets after it, and the keys that
    are its name say nothing else."""
    other_case = re.compile(r"potentially[_ ]blocked", re.IGNORECASE)
    for lang in (ZH, EN):
        assert sorted(k for k, v in lang.items() if any(m != "Potentially Blocked" for m in other_case.findall(_words(v)))) == []
        assert sorted(k for k, v in lang.items() if re.search(r"Potentially Blocked ?[（(](?!Deny Rule|Override Deny)", v)) == []
        assert sorted(k for k, v in lang.items() if re.search(r"[（(]Potentially Blocked[）)]", v)) == []
        assert {lang[k] for k in ("term_decision_potentially_blocked", "decision_potentially_blocked", "rpt_sec_sec_pb")} == {"Potentially Blocked"}
    assert not [k for k, v in EN.items() if re.search(r"blocked once enforcement starts\)|enforcement would block:", v)]


def test_what_blocks_a_potentially_blocked_connection_is_full_not_enforcement_in_general():
    """A Potentially Blocked connection is blocked once its destination is in Full; a host in Selective blocks only
    what a Deny Rule names (user 2026-11-14). So no sentence that explains Potentially Blocked, or says what "all
    enforced" would leave, speaks of enforcement in general — it says Full."""
    vague_zh = re.compile(r"強制後|切強制|開始擋之後|開始強制|還沒強制|尚未強制|已強制|切換強制|Selective 或 Full，讓預設拒絕")
    vague_en = re.compile(r"once enforc|enforcement starts|enforcement would|not enforced|enforced mode|test mode|"
                          r"after enforcement|once all enforced|Enforced counts", re.IGNORECASE)
    assert sorted(k for k, v in ZH.items() if vague_zh.search(v)) == []
    assert sorted(k for k, v in EN.items() if vague_en.search(v)) == []
    for lang in (ZH, EN):
        assert "Full" in lang["rpt_sec_coverage_intro"] and "Full" in lang["rpt_act_enforce"]
        assert "Selective" in lang["rpt_act_enforce"] and "Selective" in lang["rpt_sec_measures_enforcement"]
