"""Times of a rule schedule across zones (6.31.0 review A48–A50): a time typed in a zone is the instant that zone
says, a skipped one is none; the week chart is the window as the engine switches it, drawn on the display zone's
days — Asia/Taipei, UTC and America/New_York, on New York's switch days."""
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from illumio_ops.domain.rule_schedule import (
    Weekly,
    in_window,
    local_instant,
    week_bars,
    zone,
)

NY = "America/New_York"
SPRING = "2027-03-14"  # New York skips 02:00–03:00
FALL = "2026-11-01"    # New York has 01:00–02:00 twice


@pytest.mark.parametrize(("typed", "tz", "want"), [
    ("2027-03-14T02:30", "Asia/Taipei", datetime(2027, 3, 13, 18, 30, tzinfo=UTC)),
    ("2027-03-14T02:30", "UTC", datetime(2027, 3, 14, 2, 30, tzinfo=UTC)),
    ("2027-03-14T01:59", NY, datetime(2027, 3, 14, 6, 59, tzinfo=UTC)),
    ("2027-03-14T03:00", NY, datetime(2027, 3, 14, 7, 0, tzinfo=UTC)),
    ("2026-11-01T01:30", NY, datetime(2026, 11, 1, 5, 30, tzinfo=UTC)),  # the first of the two (EDT)
    ("2026-11-01T02:30", NY, datetime(2026, 11, 1, 7, 30, tzinfo=UTC)),
    ("2027-03-14T02:30", "UTC+05:30", datetime(2027, 3, 13, 21, 0, tzinfo=UTC)),
])
def test_a_typed_time_is_the_instant_its_zone_says(typed, tz, want):
    assert local_instant(typed, tz) == want


@pytest.mark.parametrize("typed", ["2027-03-14T02:00", "2027-03-14T02:30", "2027-03-14T02:59"])
def test_a_time_the_zone_skips_is_none(typed):
    assert local_instant(typed, NY) is None


def test_a_garbled_time_is_none():
    assert local_instant("2027-02-30T10:00", "UTC") is None


def _covered(bars, display, monday):
    """The instants a week's bars cover, as (start, end) pairs: placed by where they sit across their day (a wall-clock
    time the zone has twice would not say which)."""
    tz = zone(display)
    days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    out = []
    for b in bars:
        d = monday + timedelta(days=days.index(b.day))
        lo = datetime.combine(d, datetime.min.time(), tzinfo=tz).astimezone(UTC)
        hi = datetime.combine(d + timedelta(days=1), datetime.min.time(), tzinfo=tz).astimezone(UTC)
        out.append((lo + (hi - lo) * b.left / 100, lo + (hi - lo) * (b.left + b.width) / 100))
    return out


PLANS = [
    Weekly(days=("mon", "wed", "fri"), start="09:00", end="18:00", timezone=NY, action="enable_in_window"),
    Weekly(days=("sun",), start="01:00", end="03:30", timezone=NY, action="disable_in_window"),
    Weekly(days=("sun",), start="02:30", end="04:00", timezone=NY, action="enable_in_window"),  # a skipped start
    Weekly(days=("sat", "sun"), start="22:00", end="06:00", timezone="Asia/Taipei", action="enable_in_window"),
    Weekly(days=("mon",), start="12:00", end="20:00", timezone="UTC", action="enable_in_window"),
    Weekly(days=("sun",), start="00:30", end="01:30", timezone=NY, action="enable_in_window"),  # the repeated hour
]


@pytest.mark.parametrize("display", ["Asia/Taipei", "UTC", NY])
@pytest.mark.parametrize("plan", PLANS, ids=lambda p: f"{p.timezone}-{p.start}-{p.end}")
@pytest.mark.parametrize("week_of", [SPRING, FALL, "2027-03-21"])
def test_the_week_chart_is_where_the_engine_switches(display, plan, week_of):
    """Every minute of the week is inside a bar exactly when the engine's in_window says the window is open."""
    now = datetime.fromisoformat(week_of + "T12:00").replace(tzinfo=ZoneInfo(display))
    local = now.astimezone(zone(display))
    monday = local.date() - timedelta(days=local.weekday())
    bars = week_bars(plan, zone(display), now)
    spans = _covered(bars, display, monday)
    start = datetime.combine(monday, datetime.min.time(), tzinfo=zone(display)).astimezone(UTC)
    end = datetime.combine(monday + timedelta(days=7), datetime.min.time(), tzinfo=zone(display)).astimezone(UTC)
    t = start + timedelta(minutes=5)  # between the minutes a window can flip at
    while t < end:
        inside = any(a <= t < b for a, b in spans)
        assert inside == in_window(plan, t), (t, bars)
        t += timedelta(minutes=10)
    for b in bars:
        assert 0 <= b.left and b.left + b.width <= 100.001


def test_a_window_across_the_display_midnight_is_cut_in_two():
    plan = Weekly(days=("mon",), start="12:00", end="20:00", timezone="UTC", action="enable_in_window")
    now = datetime(2027, 3, 17, 12, tzinfo=UTC)
    bars = week_bars(plan, zone("Asia/Taipei"), now)
    assert [(b.day, b.start, b.end) for b in bars] == [("mon", "20:00", "24:00"), ("tue", "00:00", "04:00")]


def test_new_york_office_hours_move_on_a_utc_chart_when_new_york_changes_its_clocks():
    plan = Weekly(days=("mon",), start="09:00", end="18:00", timezone=NY, action="enable_in_window")
    before = week_bars(plan, zone("UTC"), datetime(2027, 3, 10, tzinfo=UTC))
    after = week_bars(plan, zone("UTC"), datetime(2027, 3, 17, tzinfo=UTC))
    assert [(b.start, b.end) for b in before] == [("14:00", "23:00")]
    assert [(b.start, b.end) for b in after] == [("13:00", "22:00")]


def test_a_skipped_start_opens_at_the_jump():
    plan = Weekly(days=("sun",), start="02:30", end="04:00", timezone=NY, action="enable_in_window")
    bars = week_bars(plan, zone(NY), datetime(2027, 3, 12, tzinfo=UTC))
    assert [(b.day, b.start, b.end) for b in bars] == [("sun", "03:00", "04:00")]
