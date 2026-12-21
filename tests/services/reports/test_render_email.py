"""The report email body (spec §6.5.5; UI redesign spec §9.1: the email is the report's first page — the conclusion,
what to know before the numbers, three numbers, the three things to do — readable without the attachments)."""
import html
import re
from datetime import UTC

import pytest

from illumio_ops.domain.report import (
    Finding,
    Kpi,
    RankBlock,
    Section,
    Share,
    ShareBlock,
)
from illumio_ops.domain.values import Language, ReportType, Severity
from illumio_ops.services.reports.render_email import (
    MAIL_SHARES,
    PART_COLOUR,
    TOKENS,
    render_email,
)
from illumio_ops.services.reports.render_html import CONSOLE_PALETTE
from tests.services.reports.conftest import make_doc
from tests.services.reports.test_render_html import _f, _unevaluated

KPIS = (Kpi(key="a", label="Pivot hosts", value=4, previous=1, better="lower"),
        Kpi(key="b", label="New detections", value=2, previous=None),
        Kpi(key="c", label="Assets", value=None, previous=None, note="no critical assets"),
        Kpi(key="d", label="Cross-env", value=5, previous=5))


def _findings(n):
    return tuple(Finding(severity=Severity.HIGH, title=f"Finding {i}", why=f"Why {i}", action=f"Do {i}")
                 for i in range(n))


def _bar(title, *parts, empty="Nothing this period."):
    return ShareBlock(title=title, empty_text=empty, parts=tuple(Share(label=l, value=v, tone=t) for l, v, t in parts))


def _charts(n=MAIL_SHARES + 2):
    """A section of n share bars (the second holds nothing) and a ranking."""
    bars = [_bar("Alerts by <severity>", ("Critical", 3, "crit"), ("High <b>", 0, "high"), ("Medium", 1200, "warn-soft"),
                 ("Low", 1, "neutral")),
            _bar("Hosts by state", ("Online", 0, "ok"), empty="No <host> in the inventory.")]
    bars += [_bar(f"Bar {i}", ("Allowed", i, "ok"), ("No decision", 1, "none")) for i in range(2, n)]
    rank = RankBlock(title="Top hosts", rows=(("ranked-host", 9),), total_rows=1, empty_text="-")
    return Section(id="charts", title="Charts", blocks=(*bars[:n], rank))


def _said(page: str) -> str:
    """The HTML body as a reader sees it: tags gone, entities read, whitespace one space."""
    body = page.split("<body>", 1)[1]
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", body)).split())


def test_subject_counts_findings():
    r = render_email(make_doc(findings=_findings(3)), tz=UTC)
    assert "Lateral movement and detections" in r.subject and "2026-10-20 – 2026-10-26" in r.subject and "3" in r.subject


def test_three_numbers_each_with_change_direction_and_note():
    r = render_email(make_doc(kpis=KPIS), tz=UTC)
    for text in ("Pivot hosts", "Up 3 from the previous period", "Lower is better", "no critical assets"):
        assert text in r.text and text in r.html
    for part in (r.text, r.html):  # the fourth number is in the report, not in the email
        assert "Cross-env" not in part and "Unchanged" not in part and "No previous period" not in part


def test_the_email_says_what_got_worse_as_the_first_page_does():
    """6.19.1: the email body is the first page, so it carries the same sentence of what got worse and what better."""
    r = render_email(make_doc(kpis=KPIS), tz=UTC)
    said = "Compared with the previous period — Worse: Pivot hosts up 3 from the previous period"
    assert said in r.text and said in html.unescape(r.html)


def test_the_three_things_to_do_not_every_finding():
    findings = (_f("Open RDP", "enforce", Severity.CRITICAL), _f("Open SMB", "enforce"),
                _f("Cross-env flows", "cross_env_rules"), _f("Wide rule", "narrow_rules", Severity.MEDIUM),
                _f("Unmanaged sources", "unmanaged", Severity.LOW))
    r = render_email(make_doc(findings=findings), tz=UTC)
    for part in (r.text, _said(r.html)):
        assert "What to do first (3)" in part
        assert "Short enforce." in part and "Findings this addresses (2): Open RDP, Open SMB" in part
        assert "Short cross_env_rules." in part and "Short narrow_rules." in part
        assert "1 more to do; see the report." in part
        assert "Short unmanaged." not in part  # the fourth thing is counted, not listed
        assert "why Open RDP" not in part and "do Open RDP" not in part  # no finding is written out
    assert "[Critical] Short enforce." in r.text


