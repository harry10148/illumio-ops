"""All current report types generate HTML and XLSX. JSON/CSV stay as values for saved files only."""
from datetime import UTC, datetime

import pytest

from illumio_ops.domain.report import ReportDocument
from illumio_ops.domain.values import ReportFormat, ReportStatus, ReportType
from illumio_ops.services.alerts.channels import SendResult
from illumio_ops.services.reports import deliver, generate, registry
from illumio_ops.services.reports.registry import (
    BuildInput,
    ReportParams,
    ReportSpec,
    specs,
)
from illumio_ops.store import reports as store
from tests.services.collect.conftest import configured_ctx

NOW = datetime(2026, 10, 30, 1, tzinfo=UTC)


def _doc(inp: BuildInput) -> ReportDocument:
    return ReportDocument(report_type=inp.params.report_type, lang=inp.lang, title="T", period_start=inp.start,
                          period_end=inp.end, generated_at=inp.now, pce_label=inp.pce_label, kpis=(), findings=(),
                          data_quality=(), sections=())


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    reg = {t: ReportSpec(report_type=t, group="policy", needs_traffic=False, build=_doc)
           for t in ReportType if t is not ReportType.POLICY_RESOLVER}
    monkeypatch.setattr(registry, "REGISTRY", reg)
    return configured_ctx(tmp_path)


def _run(ctx, formats):
    rid = generate.enqueue(ctx, ReportParams(report_type=ReportType.LATERAL_POSTURE, formats=formats), trigger="manual",
                           schedule_id=None, now=NOW)
    generate.run_queued(ctx, now=NOW)
    with ctx.db() as conn:
        return store.get(conn, rid)


def test_no_generated_spec_offers_json_or_csv():
    assert all(set(spec.formats) == {ReportFormat.HTML, ReportFormat.XLSX} for spec in specs().values())


@pytest.mark.parametrize("fmt", [ReportFormat.JSON, ReportFormat.CSV])
def test_json_and_csv_are_refused_for_new_reports(ctx, fmt):
    settings = ctx.settings.current()
    assert generate.refusal(settings, ReportParams(report_type=ReportType.LATERAL_POSTURE, formats=(fmt,))) == \
        "rpt_err_format_unsupported"


def test_html_and_xlsx_written(ctx):
    row = _run(ctx, (ReportFormat.HTML, ReportFormat.XLSX))
    assert row.status is ReportStatus.DONE and {f.rsplit(".", 1)[1] for f in row.files} == {"html", "xlsx"}


def test_mail_large_files_not_attached(ctx, monkeypatch, tmp_path):
    ctx.settings.update(ctx.settings.current().revision, lambda d: d["alerts"]["channels"]["smtp"].update(
        enabled=True, host="smtp.example.com", sender="ops@example.com", recipients=["a@example.com"]))
    sent = {}
    monkeypatch.setattr(deliver, "send_mail", lambda smtp, **kw: sent.update(kw) or SendResult(True, None))
    monkeypatch.setattr(deliver, "MAX_ATTACHMENTS_BYTES", 10)
    big = tmp_path / "x.xlsx"
    big.write_bytes(b"0" * 100)
    doc = _doc(BuildInput(ctx=ctx, params=ReportParams(report_type=ReportType.LATERAL_POSTURE,
                                                       formats=(ReportFormat.XLSX,)),
                          start=NOW, end=NOW, lang=ctx.settings.current().display.language, tz=UTC, now=NOW,
                          pce_label="p"))
    deliver.deliver(ctx, 1, doc, ReportParams(report_type=ReportType.LATERAL_POSTURE,
                                              formats=(ReportFormat.XLSX,)), [big], tz=UTC)
    assert sent["attachments"] == [] and "Reports page" in sent["text"]
