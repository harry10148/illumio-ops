"""Maintenance windows (6.32.0): what fires meanwhile is recorded and held, its end says it once on each channel, and
what still goes on is sent; and a channel that takes only the more severe alerts."""
from datetime import timedelta

import pytest

from illumio_ops.domain.alerting import Confidence, Recovery, Trigger
from illumio_ops.domain.alertrules import SystemRule
from illumio_ops.domain.values import AlertRuleType, ChannelKind, Severity, SystemCheck
from illumio_ops.services.alerts import dispatch, pauses
from illumio_ops.services.alerts.channels import SendResult
from illumio_ops.services.alerts.dispatch import run_dispatch
from illumio_ops.services.alerts.evaluate import _Recorder
from illumio_ops.services.alerts.pauses import PauseRefused
from illumio_ops.services.alerts.retention import run_alert_retention
from illumio_ops.services.shell import status as shell_status
from illumio_ops.store import alerts as store
from illumio_ops.store import pauses as pause_store
from tests.services.collect.conftest import NOW, PCE, configured_ctx, minutes

H = timedelta(hours=1)
SOON = NOW + minutes(5)
LATER = NOW + minutes(10)


@pytest.fixture
def ctx(tmp_path):
    ctx = configured_ctx(tmp_path)

    def mutate(d):
        ch = d["alerts"]["channels"]
        ch["line"].update(enabled=True, access_token="t", target_id="U1")
        ch["webhook"].update(enabled=True, url="https://hook.example/x")
    ctx.settings.update(ctx.settings.current().revision, mutate)
    return ctx


class Sent:
    def __init__(self):
        self.calls: list = []
        self.ok = True

    def __call__(self, kind, cfg, rendered, *, timeout=10.0):
        self.calls.append((kind, rendered))
        return SendResult(ok=self.ok, error=None if self.ok else "status=500")

    def texts(self, kind=ChannelKind.LINE):
        return [r.text for k, r in self.calls if k is kind]


@pytest.fixture
def sent(monkeypatch):
    s = Sent()
    monkeypatch.setattr(dispatch, "send", s)
    return s


def floor(ctx, channel, severity):
    ctx.settings.update(ctx.settings.current().revision,
                        lambda d: d["alerts"]["channels"][channel].update(min_severity=severity))


def window(ctx, *, start=NOW, end=NOW + 2 * H, keep_critical=False, note="", at=NOW):
    pauses.create(ctx, starts_at=start, ends_at=end, note=note, keep_critical=keep_critical, by="admin", now=at)
    view = pauses.pauses(ctx, now=start)
    return view.running or view.upcoming[0]


def fire(ctx, name="disk", *, at=SOON, severity=Severity.HIGH, subject=None, ongoing=False):
    """As an evaluation records an alert: through the gate, the channels' own severities and the window."""
    rule = SystemRule(id=(name.encode().hex() * 32)[:32], name=name, pack_key=None, enabled=True, notify=True, severity=severity,
                      cooldown_minutes=0, throttle=None, type="system", check=SystemCheck.DISK_LOW)
    rec = _Recorder(ctx, ctx.settings.current(), at)
    rec.record(rule, [Trigger(rule_id=rule.id, rule_type=AlertRuleType.SYSTEM, subject_key=subject or name, severity=severity,
                              first_seen=at, last_seen=at, late=False, message_key="alert_system_disk_low",
                              params={"free": "1 GB", "warn": "10 GB"}, facts={}, evidence=None, confidence=Confidence(),
                              ongoing=ongoing)])
    rec.commit("system", None)
    with ctx.db() as conn:
        return store.last_id_given(conn)


def rows(ctx, alert_id):
    with ctx.db() as conn:
        return [(d["channel"], d["status"], d["about"]) for d in store.deliveries(conn, [alert_id])]


# ── a channel's own lowest severity ──────────────────────────────────────────

def test_a_channel_takes_only_what_is_severe_enough_for_it(ctx, sent):
    floor(ctx, "line", "high")
    low, high = fire(ctx, "a", severity=Severity.MEDIUM), fire(ctx, "b", severity=Severity.HIGH)
    assert rows(ctx, low) == [("line", "below_severity", "alert"), ("webhook", "pending", "alert")]
    assert rows(ctx, high) == [("line", "pending", "alert"), ("webhook", "pending", "alert")]
    run_dispatch(ctx, now=NOW + minutes(6))
    assert len(sent.texts()) == 1 and "] b — " in sent.texts()[0] and "] a — " not in sent.texts()[0]
    assert len(sent.calls) == 2