def test_the_data_notes_are_not_in_the_email():
    r = render_email(make_doc(data_quality=("Traffic covers the whole period.", "A second note.")), tz=UTC)
    for part in (r.text, r.html):
        assert "Traffic covers the whole period." not in part and "Data notes" not in part


def test_caveats_under_the_conclusion():
    doc = make_doc(kpis=KPIS).model_copy(update={"conclusion": "One thing to do.",
                                                 "caveats": ("Two stretches were not collected.",)})
    r = render_email(doc, tz=UTC)
    for part in (r.text, _said(r.html)):
        places = [part.index(x) for x in ("One thing to do.", "Know this before reading the numbers",
                                          "Two stretches were not collected.", "Pivot hosts")]
        assert places == sorted(places)
    plain = render_email(make_doc(), tz=UTC)
    assert "Know this before" not in plain.text and "Know this before" not in plain.html


def test_zero_findings_sentence():
    r = render_email(make_doc(), tz=UTC)
    assert "Nothing in this report needs action" in r.text and "Nothing in this report needs action" in r.html


@pytest.mark.parametrize("rows,words", [
    ([("L006", "no exposure analysis")], ("Rules that could not be evaluated: 1 (no exposure analysis). This does not mean they were checked "
                                             "and found nothing; see “Rules not evaluated” for why.")),
    ([("L006", "a"), ("L007", "b"), ("B001", "c"), ("B002", "d")],
     ("Rules that could not be evaluated: 4 (a; b; c; and others). This does not mean they were checked and found "
      "nothing; see “Rules not evaluated” for why.")),
    ([], "No traffic in this period matches this report, so the rules were not evaluated; see “Rules not evaluated”.")])
def test_rules_not_evaluated_are_never_nothing_to_do(rows, words):
    r = render_email(make_doc(sections=(_unevaluated(rows),)), tz=UTC)
    for part in (r.text, _said(r.html)):
        assert words in part and "Nothing in this report needs action" not in part


def test_a_custom_report_has_no_things_to_do():
    doc = make_doc(report_type=ReportType.CUSTOM, kpis=(), sections=(Section(id="s1", title="Saved section"),))
    r = render_email(doc, tz=UTC)
    for part in (r.text, r.html):
        assert "Nothing in this report needs action" not in part and "What to do first" not in part


def test_no_link_without_external_url():
    r = render_email(make_doc(), tz=UTC)
    assert "No web UI address is set" in r.text and "href" not in r.html.split("<body", 1)[1].split("illumio-ops", 1)[0]
    assert "attached report" not in r.text and "attached report" not in r.html  # nothing said to be attached


def test_no_link_points_at_the_attachment_when_there_is_one():
    r = render_email(make_doc(findings=_findings(2)), tz=UTC, attached=True)
    for part in (r.text, r.html):
        assert "No web UI address is set" in part and "The full findings are in the attached report." in part
    linked = render_email(make_doc(findings=_findings(2), gui_link="https://ops.example/reports?id=9"), tz=UTC,
                          attached=True)
    assert "attached report" not in linked.text and "attached report" not in linked.html


def test_no_findings_are_said_to_be_in_the_attachment_when_there_are_none():
    """Not after "nothing needs action", and not for a custom report (it has no rules)."""
    custom = make_doc(report_type=ReportType.CUSTOM, kpis=(), sections=(Section(id="s1", title="Saved section"),))
    for doc in (make_doc(), custom):
        r = render_email(doc, tz=UTC, attached=True)
        for part in (r.text, r.html):
            assert "No web UI address is set" in part and "attached report" not in part


def test_the_note_about_dropped_attachments_stays():
    r = render_email(make_doc(), tz=UTC, note="The files are too large to attach.")
    for part in (r.text, r.html):
        assert "The files are too large to attach." in part and "attached report" not in part


def test_link_with_external_url():
    r = render_email(make_doc(gui_link="https://ops.example/reports?id=9"), tz=UTC)
    assert "https://ops.example/reports?id=9" in r.text and 'href="https://ops.example/reports?id=9"' in r.html


