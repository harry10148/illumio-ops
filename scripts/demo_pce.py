"""A PCE for demonstrations: a made-up company's hosts, traffic and audit events over HTTP.

    python scripts/demo_pce.py [--port 8443]      then set http://127.0.0.1:8443 as the PCE, any key

The product collects from it the way it collects from a real one, so what the pages and reports show is what they make
of data, not a mock-up. scripts/docs_shots.py takes the manual's pictures from it. Nobody's names or addresses are in
here: hosts and accounts are invented, addresses are from 10.20.0.0/16 and 10.30.0.0/16. The same day gives the same
data (everything is drawn from the day and the connection).
"""
from __future__ import annotations

import argparse
import itertools
import json
import random
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from werkzeug.serving import WSGIRequestHandler, make_server
from werkzeug.wrappers import Request, Response

ORG = "/orgs/1"
SITE = {"loc": "Taipei"}


@dataclass(frozen=True)
class Host:
    name: str
    address: str
    app: str
    env: str
    role: str
    mode: str = "visibility_only"
    os: str = "ubuntu-x86_64-noble"
    online: bool = True

    @property
    def href(self) -> str:
        return f"{ORG}/workloads/{self.name}"


HOSTS = [
    Host("erp-web-01", "10.20.1.11", "ERP", "Production", "Web", "full"),
    Host("erp-web-02", "10.20.1.12", "ERP", "Production", "Web", "full"),
    Host("erp-app-01", "10.20.1.21", "ERP", "Production", "App", "selective"),
    Host("erp-db-01", "10.20.1.31", "ERP", "Production", "DB", "selective", "win-x86_64-server"),
    Host("hr-web-01", "10.20.2.11", "HR", "Production", "Web"),
    Host("hr-app-01", "10.20.2.21", "HR", "Production", "App"),
    Host("hr-db-01", "10.20.2.31", "HR", "Production", "DB", os="win-x86_64-server"),
    Host("pos-gw-01", "10.20.3.11", "POS", "Production", "Web", "selective"),
    Host("pos-app-01", "10.20.3.21", "POS", "Production", "App", "selective"),
    Host("pos-db-01", "10.20.3.31", "POS", "Production", "DB", "full"),
    Host("file-01", "10.20.4.11", "File", "Production", "File", os="win-x86_64-server"),
    Host("dc-01", "10.20.5.11", "AD", "Production", "AD", os="win-x86_64-server"),
    Host("dc-02", "10.20.5.12", "AD", "Production", "AD", os="win-x86_64-server"),
    Host("backup-01", "10.20.6.11", "Backup", "Production", "App"),
    Host("monitor-01", "10.20.6.21", "Monitoring", "Production", "App"),
    Host("jump-01", "10.20.7.11", "Jump", "Production", "Jump", "selective", "win-x86_64-server"),
    Host("crm-web-01", "10.20.8.11", "CRM", "Production", "Web"),
    Host("crm-db-01", "10.20.8.31", "CRM", "Production", "DB"),
    Host("dev-build-01", "10.20.20.11", "Build", "Development", "App"),
    Host("dev-erp-01", "10.20.20.21", "ERP", "Development", "App"),
    Host("dev-db-01", "10.20.20.31", "ERP", "Development", "DB"),
    Host("test-hr-01", "10.20.21.21", "HR", "Test", "App"),
    Host("test-pos-01", "10.20.21.31", "POS", "Test", "App"),
    Host("report-01", "10.20.9.11", "Report", "Production", "App", online=False),
]
BY_NAME = {h.name: h for h in HOSTS}
PCS = {"pc-finance": "10.30.5.21", "pc-hr": "10.30.5.34", "pc-it": "10.30.5.8", "printer": "10.30.9.4"}


@dataclass(frozen=True)
class Talk:
    """One connection that comes back every day: who, to whom, which port, how often, as whom."""
    src: str
    dst: str
    port: int
    count: int
    decision: str = "allowed"
    user: str | None = None
    process: str | None = None
    proto: int = 6
    mb: int = 0


