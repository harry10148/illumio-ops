"""The share bar and the ranking (domain.report ShareBlock / RankBlock): what they draw, what they say beside it, and
that a section of nothing but empty charts is folded like one of empty tables."""
import re
from datetime import UTC

import pytest
from pydantic import ValidationError

from illumio_ops.domain.report import (
    RANK_ROW_CAP,
    RankBlock,
    Section,
    Share,
    ShareBlock,
    TextBlock,
)
from illumio_ops.services.reports.finish import holds_nothing
from illumio_ops.services.reports.render_html import render_html
from tests.services.reports.conftest import make_doc


def _html(*blocks, sid="c"):
    return render_html(make_doc(sections=(Section(id=sid, title="C", blocks=blocks),)), tz=UTC)


def _share(*parts, title="Whole"):
    return ShareBlock(title=title, empty_text="nothing counted", parts=tuple(Share(label=l, value=v, tone=t)
                                                                           for l, v, t in parts))


def _figure(out, cls):
    return re.search(rf'<figure class="{cls}">.*?</figure>', out, re.DOTALL).group(0)


def test_every_part_is_in_the_legend_with_its_number_and_share():
    out = _figure(_html(_share(("Allowed", 2, "ok"), ("Blocked", 0, "crit"), ("No decision", 998, "none"))),
                  "report-share")
    legend = re.findall(r'chart-share-label">(.*?)</span><span class="chart-share-n">(.*?)</span>'
                        r'<span class="chart-share-pct">(.*?)</span>', out)
    # a part too thin to see is still named, and a part of 0 too: the legend is the whole
    assert legend == [("Allowed", "2", "<1%".replace("<", "&lt;")), ("Blocked", "0", "0%"),
                      ("No decision", "998", "&gt;99%")]


def test_the_bar_draws_the_parts_that_hold_something_and_they_make_the_whole():
    out = _figure(_html(_share(("a", 1, "ok"), ("b", 0, "warn"), ("c", 3, "info"))), "report-share")
    bar = re.search(r'<svg class="chart-share-bar".*?</svg>', out, re.DOTALL).group(0)
    widths = [float(w) for w in re.findall(r'<rect data-part="[^"]+" x="[^"]+%" width="([\d.]+)%"', bar)]
    assert len(widths) == 2 and sum(widths) == pytest.approx(100, abs=0.01)


def test_a_whole_of_nothing_says_why_and_draws_no_bar():
    out = _html(_share(("a", 0, "ok"), ("b", 0, "none")))
    assert "nothing counted" in out and "chart-share-bar" not in out.split("</style>")[-1]


def test_hatched_parts_have_one_pattern_id_each_in_the_page():
    """HIGH beside CRITICAL and the part with no answer are hatched; two charts in a section, and each legend's swatch,
    define their patterns under ids no other chart uses (a repeated id draws every chart with the first one's)."""
    sev = (("Critical", 1, "crit"), ("High", 2, "high"), ("None", 3, "none"))
    out = _html(_share(*sev), _share(*sev, title="Again"))
    ids = re.findall(r'<pattern id="([^"]+)"', out)
    assert len(ids) == len(set(ids)) == 2 * (2 + 2)  # per chart: the bar's two patterns, a swatch's one each
    used = set(re.findall(r'fill="url\(#([^)]+)\)"', out))
    assert used == set(ids)


def test_a_ranking_draws_its_rows_against_the_largest_or_a_fixed_full_mark():
    out = _figure(_html(RankBlock(title="R", rows=(("a", 50), ("b", 25)), total_rows=2, empty_text="-")),
                  "report-rank")
    assert re.findall(r'class="rank-fill" width="([\d.]+)%"', out) == ["100.000", "50.000"]
    out = _figure(_html(RankBlock(title="R", rows=(("a", 50),), total_rows=1, scale_max=100, empty_text="-")),
                  "report-rank")
    assert re.findall(r'class="rank-fill" width="([\d.]+)%"', out) == ["50.000"]


def test_a_ranking_colours_a_row_by_its_tone_and_says_what_it_left_out():
    rows = tuple((f"app{i}", 100 - i) for i in range(RANK_ROW_CAP))
    out = _figure(_html(RankBlock(title="R", rows=rows, total_rows=40, tones=("ok",) * RANK_ROW_CAP,
                                  limit_note="Only the first 15 of 40.", empty_text="-")), "report-rank")
    assert out.count('class="rank-fill" data-part="ok"') == RANK_ROW_CAP
    assert "Only the first 15 of 40." in out


def test_a_ranking_holds_no_more_than_the_cap_and_one_tone_per_row():
    rows = tuple((f"a{i}", i) for i in range(RANK_ROW_CAP + 1))
    with pytest.raises(ValidationError):
        RankBlock(title="R", rows=rows, total_rows=len(rows), empty_text="-")
    with pytest.raises(ValidationError):
        RankBlock(title="R", rows=(("a", 1), ("b", 2)), total_rows=2, tones=("ok",), empty_text="-")
    with pytest.raises(ValidationError):
        RankBlock(title="R", rows=(("a", 1), ("b", 2)), total_rows=1, empty_text="-")


def test_labels_are_escaped():
    out = _html(_share(("<b>", 1, "ok")), RankBlock(title="<i>", rows=(("<s>", 1),), total_rows=1, empty_text="-"))
    body = out.split("</style>")[-1]
    assert "<b>" not in body and "<s>" not in body and "<i>" not in body


def test_a_section_of_empty_charts_holds_nothing_and_words_still_count():
    empty = (_share(("a", 0, "ok")), RankBlock(title="R", rows=(), total_rows=0, empty_text="-"))
    assert holds_nothing(Section(id="s", title="S", blocks=empty))
    assert not holds_nothing(Section(id="s", title="S", blocks=(*empty, _share(("a", 1, "ok")))))
    assert not holds_nothing(Section(id="s", title="S", blocks=(*empty, TextBlock(paragraphs=("words",)))))
