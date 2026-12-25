"""A system alert whose state ends says so, once, to whoever was told of it (6.31.0). The first test is .106's outage of
2026-12-25: a PCE that did not answer for a quarter of an hour was five alerts in four messages, and nothing said that it
was over or that the data of that time had been collected after all."""
import json
from dataclasses import replace
from datetime import timedelta

import pytest

from illumio_ops.domain.values import IngestSource
from illumio_ops.services.alerts import dispatch
from illumio_ops.services.alerts.channels import SendResult
from illumio_ops.services.alerts.dispatch import run_dispatch
from illumio_ops.services.alerts.evaluate import evaluate_system
from illumio_ops.services.alerts.system import GapMark
from illumio_ops.services.alerts.views import AlertQuery, alert_detail, list_alerts
from illumio_ops.store import alerts as store
from illumio_ops.store.flowdb import ingest_state
from tests.services.collect.conftest import NOW, PCE, configured_ctx, minutes
from tests.store.test_alert_store import trig

SOURCES = (IngestSource.EVENTS, IngestSource.TRAFFIC)


@pytest.fixture
def ctx(tmp_path):
    c = configured_ctx(tmp_path)

    def on(d):
        d["display"].update(language="zh_TW", timezone="Asia/Taipei")
        d["alerts"]["channels"]["line"].update(enabled=True, access_token="t", target_id="U1")
    c.settings.update(c.settings.current().revision, on)
    collect(c, NOW, ok=True)
    evaluate_system(c, now=NOW)
    return c


@pytest.fixture
def sent(monkeypatch):
    out = []

    def send(kind, channels, message):
        out.append(message.text)
        return SendResult(ok=True, error=None)
    monkeypatch.setattr(dispatch, "send", send)
    return out


def probe(ctx, at, failing=0, since=None):
    """The stored health check: `failing` in a row, or passing."""
    results = [{"name": "noop", "ok": not failing, "status": None, "category": "refused", "detail_key": "probe_transport_refused"}]
    with ctx.db() as conn:
        conn.execute("DELETE FROM pce_probe")
        conn.execute("INSERT INTO pce_probe (id, checked_at, results_json, pce_url, org_id, consecutive_failures, since) "
                     "VALUES (1, ?, ?, ?, ?, ?, ?)", (at.isoformat(), json.dumps(results), PCE["url"], PCE["org_id"], failing,
                                                     (since or at).isoformat()))


def collect(ctx, at, *, ok, sources=SOURCES):
    with ctx.flows().connect() as conn:
        for s in sources:
            state = ingest_state.get(conn, s)
            start = state.watermark if state and state.watermark else at - minutes(5)
            if ok:
                ingest_state.resolve_failed_gaps(conn, s, start, at, at)
                ingest_state.mark_ok(conn, s, at, watermark=at, rows=1)
            else:
                ingest_state.record_gap(conn, s, start, at, "failed", "refused", at)
                ingest_state.mark_failed(conn, s, at, "PCE request /events failed: refused")


def step(ctx, at):
    evaluate_system(ctx, now=at)
    run_dispatch(ctx, now=at)


def alerts(ctx):
    with ctx.db() as conn:
        return conn.execute("SELECT * FROM alerts ORDER BY id").fetchall()


def test_an_outage_is_one_alert_and_the_word_that_it_is_over(ctx, sent):
    down = NOW + minutes(10)
    for i in range(4):  # 10, 15, 20 and 25 minutes in: the PCE does not answer, and nothing can be collected
        at = down + minutes(5 * i)
        probe(ctx, at, failing=i + 1, since=down)
        collect(ctx, at, ok=False)
        step(ctx, at + minutes(1))
    assert len(sent) == 1 and "PCE 健康檢查" in sent[0] and [r["subject_key"] for r in alerts(ctx)] == ["pce_health"]
    up = down + minutes(20)
    probe(ctx, up, since=up)
    step(ctx, up + minutes(1))  # it answers; what it could not give meanwhile is still missing
    collect(ctx, up + minutes(2), ok=True)
    step(ctx, up + minutes(3))
    assert len(sent) == 1       # one good check: it waits for the second, as it did for the second bad one
    probe(ctx, up + minutes(5), since=up)
    step(ctx, up + minutes(6))
    [_, over] = sent
    assert "已恢復" in over.splitlines()[0]
    assert "2026-10-24 20:10 到 20:30" in over and "共 20 分鐘" in over and "都已補齊" in over
    assert "→" not in over  # nothing is left to do
    for i in range(3):
        step(ctx, up + timedelta(hours=1, minutes=i))
    assert len(sent) == 2
    [a] = list_alerts(ctx, AlertQuery(), now=up + timedelta(hours=2)).items
    assert a.recovered_at == up and not a.ongoing and "共 20 分鐘" in a.recovered
    assert [(d.about, d.status) for d in a.deliveries] == [("alert", "sent"), ("recovery", "sent")]


