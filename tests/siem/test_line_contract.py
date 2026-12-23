"""Every line this product sends holds to one contract (siem/contract.py), whatever a hostname, an account, a label or
a PCE event holds: read back here by the contract's own parser, as a receiver would."""
import json
import random
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from illumio_ops import __version__
from illumio_ops.domain.values import Severity, SiemFormat
from illumio_ops.siem import contract
from illumio_ops.siem.contract import BadLine, check_line, parse_cef
from illumio_ops.siem.fit import clean, fit_json
from illumio_ops.siem.formatters.factory import formatter_for
from illumio_ops.siem.records import Endpoint, SiemRecord

T = datetime(2026, 12, 23, 1, 2, 3, 456000, tzinfo=UTC)
HOSTILE = ["正常主機", "a b=c", " act=allowed", "x|y", "back\\slash\\", "line\nbreak", "cr\r\nlf", "tab\there", "nul\x00byte",
           "\x1b[31mred", "\u2028line", "\u0085next", "\x0bvt\x0c", "emoji😀", "q\"uote]'", " =", "\\=", "a" * 5000,
           "=\\" * 2500, "主" * 3995, "\ud800lone", "  spaces  ", "]- -"]
GOLDEN = Path(__file__).parent / "fixtures" / "own_lines.json"


def _own(kind, pick, n=1):
    return SiemRecord(
        kind=kind, record_id=n, time=T, signature=f"{kind}.x", name=pick(), severity=Severity.HIGH, summary=pick() + pick(),
        src=Endpoint(ip="10.0.0.1", host=pick(), href="/orgs/1/workloads/" + pick(), labels={pick(): pick()}),
        dst=Endpoint(ip="10.0.0.2", host=pick(), labels={"app": pick()}), port=443, proto=6, decision="blocked",
        user=pick(), process=pick(), link="https://ops.example/alerts/1", first_seen=T, last_seen=T,
        facts={"user": pick(), pick(): [pick(), 1, None]}, pce_fqdn="pce.test")


def _audit(pick, n=1):
    return SiemRecord(kind="audit", record_id=n, time=T, event={
        "href": pick(), "event_type": pick() + "x", "status": pick(), "severity": "info", "timestamp": "2026-12-23T01:02:03Z",
        "pce_fqdn": pick(), "created_by": {"user": {"href": pick(), "username": pick()}},
        "action": {"api_endpoint": pick(), "api_method": pick(), "src_ip": pick(), "http_status_code": 200},
        "resource_changes": [{"change_type": "update", "resource": {pick(): {"name": pick()}},
                              "changes": {pick(): {"before": pick(), "after": pick()}}}] * (1 + n % 40),
        "notifications": [{"info": {pick(): pick()}}] * (n % 9)})


def _cef_body(line, fmt):
    return line.split(" - ", 1)[1] if fmt.value.startswith("syslog") else line


@pytest.mark.parametrize("fmt", list(SiemFormat))
def test_no_content_breaks_a_line_or_forges_a_field(fmt):
    rnd = random.Random(7)
    pick = lambda: rnd.choice(HOSTILE)
    f = formatter_for(fmt, pce_fqdn="pce.test", pce_version="26.2")
    for n in range(1, 400):
        own = _own(("alert", "detection", "detection_update", "new_connection")[n % 4], pick, n)
        for rec in (own, _audit(pick, n)):
            line = f.format_record(rec)
            check_line(line, fmt, audit=rec.kind == "audit")
        line = f.format_record(own)
        if fmt in (SiemFormat.JSON, SiemFormat.SYSLOG_JSON):
            out = json.loads(line[line.index("{"):])
            said = out["decision"], out["user"], out["port"]
        else:
            _, out = parse_cef(line[line.index("CEF:0"):])
            said = out["act"], out["suser"], int(out["dpt"])
        user = clean(own.user)
        assert said[0] == "blocked" and said[2] == 443
        assert said[1] == user or (len(user) > 1023 and said[1] == user[:1022] + "…")


