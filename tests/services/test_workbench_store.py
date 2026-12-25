"""The workbench's pulled period (P6a, lightweight mode): read from the PCE once, kept 30 minutes for the next
clicks, dropped when it expires, when another period is asked, or when the PCE changes."""
from datetime import UTC, datetime, timedelta

import pytest

from illumio_ops.services import ondemand, workbench_store
from illumio_ops.services.ondemand import OnDemandFailed, OnDemandResult
from tests.services.collect.conftest import configured_ctx

NOW = datetime(2026, 10, 30, 12, 7, tzinfo=UTC)


def _ctx_for(ctx, start, end, *, now):
    with workbench_store.lease(ctx, start, end, now=now) as (read, info, _check):
        return read, info


@pytest.fixture
def ctx(tmp_path):
    return configured_ctx(tmp_path, mode="lightweight")


@pytest.fixture
def pulls(monkeypatch):
    log = {"opened": [], "closed": 0, "fail": None}

    def fake_open(ctx, *, start, end, spec=None, now=None, wanted=None):
        if log["fail"]:
            raise log["fail"]
        log["opened"].append((start, end))

        def close():
            log["closed"] += 1
        return OnDemandResult(ctx=ctx, rows=42, windows=1, truncated=[], earliest=start, capped_total=False,
                              unread_from=None), close
    monkeypatch.setattr(ondemand, "open_period", fake_open)
    monkeypatch.setattr(workbench_store, "open_period", fake_open)
    workbench_store.drop()
    yield log
    workbench_store.drop()


def test_lightweight_pulls_then_reuses(ctx, pulls):
    _, info = _ctx_for(ctx, NOW - timedelta(days=1), NOW, now=NOW)
    assert info is not None and info.rows == 42 and len(pulls["opened"]) == 1
    # a click a minute later asks for the same period ending a minute later: the held pull answers it
    _ctx_for(ctx, NOW - timedelta(days=1, minutes=-1), NOW + timedelta(minutes=1),
                                now=NOW + timedelta(minutes=1))
    assert len(pulls["opened"]) == 1
    start, end = pulls["opened"][0]
    assert start == datetime(2026, 10, 29, 12, tzinfo=UTC) and end == datetime(2026, 10, 30, 13, tzinfo=UTC)


def test_expired_store_removed(ctx, pulls):
    _ctx_for(ctx, NOW - timedelta(days=1), NOW, now=NOW)
    _ctx_for(ctx, NOW - timedelta(days=1), NOW, now=NOW + workbench_store.KEEP + timedelta(minutes=1))
    assert len(pulls["opened"]) == 2 and pulls["closed"] == 1


def test_other_period_replaces(ctx, pulls):
    _ctx_for(ctx, NOW - timedelta(days=1), NOW, now=NOW)
    _ctx_for(ctx, NOW - timedelta(days=7), NOW, now=NOW)
    assert len(pulls["opened"]) == 2 and pulls["closed"] == 1


def test_pce_switch_drops_store(ctx, pulls):
    _ctx_for(ctx, NOW - timedelta(days=1), NOW, now=NOW)
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["pce"].update(url="https://other.example:8443"))
    _ctx_for(ctx, NOW - timedelta(days=1), NOW, now=NOW)
    assert len(pulls["opened"]) == 2


def test_pull_failure_raised(ctx, pulls):
    pulls["fail"] = OnDemandFailed("the PCE could not answer")
    with pytest.raises(OnDemandFailed):
        _ctx_for(ctx, NOW - timedelta(days=1), NOW, now=NOW)


def test_kept_period_not_pulled(tmp_path, pulls):
    """Full mode keeps the period: the install's store answers, nothing is pulled."""
    c = configured_ctx(tmp_path, mode="full")
    got, info = _ctx_for(c, NOW - timedelta(days=1), NOW, now=NOW)
    assert got is c and info is None and pulls["opened"] == []


# ── security review (2026-10-30) ─────────────────────────────────────────────

def test_store_in_use_not_closed_by_another_period(ctx, pulls):
    """#1: a request still reading the held pull keeps it open when another request replaces it."""
    with workbench_store.lease(ctx, NOW - timedelta(days=1), NOW, now=NOW):
        _ctx_for(ctx, NOW - timedelta(days=7), NOW, now=NOW)  # replaces the held pull
        assert pulls["closed"] == 0  # still leased
    assert pulls["closed"] == 1


