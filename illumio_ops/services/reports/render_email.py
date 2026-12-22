"""The report email (spec §6.5.5; UI redesign spec §9.1): the body is the report's first page — the conclusion,
what to know before reading the numbers, the three lead numbers, the three things to do — and a link back to the
GUI, readable without opening an attachment. The findings one by one and the data notes are in the report, not
here. What it says about things to do is render_html.to_do's judgement, the one the HTML's first page prints.
The text and the HTML are written from the same parts, so they say the same.

Length rules: MAIL_KPIS numbers (the others are in the report); the first TOP_ACTIONS things to do and how many
more there are, each one sentence and where to start; the report's first MAIL_SHARES share bars, every part of each, and how many more bars there are (a ranking is in the report only:
its numbers are a table's). Only the
subject is ever cut (SUBJECT_MAX), with an ellipsis.

Colours are the report shell's own tokens (email clients do not read CSS variables, so the values are taken from
report_shell.css, never a second palette). A share bar is in the colours the report draws it in (render_html's
CONSOLE_PALETTE), as a table of coloured cells, not the report's SVG: mail clients drop inline SVG and background
images, so there is no hatching — HIGH, hatched red in the report, is the dark orange here (PART_COLOUR), darker as
it is worse, and the part with no answer is white with a dashed edge."""
from __future__ import annotations

import html
from datetime import timedelta, tzinfo

from illumio_ops.domain.conclusion import brief
from illumio_ops.domain.report import (
    ChartTone,
    Kpi,
    ReportDocument,
    ShareBlock,
    period_text,
)
from illumio_ops.domain.values import Language
from illumio_ops.services.alerts.messages import Rendered
from illumio_ops.services.mail_tokens import SEVERITY_BORDER, TOKENS
from illumio_ops.services.reports.render_html import (
    BETTER_KEYS,
    CONSOLE_PALETTE,
    LEAD_KPIS,
    compared,
    fmt_number,
    kpi_trend,
    share_pct,
    status_words,
    to_do,
    todo_sentences,
    tr,
)


def _value(k: Kpi, lang: Language) -> str:
    if k.value is None:
        return tr(lang, "rpt_kpi_no_value")
    return fmt_number(k.value) + ("%" if k.unit == "percent" else "")


SUBJECT_MAX = 200
MAIL_KPIS = LEAD_KPIS  # the numbers the first page leads with


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


MAIL_SHARES = 4
# a part's colour in a mail (the report's chart colours, report_shell.css [data-part], without hatching): severity
# darker as more severe, and so the grades and states; HIGH and a warning share one (they are never in one bar), every
# other two differ
_PART_TOKEN: dict[ChartTone, str] = {
    "crit": "tone-crit-fg", "high": "tone-warn-fg", "warn": "tone-warn-fg", "warn-soft": "tone-warn-border",
    "ok": "tone-ok-fg", "ok-soft": "tone-ok-border", "info": "tone-info-fg", "neutral": "tone-info-border"}
PART_COLOUR: dict[ChartTone, str] = {**{k: CONSOLE_PALETTE[v] for k, v in _PART_TOKEN.items()}, "none": "#FFFFFF"}


def _swatch(tone: ChartTone, size: str) -> str:
    edge = f'1px dashed {CONSOLE_PALETTE["tone-info-border"]}' if tone == "none" else f"1px solid {PART_COLOUR[tone]}"
    return f"background:{PART_COLOUR[tone]};border:{edge};{size}"