def _usual() -> list[Talk]:
    out = [
        Talk("erp-web-01", "erp-app-01", 8443, 900, process="java"), Talk("erp-web-02", "erp-app-01", 8443, 870, process="java"),
        Talk("erp-app-01", "erp-db-01", 1433, 1400, process="java", mb=600),
        Talk("hr-web-01", "hr-app-01", 8443, 220, "potentially_blocked"), Talk("hr-app-01", "hr-db-01", 1433, 340, mb=90),
        Talk("pos-gw-01", "pos-app-01", 8443, 2600), Talk("pos-app-01", "pos-db-01", 5432, 3100, process="postgres", mb=800),
        Talk("crm-web-01", "crm-db-01", 3306, 610, "potentially_blocked", mb=70),
        Talk("erp-app-01", "hr-db-01", 1433, 24, "potentially_blocked"),
        Talk("pc-finance", "erp-web-01", 443, 140), Talk("pc-hr", "hr-web-01", 443, 90), Talk("pc-finance", "file-01", 445, 60, user="CORP\\linyh"),
        Talk("pc-it", "jump-01", 3389, 12, user="CORP\\itadmin"),
        Talk("jump-01", "erp-db-01", 3389, 4, user="CORP\\itadmin", process="mstsc.exe"),
        Talk("jump-01", "erp-app-01", 22, 6, user="CORP\\itadmin"), Talk("jump-01", "pos-db-01", 22, 3, user="CORP\\itadmin"),
        Talk("dev-build-01", "dev-erp-01", 22, 30, user="CORP\\build"), Talk("dev-erp-01", "dev-db-01", 1433, 120),
        Talk("dev-build-01", "crm-web-01", 22, 2, "potentially_blocked", user="CORP\\build"),
        Talk("printer", "file-01", 445, 14), Talk("test-hr-01", "hr-db-01", 1433, 8, "potentially_blocked"),
    ]
    for h in HOSTS:
        if h.role != "AD":
            out += [Talk(h.name, "dc-01", 53, 80, proto=17), Talk(h.name, "dc-01", 88, 20), Talk(h.name, "dc-02", 389, 16)]
        if h.name != "monitor-01":
            out.append(Talk("monitor-01", h.name, 9100, 288))
        if h.role in ("DB", "File"):
            out.append(Talk("backup-01", h.name, 445 if h.os.startswith("win") else 22, 2, user="CORP\\backup", mb=4000))
    return out


USUAL = _usual()


@dataclass(frozen=True)
class Happening:
    """Something that is not usual, so many hours before now."""
    hours_ago: float
    talk: Talk


def _unusual() -> list[Happening]:
    # A development host signs in to servers of every application, then one of those reaches the finance database.
    out = [Happening(2.6 - 0.03 * i, Talk("dev-build-01", h, 22, 3, "allowed", user="CORP\\build", process="ssh"))
           for i, h in enumerate(("erp-app-01", "hr-app-01", "hr-web-01", "pos-app-01", "pos-gw-01", "crm-db-01", "backup-01",
                                  "monitor-01", "erp-web-01", "erp-web-02", "test-hr-01", "test-pos-01"))]
    out += [
        Happening(2.0, Talk("hr-app-01", "erp-db-01", 3389, 2, "potentially_blocked", user="CORP\\build", process="mstsc.exe")),
        Happening(4.2, Talk("pc-finance", "erp-db-01", 445, 5, "potentially_blocked", user="CORP\\linyh")),
        Happening(30, Talk("crm-web-01", "file-01", 445, 9, "allowed", process="java")),
        Happening(52, Talk("test-pos-01", "pos-db-01", 5432, 11, "potentially_blocked")),
        Happening(75, Talk("report-01", "erp-db-01", 1433, 6, "allowed")),
    ]
    out += [Happening(1.4 - 0.01 * i, Talk("hr-web-01", h, 445, 14, "blocked"))
            for i, h in enumerate(("erp-web-01", "erp-web-02", "pos-db-01", "erp-app-01", "erp-db-01", "pos-app-01"))]
    return out


UNUSUAL = _unusual()


def _side(name: str) -> dict[str, Any]:
    host = BY_NAME.get(name)
    if host is None:
        return {"ip": PCS[name]}
    return {"ip": host.address, "workload": {
        "href": host.href, "hostname": host.name, "managed": True, "enforcement_mode": host.mode,
        "labels": [{"key": k, "value": v} for k, v in _labels(host).items()]}}