def test_covered_request_not_blocked_by_a_pull(ctx, pulls, monkeypatch):
    """#2: while another period is being pulled, a request the held pull covers is answered at once."""
    import threading
    _ctx_for(ctx, NOW - timedelta(days=1), NOW, now=NOW)
    started, release = threading.Event(), threading.Event()
    real = workbench_store.open_period

    def slow_open(ctx, **kw):
        started.set()
        release.wait(5)
        return real(ctx, **kw)
    monkeypatch.setattr(workbench_store, "open_period", slow_open)
    t = threading.Thread(target=_ctx_for, args=(ctx, NOW - timedelta(days=7), NOW), kwargs={"now": NOW})
    t.start()
    assert started.wait(5)
    done = threading.Event()
    threading.Thread(target=lambda: (_ctx_for(ctx, NOW - timedelta(hours=2), NOW, now=NOW), done.set())).start()
    assert done.wait(2)  # not held up by the 7-day pull
    release.set()
    t.join(5)


def test_pull_shares_the_interactive_lock(ctx, pulls):
    """Security review: the workbench's pull and the lateral page's pulls share one lock."""
    import threading
    done = threading.Event()
    with ondemand.INTERACTIVE_PULL:
        t = threading.Thread(target=lambda: (_ctx_for(ctx, NOW - timedelta(days=1), NOW, now=NOW), done.set()))
        t.start()
        assert not done.wait(0.5) and pulls["opened"] == []
    assert done.wait(5) and len(pulls["opened"]) == 1
    t.join(5)


# ── a period older than the kept traffic, with the archive on (6.5.0 B1) ────

@pytest.fixture
def archive(monkeypatch):
    """A fake archive: `earliest` is where its first day starts; reading it is recorded."""
    from contextlib import contextmanager

    from illumio_ops.services import archive_read
    log = {"earliest": None, "read": [], "closed": 0, "missing": [], "days": ["2026-10-01", "2026-10-02"]}
    monkeypatch.setattr(archive_read, "earliest",
                        lambda ctx, kind, now: log["earliest"] or archive_read.floors(ctx, now)[kind])

    @contextmanager
    def fake_period(ctx, *, start, end, now=None, kinds=("flows", "events")):
        log["read"].append((start, end, kinds))
        try:
            yield archive_read.ArchiveResult(ctx=ctx, archived_days={"flows": log["days"]},
                                             missing_days={"flows": log["missing"]}, rows=7, unreadable=1,
                                             unread_from=None)
        finally:
            log["closed"] += 1
    monkeypatch.setattr(archive_read, "archive_period", fake_period)
    return log


def _full(tmp_path):
    return configured_ctx(tmp_path, mode="full", archive={"enabled": True, "retention_days": 0})


OLD = NOW - timedelta(days=40)


def test_period_before_retention_is_read_from_the_archive_not_the_pce(tmp_path, pulls, archive):
    c = _full(tmp_path)
    archive["earliest"] = OLD - timedelta(days=5)
    _, info = _ctx_for(c, OLD, OLD + timedelta(days=2), now=NOW)
    assert pulls["opened"] == [] and [k for _, _, k in archive["read"]] == [("flows",)]
    assert info.source == "archive" and info.rows == 7 and info.unreadable == 1
    assert (info.archive_first, info.archive_last, info.archive_days) == ("2026-10-01", "2026-10-02", 2)
    assert info.missing_days == []
    _ctx_for(c, OLD, OLD + timedelta(days=2), now=NOW + timedelta(minutes=1))  # held like a pull: read once
    assert len(archive["read"]) == 1 and archive["closed"] == 0
    workbench_store.drop()
    assert archive["closed"] == 1


def test_archive_days_missing_are_said_not_taken_as_complete(tmp_path, pulls, archive):
    c = _full(tmp_path)
    archive["earliest"], archive["missing"] = OLD - timedelta(days=5), ["2026-09-21"]
    _, info = _ctx_for(c, OLD, OLD + timedelta(days=2), now=NOW)
    assert info.source == "archive" and info.missing_days == ["2026-09-21"]


def test_archive_that_does_not_reach_the_period_leaves_the_pce_pull(tmp_path, pulls, archive):
    c = _full(tmp_path)
    archive["earliest"] = OLD + timedelta(days=1)  # starts after the period does
    _, info = _ctx_for(c, OLD, OLD + timedelta(days=2), now=NOW)
    assert archive["read"] == [] and len(pulls["opened"]) == 1 and info.source == "pce"


def test_archive_off_leaves_the_pce_pull(tmp_path, pulls, archive):
    c = configured_ctx(tmp_path, mode="full")
    archive["earliest"] = OLD - timedelta(days=5)
    _, info = _ctx_for(c, OLD, OLD + timedelta(days=2), now=NOW)
    assert archive["read"] == [] and len(pulls["opened"]) == 1 and info.source == "pce"


def test_lightweight_mode_never_reads_the_archive(ctx, pulls, archive):
    archive["earliest"] = OLD - timedelta(days=5)
    _, info = _ctx_for(ctx, OLD, OLD + timedelta(days=2), now=NOW)
    assert archive["read"] == [] and info.source == "pce"
