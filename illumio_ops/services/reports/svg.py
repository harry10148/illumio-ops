"""Inline SVG charts for reports (no plotting library: the bundle stays small and the HTML self-contained)."""
from __future__ import annotations

import html
from collections.abc import Sequence

# Bars are coloured by the shell stylesheet (render_html.EXTRA_CSS), not here: no colour literals in markup.
MAX_BAR = 40.0  # one day of data must not fill the chart


def bar_svg(points: Sequence[tuple[str, int | float | None]], *, width: int = 640, height: int = 160) -> str:
    """One bar per point; a None point is a gap with its label kept (no data is not 0)."""
    n = max(len(points), 1)
    top = max((v for _, v in points if v is not None), default=0) or 1
    pad_bottom, pad_top = 22, 14
    slot = width / n
    bar_w = min(max(slot * 0.7, 1.0), MAX_BAR)
    usable = height - pad_bottom - pad_top
    parts = [(f'<svg class="report-bars" role="img" viewBox="0 0 {width} {height}" width="100%" '
             f'preserveAspectRatio="none" xmlns="http://www.w3.org/2000/svg">')]
    label_every = max(1, n // 12)
    for i, (label, value) in enumerate(points):
        x = i * slot + (slot - bar_w) / 2
        if value is not None:
            h = usable * (value / top)
            parts.append(f'<rect x="{x:.1f}" y="{height - pad_bottom - h:.1f}" width="{bar_w:.1f}" '
                         f'height="{h:.1f}"><title>{html.escape(label)}: {value}</title></rect>')
        if i % label_every == 0:
            parts.append(f'<text x="{x + bar_w / 2:.1f}" y="{height - 6}" font-size="10" text-anchor="middle">'
                         f'{html.escape(label)}</text>')
    peak = max((v for _, v in points if v is not None), default=None)
    if peak is not None:
        parts.append(f'<text x="2" y="10" font-size="10">{html.escape(str(peak))}</text>')
    parts.append("</svg>")
    return "".join(parts)


# Parts drawn hatched: the second of two parts that share a colour (HIGH beside CRITICAL), and the part with no
# answer. A pattern is defined in each chart that uses it, under an id unique in the document (`uid`).
HATCHED = frozenset({"high", "none"})


def _hatch(uid: str, tone: str) -> str:
    return (f'<pattern id="{uid}-{tone}" class="hatch" data-part="{tone}" patternUnits="userSpaceOnUse" width="6" '
            f'height="6" patternTransform="rotate(45)"><rect class="hatch-bg" width="6" height="6"/>'
            f'<rect class="hatch-line" width="2" height="6"/></pattern>')


def _fill(uid: str, tone: str) -> str:
    return f' fill="url(#{uid}-{tone})"' if tone in HATCHED else ""


def share_svg(parts: Sequence[tuple[str, int, str]], *, uid: str) -> str:
    """One bar of a whole's parts (label, value, tone), left to right in the given order. No viewBox: the bar is as wide
    as the page and a hatch keeps its spacing at any width. A part of 0 is not drawn (the legend still lists it)."""
    total = sum(v for _, v, _ in parts) or 1
    tones = sorted({t for _, v, t in parts if v and t in HATCHED})
    defs = f"<defs>{''.join(_hatch(uid, t) for t in tones)}</defs>" if tones else ""
    x = 0.0
    rects = []
    for label, value, tone in parts:
        if not value:
            continue
        w = 100 * value / total
        rects.append(f'<rect data-part="{tone}" x="{x:.3f}%" width="{w:.3f}%" height="100%"{_fill(uid, tone)}>'
                     f"<title>{html.escape(label)}: {value:,}</title></rect>")
        x += w
    return (f'<svg class="chart-share-bar" role="img" width="100%" height="22" xmlns="http://www.w3.org/2000/svg">'
            f"{defs}{''.join(rects)}</svg>")


def swatch_svg(tone: str, *, uid: str) -> str:
    """The legend's square for a part, drawn as its part of the bar is."""
    defs = f"<defs>{_hatch(uid, tone)}</defs>" if tone in HATCHED else ""
    return (f'<svg class="swatch" aria-hidden="true" width="12" height="12" xmlns="http://www.w3.org/2000/svg">{defs}'
            f'<rect data-part="{tone}" width="12" height="12"{_fill(uid, tone)}/></svg>')


def rank_bar_svg(value: float, scale: float, *, tone: str | None = None, uid: str = "") -> str:
    """One bar of a ranking: its share of `scale` (the largest value, or a fixed full mark such as 100), in the colour
    its tone means (None: the ranking's one colour)."""
    w = max(0.0, min(100.0, 100 * value / scale)) if scale else 0.0
    part = f' data-part="{tone}"' if tone else ""
    defs = f"<defs>{_hatch(uid, tone)}</defs>" if tone in HATCHED else ""
    return (f'<svg class="rank-bar" aria-hidden="true" width="100%" height="14" xmlns="http://www.w3.org/2000/svg">{defs}'
            f'<rect class="rank-track" width="100%" height="100%"/><rect class="rank-fill"{part} width="{w:.3f}%" '
            f'height="100%"{_fill(uid, tone) if tone else ""}/></svg>')
