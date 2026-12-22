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
EN = json.loads((Path(__file__).resolve().parents[2] / "illumio_ops" / "i18n" / "en.json").read_text())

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


# One name per thing (user 2026-12-12, 「有看到就修要有統一性」): the names that lost, and the one each thing is called.
ONE_NAME = {
    r"基本模式|進階模式": "輕量模式；需要保留流量的功能寫「告警或完整模式」",
    r"需要告警模式|改為告警模式|改用告警|切換到告警": "需要／改為告警或完整模式（完整模式也可以）",
    r"裝置": "設備",
    r"(?<![{\w])process(?:es)?(?![}\w])": "程式",
    r"API 金鑰|寫入用 API key|金鑰的角色": "API key／寫入用 key",
    r"事件型告警|流量型告警": "事件告警／流量告警",
    r"排行": "排名",
    r"首見|第一次出現": "首次出現",
    r"最後見": "最後出現",
    r"IP list": "IP List",
    r"[Aa]udit 事件": "稽核事件",
    r"信件|電子郵件|[Ee]mail(?! 地址)": "郵件",
    r"\bGUI\b": "網頁介面",
    r"(?<![「主])(調查|告警|偵測|報表)頁": "「調查」頁（頁名放在「」裡）",
    r"跨環境管理連線|跨環境的管理 port": "跨環境管理 port 連線",
    r"回報的判定|(?<!PCE )回報狀態": "回報判定（PCE 自己的健康狀態不算）",
    r"PCE 無法回答": "PCE 無法回應",
    r"完整或告警|(告警|完整)收集模式": "告警或完整模式",
    r"寄信|一封[^。，；]*的信(?![任賴心號用息度箱])": "寄送（動作）／郵件（東西）",
    r"「[^」]+」(報表|一節|一章|這節|表(?![格頭示達]))": "報表、章節與表的名稱放在〈〉裡；「」留給按鈕、選項、欄位、數字與頁面",
}


@pytest.mark.parametrize("pattern", list(ONE_NAME))
def test_zh_calls_each_thing_by_one_name(pattern):
    hits = sorted(k for k, v in ZH.items() if re.search(pattern, _words(v)))
    hits += [f"{d.relative_to(ROOT)}:{n}" for d in ZH_DOCS
             for n, line in enumerate(d.read_text(encoding="utf-8").splitlines(), 1) if re.search(pattern, line)]
    assert hits == [], f"use {ONE_NAME[pattern]!r}: {hits}"


# The English side has one name per thing too (the 2026-12 UX-copy audit found Ruleset written ten ways). The PCE's own
# event descriptions (evdesc_*) keep the vendor's wording: "login service" and "agent" name PCE parts there.
EN_ONE_NAME = {
    r"\b[Rr]ule[ -][Ss]ets?\b": "ruleset",
    r"\b[Aa]gents?\b(?<!Lost agent)": "VEN",
    r"(?<!remote )\b[Ll]og[ -]?ins?\b(?! service| proxy)": "sign-in",
    r"\bGUI\b|\bweb interface\b": "web UI",
    r"\b[Qq]uarantine label\b": "Quarantine Label",
    r"\b(?:organis|authoris|recognis|analys(?=e\b)|prioritis|summaris|customis)\w*|\bbehaviour\b|\b(?:re)?labelled\b": "US spelling",
}


def _en_hits(pattern: str) -> list[str]:
    return sorted(k for k, v in EN.items() if not k.startswith("evdesc_") and re.search(pattern, v))


@pytest.mark.parametrize("pattern", list(EN_ONE_NAME))
def test_en_calls_each_thing_by_one_name(pattern):
    assert _en_hits(pattern) == [], f"use {EN_ONE_NAME[pattern]!r}"


def test_en_one_name_gate_catches_the_old_names():
    def old(text: str) -> bool:
        return any(re.search(p, text) for p in EN_ONE_NAME)
    assert old("the Rule Set") and old("rule-set") and not old("the ruleset")
    assert old("Agent Suspended") and not old("Lost agent found") and not old("VEN suspended")
    assert old("Login Failures") and not old("the login service") and not old("remote login") and not old("Sign-in failures")
    assert old("No GUI address") and not old("the web UI")
    assert old("organisation") and old("relabelled") and not old("organization")


def test_one_name_gate_catches_the_old_names():
    def old(text: str) -> bool:
        return any(re.search(p, _words(text)) for p in ONE_NAME)
    assert old("不帶 process") and not old("{process} 連線")
    assert old("在調查頁開啟") and not old("在「調查」頁開啟")
    assert old("送給一群裝置") and not old("送給一群設備")
    assert old("需要告警模式") and not old("需要告警或完整模式")
    assert old("需要完整或告警收集模式") and old("寄信需要") and old("收到一封列出新告警的信。") and not old("可信")


# A space between Chinese and an English word or a number, as everywhere else ("API key 新增", "{n} 台"). 6.20.7 left
# "API key新增" when it renamed API 金鑰; code spans and link targets in the docs are not prose.
_GLUED = re.compile(r"[A-Za-z0-9][一-鿿]|[一-鿿][A-Za-z0-9]")


def _prose(line: str) -> str:
    return re.sub(r"`[^`]*`|\]\([^)]*\)", "", line)


