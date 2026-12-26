"""The manual's pictures (docs/images/), taken from the product itself on the demo PCE's data.

    npm --prefix web run build && python scripts/docs_shots.py

Collects from scripts/demo_pce.py into a throwaway installation, lets the detectors, the alert rules and the reports work
on it, and photographs the pages in Traditional Chinese. Run it again when a page in the manual has changed.
"""
from __future__ import annotations

import os
import socket
import socketserver
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from werkzeug.serving import make_server

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
os.environ.setdefault("ILLUMIO_OPS_RATELIMIT_URI", "memory://")

from illumio_ops.domain.values import Language, ReportType
from illumio_ops.paths import resolve_paths
from illumio_ops.pce import async_query
from illumio_ops.pce.rate_limit import RateLimiter
from illumio_ops.services.alerts.dispatch import run_dispatch
from illumio_ops.services.alerts.evaluate import (
    evaluate_events,
    evaluate_lateral,
    evaluate_system,
    evaluate_traffic,
)
from illumio_ops.services.analysis.detect import run_detection
from illumio_ops.services.analysis.hourly import run_hourly_analysis
from illumio_ops.services.collect.backfill import ensure_initial_backfill
from illumio_ops.services.collect.events import run_events_cycle
from illumio_ops.services.collect.inventory import run_inventory_cycle
from illumio_ops.services.collect.traffic import run_traffic_cycle
from illumio_ops.services.context import AppContext
from illumio_ops.services.pce_health import run_probe
from illumio_ops.services.reports.generate import enqueue, run_queued
from illumio_ops.services.reports.registry import ReportParams
from illumio_ops.settings.schema import default_settings
from illumio_ops.settings.secrets import hash_password, new_secret_key
from illumio_ops.settings.store import SettingsStore
from illumio_ops.store.db import migrate
from illumio_ops.web.app import create_app
from scripts import demo_pce

OUT = REPO / "docs" / "images"
PASSWORD = "docs-shots-only"  # of the throwaway installation


class _Mail(socketserver.StreamRequestHandler):
    """Takes any mail and keeps none."""

    def handle(self) -> None:
        self.wfile.write(b"220 mail.example.com\r\n")
        body = False
        for line in self.rfile:
            if body:
                if line == b".\r\n":
                    body = False
                    self.wfile.write(b"250 taken\r\n")
                continue
            word = line[:4].upper()
            body = word == b"DATA"
            self.wfile.write(b"354 go on\r\n" if body else b"221 bye\r\n" if word == b"QUIT" else b"250 ok\r\n")
            if word == b"QUIT":
                return


class _MailServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = daemon_threads = True


def _installation(root: Path, pce_url: str, mail_port: int) -> AppContext:
    paths = resolve_paths(root)
    paths.ensure_dirs()
    store = SettingsStore(paths.settings_file)
    s = default_settings(password_hash=hash_password(PASSWORD), secret_key=new_secret_key())
    store.create_initial(password_hash=s.web.password_hash, secret_key=s.web.secret_key)

    def fill(d: dict[str, Any]) -> None:
        d["display"].update(language="zh_TW", timezone="Asia/Taipei")
        d["pce"].update(url=pce_url, org_id="1", api_key="demo", api_secret="demo", write_api_key="demo-write", write_api_secret="demo")
        d["collection"].update(mode="full", backfill_days=35)
        d["collection"]["retention"].update(baseline_days=30)
        d["lateral"].update(critical_assets=[{"key": "app", "value": "ERP"}])
        d["alerts"]["channels"]["smtp"].update(enabled=True, host="mail.example.com", port=mail_port, security="none", sender="illumio-ops@example.com",
                                               recipients=["secops@example.com"])
        d["reports"].update(gui_external_url="https://illumio-ops.example.com:5001")
    store.update(0, fill)
    ctx = AppContext(paths=paths, settings=store, rate_limiter=RateLimiter(600_000))  # the demo PCE needs no sparing
    with ctx.db() as conn:
        migrate(conn)
    return ctx