def test_while_it_goes_on_the_alert_says_so(ctx, sent):
    probe(ctx, NOW + minutes(5), failing=2, since=NOW)
    step(ctx, NOW + minutes(5))
    [a] = alerts(ctx)
    assert alert_detail(ctx, a["id"]).ongoing and alert_detail(ctx, a["id"]).recovered is None


def test_a_collection_that_fails_by_itself_has_its_own_end(ctx, sent):
    probe(ctx, NOW + minutes(14), since=NOW - timedelta(days=1))
    for i in range(3):
        collect(ctx, NOW + minutes(5 * i + 5), ok=False, sources=[IngestSource.EVENTS])
    step(ctx, NOW + minutes(16))
    assert [r["subject_key"] for r in alerts(ctx)] == ["collection_failing:events"]
    collect(ctx, NOW + minutes(20), ok=True)
    step(ctx, NOW + minutes(21))
    assert "已恢復" in sent[1] and "都已補齊" in sent[1] and len(sent) == 2


def test_a_pce_back_while_nothing_can_be_collected_is_over_and_the_collection_is_an_alert(ctx, sent):
    """The PCE answers again and refuses the key: the first trouble is over, and there is another."""
    for i in range(3):
        at = NOW + minutes(5 * i + 5)
        probe(ctx, at, failing=i + 1, since=NOW + minutes(5))
        collect(ctx, at, ok=False)
        step(ctx, at)
    up = NOW + minutes(20)
    probe(ctx, up, since=up)
    step(ctx, up)
    assert [r["subject_key"] for r in alerts(ctx)] == ["pce_health"] and len(sent) == 1  # their next turn may go well
    probe(ctx, up + minutes(15), since=up)
    step(ctx, up + minutes(16))
    step(ctx, up + minutes(17))  # the PCE's alert stands no more: what still fails is the collections' own
    assert sorted(r["subject_key"] for r in alerts(ctx)) == ["collection_failing:events", "collection_failing:traffic", "pce_health"]
    over = next(t for t in sent if "已恢復" in t)
    assert "還有資料沒補齊" in over


def test_a_state_said_again_after_its_cooldown_ends_once_from_when_it_began(ctx, sent):
    for hour in (1, 3, 5):
        at = NOW + timedelta(hours=hour)
        probe(ctx, at, failing=hour * 12, since=NOW + minutes(30))
        step(ctx, at)
    assert len(sent) == 3
    up = NOW + timedelta(hours=6)
    probe(ctx, up + minutes(5), since=up)
    collect(ctx, up, ok=True)
    step(ctx, up + minutes(5))
    assert len(sent) == 4 and "共 5 小時 30 分鐘" in sent[3]
    assert {r["recovered_at"] for r in alerts(ctx)} == {up.isoformat()}


def test_the_same_trouble_again_after_its_end_is_news(ctx, sent):
    """Within the hour its rule stays quiet about the same thing: but it has been said to be over."""
    def down_and_up(at):
        probe(ctx, at + minutes(5), failing=2, since=at)
        step(ctx, at + minutes(5))
        probe(ctx, at + minutes(20), since=at + minutes(10))
        collect(ctx, at + minutes(20), ok=True)
        step(ctx, at + minutes(20))
    down_and_up(NOW)
    down_and_up(NOW + minutes(25))
    assert ["已恢復" in t for t in sent] == [False, True, False, True]


def test_a_pce_whose_alert_only_records_does_not_keep_the_collections_quiet(ctx, sent):
    def record_only(d):
        for r in d["alerts"]["rules"]:
            if r.get("check") == "pce_health":
                r["notify"] = False
    ctx.settings.update(ctx.settings.current().revision, record_only)
    for i in range(3):
        at = NOW + minutes(5 * i + 5)
        probe(ctx, at, failing=i + 1, since=NOW + minutes(5))
        collect(ctx, at, ok=False)
        step(ctx, at)
    assert len(sent) == 1 and "收集" in sent[0]


def test_nobody_is_told_of_the_end_of_what_nobody_was_told_of(ctx, sent):
    def record_only(d):
        for r in d["alerts"]["rules"]:
            if r["type"] == "system":
                r["notify"] = False
    ctx.settings.update(ctx.settings.current().revision, record_only)
    probe(ctx, NOW + minutes(5), failing=2, since=NOW)
    step(ctx, NOW + minutes(5))
    probe(ctx, NOW + minutes(15), since=NOW + minutes(10))
    collect(ctx, NOW + minutes(15), ok=True)
    step(ctx, NOW + minutes(16))
    [a] = alerts(ctx)
    assert sent == [] and a["recovered_at"] and not a["ongoing"]


