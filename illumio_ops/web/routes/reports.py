"""Reports: the catalog, generating one, the list, one report, deleting one or several (spec §6.5 報表, §6.5.5), and
a report's file — downloaded, or an HTML report opened in the browser (not under /api: a file, not an envelope; the
login check is done here)."""
from __future__ import annotations

from datetime import UTC, datetime
from html import escape
from typing import Any

from flask import Blueprint, Response, request, send_from_directory
from flask_login import current_user
from pydantic import BaseModel, Field, ValidationError

from illumio_ops.i18n import translate
from illumio_ops.services.mail_tokens import TOKENS
from illumio_ops.services.reports import retention, views
from illumio_ops.services.reports.generate import REFUSAL_FIELDS, reach, refusal
from illumio_ops.services.reports.registry import ReportParams
from illumio_ops.services.reports.views import Catalog, ReportItem, ReportPage
from illumio_ops.web.auth import get_ctx
from illumio_ops.web.contract import ApiFailure, Empty, api_route, operation
from illumio_ops.web.errors import api_error


class ListQuery(BaseModel):
    page: int = Field(default=1, ge=1, le=10_000)


BULK_MAX = 500


class BulkDelete(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=BULK_MAX)
    created_at: dict[int, datetime] = Field(default_factory=dict)


class BulkDeleted(BaseModel):
    removed: list[int]
    running: list[int]  # being made: kept, deleted once done
    missing: list[int]


# An HTML report opened in the browser runs its own inline style and table script, which the console's policy
# forbids. It gets its own: a sandbox without allow-same-origin gives the page an opaque origin, so its script can
# reach neither the console's session cookie nor its API, and it may load nothing from anywhere.
INLINE_REPORT_CSP: dict[str, str | list[str]] = {
    "default-src": "'none'",
    "style-src": "'unsafe-inline'",
    "script-src": "'unsafe-inline'",
    "img-src": "data:",
    "base-uri": "'none'",
    "form-action": "'none'",
    "sandbox": "allow-scripts allow-modals allow-popups allow-popups-to-escape-sandbox",
}


OP_CATALOG = operation("reports.catalog", "GET", "/api/reports/catalog", None, Catalog)
OP_LIST = operation("reports.list", "GET", "/api/reports", None, ReportPage)
OP_GET = operation("reports.get", "GET", "/api/reports/<int:report_id>", None, ReportItem)
OP_GENERATE = operation("reports.generate", "POST", "/api/reports", ReportParams, ReportItem)
OP_DELETE = operation("reports.delete", "DELETE", "/api/reports/<int:report_id>", None, Empty)
OP_BULK_DELETE = operation("reports.bulk_delete", "POST", "/api/reports/bulk-delete", BulkDelete, BulkDeleted)

bp = Blueprint("reports", __name__)


@api_route(bp, OP_CATALOG)
def catalog() -> Catalog:
    return views.catalog(get_ctx())


@api_route(bp, OP_LIST)
def list_reports() -> ReportPage:
    try:
        q = ListQuery.model_validate(request.args.to_dict())
    except ValidationError:
        raise ApiFailure(400, "invalid_input", "err_invalid_input", field="page") from None
    return views.list_reports(get_ctx(), page=q.page)


@api_route(bp, OP_GET)
def get_report(report_id: int) -> ReportItem:
    found = views.get_report(get_ctx(), report_id)
    if found is None:
        raise ApiFailure(404, "not_found", "err_not_found")
    return found


@api_route(bp, OP_GENERATE)
def generate(body: ReportParams) -> ReportItem:
    ctx = get_ctx()
    now = datetime.now(UTC)
    reason = refusal(ctx.settings.current(), body, now=now, reached=reach(ctx, now))
    if reason:
        raise ApiFailure(400, "invalid_input", reason, field=f"report.{REFUSAL_FIELDS[reason]}")
    return views.generate_now(ctx, body)


@api_route(bp, OP_DELETE)
def delete_report(report_id: int) -> Empty:
    raw_created_at = request.args.get("created_at")
    try:
        created_at = datetime.fromisoformat(raw_created_at) if raw_created_at else None
    except ValueError:
        raise ApiFailure(400, "invalid_input", "err_invalid_input", field="created_at") from None
    outcome = retention.remove_report(get_ctx(), report_id, by=str(current_user.get_id()), created_at=created_at)
    if outcome == "missing":
        raise ApiFailure(404, "not_found", "err_not_found")
    if outcome == "running":
        raise ApiFailure(409, "report_running", "gui_reports_err_running")
    return Empty()