def test_an_alert_below_every_channel_is_still_an_alert_that_notifies(ctx, sent):
    """The SIEM sends alerts whose rule notifies: a channel's severity is about the channel."""
    floor(ctx, "line", "critical")
    floor(ctx, "webhook", "high")
    a = fire(ctx, severity=Severity.MEDIUM)
    assert [s for _, s, _ in rows(ctx, a)] == ["below_severity", "below_severity"]
    with ctx.db() as conn:
        assert store.get_alert(conn, a, pce_url=PCE["url"], org_id=PCE["org_id"])["notify"] == 1
    run_dispatch(ctx, now=NOW + H)
    assert sent.calls == []


# ── a window ─────────────────────────────────────────────────────────────────

def test_what_fires_in_a_window_is_held_and_said_once_when_it_ends(ctx, sent):
    window(ctx, note="Move  the\nstorage")
    held = [fire(ctx, "disk", subject=f"s{i}") for i in range(3)] + [fire(ctx, "other", severity=Severity.CRITICAL)]
    assert all(s == "paused" for a in held for _, s, _ in rows(ctx, a))
    run_dispatch(ctx, now=NOW + H)
    assert sent.calls == []
    assert shell_status(ctx, now=NOW + H).paused_until == NOW + 2 * H
    assert pauses.pauses(ctx, now=NOW + H).running.held == 4

    run_dispatch(ctx, now=NOW + 2 * H)
    [text] = sent.texts()
    assert "4 alerts were not sent" in text and "1 Critical" in text and "3 High" in text
    assert "disk (3)" in text and "other (1)" in text and "Move the storage" in text
    assert len(sent.calls) == 2  # one message on each channel
    run_dispatch(ctx, now=NOW + 3 * H)
    assert len(sent.calls) == 2
    assert shell_status(ctx, now=NOW + 3 * H).paused_until is None
    after = fire(ctx, "disk", at=NOW + 3 * H, subject="s9")
    assert [s for _, s, _ in rows(ctx, after)] == ["pending", "pending"]


def test_critical_alerts_go_out_all_the_same_when_the_window_keeps_them(ctx, sent):
    window(ctx, keep_critical=True)
    fire(ctx, "a", severity=Severity.HIGH)
    fire(ctx, "b", severity=Severity.CRITICAL)
    run_dispatch(ctx, now=NOW + minutes(6))
    [text] = sent.texts()
    assert "] b — " in text and "] a — " not in text


def test_what_still_goes_on_is_sent_when_the_window_ends_and_only_once(ctx, sent):
    window(ctx)
    for n in range(3):  # said again each time its cooldown ended
        fire(ctx, "pce", at=NOW + n * minutes(20), subject="pce_health:x", ongoing=True)
    run_dispatch(ctx, now=NOW + 2 * H)
    [text] = sent.texts()
    assert text.count("] pce — ") == 1 and "still going on" in text
    assert "not sent" not in text  # nothing else was held: the earlier ones are the same state


def test_what_was_over_again_is_counted_as_such(ctx, sent):
    window(ctx)
    fire(ctx, "pce", subject="pce_health:x", ongoing=True)
    with ctx.db() as conn:
        store.end_ongoing(conn, store.ongoing_alerts(conn, pce_url=PCE["url"], org_id=PCE["org_id"]),
                          Recovery(NOW + minutes(5), NOW + minutes(15), None), NOW + minutes(15))
    run_dispatch(ctx, now=NOW + minutes(16))
    assert sent.calls == []  # nobody was told it began
    run_dispatch(ctx, now=NOW + 2 * H)
    [text] = sent.texts()
    assert "1 alert was not sent" in text and "1 of them has recovered" in text


def test_the_end_of_what_was_said_before_the_window_goes_out_in_it(ctx, sent):
    fire(ctx, "pce", at=NOW - minutes(5), subject="pce_health:x", ongoing=True)
    run_dispatch(ctx, now=NOW - minutes(4))
    window(ctx)
    with ctx.db() as conn:
        store.end_ongoing(conn, store.ongoing_alerts(conn, pce_url=PCE["url"], org_id=PCE["org_id"]),
                          Recovery(NOW - minutes(5), NOW + minutes(15), None), NOW + minutes(15))
    run_dispatch(ctx, now=NOW + minutes(16))
    assert len(sent.texts()) == 2 and "Recovered" in sent.texts()[1]


