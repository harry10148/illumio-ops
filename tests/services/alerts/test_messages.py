"""Alert messages per channel: the same facts in five shapes, each within its channel's limit, cut visibly."""
import json
from datetime import UTC, datetime, timedelta, timezone

import pytest

from illumio_ops.domain.values import ChannelKind, Language, Severity
from illumio_ops.services.alerts.messages import AlertView, console_url, render, summary

NOW = datetime(2026, 10, 26, 4, 0, tzinfo=UTC)


def view(i=1, *, late=False, gaps=(), pack_key="rule_agent_tampering", name="", severity=Severity.HIGH, hosts=None):
    return AlertView(id=i, rule_name=name, pack_key=pack_key, severity=severity, subject_key="h", fired_at=NOW,
                     late=late, message_key="alert_event_immediate",
                     params={"event_types": ["agent.tampering"], "hosts": hosts or ["web-01"], "hosts_total": 1},
                     facts={"matches": 3, "threshold": 1},
                     confidence={"incomplete_gaps": [list(g) for g in gaps], "field": None, "covered": None,
                                 "total": None, "latency_seconds": None, "window": None})


def test_line_truncates_with_remaining_count():
    many = [view(i, hosts=["x" * 400]) for i in range(40)]
    r = render(many, ChannelKind.LINE, lang=Language.EN, tz=UTC, console_url=None)
    assert len(r.text) <= 4500
    assert "more alerts" in r.text.splitlines()[-1]  # says what was left out


def test_single_alert_over_the_limit_is_marked_truncated():
    r = render([view(hosts=["y" * 6000])], ChannelKind.LINE, lang=Language.EN, tz=UTC, console_url=None)
    assert len(r.text) <= 4500 and "(truncated)" in r.text


def test_telegram_limit_counts_markup():
    r = render([view(i, hosts=["<b>&" * 300]) for i in range(30)], ChannelKind.TELEGRAM, lang=Language.EN, tz=UTC,
               console_url=None)
    assert len(r.text) <= 3800 and "<b>&<b>" not in r.text  # escaped, and the escaped length is what counts


def test_mail_has_plain_and_html():
    r = render([view(), view(2)], ChannelKind.SMTP, lang=Language.EN, tz=UTC, console_url="https://pce:8443")
    assert r.html and "<html" in r.html and "VEN tampering detected" in r.html and r.text
    assert r.subject.startswith("[illumio-ops] HIGH VEN tampering detected") and "+1" in r.subject


def test_teams_card_caps_items():
    r = render([view(i) for i in range(25)], ChannelKind.TEAMS, lang=Language.EN, tz=UTC, console_url=None)
    body = json.dumps(r.card)
    assert r.card["type"] == "message" and body.count("VEN tampering detected") == 10 and "15 more" in body


def test_webhook_payload_fields():
    r = render([view()], ChannelKind.WEBHOOK, lang=Language.EN, tz=UTC, console_url=None)
    [a] = r.payload["alerts"]
    assert a["id"] == 1 and a["severity"] == "high" and a["rule"] == "VEN tampering detected"
    assert a["facts"] == {"matches": 3, "threshold": 1} and a["late"] is False and r.payload["truncated"] == 0


def test_time_in_display_timezone():
    r = render([view()], ChannelKind.LINE, lang=Language.EN, tz=timezone(timedelta(hours=8)), console_url=None)
    assert "2026-10-26 12:00" in r.text


def test_zh_tw_and_en_rendered():
    zh = render([view()], ChannelKind.LINE, lang=Language.ZH_TW, tz=UTC, console_url=None)
    en = render([view()], ChannelKind.LINE, lang=Language.EN, tz=UTC, console_url=None)
    assert "VEN 遭竄改" in zh.text and "web-01 發生 agent.tampering（3 筆）" in zh.text
    assert "agent.tampering on web-01 (3)" in en.text


def test_late_and_confidence_caveats_shown():
    gap = (NOW - timedelta(minutes=30), NOW, "ingest_failed")
    r = render([view(late=True, gaps=[gap])], ChannelKind.LINE, lang=Language.EN, tz=UTC, console_url=None)
    assert "arrived late" in r.text and "incomplete" in r.text