def _labels(host: Host) -> dict[str, str]:
    return {"role": host.role, "app": host.app, "env": host.env, **SITE}


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _record(talk: Talk, first: datetime, last: datetime, count: int) -> dict[str, Any]:
    service: dict[str, Any] = {"port": talk.port, "proto": talk.proto}
    if talk.user:
        service["user_name"] = talk.user
    if talk.process:
        service["process_name"] = talk.process
    out: dict[str, Any] = {
        "src": _side(talk.src), "dst": _side(talk.dst), "service": service, "policy_decision": talk.decision,
        # an unmanaged address has no VEN: the destination's reports the connection
        "flow_direction": "outbound" if talk.src in BY_NAME else "inbound", "num_connections": max(1, count), "state": "closed",
        "transmission": "unicast", "client_type": "vm",
        "timestamp_range": {"first_detected": _iso(first), "last_detected": _iso(last)}}
    if talk.mb:
        out["dst_bi"], out["dst_bo"] = talk.mb * 200_000, talk.mb * 800_000
    return out


def flows(start: datetime, end: datetime, now: datetime, *, today: datetime) -> Iterator[dict[str, Any]]:
    """The records of [start, end] a PCE has at `now`, as it aggregates them: one a connection a day. What is unusual
    happened so many hours before `today`."""
    day = start.date()
    while day <= end.date():
        midnight = datetime(day.year, day.month, day.day, tzinfo=UTC)
        for i, talk in enumerate(USUAL):
            rng = random.Random(f"{day}-{i}")
            first = midnight + timedelta(minutes=rng.randrange(0, 40))
            last = min(midnight + timedelta(hours=23, minutes=rng.randrange(0, 59)), now)
            if first < last and first <= end and last >= start:
                weekend = 0.35 if day.weekday() >= 5 and talk.src not in ("monitor-01", "backup-01") else 1.0
                yield _record(talk, first, last, int(talk.count * weekend * rng.uniform(0.8, 1.2)))
        day += timedelta(days=1)
    for h in UNUSUAL:
        first = today - timedelta(hours=h.hours_ago)
        last = first + timedelta(minutes=12)
        if first <= end and last >= start and last <= now:
            yield _record(h.talk, first, last, h.talk.count)


def _user(name: str) -> dict[str, Any]:
    return {"user": {"href": f"/users/{name.split('.')[0]}", "username": f"{name}@example.com"}}


def events(now: datetime) -> list[dict[str, Any]]:
    """Audit events, the newest first."""
    out: list[dict[str, Any]] = []

    def add(hours_ago: float, event_type: str, *, by: dict[str, Any], status: str | None = "success", severity: str = "info",
            address: str = "10.30.5.8", what: dict[str, Any] | None = None, info: dict[str, Any] | None = None) -> None:
        out.append({"href": f"{ORG}/events/demo-{len(out):04d}", "timestamp": _iso(now - timedelta(hours=hours_ago)),
                    "event_type": event_type, "status": status, "severity": severity, "pce_fqdn": "pce.example.com",
                    "created_by": by, "action": {"src_ip": address, "api_method": "POST", "api_endpoint": "/api/v2/orgs/1"},
                    "resource_changes": [what] if what else [], "notifications": [{"notification_type": event_type, "info": info}] if info else []})

    def ruleset(name: str) -> dict[str, Any]:
        return {"change_type": "update", "resource": {"rule_set": {"href": f"{ORG}/sec_policy/draft/rule_sets/1", "name": name}},
                "changes": {"enabled": {"before": False, "after": True}}}

    for d in range(28):
        add(24 * d + 5, "user.sign_in", by=_user("amy.chen"))
        add(24 * d + 3, "agent.refresh_policy", by={"agent": {"href": f"{ORG}/agents/1", "hostname": "erp-web-01"}})
        if d % 6 == 2:
            add(24 * d + 6, "sec_policy.create", by=_user("amy.chen"), what={"change_type": "create", "resource": {}, "changes": {}})
    add(9.0, "rule_set.update", by=_user("ben.wu"), what=ruleset("ERP Production"))
    add(8.9, "sec_policy.create", by=_user("ben.wu"), what={"change_type": "create", "resource": {}, "changes": {}})
    add(3.2, "agent.tampering", by={"agent": {"href": f"{ORG}/agents/9", "hostname": "crm-web-01"}, "ven": {
        "href": f"{ORG}/vens/crm-web-01", "hostname": "crm-web-01"}}, severity="err", address="10.20.8.11",
        info={"event_classification": "MODIFIED_RULES"})
    for i in range(6):
        add(1.8 - i * 0.02, "user.sign_in", by=_user("ben.wu"), status="failure", severity="warning", address="10.30.5.77")
    return sorted(out, key=lambda e: str(e["timestamp"]), reverse=True)