def test_zh_puts_a_space_between_chinese_and_english():
    hits = sorted(k for k, v in ZH.items() if _GLUED.search(v))
    for d in ZH_DOCS:
        if d.suffix != ".md":
            continue
        fenced = False
        for n, line in enumerate(d.read_text(encoding="utf-8").splitlines(), 1):
            if line.startswith("```"):
                fenced = not fenced
            elif not fenced and _GLUED.search(_prose(line)):
                hits.append(f"{d.relative_to(ROOT)}:{n}")
    assert hits == [], f"put a space between Chinese and English: {hits}"


def test_the_space_gate_catches_glued_words():
    assert _GLUED.search("API key新增") and _GLUED.search("一起 Provision其他") and _GLUED.search("共3台")
    assert not _GLUED.search("API key 新增") and not _GLUED.search("{n} 台") and not _GLUED.search(_prose("用 `ops`跑"))


WEB = ROOT / "web" / "src"
_NAV = re.compile(r"registerNav\(\{(.*?)\}\)", re.DOTALL)
# a tab's label key: tabButton("id", "key"), tabItem("id", "key"), the Tabs items' { value: "id", label: t("key") },
# or a button's data-tab="id">{t("key")}
_TAB = re.compile(r'tab(?:Button|Item)\("\w+", "(\w+)"\)|value: "\w+", label: t\("(\w+)"\)|data-tab="\w+">\{t\("(\w+)"\)')


def _menu() -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """What the menu really shows, read from the pages' registerNav calls (6.20.6 checked the nav_ keys instead and let
    「系統 › 報表設定」 through: that item is hidden, report settings moved under 報表 › 排程): section → the label keys
    of the items not hidden, and page label key → the label keys of its tabs."""
    sections: dict[str, set[str]] = {}
    tabs: dict[str, set[str]] = {}
    for f in sorted(WEB.rglob("*.tsx")):
        text = f.read_text(encoding="utf-8")
        shown = []
        for body in _NAV.findall(text):
            if "hidden: true" in body:
                continue
            section = re.search(r'section: "(\w+)"', body).group(1)
            key = re.search(r'labelKey: "(\w+)"', body).group(1)
            sections.setdefault(section, set()).add(key)
            shown.append(key)
        for key in shown:
            tabs.setdefault(key, set()).update(next(g for g in groups if g) for groups in _TAB.findall(text))
    return sections, tabs


_PAGE = re.compile(r"「([^」›『]+)」頁")


def _misnamed(table: dict[str, str]) -> list[tuple[str, str]]:
    sections, tabs = _menu()
    label = {k: table[k] for keys in sections.values() for k in keys}
    system = {table[k] for k in sections["system"]}
    pages = {table[k] for s, keys in sections.items() if s != "system" for k in keys}
    tab_of = {table[k]: {table[t] for t in tabs.get(k, ())} for k in label}
    bad = []
    for key, text in table.items():
        if key.startswith("nav_"):
            continue
        for m in re.finditer(" › ", text):
            before, after = text[:m.start()], text[m.end():]
            first = next((name for name in sorted(pages | {table["nav_system"]}, key=len, reverse=True)
                          if before.endswith(name)), None)
            allowed = system if first == table["nav_system"] else tab_of.get(first, set())
            if first is None or not any(after.startswith(name) for name in allowed):
                bad.append((key, text[max(0, m.start() - 12):m.end() + 12]))
        bad += [(key, name) for name in _PAGE.findall(text) if name not in pages | system]
    return sorted(bad)


@pytest.mark.parametrize("table", [ZH, EN], ids=["zh_TW", "en"])
def test_a_page_named_in_a_sentence_is_a_page_in_the_menu(table):
    """A sentence that sends the reader to a page names it as the menu shows it (「資料收集」頁 sent readers to a page the
    menu calls 模式與資料來源, user 2026-12-12; 「系統 › 報表設定」 to an item no longer in the menu, 6.20.7)."""
    assert _misnamed(table) == []


def test_the_page_gate_catches_a_page_not_in_the_menu():
    probe = dict(ZH, probe_a="請到「資料收集」頁切換", probe_b="門檻在「系統 › 報表設定」。", probe_c="見「報表 › 範本」的說明",
                 probe_d="到「報表 › 排程」的報表設定")
    assert [k for k, _ in _misnamed(probe) if k.startswith("probe_")] == ["probe_a", "probe_b"]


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
        assert "Selective" in lang["rpt_rule_l008_rec"] and "Selective" in lang["rpt_sec_measures_enforcement"]


# Built-in event rule names are in sentence case (6.20.11 changed 16 of them; two kept Title Case until 6.20.12).
# A word after the first starts in lower case unless it is an acronym (VEN, API, PCE).
def _title_cased_words(name: str) -> list[str]:
    return [w for w in name.split()[1:] if w[:1].isupper() and not w.isupper()]


def test_builtin_event_rule_names_are_sentence_case():
    from illumio_ops.domain.alertpack import _EVENTS
    keys = [row[0] for row in _EVENTS]
    assert len(keys) == 16
    bad = {k: EN[k] for k in keys if _title_cased_words(EN[k]) or not EN[k][:1].isupper()}
    assert bad == {}, f"sentence case, acronyms kept: {bad}"


def test_sentence_case_gate_catches_title_case():
    assert _title_cased_words("Ruleset Changed") == ["Changed"]
    assert _title_cased_words("API Key Created / Deleted") == ["Key", "Created", "Deleted"]
    assert _title_cased_words("VEN tampering detected") == [] and _title_cased_words("API key created / deleted") == []