def _work(ctx: AppContext, now: datetime, pce: Any) -> None:
    """What the service does in its first days, in a minute: two rounds, so there is a before to compare with."""
    say = lambda what: print(f"  {what}", file=sys.stderr, flush=True)
    pce.now = now - timedelta(hours=15)  # the backfill must not find what the rounds below are to come upon
    say("PCE、清冊")
    run_probe(ctx)
    run_inventory_cycle(ctx)
    say("回填")
    ensure_initial_backfill(ctx)
    for hours in (14, 10, 6, 3, 1, 0):
        at = now - timedelta(hours=hours)
        pce.now = at
        say(f"收集與偵測（{hours} 小時前）")
        run_events_cycle(ctx, now=at)
        evaluate_events(ctx, now=at)
        run_traffic_cycle(ctx, now=at)
        run_detection(ctx, now=at)
        evaluate_traffic(ctx, now=at)
        evaluate_lateral(ctx, now=at)
        evaluate_system(ctx, now=at)
        run_dispatch(ctx, now=at)
    say("每小時分析")
    run_inventory_cycle(ctx, now=now)
    with ctx.db() as conn:  # an installation of a month, not of this minute: no note that earlier alerts name no hosts
        conn.execute("UPDATE alert_devices_since SET at = ?", ((now - timedelta(days=60)).isoformat(),))
    run_hourly_analysis(ctx, now=now)
    for kind in (ReportType.WEEKLY_OVERVIEW, ReportType.TRAFFIC, ReportType.SECURITY_RISK):
        say(f"報表 {kind.value}")
        enqueue(ctx, ReportParams(report_type=kind, lookback_days=7, lang=Language.ZH_TW), trigger="manual", schedule_id=None, now=now)
        run_queued(ctx, now=now)


@contextmanager
def demo(root: Path) -> Iterator[tuple[str, AppContext]]:
    """The web UI of an installation with the demo company's data in it: (address, context)."""
    async_query._POLL_START = 0.01  # the demo PCE's answers are ready at once
    resolve = socket.getaddrinfo
    # The made-up company's names lead here, so that the pages show those and not 127.0.0.1.
    socket.getaddrinfo = lambda host, *a, **k: resolve("127.0.0.1" if str(host).endswith(".example.com") else host, *a, **k)  # type: ignore[assignment]
    now = datetime.now(UTC).replace(microsecond=0)
    app = demo_pce.DemoPce(today=now, now=now)
    pce = make_server("127.0.0.1", 0, app, threaded=True, request_handler=demo_pce.Quiet)
    mail = _MailServer(("127.0.0.1", 0), _Mail)
    for server in (pce, mail):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    ctx = _installation(root, f"http://pce.example.com:{pce.server_port}", mail.server_address[1])
    _work(ctx, now, app)
    web = make_server("127.0.0.1", 0, create_app(ctx, use_https=False), threaded=True, request_handler=demo_pce.Quiet)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{web.server_port}", ctx
    finally:
        socket.getaddrinfo = resolve
        for server in (web, pce, mail):
            server.shutdown()


def _open(page: Any, url: str, path: str, ready: str) -> None:
    page.goto(url + path)
    page.wait_for_selector(ready)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(400)


def shoot(page: Any, url: str, ctx: AppContext) -> None:
    """One picture a line: what to open, what to press, how much of it. The page is in the manual's language."""
    def keep(name: str, height: int) -> None:
        # The version is not in the pictures: they are not taken again for every release.
        page.add_style_tag(content=".nav-version { visibility: hidden }")
        page.set_viewport_size({"width": WIDTH, "height": height})
        page.evaluate("(document.querySelector('main.content') ?? document.scrollingElement).scrollTo(0, 0)")
        page.wait_for_timeout(250)
        page.screenshot(path=OUT / f"{name}.png")
        page.set_viewport_size({"width": WIDTH, "height": 900})

    with ctx.db() as conn:
        fanout = conn.execute("SELECT id FROM alerts WHERE pack_key = 'rule_lateral_fanout'").fetchone()[0]
    _open(page, url, "/", "[data-role=alert-list]")
    page.locator("[data-role=alert-list] tbody tr", has_text="hr-app-01 經 port 3389").first.locator("td").first.click()
    page.wait_for_timeout(600)
    keep("alerts", 740)
    _open(page, url, f"/investigate?alert={fanout}", "main h1")
    page.wait_for_timeout(1200)
    keep("investigate", 700)
    _open(page, url, "/detect", "main h1")
    keep("detect", 640)
    _open(page, url, "/hosts?key=/orgs/1/workloads/dev-build-01", "[data-role=host-profile]")
    keep("host", 640)
    _open(page, url, "/alert-rules?tab=channels", "[data-role=pause-add]")
    page.click("[data-role=pause-add]")
    keep("channels", 680)
    weekly = next((ctx.paths.root / "reports").glob("*/*weekly*.html"))
    _open(page, url, f"/reports/view/{weekly.parent.name}/{weekly.name}", "main, body")
    keep("weekly", 860)


WIDTH = 1120  # wide enough for the pages' full layout, narrow enough to read on an A4 page


def main() -> int:
    from playwright.sync_api import sync_playwright

    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp, demo(Path(tmp)) as (url, ctx), sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_context(locale="zh-TW", viewport={"width": WIDTH, "height": 900}, device_scale_factor=2).new_page()
        page.goto(url + "/")
        page.fill("input[autocomplete=username]", "illumio")
        page.fill("input[type=password]", PASSWORD)
        page.click("button[type=submit]")
        page.wait_for_selector(".shell")
        shoot(page, url, ctx)
        browser.close()
    for f in sorted(OUT.glob("*.png")):
        print(f"{f.relative_to(REPO)}  {f.stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