def test_custom_rule_name_used():
    r = render([view(name="My rule", pack_key=None)], ChannelKind.LINE, lang=Language.EN, tz=UTC, console_url=None)
    assert "My rule" in r.text


def test_console_url_defaults_by_deployment():
    from illumio_ops.settings.schema import PceSettings
    base = {"url": "https://pce.example:8443", "org_id": "1", "api_key": "", "api_secret": "", "console_url": None,
            "verify_tls": True, "events_timeout_seconds": None}
    assert console_url(PceSettings(**base, deployment_type="on_prem")) == "https://pce.example:8443"
    assert console_url(PceSettings(**base, deployment_type="saas")) == "https://console.illum.io"
    custom = base | {"console_url": "https://acme.illumio.ai"}
    assert console_url(PceSettings(**custom, deployment_type="saas")) == "https://acme.illumio.ai"


def test_teams_card_does_not_interpret_markdown_from_alert_data():
    # Hostnames, users and processes come from the PCE; in a Markdown TextBlock "[x](https://evil)" becomes a link.
    r = render([view(hosts=["[click](https://evil.example)"])], ChannelKind.TEAMS, lang=Language.EN, tz=UTC,
               console_url=None)
    blocks = r.card["attachments"][0]["content"]["body"]
    data = [b for b in blocks if "evil.example" in json.dumps(b)]
    assert data and all(b["type"] == "RichTextBlock" and b["inlines"][0]["type"] == "TextRun" for b in data)


def _tamper(**reading):
    v = view()
    return AlertView(**{**v.__dict__, "params": {**v.params, **reading}})


def test_tamper_alert_carries_its_reading_on_every_channel():
    """Spec §6.5.2/§6.5.4: a signal event names process, PID and action; a confirmed one says it has no process
    information; both name the host's pattern (review: stored, never shown)."""
    signal = _tamper(classification="signal", process="nft", pid=4242, actions=["add_rule"], pattern="regular_cycle",
                     has_process_info=True)
    confirmed = _tamper(classification="confirmed", process=None, pid=None, actions=[], pattern="too_few",
                        has_process_info=False)
    for channel in ChannelKind:
        text = json.dumps(render([signal], channel, lang=Language.EN, tz=UTC, console_url=None).__dict__)
        assert "nft" in text and "4242" in text and "Added a rule" in text and "regular cycle" in text, channel
        text = json.dumps(render([confirmed], channel, lang=Language.EN, tz=UTC, console_url=None).__dict__)
        assert "no process information" in text, channel


def test_next_steps_go_with_the_alert_where_there_is_room():
    """Parity audit 2026-11-06 A3: what to do next. Mail, Teams and webhook carry it for every alert; LINE and
    Telegram, short by design, only when the message is about one alert."""
    from illumio_ops.services.alerts.messages import next_steps
    [step] = next_steps(view(), Language.EN)
    assert "restores" in step  # the tampering step: the VEN puts its policy back; the question is who changed it
    mail = render([view(), view(2)], ChannelKind.SMTP, lang=Language.EN, tz=UTC, console_url=None)
    assert mail.text.count(step) == 2 and mail.html.count("restores") == 2
    teams = json.dumps(render([view()], ChannelKind.TEAMS, lang=Language.EN, tz=UTC, console_url=None).card)
    assert "restores" in teams
    hook = render([view()], ChannelKind.WEBHOOK, lang=Language.EN, tz=UTC, console_url=None)
    assert hook.payload["alerts"][0]["next_steps"] == [step]
    assert step in render([view()], ChannelKind.LINE, lang=Language.EN, tz=UTC, console_url=None).text
    assert step not in render([view(), view(2)], ChannelKind.LINE, lang=Language.EN, tz=UTC, console_url=None).text


def _pce_health(params):
    return AlertView(id=1, rule_name="", pack_key="rule_system_pce_health", severity=Severity.HIGH,
                     subject_key="pce_health", fired_at=NOW, late=False, message_key="alert_system_pce_health",
                     params=params, facts=params, confidence={})


