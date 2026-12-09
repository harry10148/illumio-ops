"""The meaning of the words a report uses (glossary.py, 6.19.0): which words a page explains is read from what the page
says, in both languages, and each word has one meaning in both."""
import json
from pathlib import Path

import pytest

from illumio_ops.domain.values import Language, ReportType
from illumio_ops.services.reports import glossary
from illumio_ops.services.reports.finish import finish
from illumio_ops.services.reports.registry import BuildInput, ReportParams, specs
from illumio_ops.services.reports.render_html import render_html
from tests.services.reports import test_report_i18n as rich

ctx = rich.ctx  # the sample install with every setting and analysis (module scope)
DICTS = {lang: json.loads((Path(__file__).resolve().parents[3] / f"illumio_ops/i18n/{name}.json").read_text("utf-8"))
         for lang, name in ((Language.ZH_TW, "zh_TW"), (Language.EN, "en"))}


def test_every_word_has_a_name_and_a_meaning_in_both_languages():
    assert len({t.id for t in glossary.TERMS}) == len(glossary.TERMS)
    for t in glossary.TERMS:
        for d in DICTS.values():
            assert d[t.name].strip() and d[t.meaning].strip(), t.id
    assert set(glossary.FIRST_PAGE) <= set(glossary.BY_ID)


@pytest.mark.parametrize(("text", "lang", "ids"), [
    ("Open the report and export it.", Language.EN, set()),  # "port" inside a longer word is not the word
    ("Potentially Blocked connections: 3", Language.EN, {"potentially_blocked"}),  # not "Blocked" as well
    ("Allowed, Potentially Blocked, Blocked", Language.EN, {"allowed", "potentially_blocked", "blocked"}),
    ("a full list of the VENs on port 445", Language.EN, {"ven", "port"}),  # "full" is not the mode
    ("失聯的 VEN 1 台；VEN總覽", Language.ZH_TW, {"ven"}),  # Latin right against Chinese still a word
    ("切到 Full 之後；只擋 Deny Rule 指定的", Language.ZH_TW, {"full", "deny_rule"}),
    ("Override Deny rules and pivot hosts", Language.EN, {"deny_rule", "pivot_host"}),
])
def test_a_word_is_found_whole_and_the_longest_form_wins(text, lang, ids):
    assert glossary.found(text, lang) == ids


@pytest.mark.parametrize("lang", list(Language))
def test_a_meaning_brings_the_words_it_uses(lang):
    # Potentially Blocked is explained by the VEN (whose meaning uses the PCE) and Full; Selective by Deny Rule
    assert glossary.explained(["potentially_blocked", "selective"], lang) == [
        "ven", "pce", "potentially_blocked", "full", "selective", "deny_rule"]
    # within a list, only that list's words come along (the VEN's meaning uses the PCE)
    assert glossary.explained(["ven"], lang) == ["ven", "pce"]
    assert glossary.explained(["ven"], lang, within=("ven", "port")) == ["ven"]


def _page(ctx, report_type, lang):
    cond = rich.APP_DB if specs()[report_type].requires_app else None
    custom_id = rich._custom(ctx) if report_type is ReportType.CUSTOM else None
    doc = finish(specs()[report_type].build(BuildInput(
        ctx=ctx, params=ReportParams(report_type=report_type, filter=cond, custom_id=custom_id), start=rich.START,
        end=rich.END, lang=lang, tz=rich.UTC, now=rich.NOW, pce_label="pce")))
    return render_html(doc, tz=rich.UTC)


def _cut(page: str, start: str, end: str) -> tuple[str, str]:
    """(the page without the piece from `start` to the first `end` after it, that piece); the piece is "" when the
    page has none."""
    at = page.find(start)
    if at < 0:
        return page, ""
    stop = page.index(end, at) + len(end)
    return page[:at] + page[stop:], page[at:stop]


def _listed(piece: str) -> list[str]:
    import re
    return re.findall(r"<dt>(.*?)</dt>", piece)


@pytest.mark.parametrize("lang", list(Language))
@pytest.mark.parametrize("report_type", rich.GENERATED)
def test_the_terms_listed_are_those_the_page_uses(ctx, report_type, lang):
    """Read from the rendered page: the closing part lists every word the rest of the page uses and the words their
    meanings use — no other. The first page's box lists the words of its short list the first page uses."""
    page = _page(ctx, report_type, lang)
    rest, section = _cut(page, '<section class="chapter" id="terms"', "</section>")
    rest, box = _cut(rest, '<div class="terms-box"', "</dl></div>")
    if report_type not in glossary.GLOSSARY_TYPES:
        assert section == box == "", "only the four types explain their words (6.19.0)"
        return
    names = {glossary.name(t.id, lang): t.id for t in glossary.TERMS}
    used = glossary.found(glossary.page_text(rest), lang)
    assert {"ven", "pce", "potentially_blocked"} <= used, "the sample no longer uses the words it is meant to"
    assert [names[n] for n in _listed(section)] == glossary.explained(used, lang)
    first, _ = _cut(rest, '<section class="findings"', "</section>")  # the first page: up to the findings
    first = first.split('<nav class="toc"', 1)[0].split('<section class="other-kpis"', 1)[0]
    in_box = [names[n] for n in _listed(box)]
    assert in_box and set(in_box) <= set(glossary.FIRST_PAGE)
    import re
    lead_names = set(re.findall(r'data-role="kpi-label">(.*?)</div><div class="lead-meaning"', page))
    assert not set(_listed(box)) & lead_names, "a lead number's cell says what it counts: the box does not again"
    assert in_box == [i for i in glossary.explained(glossary.found(glossary.page_text(first), lang), lang,
                                                    within=glossary.FIRST_PAGE)
                      if glossary.name(i, lang) not in lead_names]


@pytest.mark.parametrize("lang", list(Language))
@pytest.mark.parametrize("report_type", sorted(glossary.GLOSSARY_TYPES, key=lambda t: t.value))
def test_every_lead_number_says_what_it_counts(ctx, report_type, lang):
    """A3: under each lead number's name, one line of what it counts (fixed by how it is computed)."""
    from tests.services.reports.dom import dom
    page = dom(_page(ctx, report_type, lang))
    cells = page.find_attr("data-role", "lead-kpi")
    assert cells, "the report has no lead number"
    for cell in cells:
        assert cell.text_of("data-role", "kpi-meaning").strip(), cell.attrs["data-kpi"]


def test_no_previous_period_is_said_beside_the_numbers_not_in_the_data_notes():
    """E1: finish.py's "no previous period" note is about the numbers, so the first page says it under them; the
    data notes do not say it again. A report without lead numbers keeps it in the notes."""
    from illumio_ops.domain.report import Kpi
    from tests.services.reports.conftest import make_doc
    from tests.services.reports.dom import dom
    k = Kpi(key="pivots", label="Pivot hosts", value=4, previous=None, better="lower")
    doc = finish(make_doc(kpis=(k,)))
    said = ("The key numbers above have no previous period to compare with: they are this period's only. Sections "
            "further down that have a previous number say it there.")
    assert said in doc.data_quality, "finish.py no longer adds the note this test is about"
    page = dom(render_html(doc, tz=rich.UTC))
    assert page.one("data-role", "no-previous").text() == said
    assert said not in page.one("class", "notes-list").text()
    bare = dom(render_html(doc.model_copy(update={"kpis": ()}), tz=rich.UTC))
    assert said in bare.one("class", "notes-list").text()