def _shares(doc: ReportDocument) -> tuple[list[str], str]:
    """The first MAIL_SHARES share bars of the report, as text lines and HTML; nothing when it has none."""
    bars = [b for s in doc.sections for b in s.blocks if isinstance(b, ShareBlock)]
    if not bars:
        return [], ""
    t, lang = TOKENS, doc.lang
    title = tr(lang, "rpt_mail_charts")
    lines, parts = [title], [f"<h3>{_e(title)}</h3>"]
    for b in bars[:MAIL_SHARES]:
        lines.append(b.title)
        parts.append(f'<div style="color:{t["text-1"]};font-weight:600;margin:10px 0 4px">{_e(b.title)}</div>')
        whole = sum(p.value for p in b.parts)
        if not whole:
            lines.append(b.empty_text)
            parts.append(f'<div style="color:{t["text-2"]}">{_e(b.empty_text)}</div>')
            continue
        cells = "".join(
            f'<td width="{100 * p.value / whole:.2f}%" bgcolor="{PART_COLOUR[p.tone]}" '
            f'style="{_swatch(p.tone, "height:14px;padding:0;font-size:0;line-height:0")}"></td>'
            for p in b.parts if p.value)
        parts.append(f'<table role="presentation" style="border-collapse:collapse;width:100%;table-layout:fixed">'
                     f"<tr>{cells}</tr></table>")
        legend = []
        for p in b.parts:
            pct = share_pct(p.value, whole)
            lines.append(f"- {p.label}: {p.value:,} ({pct})")
            legend.append(
                f'<span style="display:inline-block;margin:4px 14px 0 0;white-space:nowrap">'
                f'<span style="display:inline-block;vertical-align:middle;{_swatch(p.tone, "width:10px;height:10px")}">'
                f'</span> {_e(p.label)}: <b>{p.value:,}</b> <span style="color:{t["text-2"]}">({_e(pct)})</span></span>')
        parts.append(f'<div style="font-size:13px">{"".join(legend)}</div>')
    if len(bars) > MAIL_SHARES:
        more = tr(lang, "rpt_mail_charts_more", n=len(bars) - MAIL_SHARES)
        lines.append(more)
        parts.append(f'<p style="color:{t["text-2"]}">{_e(more)}</p>')
    lines.append("")
    return lines, "".join(parts)


def _subject(doc: ReportDocument, tz: tzinfo | None) -> str:
    """'Weekly overview 12/14–12/20: 6 high findings, 3 VENs out of contact': what it is, of when, and its numbers in
    a few words (6.22.0: with the whole opening sentence it was 183 characters, and a phone showed the prefix). It
    never says "nothing to act on" where rules were not evaluated or a result is missing (render_html.status_words)."""
    lang, verdict = doc.lang, to_do(doc)
    first = doc.period_start.astimezone(tz)
    last = (doc.period_end - timedelta(microseconds=1)).astimezone(tz)
    days = f"{first:%m/%d}" if first.date() == last.date() else f"{first:%m/%d}–{last:%m/%d}"
    words = brief(doc, lambda key, params: tr(lang, key, **params))
    lacking = verdict is not None and bool(verdict.held or verdict.pending)
    if verdict is not None and not words:
        words = (tr(lang, "rpt_mail_status_items", n=len(doc.findings)) if doc.findings and not lacking
                 else status_words(doc, verdict))
    elif verdict is not None and lacking:
        words = tr(lang, "rpt_mail_status_lacking", brief=words, status=status_words(doc, verdict))
    subject = (tr(lang, "rpt_mail_subject", title=doc.title, period=days, status=words) if words
               else tr(lang, "rpt_mail_subject_plain", title=doc.title, period=days))
    return subject if len(subject) <= SUBJECT_MAX else subject[:SUBJECT_MAX - 1] + "…"