def test_pce_health_alert_says_what_the_pce_reported():
    v = _pce_health({"failures": ["health"], "checked_at": NOW.isoformat(), "consecutive": 2, "category": "critical",
                     "detail_key": "probe_health_bad", "http_status": 200,
                     "notes": ["required service(s) are not running: database_monitor"]})
    zh = summary(v, Language.ZH_TW)
    assert "PCE 健康狀態" in zh and "health" not in zh.split("。")[0]  # the probe by name, not its id
    assert "PCE 回報狀態為 critical" in zh and "database_monitor" in zh and "連續 2 次" in zh
    en = summary(v, Language.EN)
    assert "critical" in en and "database_monitor" in en and "2 checks in a row" in en


def test_pce_health_alert_names_the_http_status_of_a_server_error():
    v = _pce_health({"failures": ["noop"], "checked_at": NOW.isoformat(), "consecutive": 3,
                     "category": "server_error", "detail_key": "probe_server_error", "http_status": 503, "notes": []})
    assert "HTTP 503" in summary(v, Language.EN)


def test_pce_health_alert_from_before_the_reasons_still_reads():
    v = _pce_health({"failures": ["health"], "checked_at": NOW.isoformat()})
    assert summary(v, Language.EN).startswith("The PCE health check failed: PCE health")


def test_mail_html_card_per_alert_with_its_severity_in_words_and_colour():
    """The alert email is laid out as the report email is (it was a bare list from 6.0.0 to 6.12.5): a card per
    alert, the severity named in words and its colour on the card's edge, from the report shell's tokens."""
    import re

    from illumio_ops.services.mail_tokens import SEVERITY_BORDER, TOKENS
    alerts = [view(1, severity=Severity.CRITICAL), view(2, severity=Severity.MEDIUM), view(3, severity=Severity.LOW)]
    r = render(alerts, ChannelKind.SMTP, lang=Language.EN, tz=UTC, console_url="https://pce:8443")
    cards = re.findall(r'<div data-severity="(\w+)" style="border-left:4px solid (#[0-9A-Fa-f]{6})', r.html)
    assert cards == [(s.value, TOKENS[SEVERITY_BORDER[s]]) for s in (Severity.CRITICAL, Severity.MEDIUM, Severity.LOW)]
    assert len({colour for _, colour in cards}) == 3
    for word in ("[Critical]", "[Medium]", "[Low]"):
        assert word in r.html
    assert "2026-10-26 04:00" in r.html and 'href="https://pce:8443"' in r.html and "<!DOCTYPE html>" in r.html


def test_mail_html_escapes_what_the_pce_sent():
    r = render([view(hosts=['<img src=x onerror="a">'])], ChannelKind.SMTP, lang=Language.EN, tz=UTC,
               console_url='https://pce"><script>')
    assert "<img" not in r.html and "<script>" not in r.html
    assert "&lt;img src=x onerror=&quot;a&quot;&gt;" in r.html


def test_mail_html_says_how_many_are_left_out():
    r = render([view(i) for i in range(51)], ChannelKind.SMTP, lang=Language.EN, tz=UTC, console_url=None)
    assert r.html.count("data-severity=") == 50 and "1 more" in r.html


def test_telegram_subject_is_bold_and_the_body_has_no_tags():
    r = render([view(hosts=["<b>x"])], ChannelKind.TELEGRAM, lang=Language.EN, tz=UTC, console_url=None)
    head, body = r.text.split("\n", 1)
    assert head.startswith("<b>[illumio-ops] HIGH") and head.endswith("</b>")
    assert "<" not in body
    line = render([view()], ChannelKind.LINE, lang=Language.EN, tz=UTC, console_url=None)
    assert "<b>" not in line.text


# ── the way back to this console (6.30.0: a mail named a button that was not in it and linked to the PCE only) ──

GUI = "https://ops.example:5443"


def _known(i=1):
    v = view(i, pack_key="rule_lateral_fanout")
    return AlertView(**{**v.__dict__, "message_key": "focus_title_fanout", "params": {**v.params, "detector": "fanout"}})


def test_a_message_opens_the_alert_in_this_console():
    def one(channel, **kw):
        return render([_known(7)], channel, lang=Language.EN, tz=UTC, console_url="https://pce:8443", gui_base=GUI, **kw)
    url = f"{GUI}/alerts/7"
    mail = one(ChannelKind.SMTP)
    assert f'href="{url}"' in mail.html and f"Open in illumio-ops: {url}" in mail.text and "https://pce:8443" in mail.html
    assert one(ChannelKind.LINE).text.endswith(url) and one(ChannelKind.TELEGRAM).text.endswith(url)
    content = one(ChannelKind.TEAMS).card["attachments"][0]["content"]
    assert content["actions"] == [{"type": "Action.OpenUrl", "url": url, "title": "Open this alert in illumio-ops"}]
    assert one(ChannelKind.WEBHOOK).payload["alerts"][0]["url"] == url