def workloads(now: datetime) -> list[dict[str, Any]]:
    out = []
    for i, h in enumerate(HOSTS):
        beat = now - (timedelta(minutes=3) if h.online else timedelta(days=2, hours=4))
        rate = {"full": 88, "selective": 64}.get(h.mode, 22)
        out.append({
            "href": h.href, "hostname": h.name, "name": h.name, "managed": True, "online": h.online, "os_id": h.os,
            "enforcement_mode": h.mode, "visibility_level": "flow_summary",
            "labels": [{"key": k, "value": v, "href": f"{ORG}/labels/{k}-{v}"} for k, v in _labels(h).items()],
            "interfaces": [{"name": "eth0", "address": h.address, "cidr_block": 24}],
            "ven": {"href": f"{ORG}/vens/{h.name}", "version": "25.2.40-1021" if i % 4 else "24.5.10-890", "hostname": h.name},
            "agent": {"href": f"{ORG}/agents/{i}", "status": {
                "status": "active", "agent_version": "25.2.40", "last_heartbeat_on": _iso(beat), "security_policy_sync_state": "synced",
                "security_policy_received_at": _iso(now - timedelta(hours=8)), "security_policy_applied_at": _iso(now - timedelta(hours=8)),
                "managed_since": _iso(now - timedelta(days=200)), "fw_config_current": True, "agent_health": []}},
            "risk_summary": {"ransomware": {"workload_exposure_severity": "low" if rate > 80 else "medium" if rate > 50 else "high",
                                            "ransomware_protection_percent": rate, "last_updated_at": _iso(now - timedelta(hours=6))}}})
    return out


