"""Writes the identifiers Graylog holds of what this product sent, one a line, for
`python -m illumio_ops.crosscheck siem --received FILE`:

    GRAYLOG_TOKEN=... python scripts/received_from_graylog.py https://graylog:9000 --input INPUT_ID --days 7 > received.txt

The token is read from the environment only. Reads; changes nothing."""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.request
from datetime import UTC, datetime, timedelta

STEP = timedelta(hours=6)
MOST = 10_000  # Graylog's own page limit: a step that fills it is split


def _page(url: str, token: str, query: str, start: datetime, end: datetime) -> list[list[str]]:
    body = {"query": query, "fields": ["externalId", "event_href"], "size": MOST,
            "timerange": {"type": "absolute", "from": _t(start), "to": _t(end)}}
    req = urllib.request.Request(f"{url.rstrip('/')}/api/search/messages", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json",
                                          "X-Requested-By": "illumio-ops",
                                          "Authorization": "Basic " + base64.b64encode(f"{token}:token".encode()).decode()})
    with urllib.request.urlopen(req, timeout=60) as resp:
        rows: list[list[str]] = json.load(resp)["datarows"]
    return rows


def _t(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("url")
    ap.add_argument("--input", required=True, help="the id of the Graylog input this product sends to")
    ap.add_argument("--days", type=int, default=7)
    args = ap.parse_args()
    token = os.environ.get("GRAYLOG_TOKEN", "")
    if not token:
        sys.stderr.write("GRAYLOG_TOKEN is not set\n")
        return 2
    end = datetime.now(UTC) + timedelta(minutes=5)
    spans = []
    at = end - timedelta(days=args.days, hours=12)
    while at < end:
        spans.append((at, min(at + STEP, end)))
        at += STEP
    while spans:
        a, b = spans.pop()
        rows = _page(args.url, token, f"gl2_source_input:{args.input}", a, b)
        if len(rows) >= MOST and b - a > timedelta(minutes=1):
            mid = a + (b - a) / 2
            spans += [(a, mid), (mid, b)]
            continue
        for row in rows:
            ref = next((x for x in row if x and x != "-"), None)
            if ref:
                sys.stdout.write(ref + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
