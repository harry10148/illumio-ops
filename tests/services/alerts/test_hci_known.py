"""A mark of any shape stored (an old version's, one edited by hand) neither stops the alert evaluation nor the
pages that show the marks (6.31.0 review)."""
import pytest

from illumio_ops.domain.values import IngestSource
from illumio_ops.services.alerts import known
from illumio_ops.services.alerts.evaluate import evaluate_lateral
from illumio_ops.store.flowdb import ingest_state
from tests.services.alerts.test_evaluate import NOW, _alerts, _detect, _mark, minutes
from tests.services.collect.conftest import configured_ctx


@pytest.fixture
def ctx(tmp_path):  # as test_evaluate's: a traffic collection has succeeded
    c = configured_ctx(tmp_path)
    with c.flows().connect() as conn:
        ingest_state.mark_ok(conn, IngestSource.TRAFFIC, NOW - minutes(30), watermark=NOW - minutes(30), rows=0)
    return c


@pytest.mark.parametrize("fingerprint", ["new|a|b|²|6", "new|a|b|--5|6", "new|a|b|22|٣", "newproc|h|1|6", "|", "new"])
def test_a_strange_fingerprint_is_shown_as_text(ctx, fingerprint):
    _mark(ctx, fingerprint=fingerprint)
    [view] = known.list_known(ctx).items
    assert isinstance(view.what, str)
    if fingerprint == "newproc|h|1|6":  # a process's name is not read as a port
        assert "port" not in view.what


def test_the_evaluation_does_not_depend_on_what_the_page_works_out(ctx, monkeypatch):
    mark = _mark(ctx)
    _mark(ctx, fingerprint="new|x|y|²|6", subject="odd")

    def broken(_ctx):
        raise ValueError("the page's view of the marks")
    monkeypatch.setattr(known, "list_known", broken)
    evaluate_lateral(ctx, now=NOW)
    _detect(ctx, at=NOW + minutes(1))
    assert evaluate_lateral(ctx, now=NOW + minutes(2)).fired == 1
    [a] = _alerts(ctx)
    assert a["grouped_annotation"] == mark