def test_a_channel_is_told_only_of_what_it_would_have_had(ctx, sent):
    floor(ctx, "line", "high")
    window(ctx)
    fire(ctx, "a", severity=Severity.MEDIUM)
    run_dispatch(ctx, now=NOW + 2 * H)
    assert [k for k, _ in sent.calls] == [ChannelKind.WEBHOOK]


def test_a_window_with_nothing_held_says_nothing(ctx, sent):
    window(ctx)
    run_dispatch(ctx, now=NOW + 3 * H)
    assert sent.calls == [] and pauses.pauses(ctx, now=NOW + 3 * H).past[0].held == 0


def test_the_word_about_a_long_window_is_tried_again_like_any_other(ctx, sent):
    """Old alerts are given up at the first failure (24 hours): what a window held is as old as the window's end."""
    window(ctx, end=NOW + 72 * H)
    a = fire(ctx, "disk")
    sent.ok = False
    run_dispatch(ctx, now=NOW + 72 * H)
    assert ("line", "pending", "pause") in rows(ctx, a)
    sent.ok = True
    run_dispatch(ctx, now=NOW + 72 * H + minutes(2))
    assert ("line", "sent", "pause") in rows(ctx, a) and ("line", "paused", "alert") in rows(ctx, a)


def test_a_word_whose_alerts_were_all_withdrawn_is_not_sent_as_none(ctx, sent):
    window(ctx)
    a = fire(ctx, "disk")
    sent.ok = False
    run_dispatch(ctx, now=NOW + 2 * H)
    with ctx.db() as conn:
        conn.execute("UPDATE alerts SET withdrawn_at = ?", (NOW.isoformat(),))
    sent.ok, sent.calls[:] = True, []
    run_dispatch(ctx, now=NOW + 3 * H)
    assert sent.calls == [] and all(about == "alert" for _, _, about in rows(ctx, a))


def test_an_evaluation_that_records_after_the_end_was_dealt_with_is_not_held_for_good(ctx, sent):
    window(ctx)
    run_dispatch(ctx, now=NOW + 2 * H)
    late = fire(ctx, "disk", at=NOW + 2 * H - minutes(1))
    assert [s for _, s, _ in rows(ctx, late)] == ["pending", "pending"]


def test_the_webhook_entry_for_what_was_held_names_no_alert(ctx, sent):
    window(ctx)
    fire(ctx, "disk")
    run_dispatch(ctx, now=NOW + 2 * H)
    [payload] = [r.payload for k, r in sent.calls if k is ChannelKind.WEBHOOK]
    [entry] = payload["alerts"]
    assert entry["id"] is None and entry["status"] == "held" and entry["facts"]["held"] == 1
    assert entry["facts"]["severities"] == {"high": 1}


# ── keeping them ─────────────────────────────────────────────────────────────

def refused(call):
    with pytest.raises(PauseRefused) as e:
        call()
    return e.value.reason


def test_what_is_refused(ctx):
    def make(s, e):
        return lambda: pauses.create(ctx, starts_at=s, ends_at=e, note="", keep_critical=True, by="a", now=NOW)

    assert refused(make(None, NOW)) == "over"
    assert refused(make(NOW + 2 * H, NOW + H)) == "order"
    assert refused(make(None, NOW + timedelta(days=7, minutes=1))) == "too_long"
    assert refused(make(NOW + timedelta(days=91), NOW + timedelta(days=91, hours=1))) == "too_far"
    window(ctx, start=NOW + 4 * H, end=NOW + 6 * H)
    assert refused(make(None, NOW + 5 * H)) == "overlaps"
    make(None, NOW + 4 * H)()   # up to the other's beginning is no overlap
    make(NOW + 6 * H, NOW + 7 * H)()
    assert [p.starts_at for p in pauses.pauses(ctx, now=NOW).upcoming] == [NOW + 4 * H, NOW + 6 * H]