def test_html_escapes_and_uses_shell_colours_only():
    doc = make_doc(
        title="<i>t</i>", kpis=(Kpi(key="a", label="<u>k</u>", value=1, previous=None, note="<s>n</s>"),),
        findings=(_f("<b>x</b>", "enforce", action_short="<em>short</em>"),),
    ).model_copy(update={"conclusion": "<p>c</p>", "caveats": ("<a>cav</a>",)})
    r = render_email(doc, tz=UTC, note="<q>note</q>")
    for raw in ("<b>x</b>", "<i>t</i>", "<u>k</u>", "<s>n</s>", "<em>short</em>", "<p>c</p>", "<a>cav</a>",
                "<q>note</q>"):
        assert raw not in r.html and html.escape(raw) in r.html and raw in r.text
    colours = set(re.findall(r"#[0-9A-Fa-f]{6}", r.html))
    from illumio_ops.services.reports.render_email import TOKENS
    assert colours <= {c.upper() for c in TOKENS.values()} | {c.lower() for c in TOKENS.values()}


@pytest.mark.parametrize("lang", [Language.EN, Language.ZH_TW])
def test_the_text_and_the_html_say_the_same(lang):
    findings = (_f("Open RDP", "enforce", Severity.CRITICAL), _f("Open SMB", "enforce"),
                _f("Cross-env flows", "cross_env_rules"), _f("Wide rule", "narrow_rules", Severity.MEDIUM),
                _f("Unmanaged sources", "unmanaged", Severity.LOW))
    doc = make_doc(lang=lang, kpis=KPIS, findings=findings, sections=(_unevaluated([("L006", "x")]), _charts())).model_copy(
        update={"conclusion": "One thing to do.", "caveats": ("Two stretches were not collected.",)})
    for kw in ({"attached": True}, {"note": "Too large."}):  # (the document has findings)
        r = render_email(doc, tz=UTC, **kw)
        said = _said(r.html).replace(" ", "")
        # a line of the text is one or more things the HTML sets apart (a number's name, its value, what is under it)
        pieces = [x.strip().replace(" ", "") for line in r.text.splitlines()
                  for x in re.split(r"^- |[:;()]", line) if x.strip()]
        assert len(pieces) > 20 and not [x for x in pieces if x not in said]
        text = r.text.replace(" ", "").replace("\n", "")  # and nothing is in the HTML alone
        shown = [x.replace(" ", "") for x in re.split(r"<[^>]+>", r.html.split("<body>", 1)[1]) if x.strip()]
        alone = [x for x in shown if not all(piece in text for piece in re.split(r"[·:;()]|PCE", html.unescape(x)) if piece)]
        assert not alone, alone


def test_zh_tw_body():
    r = render_email(make_doc(lang=Language.ZH_TW, kpis=KPIS), tz=UTC)
    assert "無上期資料" not in r.text and "［illumio-ops］" in r.subject
    assert "越低越好" in r.text and "本期沒有需要處理的項目。" in r.html


def test_a_report_with_no_key_number_prints_no_heading_over_nothing():
    """6.6.0: a report where nothing was computed (ransomware before its analysis) has its sentence and no "Key
    metrics" heading with nothing under it. (The data notes that say why are in the report, not in the email.)"""
    doc = make_doc(kpis=(), data_quality=("The ransomware analysis has not been computed yet.",)).model_copy(
        update={"conclusion": "No ransomware protection analysis result for this period; the data notes say why."})
    r = render_email(doc, tz=UTC)
    assert "Key metrics" not in r.text and "Key metrics" not in r.html
    for part in (r.text, r.html):
        assert "the data notes say why" in part
    one = render_email(make_doc(kpis=KPIS[:1]), tz=UTC)
    assert "Key metrics" in one.text and "()" not in one.text


def test_the_subject_never_says_nothing_to_act_on_when_rules_were_not_evaluated_or_for_a_custom_report():
    assert "nothing to act on" in render_email(make_doc(findings=()), tz=UTC).subject
    held = render_email(make_doc(findings=(), sections=(_unevaluated([("L006", "x")]),)), tz=UTC).subject
    assert "nothing to act on" not in held and "rules not evaluated" in held
    custom = render_email(make_doc(findings=(), report_type=ReportType.CUSTOM), tz=UTC).subject
    assert "nothing to act on" not in custom and "2026-10-26" in custom and ": " not in custom.split("2026-10-26", 1)[1][:3]


