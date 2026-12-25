"""A section is removed or reopened only as the page showed it (6.31.0, review A03/A04/A35): the page sends the
definition's version, so a second click, or a page another administrator changed underneath, is refused and said
instead of acting on the section that moved into the place; and the same section is not saved twice."""
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.services import custom_reports as cr
from illumio_ops.services.workbench import EventRequest
from tests.services.collect.conftest import configured_ctx

NOW = datetime(2026, 10, 31, 12, tzinfo=UTC)


def _events(kind="agent.tampering"):
    return EventRequest(mode="events", start=NOW - timedelta(days=1), end=NOW, view="detail", event_types=(kind,))


@pytest.fixture
def ctx(tmp_path):
    return configured_ctx(tmp_path)


def _three(ctx):
    rep = cr.add_section(ctx, report_id=None, name="R", title="A", request=_events("a"), by="a", now=NOW)
    rep = cr.add_section(ctx, report_id=rep.id, name=None, title="B", request=_events("b"), by="a", now=NOW)
    return cr.add_section(ctx, report_id=rep.id, name=None, title="C", request=_events("c"), by="a", now=NOW)


def test_second_remove_of_the_same_view_refused(ctx):
    rep = _three(ctx)
    cr.remove_section(ctx, rep.id, 0, version=rep.version, now=NOW)
    with pytest.raises(cr.Stale):  # the double click: B now sits at 0
        cr.remove_section(ctx, rep.id, 0, version=rep.version, now=NOW)
    assert [s.title for s in cr.get(ctx, rep.id).sections] == ["B", "C"]


def test_two_identical_sections_one_click_removes_one(ctx):
    """A hash of the section alone would let the second request remove the twin that moved up."""
    rep = cr.add_section(ctx, report_id=None, name="R", title="A", request=_events(), by="a", now=NOW)
    rep = cr.add_section(ctx, report_id=rep.id, name=None, title="B", request=_events("b"), by="a", now=NOW)
    # the same content once more, as a 6.30 double click left it
    with ctx.db() as conn:
        cr.store.update(conn, rep.id, name="R", sections_json=cr._dump([rep.sections[0], *rep.sections]), at=NOW)
    rep = cr.get(ctx, rep.id)
    cr.remove_section(ctx, rep.id, 0, version=rep.version, now=NOW)
    with pytest.raises(cr.Stale):
        cr.remove_section(ctx, rep.id, 0, version=rep.version, now=NOW)
    assert [s.title for s in cr.get(ctx, rep.id).sections] == ["A", "B"]


def test_rename_keeps_the_version(ctx):
    rep = _three(ctx)
    cr.rename(ctx, rep.id, "R2", now=NOW)
    assert cr.remove_section(ctx, rep.id, 1, version=rep.version, now=NOW).sections[1].title == "C"


def test_reopen_checks_the_version(ctx):
    rep = _three(ctx)
    assert cr.section_request(ctx, rep.id, 2, version=rep.version, now=NOW).event_types == ("c",)
    cr.remove_section(ctx, rep.id, 0, version=rep.version, now=NOW)
    with pytest.raises(cr.Stale):
        cr.section_request(ctx, rep.id, 1, version=rep.version, now=NOW)
    # a link without one (bookmarked before 6.31) still opens what is at that place now
    assert cr.section_request(ctx, rep.id, 1, now=NOW).event_types == ("c",)


def test_same_section_not_saved_twice(ctx):
    rep = cr.add_section(ctx, report_id=None, name="R", title="A", request=_events(), by="a", now=NOW)
    with pytest.raises(cr.Duplicate):
        cr.add_section(ctx, report_id=rep.id, name=None, title="A", request=_events(), by="a", now=NOW)
    with pytest.raises(cr.Duplicate):  # "a new report" sent twice
        cr.add_section(ctx, report_id=None, name="R", title="A", request=_events(), by="a", now=NOW)
    # another title, or another report of the same section, is no repeat
    cr.add_section(ctx, report_id=rep.id, name=None, title="A again", request=_events(), by="a", now=NOW)
    cr.add_section(ctx, report_id=None, name="Other", title="A", request=_events(), by="a", now=NOW)
    assert {r.name: len(r.sections) for r in cr.list_reports(ctx)} == {"R": 2, "Other": 1}