@dataclass
class DemoPce:
    """The HTTP side. `today` is when the unusual is over; `now` can be put before it, to collect in several rounds (the
    pictures). Neither given: the start of this program, and the clock."""
    today: datetime = field(default_factory=lambda: datetime.now(UTC))
    now: datetime | None = None
    queries: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    _ids: Any = field(default_factory=lambda: itertools.count(1))

    def clock(self) -> datetime:
        return self.now or datetime.now(UTC)

    def __call__(self, environ: dict[str, Any], start_response: Any) -> Any:
        status, body = self._answer(Request(environ))
        raw = b"" if body is None else json.dumps(body).encode()
        return Response(raw, status=status, content_type="application/json")(environ, start_response)

    def _answer(self, req: Request) -> tuple[int, Any]:
        path = req.path.removeprefix("/api/v2")
        if path == "/health":
            return 200, [{"status": "normal", "fqdn": "pce.example.com", "nodes": []}]
        if path in ("/noop", "/node_available"):
            return 204 if path == "/noop" else 200, None
        path = path.removeprefix(ORG)
        if path == "/traffic_flows/async_queries" and req.method == "POST":
            return 202, self._query(req.get_json())
        if path.startswith("/traffic_flows/async_queries/"):
            return self._query_state(req.method, path)
        if path == "/events":
            return 200, self._events(req)
        if path == "/workloads":
            return 200, workloads(self.clock())
        if path.startswith("/workloads/") and path.endswith("/risk_details"):
            return 200, {"risk_details": {"ransomware": {"details": self._risky(path.split("/")[2])}}}
        if path == "/reports/risk_summary":
            return 404, None
        if path.startswith("/sec_policy/") or path == "/labels":
            return 200, self._policy(path)
        return 404, []

    def _query(self, spec: dict[str, Any]) -> dict[str, Any]:
        start, end = (datetime.fromisoformat(str(spec[k])) for k in ("start_date", "end_date"))
        wanted = set(spec.get("policy_decisions") or ())
        rows = [r for r in flows(start, end, self.clock(), today=self.today) if not wanted or r["policy_decision"] in wanted]
        href = f"{ORG}/traffic_flows/async_queries/{next(self._ids)}"
        self.queries[href] = rows
        return {"href": href, "status": "queued"}

    def _query_state(self, method: str, path: str) -> tuple[int, Any]:
        href = ORG + path.removesuffix("/download").removesuffix("/update_rules")
        rows = self.queries.get(href)
        if rows is None:
            return 404, None
        if method == "DELETE":
            del self.queries[href]
            return 204, None
        if path.endswith("/download"):
            return 200, rows
        if path.endswith("/update_rules"):
            for r in rows:
                r["draft_policy_decision"] = "potentially_blocked" if r["policy_decision"] != "allowed" else "allowed"
            return 202, None
        return 200, {"href": href, "status": "completed", "rules": "completed", "matches_count": len(rows), "flows_count": len(rows)}

    def _events(self, req: Request) -> list[dict[str, Any]]:
        lo, hi = req.args.get("timestamp[gte]"), req.args.get("timestamp[lte]") or req.args.get("timestamp[lt]")
        at = _iso(self.clock())
        found = [e for e in events(self.today) if e["timestamp"] <= at and (lo is None or e["timestamp"] >= _iso(datetime.fromisoformat(lo)))
                 and (hi is None or e["timestamp"] <= _iso(datetime.fromisoformat(hi)))]
        return found[:int(req.args.get("max_results", 500))]

    def _risky(self, name: str) -> list[dict[str, Any]]:
        host = BY_NAME.get(name)
        if host is None:
            return []
        ports = [(445, "SMB", "critical"), (3389, "RDP", "critical")] if host.os.startswith("win") else [(22, "SSH", "high")]
        state = "protected_closed" if host.mode == "full" else "unprotected"
        return [{"name": n, "port": p, "proto": 6, "severity": s, "protection_state": state, "port_status": "listening", "category": "admin"} for p, n, s in ports]

    def _policy(self, path: str) -> list[dict[str, Any]]:
        if path == "/labels":
            pairs = sorted({kv for h in HOSTS for kv in _labels(h).items()})
            return [{"href": f"{ORG}/labels/{k}-{v}", "key": k, "value": v} for k, v in pairs]
        kind, version = path.rsplit("/", 1)[-1], path.split("/")[2]
        base = f"{ORG}/sec_policy/{version}/{kind}"
        if kind == "rule_sets":
            return [_rule_set(base, i, app, env) for i, (app, env) in enumerate((("ERP", "Production"), ("POS", "Production"),
                                                                                 ("HR", "Production"), ("ERP", "Development")), 1)]
        if kind == "ip_lists":
            return [{"href": f"{base}/1", "name": "Any (0.0.0.0/0 and ::/0)", "ip_ranges": [{"from_ip": "0.0.0.0/0"}]},
                    {"href": f"{base}/2", "name": "辦公室網段", "ip_ranges": [{"from_ip": "10.30.0.0/16"}]}]
        if kind == "services":
            return [{"href": f"{base}/{i}", "name": n, "service_ports": [{"port": p, "proto": 6}]}
                    for i, (n, p) in enumerate((("SQL Server", 1433), ("SSH", 22), ("RDP", 3389), ("HTTPS", 443)), 1)]
        return []


def _rule_set(base: str, i: int, app: str, env: str) -> dict[str, Any]:
    scope = [[{"label": {"href": f"{ORG}/labels/{k}-{v}"}, "exclusion": False} for k, v in (("app", app), ("env", env))]]

    def rule(n: int, src: str, dst: str, port: int, on: bool = True) -> dict[str, Any]:
        return {"href": f"{base}/{i}/sec_rules/{n}", "enabled": on, "description": f"{src} → {dst}", "unscoped_consumers": False,
                "providers": [{"label": {"href": f"{ORG}/labels/role-{dst}"}}], "consumers": [{"label": {"href": f"{ORG}/labels/role-{src}"}}],
                "ingress_services": [{"port": port, "proto": 6}], "resolve_labels_as": {"providers": ["workloads"], "consumers": ["workloads"]}}
    return {"href": f"{base}/{i}", "name": f"{app} {env}", "enabled": True, "scopes": scope,
            "rules": [rule(1, "Web", "App", 8443), rule(2, "App", "DB", 1433), rule(3, "Jump", "DB", 3389, on=False)], "deny_rules": []}


class Quiet(WSGIRequestHandler):
    """Not a line for every request."""

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    ap.add_argument("--port", type=int, default=8443)
    port = ap.parse_args().port
    print(f"demo PCE on http://127.0.0.1:{port} (organization 1, any API key); Ctrl-C ends it", flush=True)
    make_server("127.0.0.1", port, DemoPce(), threaded=True, request_handler=Quiet).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