def test_an_alert_still_waiting_for_its_channel_goes_out_with_its_end(ctx, monkeypatch):
    texts, works = [], [False]

    def send(kind, channels, message):
        if works[0]:
            texts.append(message.text)
        return SendResult(ok=works[0], error=None if works[0] else "timed out")
    monkeypatch.setattr(dispatch, "send", send)
    probe(ctx, NOW + minutes(5), failing=2, since=NOW)
    step(ctx, NOW + minutes(5))
    probe(ctx, NOW + minutes(30), since=NOW + minutes(20))
    collect(ctx, NOW + minutes(30), ok=True)
    step(ctx, NOW + minutes(31))
    works[0] = True
    run_dispatch(ctx, now=NOW + minutes(60))
    [text] = texts
    assert "PCE 健康檢查" in text and "[已恢復]" in text


def test_the_word_that_it_is_over_never_comes_before_the_word_that_it_began(ctx, monkeypatch):
    """The channel refuses the alert, and works again before the alert's next try: the recovery waited for it."""
    texts, works = [], [False]

    def send(kind, channels, message):
        if works[0]:
            texts.append(message.text)
        return SendResult(ok=works[0], error=None if works[0] else "timed out")
    monkeypatch.setattr(dispatch, "send", send)
    probe(ctx, NOW + minutes(5), failing=2, since=NOW)
    step(ctx, NOW + minutes(5))
    with ctx.db() as conn:
        conn.execute("UPDATE alert_deliveries SET next_attempt_at = ?", ((NOW + minutes(40)).isoformat(),))
    works[0] = True
    probe(ctx, NOW + minutes(30), since=NOW + minutes(20))
    collect(ctx, NOW + minutes(30), ok=True)
    step(ctx, NOW + minutes(31))
    assert texts == []
    run_dispatch(ctx, now=NOW + minutes(41))
    [text] = texts
    assert text.index("PCE 健康檢查") < text.index("[已恢復]")


def test_a_recovery_waits_for_the_alert_of_whichever_rule_said_so(ctx, monkeypatch):
    """Two rules watch the same thing; the recovery is the last one's, and the other's alert still waits for its try."""
    texts = []
    monkeypatch.setattr(dispatch, "send", lambda kind, channels, m: (texts.append(m.text), SendResult(ok=True, error=None))[1])

    def twice(d):
        rule = next(r for r in d["alerts"]["rules"] if r.get("check") == "pce_health")
        d["alerts"]["rules"].append(rule | {"id": "f" * 32, "name": "second", "pack_key": None})
    ctx.settings.update(ctx.settings.current().revision, twice)
    probe(ctx, NOW + minutes(5), failing=2, since=NOW)
    evaluate_system(ctx, now=NOW + minutes(5))
    first, last = alerts(ctx)
    with ctx.db() as conn:
        conn.execute("UPDATE alert_deliveries SET next_attempt_at = ? WHERE alert_id = ?", ((NOW + minutes(40)).isoformat(), first["id"]))
        conn.execute("UPDATE alert_deliveries SET status = 'sent' WHERE alert_id = ?", (last["id"],))
    probe(ctx, NOW + minutes(30), since=NOW + minutes(20))
    collect(ctx, NOW + minutes(30), ok=True)
    step(ctx, NOW + minutes(31))
    assert texts == []
    run_dispatch(ctx, now=NOW + minutes(41))
    [text] = texts
    assert text.index("PCE 健康檢查") < text.index("[已恢復]")


def test_a_recovery_waits_for_the_collections_turn_and_claims_nothing_it_does_not_know(ctx, sent):
    probe(ctx, NOW + minutes(5), failing=2, since=NOW)
    step(ctx, NOW + minutes(5))
    probe(ctx, NOW + minutes(16), since=NOW + minutes(10))
    step(ctx, NOW + minutes(16))
    assert len(sent) == 1                       # nothing was read since the PCE is back: a moment more
    probe(ctx, NOW + minutes(26), since=NOW + minutes(10))
    step(ctx, NOW + minutes(26))                # a collection every hour: said without a word about the data
    assert len(sent) == 2 and "[已恢復]" in sent[1] and "補齊" not in sent[1]


def test_a_pce_alert_that_reached_nobody_does_not_keep_the_collections_quiet(ctx, sent):
    """No channel was on when the PCE's alert was made; one is turned on while the PCE is still down."""
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["alerts"]["channels"]["line"].update(enabled=False))
    probe(ctx, NOW + minutes(5), failing=2, since=NOW)
    step(ctx, NOW + minutes(5))
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["alerts"]["channels"]["line"].update(enabled=True))
    for m in (5, 10, 15):
        collect(ctx, NOW + minutes(m), ok=False)
    probe(ctx, NOW + minutes(15), failing=9, since=NOW)
    step(ctx, NOW + minutes(16))
    assert any("收集" in t for t in sent), sent