@api_route(bp, OP_BULK_DELETE)
def bulk_delete(body: BulkDelete) -> BulkDeleted:
    ctx = get_ctx()
    out: dict[str, list[int]] = {"removed": [], "running": [], "missing": []}
    for rid in dict.fromkeys(body.ids):
        out[retention.remove_report(ctx, rid, by=str(current_user.get_id()), created_at=body.created_at.get(rid))].append(rid)
    return BulkDeleted(**out)


def _report_file(report_id: int, name: str, *, inline: bool) -> Response | tuple[Response, int]:
    ctx = get_ctx()
    if not current_user.is_authenticated:
        return api_error(401, "auth_required", "err_auth_required")
    if ctx.settings.current().web.must_change_password:
        return api_error(423, "password_change_required", "err_password_change_required")
    path = views.report_file(ctx, report_id, name)
    if path is None or (inline and path.suffix.lower() != ".html"):
        return _not_found(ctx, report_id)
    resp = send_from_directory(path.parent, path.name, as_attachment=not inline, max_age=0,
                               mimetype="text/html" if inline else None)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


# The page said when a report's file is not there: styled within itself (the console's own styles are not loaded on
# these routes), in the display language, with the way back to the list.
FILE_PAGE_CSP: dict[str, str | list[str]] = {
    "default-src": "'none'", "style-src": "'unsafe-inline'", "base-uri": "'none'", "form-action": "'none'",
    "frame-ancestors": "'none'"}
_PAGE = ("<!DOCTYPE html><html lang=\"{lang}\"><head><meta charset=\"utf-8\">"
         "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><title>{title}</title><style>"
         "body{{font-family:system-ui,-apple-system,'Segoe UI','Noto Sans TC',sans-serif;background:{ground};color:{text};"
         "margin:0;padding:48px 20px}}main{{max-width:560px;margin:0 auto;background:{card};border:1px solid {line};"
         "border-radius:8px;padding:28px}}h1{{font-size:20px;margin:0 0 12px}}p{{line-height:1.6;margin:0 0 16px}}"
         "a{{display:inline-block;background:{accent};color:{on_accent};text-decoration:none;padding:10px 16px;border-radius:6px}}"
         "</style></head><body><main><h1>{title}</h1><p>{body}</p><a href=\"/reports?tab=produced&amp;id={rid}\">{back}</a>"
         "</main></body></html>")


def _not_found(ctx: Any, report_id: int) -> tuple[Response, int]:
    """Still a 404; the file's name from the address is not repeated on the page."""
    lang = ctx.settings.current().display.language
    page = _PAGE.format(lang="zh-Hant" if lang.value == "zh_TW" else "en",
                        title=escape(translate(lang, "rpt_file_missing_title")),
                        body=escape(translate(lang, "rpt_file_missing_body")),
                        back=escape(translate(lang, "rpt_file_missing_back")), rid=report_id, ground=TOKENS["surface-2"],
                        text=TOKENS["text-1"], card=TOKENS["surface-1"], line=TOKENS["line"], accent=TOKENS["accent-fg"],
                        on_accent=TOKENS["accent-on"])
    return Response(page, mimetype="text/html"), 404


@bp.get("/reports/files/<int:report_id>/<name>")
def download(report_id: int, name: str) -> Response | tuple[Response, int]:
    return _report_file(report_id, name, inline=False)


@bp.get("/reports/view/<int:report_id>/<name>")
def open_inline(report_id: int, name: str) -> Response | tuple[Response, int]:
    """An HTML report shown in the browser (5.x /reports/<file>), under INLINE_REPORT_CSP."""
    return _report_file(report_id, name, inline=True)


# flask-talisman reads a view's own options from this attribute (what its @talisman(...) decorator sets).
open_inline.talisman_view_options = {"content_security_policy": INLINE_REPORT_CSP}  # type: ignore[attr-defined]
download.talisman_view_options = {"content_security_policy": FILE_PAGE_CSP}  # type: ignore[attr-defined]