def test_a_message_about_several_links_each_where_there_is_room_else_the_list():
    def many(channel, n=2):
        return render([_known(i) for i in range(n)], channel, lang=Language.EN, tz=UTC, console_url=None, gui_base=f"{GUI}/")
    assert [f'href="{GUI}/alerts/{i}"' in many(ChannelKind.SMTP).html for i in (0, 1)] == [True, True]
    for channel, limit in ((ChannelKind.LINE, 4500), (ChannelKind.TELEGRAM, 3800)):
        text = many(channel, 60).text  # cut to the channel's limit, and the link is still whole
        assert len(text) <= limit and text.endswith(f"{GUI}/") and "more alerts" in text
    assert many(ChannelKind.TEAMS).card["attachments"][0]["content"]["actions"][0]["url"] == f"{GUI}/"


def test_without_the_consoles_address_nothing_links_to_it():
    for channel in ChannelKind:
        r = render([_known()], channel, lang=Language.EN, tz=UTC, console_url=None)
        said = json.dumps([r.text, r.html, r.card])
        assert "Open in illumio-ops" not in said and "Action.OpenUrl" not in said and "Open this alert" not in said
    assert r.payload is None or r.payload["alerts"][0]["url"] is None


def test_a_step_says_where_its_button_is_for_who_reads_it():
    from illumio_ops.services.alerts.messages import next_steps
    for lang, here, there in ((Language.EN, "“Stop notifying for this kind” below:", "on the alert's page in illumio-ops:"),
                              (Language.ZH_TW, "用下方「這類以後不再發通知」", "用 illumio-ops「告警」頁上的「這類以後不再發通知」")):
        on_page, message = next_steps(_known(), lang, on_page=True)[-1], next_steps(_known(), lang)[-1]
        assert here in on_page and there in message and here not in message


def test_an_address_longer_than_a_message_leaves_the_alerts_and_ends():
    """6.30.0 review: the settings file takes an address of any length; escaped, it left the alerts less than nothing
    of the message, and the cut never ended."""
    for channel in (ChannelKind.LINE, ChannelKind.TELEGRAM):
        r = render([view(hosts=["y" * 6000])], channel, lang=Language.EN, tz=UTC, console_url=None,
                   gui_base="https://a/" + "'" * 5000)
        assert "VEN tampering detected" in r.text and len(r.text) <= 4500 and "https://a/" not in r.text


def _refused_calls(callers, more=0, event_types=("request.authentication_failed",)):
    v = view(1, pack_key="rule_api_auth_failed")
    return AlertView(**{**v.__dict__, "message_key": "alert_event_count", "facts": {"matches": 5, "threshold": 5, "window_minutes": 10},
                        "params": {"event_types": list(event_types), "hosts": [], "hosts_total": 0, "actors": [],
                                   "callers": callers, "callers_more": more}})


def test_an_alert_names_the_callers_on_every_channel():
    who = {"address": "203.0.113.7", "count": 5, "accounts": [], "api_keys": ["1ce1d0"], "calls": ["GET /workloads", "GET /events"]}
    v = _refused_calls([who])
    assert summary(v, Language.ZH_TW).endswith("來源：203.0.113.7（5 次、API key 1ce1d0、GET /workloads、GET /events）。")
    assert summary(v, Language.EN).endswith("From 203.0.113.7 (5 times, API key 1ce1d0, GET /workloads, GET /events).")
    for channel in ChannelKind:
        r = render([v], channel, lang=Language.ZH_TW, tz=UTC, console_url=None)
        assert "203.0.113.7" in json.dumps([r.text, r.html, r.card, r.payload], ensure_ascii=False)
    tried = {"address": "192.0.2.1", "count": 1, "accounts": ["root", "a@example.com"], "api_keys": [], "calls": ["POST /login/users/sign_in"]}
    several = _refused_calls([tried, {**tried, "address": "192.0.2.2", "accounts": []}], more=4, event_types=("user.sign_in",))
    assert summary(several, Language.ZH_TW).endswith("來源：192.0.2.1（帳號 root、a@example.com）；192.0.2.2；另有 4 個位址。")