def render_email(doc: ReportDocument, *, tz: tzinfo | None, note: str | None = None,
                 attached: bool = False) -> Rendered:
    """`note`: a line before the link saying an attachment was left out for its size. `attached`: the email carries
    the report as a file, so an email without a link says where its findings are (when it has any)."""
    lang = doc.lang
    period = period_text(doc.period_start, doc.period_end, tz)
    subject = _subject(doc, tz)
    t = TOKENS
    lines = [f"{doc.title}  {period}", f"PCE: {doc.pce_label}", ""]
    parts = [(f'<h2 style="margin:0 0 4px">{_e(doc.title)}</h2>'
              f'<div style="color:{t["text-3"]};font-size:12px">{_e(period)} · PCE {_e(doc.pce_label)}</div>')]
    if doc.conclusion:
        lines += [doc.conclusion, ""]
        parts.append(f'<p style="font-size:16px;font-weight:600;margin:12px 0">{_e(doc.conclusion)}</p>')
    if doc.caveats:
        title = tr(lang, "rpt_caveats_title")
        lines += [title, *doc.caveats, ""]
        parts.append(
            f'<div style="border-left:3px solid {t["accent-fg"]};background:{t["surface-2"]};padding:8px 12px;'
            f'margin:12px 0"><div style="font-weight:600">{_e(title)}</div>'
            + "".join(f'<div style="color:{t["text-2"]}">{_e(c)}</div>' for c in doc.caveats) + "</div>")

    kpis = doc.kpis[:MAIL_KPIS]
    if kpis:  # a report with no key number (nothing computed) prints no heading over nothing
        title = tr(lang, "rpt_mail_kpis")
        lines.append(title)
        cells = []
        for k in kpis:
            # under the value: the change from the previous period, which way is better, the number's own note —
            # each only when there is one
            under = [x for x in (kpi_trend(k, lang), tr(lang, BETTER_KEYS[k.better]) if k.better in BETTER_KEYS else "",
                                 k.note or "") if x]
            lines.append(f"- {k.label}: {_value(k, lang)}" + (f" ({'; '.join(under)})" if under else ""))
            cells.append(
                f'<td style="border:1px solid {t["line"]};padding:8px;vertical-align:top;width:{100 // MAIL_KPIS}%">'
                f'<div style="color:{t["text-2"]};font-size:12px">{_e(k.label)}</div>'
                f'<div style="color:{t["text-1"]};font-size:20px;font-weight:600">{_e(_value(k, lang))}</div>'
                + "".join(f'<div style="color:{t["text-3"]};font-size:12px">{_e(x)}</div>' for x in under) + "</td>")
        # the first page's sentence of what got worse and what better (6.19.1), under the numbers
        judged = [s for s in (compared(doc),) if s]
        lines += [*judged, ""]
        parts.append(f'<h3>{_e(title)}</h3><table style="border-collapse:collapse;width:100%;table-layout:fixed">'
                     f'<tr>{"".join(cells)}</tr></table>'
                     + "".join(f'<p style="color:{t["text-2"]};font-weight:600;margin:8px 0">{_e(s)}</p>'
                               for s in judged))

    todo = to_do(doc)
    if todo is not None:  # a custom report has no rules: nothing is said about things to do
        said = []  # the sentences under the list
        if todo.top:
            title = tr(lang, "rpt_actions_title", n=len(todo.top))
            lines.append(title)
            items = []
            for i, a in enumerate(todo.top, start=1):
                severity = tr(lang, "severity_" + a.severity.value)
                said_of = f"{a.short} {a.focus}".strip() if lang is not Language.ZH_TW else a.short + a.focus
                lines.append(f"{i}. [{severity}] {said_of}")
                items.append(
                    f'<div style="border-left:3px solid {t[SEVERITY_BORDER.get(a.severity, "tone-neutral-border")]};'
                    f'background:{t["surface-2"]};padding:6px 10px;margin:6px 0">'
                    f'<div style="color:{t["text-1"]};font-weight:600">{i}. [{_e(severity)}] {_e(said_of)}</div></div>')
            parts.append(f"<h3>{_e(title)}</h3>" + "".join(items))
            if todo.more:
                said.append(tr(lang, "rpt_mail_actions_more", n=todo.more))
        said += [sentence for sentence, _, _ in todo_sentences(doc, todo)]
        if todo.held:
            said.append(todo.held)
        lines += [*said, ""]
        parts += [f'<p style="color:{t["text-2"]}">{_e(x)}</p>' for x in said]

    shared, shown = _shares(doc)
    lines += shared
    if shown:
        parts.append(shown)

    # the last lines: an attachment left out for its size, then the link — or, without one, that there is none and
    # (when the report is attached) where the findings are
    last = [note] if note else []
    if doc.gui_link:
        lines += [*last, tr(lang, "rpt_mail_link", url=doc.gui_link)]
        link = f'<a style="color:{t["accent-fg"]}" href="{_e(doc.gui_link)}">{_e(tr(lang, "rpt_open_in_gui"))}</a>'
    else:
        last.append(tr(lang, "rpt_mail_no_link"))
        if attached and doc.findings:  # never after "nothing needs action", nor for a report without rules
            last.append(tr(lang, "rpt_mail_see_attachment"))
        lines += last
        link = ""
    foot = "<br>".join(_e(x) for x in last)
    parts.append(
        (f'<p style="color:{t["text-3"]};font-size:12px;border-top:1px dashed {t["line"]};padding-top:6px">{foot}</p>'
         if foot else "") + (f"<p>{link}</p>" if link else ""))
    body = (f'<div style="font-family:sans-serif;color:{t["text-1"]};max-width:720px;overflow-wrap:anywhere">'
            + "".join(parts) + "</div>")
    lang_attr = "zh-TW" if lang is Language.ZH_TW else "en"
    page = f'<!DOCTYPE html><html lang="{lang_attr}"><head><meta charset="utf-8"></head><body>{body}</body></html>'
    return Rendered(subject=subject, text="\n".join(lines), html=page, card=None, payload=None)
