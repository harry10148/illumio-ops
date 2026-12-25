"""A pull nobody wants any more stops (6.31.0): a browser tab that asks the workbench for another period stops the
reading of the one it asked for before, before its next piece is read from the PCE, and the throwaway store goes.
Another tab, another user, or another request still waiting for the same period keep it going; a request without a
tab, and the reports, are never stopped."""
import threading
from datetime import timedelta

import pytest

from illumio_ops.services import ondemand, workbench_store
from tests.services.collect.conftest import configured_ctx
from tests.services.test_ondemand import END, NOW, START, FakePce, _hourly, _leftovers


@pytest.fixture
def ctx(tmp_path):
    return configured_ctx(tmp_path, mode="lightweight")


def test_a_pull_stops_before_its_next_piece_once_unwanted_and_leaves_nothing(ctx, monkeypatch):
    fake = FakePce(_hourly)
    monkeypatch.setattr(ondemand, "run_traffic_query", fake)
    asked = {"n": 0}

    def wanted():
        asked["n"] += 1
        return asked["n"] <= 1  # the first piece is wanted; the page asks for another period then
    with pytest.raises(ondemand.Superseded):
        ondemand.open_period(ctx, start=START, end=END, now=NOW, wanted=wanted)
    assert len(fake.payloads) == 1  # the next days were never asked of the PCE
    assert _leftovers(ctx) == []


def test_without_wanted_nothing_stops(ctx, monkeypatch):
    fake = FakePce(_hourly)
    monkeypatch.setattr(ondemand, "run_traffic_query", fake)
    with ondemand.pull_period(ctx, start=START, end=END, now=NOW) as res:  # what reports call
        assert res.rows == 72


def test_the_latest_period_of_a_tab_is_the_one_wanted():
    a, b = ("u1", "tab-a"), ("u1", "tab-b")
    old = workbench_store.asked(a, START, END)
    other_tab = workbench_store.asked(b, START, END)
    other_user = workbench_store.asked(("u2", "tab-a"), START, END)
    assert old()
    same_period = workbench_store.asked(a, START + timedelta(minutes=5), END)  # other conditions, same hours
    assert old() and same_period()
    new = workbench_store.asked(a, START - timedelta(days=3), END)
    assert not old() and not same_period() and new()
    assert other_tab() and other_user()  # another tab, another user: untouched
    assert workbench_store.asked(None, START, END)()  # a request naming no tab is always wanted


@pytest.fixture
def lightweight(tmp_path):
    workbench_store.drop()
    yield configured_ctx(tmp_path, mode="lightweight")
    workbench_store.drop()


def _lease(c, start, end, wanted, out):
    try:
        with workbench_store.lease(c, start, end, now=NOW, wanted=wanted) as (_read, info, _check):
            out.append(info.rows if info else None)
    except ondemand.Superseded:
        out.append("superseded")


def test_a_request_waiting_its_turn_for_a_period_no_longer_asked_does_not_pull(lightweight, monkeypatch):
    opened = []

    def fake_open(ctx, *, start, end, now=None, wanted=None, **kw):
        opened.append((start, end))
        return ondemand.OnDemandResult(ctx=ctx, rows=1, windows=1, truncated=[], earliest=start,
                                       capped_total=False, unread_from=None), lambda: None
    monkeypatch.setattr(workbench_store, "open_period", fake_open)
    tab = ("u1", "tab-q")
    out: list = []
    with ondemand.INTERACTIVE_PULL:  # another pull is running: these wait their turn
        old = workbench_store.asked(tab, START, END)
        t = threading.Thread(target=_lease, args=(lightweight, START, END, old, out))
        t.start()
        workbench_store.asked(tab, START - timedelta(days=1), END)  # the page asks for another period meanwhile
    t.join(5)
    assert out == ["superseded"] and opened == []


def test_a_pull_another_request_still_waits_for_goes_on(lightweight, monkeypatch):
    """The tab that started it asked for another period, but another request (another tab) waits for this one."""
    started, go = threading.Event(), threading.Event()
    checks: list[bool] = []

    def fake_open(ctx, *, start, end, now=None, wanted=None, **kw):
        started.set()
        go.wait(5)
        checks.append(wanted())  # what open_period asks before its next piece
        if not wanted():
            raise ondemand.Superseded
        return ondemand.OnDemandResult(ctx=ctx, rows=7, windows=1, truncated=[], earliest=start,
                                       capped_total=False, unread_from=None), lambda: None
    monkeypatch.setattr(workbench_store, "open_period", fake_open)
    mine, theirs = ("u1", "tab-1"), ("u1", "tab-2")
    out1: list = []
    out2: list = []
    t1 = threading.Thread(target=_lease, args=(lightweight, START, END, workbench_store.asked(mine, START, END), out1))
    t1.start()
    assert started.wait(5)
    t2 = threading.Thread(target=_lease, args=(lightweight, START, END, workbench_store.asked(theirs, START, END), out2))
    t2.start()
    for _ in range(100):  # tab 2's request is registered as waiting for the period
        with workbench_store._lock:
            if len(workbench_store._waiting.get((START, END), [])) == 2:
                break
        threading.Event().wait(0.01)
    workbench_store.asked(mine, START - timedelta(days=2), END)  # tab 1 moves on
    go.set()
    t1.join(5)
    t2.join(5)
    assert checks == [True] and out1 == [7] and out2 == [7]  # read once, for the one still waiting


def test_a_pull_nobody_waits_for_any_more_stops(lightweight, monkeypatch):
    started, go = threading.Event(), threading.Event()

    def fake_open(ctx, *, start, end, now=None, wanted=None, **kw):
        started.set()
        go.wait(5)
        if not wanted():
            raise ondemand.Superseded
        return ondemand.OnDemandResult(ctx=ctx, rows=7, windows=1, truncated=[], earliest=start,
                                       capped_total=False, unread_from=None), lambda: None
    monkeypatch.setattr(workbench_store, "open_period", fake_open)
    tab = ("u1", "tab-x")
    out: list = []
    t = threading.Thread(target=_lease, args=(lightweight, START, END, workbench_store.asked(tab, START, END), out))
    t.start()
    assert started.wait(5)
    workbench_store.asked(tab, START - timedelta(days=2), END)
    go.set()
    t.join(5)
    assert out == ["superseded"]