def test_one_that_runs_is_made_longer_and_keeps_its_beginning(ctx):
    p = window(ctx)
    pauses.change(ctx, p.id, starts_at=NOW + H, ends_at=NOW + 5 * H, note="more", keep_critical=True, version=p.version, now=NOW + H)
    now = pauses.pauses(ctx, now=NOW + H).running
    assert (now.starts_at, now.ends_at, now.note, now.keep_critical) == (NOW, NOW + 5 * H, "more", True)
    assert refused(lambda: pauses.change(ctx, p.id, starts_at=None, ends_at=NOW + 6 * H, note="", keep_critical=True,
                                         version=p.version, now=NOW + H)) == "changed"
    window(ctx, start=NOW + 6 * H, end=NOW + 7 * H, at=NOW + H)
    assert refused(lambda: pauses.change(ctx, p.id, starts_at=None, ends_at=NOW + 7 * H, note="", keep_critical=True,
                                         version=now.version, now=NOW + H)) == "overlaps"
    assert refused(lambda: pauses.change(ctx, p.id, starts_at=None, ends_at=NOW + 9 * H, note="", keep_critical=True,
                                         version=now.version, now=NOW + 5 * H)) == "ended"


def test_ending_one_early_tells_at_once_and_one_not_begun_goes_away(ctx, sent):
    p = window(ctx)
    window(ctx, start=NOW + 4 * H, end=NOW + 6 * H)
    fire(ctx, "disk")
    pauses.end(ctx, p.id, by="root", now=NOW + H)
    run_dispatch(ctx, now=NOW + H)
    assert len(sent.texts()) == 1
    view = pauses.pauses(ctx, now=NOW + H)
    assert view.running is None and view.past[0].ended_by == "root" and view.past[0].ends_at == NOW + H
    assert refused(lambda: pauses.end(ctx, p.id, by="root", now=NOW + H)) == "ended"
    [planned] = view.upcoming
    pauses.end(ctx, planned.id, by="root", now=NOW + H)
    assert pauses.pauses(ctx, now=NOW + H).upcoming == []
    with pytest.raises(LookupError):
        pauses.end(ctx, planned.id, by="root", now=NOW + H)


def test_old_windows_go_with_the_alerts_of_their_time(ctx, sent):
    window(ctx)
    fire(ctx, "disk")
    run_dispatch(ctx, now=NOW + 2 * H)
    run_alert_retention(ctx, now=NOW + timedelta(days=89))
    assert len(pauses.pauses(ctx, now=NOW + timedelta(days=89)).past) == 1
    run_alert_retention(ctx, now=NOW + timedelta(days=91))
    assert pauses.pauses(ctx, now=NOW + timedelta(days=91)).past == []


def test_deliveries_from_before_are_kept_by_the_migration(tmp_path, monkeypatch):
    from illumio_ops.store import db
    conn = db.connect(tmp_path / "old.sqlite")
    migrations = db._migrations()
    monkeypatch.setattr(db, "_migrations", lambda package=None: migrations[:28])
    db.migrate(conn)
    conn.execute("INSERT INTO alerts (id, pce_url, org_id, rule_id, rule_type, rule_name, severity, subject_key, fired_at, first_seen, "
                 "last_seen, late, notify, message_key, params_json, facts_json, confidence_json) VALUES (7, 'u', '1', 'r', 'system', "
                 "'n', 'high', 's', ?, ?, ?, 0, 1, 'k', '{}', '{}', '{}')", (NOW.isoformat(),) * 3)
    conn.execute("INSERT INTO alert_deliveries (id, alert_id, channel, status, attempts, sent_at, about) "
                 "VALUES (3, 7, 'line', 'sent', 2, ?, 'recovery')", (NOW.isoformat(),))
    conn.commit()
    monkeypatch.undo()
    db.migrate(conn)
    [d] = conn.execute("SELECT * FROM alert_deliveries").fetchall()
    assert (d["id"], d["alert_id"], d["channel"], d["status"], d["attempts"], d["about"], d["pause_id"]) == (3, 7, "line", "sent", 2, "recovery", None)
    conn.execute("DELETE FROM alerts")  # still goes with its alert
    assert conn.execute("SELECT COUNT(*) FROM alert_deliveries").fetchone()[0] == 0


def test_windows_saved_at_once_cannot_both_be_taken(ctx):
    with ctx.db() as conn:
        one = pause_store.create(conn, starts_at=NOW, ends_at=NOW + H, note="", keep_critical=True, by="a", at=NOW)
        two = pause_store.create(conn, starts_at=NOW, ends_at=NOW + H, note="", keep_critical=True, by="b", at=NOW)
    assert one is not None and two is None