@pytest.mark.parametrize(("new", "high", "said"), [
    (157, 7, "high or critical new detections: 7"),
    (3, 0, "new detections: 3, none high or critical"),
    (0, 0, "no new detections"),
])
def test_a_detections_subject_says_its_detections_not_nothing_to_act_on(new, high, said):
    doc = make_doc(findings=(), report_type=ReportType.LATERAL_POSTURE, kpis=(
        Kpi(key="new_detections", label="New", value=new, previous=None),
        Kpi(key="high_critical_detections", label="High", value=high, previous=None)))
    subject = render_email(doc, tz=UTC).subject
    assert said in subject and "nothing to act on" not in subject


def test_a_subject_says_an_analysis_had_no_result_not_nothing_to_act_on():
    doc = make_doc(findings=()).model_copy(update={"findings_pending": ("exposure analysis",)})
    subject = render_email(doc, tz=UTC).subject
    assert "an analysis has no result this time" in subject and "nothing to act on" not in subject


def test_the_first_share_bars_every_part_and_how_many_more():
    r = render_email(make_doc(sections=(_charts(),)), tz=UTC)
    said = _said(r.html)
    assert "What the numbers are made of" in r.text and "What the numbers are made of" in said
    for bar in ("Alerts by <severity>", "Bar 3"):
        assert bar in r.text and bar in said
    assert "Bar 4" not in r.text and "Bar 4" not in said and "2 more charts are in the report." in r.text
    # every part with its number and share, the one of 0 too; a share under 1% is said so
    for line in ("- Critical: 3 (<1%)", "- High <b>: 0 (0%)", "- Medium: 1,200 (>99%)", "- Low: 1 (<1%)"):
        assert line in r.text and line[2:] in said
    assert "High <b>" not in r.html and "&lt;1%" in r.html and "&gt;99%" in r.html
    # a bar whose parts are all 0 says so and draws nothing; a ranking is not in the email
    assert "No <host> in the inventory." in r.text and "No <host> in the inventory." in said
    assert "ranked-host" not in r.text and "ranked-host" not in r.html
    # three parts with a value: three cells, widths adding up to the whole
    first = r.html.split("Alerts by &lt;severity&gt;", 1)[1].split("</table>", 1)[0]
    widths = [float(w) for w in re.findall(r'<td width="([\d.]+)%"', first)]
    assert len(widths) == 3 and abs(sum(widths) - 100) < 0.1


def test_a_report_without_share_bars_has_no_charts_heading():
    r = render_email(make_doc(sections=(_charts(0),)), tz=UTC)
    assert "What the numbers are made of" not in r.text + r.html
    r = render_email(make_doc(sections=(_charts(MAIL_SHARES),)), tz=UTC)
    assert "more chart" not in r.text + r.html and "Bar 3" in r.text


def test_the_bars_are_mail_safe_and_in_the_shell_colours():
    r = render_email(make_doc(sections=(_charts(),)), tz=UTC)
    for raw in ("<svg", "var(", "background-image", "class=", "url("):
        assert raw not in r.html
    # the shell's tokens, and in the bars the colours the report draws them in
    colours = {c.upper() for c in re.findall(r"#[0-9A-Fa-f]{6}", r.html)}
    assert colours <= {c.upper() for c in (*TOKENS.values(), *CONSOLE_PALETTE.values(), "#FFFFFF")}
    assert {PART_COLOUR["crit"], PART_COLOUR["warn-soft"], PART_COLOUR["neutral"]} <= colours


def test_no_two_parts_of_a_bar_share_a_colour():
    from illumio_ops.services.reports.readiness import _GRADE_PART
    from illumio_ops.services.reports.weekly_overview import (
        _BUCKET_PART,
        _DECISION_PART,
        _MODE_PART,
        _SEVERITY_PART,
    )
    bars = [[*_SEVERITY_PART.values()], [*_BUCKET_PART.values()], [*_MODE_PART.values()],
            [*_DECISION_PART.values(), "none"], [*_GRADE_PART.values(), "none"]]
    for tones in bars:
        colours = [PART_COLOUR[t] for t in tones]
        assert len(set(colours)) == len(colours), tones
    # and severity is darker as it is more severe, in grey too
    def lum(h):
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    severity = [lum(PART_COLOUR[t]) for t in _SEVERITY_PART.values()]  # CRITICAL first
    assert severity == sorted(severity)