def _golden_records():
    web = Endpoint(ip="10.0.0.5", host="web01", href="/orgs/1/workloads/w1", labels={"app": "shop", "env": "prod"})
    db = Endpoint(ip="10.0.0.9", host="db01", href="/orgs/1/workloads/w2", labels={"app": "shop"})
    common = {"time": T, "severity": Severity.HIGH, "src": web, "dst": db, "port": 445, "proto": 6, "first_seen": T,
              "last_seen": T, "pce_fqdn": "pce.example"}
    return {
        "detection": SiemRecord(kind="detection", record_id=42, signature="detection.new_admin_connection",
                                name="New management connection", summary="web01 to db01", decision="allowed",
                                user="LAB\\adm", process="psexec.exe", facts={"detection": "detection:42"}, **common),
        "detection_update": SiemRecord(kind="detection_update", record_id=3, signature="detection_update.fanout",
                                       name="Fan-out", summary="rose", facts={"severity_from": "medium"}, **common),
        "alert": SiemRecord(kind="alert", record_id=7, signature="alert.lateral", name="Fan-out", summary="web01",
                            link="https://ops.example/alerts/7", facts={"rule_id": "r1"}, **common),
        "new_connection": SiemRecord(kind="new_connection", record_id=9, signature="new_connection.allowed",
                                     name="New connection", summary="web01 to db01", decision="allowed", src=web, dst=db,
                                     port=443, proto=6, time=T, first_seen=T, pce_fqdn="pce.example"),
        "audit": SiemRecord(kind="audit", record_id=1, time=T, event={
            "href": "/orgs/1/events/e1", "event_type": "sec_policy.create", "status": "success", "severity": "info",
            "timestamp": "2026-12-23T01:02:03.456Z", "pce_fqdn": "pce.example",
            "created_by": {"user": {"href": "/users/1", "username": "ann@example.com"}},
            "action": {"api_endpoint": "/api/v2/x", "api_method": "POST", "src_ip": "10.0.0.7", "http_status_code": 201},
            "resource_changes": [{"change_type": "create", "resource": {"sec_policy": {"name": "p"}}}],
            "notifications": []}),
    }


def _lines():
    return {f"{name} {fmt.value}": formatter_for(fmt, pce_fqdn="pce.example", pce_version="26.2").format_record(rec)
            .replace(f"|{__version__}|", "|VERSION|")
            for name, rec in _golden_records().items() for fmt in SiemFormat}


def test_the_lines_are_the_ones_the_socs_rules_were_written_against():
    """A changed line here is a changed product for whoever has rules on it. To take a wanted change:
    python -m tests.siem.test_line_contract, and say it in the changelog and in docs/guide/v6-siem-east-west.md."""
    assert _lines() == json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_the_guide_names_every_field():
    guide = (Path(__file__).resolve().parents[2] / "docs/guide/v6-siem-east-west.md").read_text(encoding="utf-8")
    keys = {k for k in contract.OPS_CEF if not k.endswith("Label")} | {
        k for k in contract.OPS_JSON if not k.startswith("dst_")}  # the guide writes dst_* once for the four
    assert sorted(k for k in keys if f"`{k}`" not in guide) == []


@pytest.mark.parametrize(("line", "why"), [
    ("CEF:0|a|b|1|s|n|5|rt=1 cat=x externalId=1 rt=2", "rt is there twice"),
    ("CEF:0|a|b|1|s|n|5|rt=1 cat=x externalId=1 evil=2", "unknown field evil"),
    ("CEF:0|a|b|1|s|n|5|rt=1 cat=x", "no externalId"),
    ("CEF:0|a|b|1|s|n|5|rt=1 cat=x externalId=1 cs5={\"a\": cs5Label=facts", "not whole JSON"),
    ("CEF:0|a|b|s|n|5|rt=1", "not a CEF header"),
    ("CEF:0|a|b|1|s|n|5|rt=1 cat=x externalId=1 msg=a\nb", "a line break"),
    ("CEF:0|a|b|1|s|n|5|rt=1 cat=x externalId=1 msg=" + "x" * 70_000, "more than"),
])
def test_the_check_says_what_is_wrong_and_none_of_the_values(line, why):
    with pytest.raises(BadLine, match=why):
        check_line(line, SiemFormat.CEF, audit=False)


def test_json_with_a_field_of_the_wrong_kind_is_refused():
    line = formatter_for(SiemFormat.JSON).format_record(_golden_records()["alert"])
    with pytest.raises(BadLine, match="port is not int"):
        check_line(line.replace('"port":445', '"port":"445"'), SiemFormat.JSON, audit=False)


@pytest.mark.parametrize("value", [{"a": ["x" * 50] * 1000, "b": 1}, {"k" * 5000: 1}, ["y"] * 20_000,
                                   {"a": {"b": {"c": ["z" * 9000]}}}, {str(i): "v" for i in range(9000)},
                                   {str(i): {str(j): j for j in range(300)} for i in range(300)}])
def test_what_does_not_fit_is_left_out_whole_and_said(value):
    began = time.monotonic()
    text, short = fit_json(value)
    assert time.monotonic() - began < 3  # one record must not hold up the others
    assert short and len(text) <= 3995
    json.loads(text)
    assert fit_json({"a": 1}) == ('{"a":1}', False)


if __name__ == "__main__":
    GOLDEN.write_text(json.dumps(_lines(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