def test_the_alerts_page_shows_what_was_held_and_its_summary(ctx, sent):
    from illumio_ops.services.alerts.views import alert_detail
    window(ctx)
    a = fire(ctx, "disk")
    run_dispatch(ctx, now=NOW + 2 * H)
    shown = {(d.channel, d.status, d.about) for d in alert_detail(ctx, a).deliveries}
    assert shown == {("line", "paused", "alert"), ("webhook", "paused", "alert"), ("line", "sent", "pause"), ("webhook", "sent", "pause")}


# ── independent review, 2026-12-26 ───────────────────────────────────────────

def end_all(ctx, began, ended):
    with ctx.db() as conn:
        store.end_ongoing(conn, store.ongoing_alerts(conn, pce_url=PCE["url"], org_id=PCE["org_id"]), Recovery(began, ended, None), ended)


def test_a_state_that_ended_and_began_again_in_a_window_was_two(ctx, sent):
    window(ctx)
    fire(ctx, "pce", at=NOW + minutes(5), subject="pce_health:x", ongoing=True)
    end_all(ctx, NOW + minutes(5), NOW + minutes(15))
    fire(ctx, "pce", at=NOW + minutes(40), subject="pce_health:x", ongoing=True)
    run_dispatch(ctx, now=NOW + 2 * H)
    [text] = sent.texts()
    assert "] pce — " in text and "1 alert was not sent" in text and "1 of them has recovered" in text


def test_many_held_alerts_are_settled_quickly(ctx, sent):
    import time
    window(ctx, end=NOW + 72 * H)
    first = fire(ctx, "disk")
    with ctx.db() as conn:
        conn.execute("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 20000) "
                     "INSERT INTO alert_deliveries (alert_id, channel, status, attempts, pause_id) SELECT ?, 'line', 'paused', 0, "
                     "(SELECT id FROM notification_pauses) FROM n", (first,))
    began = time.monotonic()
    run_dispatch(ctx, now=NOW + 72 * H)
    assert time.monotonic() - began < 5 and len(sent.texts()) == 1  # each is not compared with all the others


def test_the_id_of_a_canceled_window_is_not_given_again(ctx):
    a = window(ctx, start=NOW + H, end=NOW + 2 * H)
    pauses.end(ctx, a.id, by="x", now=NOW)
    b = window(ctx, start=NOW + H, end=NOW + 2 * H)
    assert b.id != a.id


def test_what_is_held_outlives_a_short_retention_until_it_is_said(ctx, sent):
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["alerts"].update(retention_days=1))
    window(ctx, end=NOW + 72 * H)
    a = fire(ctx, "disk")
    run_alert_retention(ctx, now=NOW + 48 * H)
    sent.ok = False
    run_dispatch(ctx, now=NOW + 72 * H)
    run_alert_retention(ctx, now=NOW + 72 * H + minutes(1))  # the word waits for its next try
    sent.ok = True
    run_dispatch(ctx, now=NOW + 72 * H + minutes(5))
    assert "1 alert was not sent" in sent.texts()[-1]
    run_alert_retention(ctx, now=NOW + 73 * H)
    assert rows(ctx, a) == []


def test_the_word_about_a_window_is_never_what_a_full_message_leaves_out(ctx, sent):
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["alerts"]["channels"]["teams"].update(
        enabled=True, webhook_url="https://teams.example/x"))
    window(ctx)
    fire(ctx, "held")
    for i in range(12):
        fire(ctx, "later", at=NOW + 2 * H, subject=f"s{i}")
    run_dispatch(ctx, now=NOW + 2 * H)
    [card] = [r.card for k, r in sent.calls if k is ChannelKind.TEAMS]
    assert "1 alert was not sent" in str(card) and "Maintenance over" in str(card)


def test_a_window_made_longer_while_its_end_was_being_dealt_with_stays_one(ctx):
    p = window(ctx)
    with ctx.db() as conn:
        assert [r["id"] for r in pause_store.to_settle(conn, NOW + 2 * H)] == [p.id]
    pauses.change(ctx, p.id, starts_at=None, ends_at=NOW + 4 * H, note="", keep_critical=True, version=p.version, now=NOW + 2 * H - minutes(1))
    with ctx.db() as conn:
        assert not pause_store.settle(conn, p.id, NOW + 2 * H)  # it runs until four now
    assert shell_status(ctx, now=NOW + 3 * H).paused_until == NOW + 4 * H


