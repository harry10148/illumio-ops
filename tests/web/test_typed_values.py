"""web/src/time.ts and typed.ts, run by Node (which strips the types): what a typed time, number or list means."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "web" / "src"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="needs Node 22")


def run(script: str, tz: str = "UTC"):
    code = f'''import {{ setDisplayZone, fromLocalInput, toLocalInput, zoneName }} from "{WEB}/time.ts";
import {{ parseNumber, splitList, splitLines }} from "{WEB}/typed.ts";
import {{ endDays, fromLocalIn, sameClock, skippedDate }} from "{WEB}/pages/schedules/zoned.ts";
console.log(JSON.stringify((() => {{ {script} }})()));'''
    out = subprocess.run([NODE, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", code],
                         capture_output=True, text=True, timeout=60, check=True, env={"TZ": tz, "PATH": "/usr/bin:/bin"})
    return json.loads(out.stdout)


@pytest.mark.parametrize("browser", ["UTC", "Asia/Taipei", "America/New_York"])
@pytest.mark.parametrize(("zone", "local", "instant"), [
    ("Asia/Taipei", "2026-12-25T09:00", "2026-12-25T01:00:00.000Z"),
    ("+08:00", "2026-12-25T09:00", "2026-12-25T01:00:00.000Z"),
    ("-03:30", "2026-12-25T23:45", "2026-12-26T03:15:00.000Z"),
    ("Europe/London", "2026-07-01T09:00", "2026-07-01T08:00:00.000Z"),
    ("America/New_York", "2026-03-08T02:30", None),                         # skipped when the clocks go forward
    ("America/New_York", "2026-03-08T03:00", "2026-03-08T07:00:00.000Z"),
    ("America/New_York", "2026-11-01T01:30", "2026-11-01T05:30:00.000Z"),   # there twice: the first
    ("Europe/Berlin", "2026-10-25T02:30", "2026-10-25T00:30:00.000Z"),       # the same east of Greenwich
    ("Europe/Berlin", "2026-03-29T02:30", None),
    ("Australia/Lord_Howe", "2026-04-05T01:45", "2026-04-04T14:45:00.000Z"), # clocks that go back half an hour
    ("Pacific/Kiritimati", "2026-12-25T00:15", "2026-12-24T10:15:00.000Z"),
    ("Asia/Taipei", "", None), ("Asia/Taipei", "2026-13-45T09:00", None),
])
def test_a_typed_time_is_of_the_display_zone_wherever_the_browser_is(browser, zone, local, instant):
    if zone[0] not in "+-" and local:
        assert run(f'return fromLocalIn({local!r}, {zone!r});', browser) == instant  # a schedule's own zone: the same
    assert run(f'setDisplayZone({zone!r}); return fromLocalInput({local!r});', browser) == instant
    if instant:
        assert run(f'setDisplayZone({zone!r}); return toLocalInput({instant!r});', browser) == local


@pytest.mark.parametrize(("a", "b", "same"), [
    ("Asia/Taipei", "UTC+08:00", True), ("UTC", "UTC+00:00", True), ("Asia/Taipei", "Asia/Tokyo", False),
    ("Europe/London", "UTC", False), ("America/New_York", "America/Toronto", True),
])
def test_a_schedule_whose_clock_is_the_displays_own_says_nothing_of_its_zone(a, b, same):
    for month in ("2026-01-15", "2026-07-15"):
        assert run(f'return sameClock("{a}", "{b}", new Date("{month}"));') is same


def test_a_window_past_midnight_ends_on_the_next_day():
    assert run('return endDays(["sat", "sun"], "23:00", "02:30");') == ["sun", "mon"]
    assert run('return endDays(["sat", "sun"], "09:00", "18:00");') == ["sat", "sun"]
    at = 'new Date("2026-01-10")'  # Berlin's clocks skip 02:30 on Sunday 29 March
    assert run(f'return skippedDate(endDays(["sat"], "23:00", "02:30"), "02:30", "Europe/Berlin", {at});') == "2026-03-29"
    assert run(f'return skippedDate(endDays(["sun"], "23:00", "02:30"), "02:30", "Europe/Berlin", {at});') is None


def test_the_zone_has_a_name_to_show():
    assert run('setDisplayZone("Asia/Taipei"); return zoneName();') == "Asia/Taipei"
    assert run('setDisplayZone("+08:00"); return zoneName();') == "UTC+08:00"
    assert run('setDisplayZone(null); return zoneName();', "Asia/Tokyo") == "Asia/Tokyo"


def test_numbers_as_people_type_them():
    typed = ["10", " 10 ", "１０", "0.5", ".5", "0.", "", "  ", "abc", "1,000", "1e3", "-3", "+3", "٣", "1 0"]
    assert run(f"return {json.dumps(typed)}.map(parseNumber);") == [10, 10, 10, .5, .5, None, None, None, None, None, None, -3, 3, None, None]


def test_lists_as_people_paste_them():
    assert run(r'return splitList("a@x, b@x;c@x\nd@x\te@x，f@x、a@x ");') == ["a@x", "b@x", "c@x", "d@x", "e@x", "f@x"]
    assert run(r'return splitLines("C:\\Program Files\\a.exe; b.exe\n c.exe,b.exe\n");') == [r"C:\Program Files\a.exe", "b.exe", "c.exe"]
