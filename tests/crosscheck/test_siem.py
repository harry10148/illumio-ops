"""The SIEM's side against ours: what was handed over and is not there is named (6.28.0)."""
from datetime import timedelta

import pytest

from illumio_ops.crosscheck import siem
from illumio_ops.crosscheck.model import Run
from illumio_ops.services import operator_log
from illumio_ops.services.siem.dispatch import run_siem
from tests.services.siem.conftest import (
    NOW,
    FakeTransport,
    add_events,
    configure,
    destination,
)
from tests.web.conftest import make_ctx


@pytest.fixture
def sent(tmp_path):
    ctx = make_ctx(tmp_path)
    configure(ctx, destination(sources=["audit", "operations"]))
    run_siem(ctx, transport_factory=lambda d: FakeTransport())
    add_events(ctx, [1, 2, 3])
    operator_log.record(ctx, "auth.login", actor="ann", source_ip="10.0.0.1")
    t = FakeTransport()
    run_siem(ctx, transport_factory=lambda d: t)
    assert len(t.lines) == 4
    return ctx, t.lines, tmp_path / "received.txt"


def _run(ctx, path, dest=None):
    from datetime import UTC, datetime
    return Run(paths=ctx.paths, settings=ctx.settings.current(), pce=None, start=NOW - timedelta(days=1),
               end=datetime.now(UTC) + timedelta(minutes=1), now=NOW, cache={siem.RECEIVED: path, siem.DESTINATION: dest})


def _said(findings):
    return {f.item: (f.status, f.sample) for f in findings}


def test_all_received(sent):
    ctx, lines, path = sent
    path.write_text("\n".join(lines))
    assert _said(siem.check(_run(ctx, path))) == {"audit: received": ("consistent", None), "operation: received": ("consistent", None)}


def test_what_is_not_there_is_named_and_a_second_copy_is_no_fault(sent):
    ctx, lines, path = sent
    path.write_text("\n".join([*[x for x in lines if "events/e2" not in x], lines[0]]))
    found = siem.check(_run(ctx, path))
    status, sample = _said(found)["audit: received"]
    assert status == "inconsistent" and [s["ref"] for s in sample] == ["/orgs/1/events/e2"]
    assert "1 more than once" in next(f.detail for f in found if f.item == "audit: received")


def test_an_empty_export_is_never_a_pass_and_a_file_is_needed(sent):
    ctx, _, path = sent
    path.write_text("nothing of ours\n")
    assert [f.status for f in siem.check(_run(ctx, path))] == ["inconsistent"]
    with pytest.raises(siem.NoReceivedFile):
        siem.check(_run(ctx, None))
    assert [f.status for f in siem.check(_run(ctx, path, "other"))] == ["unchecked"]