@pytest.mark.parametrize(("typed", "shown"), [
    ("john.smith", "john[.]smith"), ("root@example.com", "root@example.com"), ("CORP\\alice", "CORP\\alice"),
    ("www.evil.example@", None), ("@www.evil.example", None), ("a@@www.evil.example", None), ("@evil_channel", None),
    ("a@b", None), ("a b", None), ("", None)])
def test_a_user_name_is_shown_without_what_would_become_a_link(typed, shown):
    from illumio_ops.services.alerts.messages import _account
    assert _account(typed) == shown


def test_what_somebody_not_signed_in_typed_does_not_become_part_of_a_message():
    typed = ["admin", "www.evil.example", "密碼到期請到evil.example更新", "Your password expired: https://evil.example/", "a b"]
    who = {"address": "203.0.113.7", "count": 4, "accounts": typed, "api_keys": ["1ce1", "https://evil.example"],
           "calls": ["GET /events", "GET /https://evil.example/x", "GET //evil.example", "GET /www.evil.example"]}
    v = _refused_calls([who])
    for channel in ChannelKind:
        r = render([v], channel, lang=Language.ZH_TW, tz=UTC, console_url=None)
        said = json.dumps([r.text, r.html, r.card, r.payload and r.payload["alerts"][0]["summary"]], ensure_ascii=False)
        assert "evil.example" not in said and "a b" not in said
        assert "帳號 admin、www[.]evil[.]example、另有不像帳號名稱的文字（打開告警可看）、API key 1ce1、GET /events" in said


def test_an_alert_from_before_the_callers_were_kept_reads_as_it_did():
    assert summary(_refused_calls([]), Language.ZH_TW).endswith("（門檻 5）")


def test_the_word_that_it_is_over_reads_as_such_on_every_channel():
    from illumio_ops.domain.alerting import Recovery
    over = Recovery(NOW - timedelta(minutes=95), NOW, whole=True)
    v = AlertView(**{**_pce_health({"failures": ["noop"], "since": "x"}).__dict__, "id": 7, "over": over})

    def one(channel, *views, lang=Language.ZH_TW):
        return render(views or [v], channel, lang=lang, tz=timezone(timedelta(hours=8)), tz_label="UTC+8", console_url=None, gui_base=GUI)
    said = "2026-10-26 10:25 到 12:00 UTC+8，共 1 小時 35 分鐘。 這段期間的事件與流量都已補齊。"
    for channel in ChannelKind:
        r = one(channel)
        text = json.dumps([r.text, r.html, r.card, r.payload], ensure_ascii=False)
        assert said in text and "已恢復" in r.subject and "→" not in text and f"{GUI}/alerts/7" in text
        assert "健康檢查失敗的期間" not in text  # what to do about it: nothing any more
    hook = one(ChannelKind.WEBHOOK, v, view(8)).payload["alerts"]
    assert [a["status"] for a in hook] == ["recovered", "firing"] and hook[0]["next_steps"] == []
    # an alert in the same message is what it is named for, whatever its severity
    assert "已恢復" not in one(ChannelKind.SMTP, v, view(8, severity=Severity.LOW)).subject
    assert 'data-severity="recovered"' in one(ChannelKind.SMTP).html
    assert "1 hour 35 minutes. The events and traffic of that time have all been collected." in one(ChannelKind.LINE, lang=Language.EN).text


@pytest.mark.parametrize(("minutes", "words"), [(0.2, "1 分鐘"), (59, "59 分鐘"), (60, "1 小時"), (61, "1 小時 1 分鐘"),
                                                (47 * 60 + 5, "47 小時 5 分鐘"), (48 * 60, "2 天"), (75 * 60, "3 天 3 小時")])
def test_how_long_it_lasted(minutes, words):
    from illumio_ops.domain.alerting import Recovery
    from illumio_ops.services.alerts.messages import recovery_text
    text = recovery_text(Recovery(NOW - timedelta(minutes=minutes), NOW), Language.ZH_TW)
    assert text.endswith(f"共 {words}。")
