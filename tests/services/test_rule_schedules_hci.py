"""Rule schedules, 6.31.0 review: an edit or a delete asked on an older version touches nothing (A14, C27) — pausing
is not a new version; "check now" says the mode it ran in, not the one the page last showed (A15)."""
import pytest
import responses

from illumio_ops.domain.rule_schedule import Expiry, Weekly
from illumio_ops.services import rule_schedules as rs
from illumio_ops.store import rule_schedules as store
from tests.services.collect.conftest import configured_ctx
from tests.services.test_rule_schedules_engine import (
    NOW,
    RS,
    WINDOW,
    _add,
    _add_mode,
    _pce,
)


@pytest.fixture
def ctx(tmp_path):
    c = configured_ctx(tmp_path, mode="full")
    c.settings.update(c.settings.current().revision, lambda d: d["pce"].update(write_api_key="wk", write_api_secret="ws"))
    return c


EVENING = Weekly(days=("tue",), start="18:00", end="23:00", timezone="Asia/Taipei", action="disable_in_window")


def _rev(ctx, sid):
    return next(v for v in rs.schedules(ctx, now=NOW)[1] if v.id == sid).revision


@responses.activate
def test_an_edit_on_an_older_version_writes_nothing(ctx):
    sid = _add(ctx, href=RS)
    seen = _rev(ctx, sid)
    _pce(href=RS, enabled=True)
    rs.update(ctx, sid, EVENING, provision=True, revision=seen, now=NOW)  # the other person's save
    responses.reset()  # from here an unregistered PCE call fails the test
    with pytest.raises(rs.Changed):
        rs.update(ctx, sid, WINDOW, provision=False, revision=seen, now=NOW)
    with ctx.db() as conn:
        row = store.get(conn, sid)
    assert rs.plan_of(row["plan_json"]) == EVENING and row["provision"] == 1
    assert len(responses.calls) == 0


def test_pausing_is_not_a_new_version(ctx):
    sid = _add(ctx)
    seen = _rev(ctx, sid)
    rs.set_paused(ctx, sid, True, now=NOW)
    assert _rev(ctx, sid) == seen


def test_the_mode_is_part_of_the_version(ctx):
    sid = _add_mode(ctx, provision=False)
    seen = _rev(ctx, sid)
    with ctx.db() as conn:
        conn.execute("UPDATE rule_schedules SET provision = 1 WHERE id = ?", (sid,))
        conn.commit()
    assert _rev(ctx, sid) != seen


@responses.activate
def test_a_delete_on_an_older_version_touches_nothing(ctx):
    sid = _add_mode(ctx, href=RS, provision=False)
    seen = _rev(ctx, sid)
    with ctx.db() as conn:  # somebody switched it to provisioning since the deletion was confirmed
        conn.execute("UPDATE rule_schedules SET provision = 1 WHERE id = ?", (sid,))
        conn.commit()
    with pytest.raises(rs.Changed):
        rs.delete(ctx, sid, by="admin", revision=seen, now=NOW)
    with ctx.db() as conn:
        assert store.get(conn, sid) is not None
    assert len(responses.calls) == 0
    _pce(href=RS, enabled=True)
    out = rs.delete(ctx, sid, by="admin", revision=_rev(ctx, sid), now=NOW)
    assert out.note_cleared


@responses.activate
def test_check_now_says_the_mode_it_ran_in(ctx):
    sid = _add_mode(ctx, provision=False)  # the page still shows "Draft only"
    with ctx.db() as conn:
        conn.execute("UPDATE rule_schedules SET provision = 1 WHERE id = ?", (sid,))
        conn.commit()
    _pce(enabled=False)
    result = rs.check_now(ctx, sid, now=NOW)
    assert result.outcome == "switched" and result.provision is True


def test_the_week_leaves_out_paused_and_expiry_schedules(ctx):
    from datetime import timedelta
    a = _add(ctx)
    _add(ctx, href=RS, plan=Expiry(expire_at=NOW + timedelta(days=1), timezone="UTC"))
    _add(ctx, href="/orgs/1/sec_policy/active/rule_sets/7", paused=True)
    rows = rs.week(rs.schedules(ctx, now=NOW)[1], "UTC", now=NOW)
    assert [r.schedule_id for r in rows] == [a]
    # Monday 08:00–18:00 in Taipei is Monday 00:00–10:00 in UTC
    assert [(b.day, b.start, b.end) for b in rows[0].bars] == [("mon", "00:00", "10:00")]