def test_one_already_dealt_with_is_not_made_longer(ctx, sent):
    p = window(ctx)
    run_dispatch(ctx, now=NOW + 2 * H)
    assert refused(lambda: pauses.change(ctx, p.id, starts_at=None, ends_at=NOW + 4 * H, note="", keep_critical=True,
                                         version=p.version, now=NOW + 2 * H - minutes(1))) == "ended"


def speaks_for_collections(ctx, monkeypatch, severity, *, at=LATER):
    """Whether the PCE alert that stands keeps a collection's failure of this severity unsaid."""
    from illumio_ops.services.alerts import evaluate
    seen = []
    monkeypatch.setattr(evaluate, "evaluate_system_rule", lambda rule, facts, now: seen.append(facts.pce_told) or [])

    def rules(d):
        d["alerts"]["rules"] = [r | {"severity": severity} for r in d["alerts"]["rules"] if r.get("check") == "collection_failing"]
    ctx.settings.update(ctx.settings.current().revision, rules)
    evaluate.evaluate_system(ctx, now=at)
    [told] = seen
    return told


@pytest.mark.parametrize(("severity", "keeps", "speaks"), [("critical", True, False), ("critical", False, True), ("high", True, True)])
def test_a_held_pce_alert_speaks_only_for_what_would_be_held_with_it(ctx, sent, monkeypatch, severity, keeps, speaks):
    """A collection's failure is not said beside "the PCE does not answer"; when that is held and the failure would go
    out, nobody would be told anything."""
    window(ctx, keep_critical=keeps)
    fire(ctx, "pce", subject="pce_health", ongoing=True)
    assert speaks_for_collections(ctx, monkeypatch, severity) is speaks


def test_a_pce_alert_speaks_only_where_it_went(ctx, sent, monkeypatch):
    """LINE takes critical alerts only and was not told of the PCE: a critical failure to collect is news there."""
    floor(ctx, "line", "critical")
    fire(ctx, "pce", subject="pce_health", ongoing=True)
    assert speaks_for_collections(ctx, monkeypatch, "critical") is False
    assert speaks_for_collections(ctx, monkeypatch, "high") is True  # that would go where the PCE's went


def test_what_a_window_held_does_not_speak_for_anything_after_it(ctx, sent, monkeypatch):
    window(ctx)
    for n in range(2):
        last = fire(ctx, "pce", at=NOW + n * minutes(20), subject="pce_health", ongoing=True)
    run_dispatch(ctx, now=NOW + 2 * H)
    with ctx.db() as conn:  # and what was released could not be sent at all
        conn.execute("UPDATE alert_deliveries SET status = 'failed' WHERE alert_id = ?", (last,))
    assert speaks_for_collections(ctx, monkeypatch, "high", at=NOW + 3 * H) is False


def test_a_state_said_again_right_after_the_window_is_sent_once(ctx, sent):
    window(ctx)
    fire(ctx, "pce", subject="pce_health:x", ongoing=True)
    fire(ctx, "pce", at=NOW + 2 * H + timedelta(seconds=1), subject="pce_health:x", ongoing=True)  # before the end is dealt with
    run_dispatch(ctx, now=NOW + 2 * H + minutes(1))
    [text] = sent.texts()
    assert text.count("] pce — ") == 1 and "not sent" not in text


def test_a_window_outlives_a_short_retention_until_its_word_is_sent(ctx, sent):
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["alerts"].update(retention_days=1))
    window(ctx)
    fire(ctx, "disk")
    sent.ok = False
    run_dispatch(ctx, now=NOW + 2 * H)
    run_alert_retention(ctx, now=NOW + 72 * H)  # the service was stopped for three days
    sent.ok = True
    run_dispatch(ctx, now=NOW + 72 * H + minutes(5))
    assert "1 alert was not sent" in sent.texts()[-1]


def test_one_rule_is_named_once_whatever_it_said(ctx, sent):
    window(ctx)
    for i, key in enumerate(("alert_system_disk_low", "alert_system_job_failing", "alert_system_disk_low")):
        a = fire(ctx, "disk", subject=f"s{i}")
        with ctx.db() as conn:
            conn.execute("UPDATE alerts SET message_key = ? WHERE id = ?", (key, a))
    run_dispatch(ctx, now=NOW + 2 * H)
    assert "Rules: disk (3)." in sent.texts()[0]