def test_the_word_that_it_is_over_names_what_it_is_about(ctx, sent):
    for m in (5, 10, 15):
        collect(ctx, NOW + minutes(m), ok=False, sources=(IngestSource.TRAFFIC,))
        collect(ctx, NOW + minutes(m), ok=True, sources=(IngestSource.EVENTS,))
    step(ctx, NOW + minutes(16))
    collect(ctx, NOW + minutes(20), ok=True)
    step(ctx, NOW + minutes(21))
    assert "[已恢復]" in sent[-1] and "流量：" in sent[-1]


def test_the_end_of_a_long_outage_is_tried_again_like_any_message(ctx, monkeypatch):
    """A delivery is given up when it is a day old: the word that three days of trouble are over is new, not three days old."""
    monkeypatch.setattr(dispatch, "send", lambda *a: SendResult(ok=True, error=None))
    probe(ctx, NOW + minutes(5), failing=2, since=NOW)
    step(ctx, NOW + minutes(5))
    monkeypatch.setattr(dispatch, "send", lambda *a: SendResult(ok=False, error="timed out"))
    up = NOW + timedelta(days=3)
    probe(ctx, up + minutes(5), since=up)
    collect(ctx, up, ok=True)
    step(ctx, up + minutes(5))
    with ctx.db() as conn:
        rows = [(d["about"], d["status"]) for d in store.deliveries(conn, [alerts(ctx)[0]["id"]])]
    assert rows == [("alert", "sent"), ("recovery", "pending")]


def test_what_is_not_there_any_more_ends_without_a_word(ctx, sent):
    t = replace(trig("channel_failing:teams"), ongoing=True)
    with ctx.db() as conn:  # a channel turned off after its alert
        store.insert_alert(conn, pce_url=PCE["url"], org_id=PCE["org_id"], rule_name="r", pack_key=None, trigger=t, at=NOW,
                           channels=["line"], hold=None)
    run_dispatch(ctx, now=NOW)
    evaluate_system(ctx, now=NOW + minutes(1))
    run_dispatch(ctx, now=NOW + minutes(1))
    [a] = alerts(ctx)
    assert not a["ongoing"] and a["recovered_at"] is None and len(sent) == 1


def test_alerts_from_before_are_left_alone(ctx, sent):
    with ctx.db() as conn:  # as the migration leaves them
        store.insert_alert(conn, pce_url=PCE["url"], org_id=PCE["org_id"], rule_name="r", pack_key=None,
                           trigger=trig("pce_health"), at=NOW - timedelta(days=9), channels=[], hold=None)
    probe(ctx, NOW + minutes(1))
    step(ctx, NOW + minutes(2))
    assert sent == [] and alerts(ctx)[0]["recovered_at"] is None


# ── data lost ──

def lost(ctx):
    return [r["subject_key"] for r in alerts(ctx) if r["subject_key"].startswith("data_loss")]


def test_a_window_read_again_was_not_lost(ctx, sent):
    collect(ctx, NOW + minutes(5), ok=False)
    step(ctx, NOW + minutes(6))
    collect(ctx, NOW + minutes(10), ok=True)
    for i in range(3):
        step(ctx, NOW + timedelta(hours=i + 1))
    assert lost(ctx) == [] and sent == []


def test_a_window_still_missing_an_hour_after_the_collection_went_on_is_lost(ctx, sent):
    with ctx.flows().connect() as conn:
        ingest_state.record_gap(conn, IngestSource.EVENTS, NOW - timedelta(days=9), NOW - timedelta(days=8), "failed", "x", NOW)
    step(ctx, NOW + minutes(5))
    step(ctx, NOW + minutes(50))
    assert lost(ctx) == []
    step(ctx, NOW + minutes(61))
    step(ctx, NOW + timedelta(hours=9))
    assert lost(ctx) == ["data_loss:events:failed"]


def test_while_the_collection_still_fails_nothing_is_called_lost(ctx, sent):
    for i in range(30):
        collect(ctx, NOW + minutes(5 * i + 5), ok=False)
        evaluate_system(ctx, now=NOW + minutes(5 * i + 6))
    assert lost(ctx) == []
    with ctx.db() as conn:  # the mark does not grow with every try: each window holds the one before it
        mark = GapMark.read(store.eval_watermark(conn, "system", pce_url=PCE["url"], org_id=PCE["org_id"]))
    assert len(mark.waiting) == 2 and GapMark.read(mark.text()) == mark and GapMark.read("7") == GapMark(7)
