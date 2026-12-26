"""The documents (docs/*.md) as PDF files, for the installation bundle: customers get them with the program.

    python scripts/docs_pdf.py [DIR]      (default: build/docs)

Needs the development packages (requirements-dev.txt), Playwright's Chromium, and a Traditional Chinese font. The same
commit gives the same files: the dates in them are the commit's.
"""
from __future__ import annotations

import base64
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from markdown_it import MarkdownIt
from pypdf import PdfReader, PdfWriter
from pypdf.generic import TextStringObject

REPO = Path(__file__).resolve().parents[1]
DOCS = REPO / "docs"
TAIPEI = timezone(timedelta(hours=8))
FONTS = REPO / "web" / "src" / "styles" / "fonts"
sys.path.insert(0, str(REPO))

from illumio_ops import __version__

# Illumio's palette. Headings in Montserrat; Chinese in Microsoft JhengHei, or Noto Sans CJK TC where that is not
# installed (a Linux build host).
CSS = """
@font-face { font-family: Montserrat; src: url(data:font/woff2;base64,%(font)s) format("woff2"); font-weight: 300 700 }
/* Diagrams are drawn with one column for a letter and two for a Chinese character: DejaVu Sans Mono's column is .602 of its
   size, so the Chinese beside it is set 1.204 times as large. (The CJK monospace fonts make a box's lines two columns.) */
@font-face { font-family: Column; src: local("Noto Sans CJK TC Regular"), local("NotoSansCJKtc-Regular"), local("Noto Sans CJK TC"); size-adjust: 120.4%% }
@page { size: A4; margin: 17mm 17mm 18mm }
* { box-sizing: border-box }
body { margin: 0; color: #313638; font: 9.6pt/1.65 Montserrat, "Microsoft JhengHei", "Noto Sans CJK TC", sans-serif }
header { border-top: 5pt solid #FF5500; padding: 26pt 0 14pt; margin-bottom: 16pt; border-bottom: .6pt solid #cfc8ba }
header p { margin: 0; color: #5c6467 } header .name { font-weight: 600; color: #313638; letter-spacing: .02em }
h1 { font-size: 27pt; line-height: 1.25; margin: 4pt 0 8pt; font-weight: 600 }
nav { break-after: page } nav.short { break-after: auto } nav ol { list-style: none; margin: 0; padding: 0; columns: 1 }
nav li { display: flex; gap: 6pt; align-items: baseline; padding: 2.6pt 0; break-inside: avoid }
nav li.sub { padding: 1pt 0 1pt 14pt; color: #5c6467; font-size: 8.8pt }
nav a { color: inherit; text-decoration: none } nav i { flex: 1; border-bottom: .6pt dotted #a9a294 }
h2 { font-size: 15.5pt; line-height: 1.35; margin: 24pt 0 8pt; padding-top: 7pt; border-top: 1.6pt solid #FF5500; font-weight: 600; break-after: avoid }
h3 { font-size: 11.6pt; margin: 15pt 0 4pt; font-weight: 600; break-after: avoid }
p, ul, ol { margin: 0 0 7pt; orphans: 2; widows: 2 } ul, ol { padding-left: 16pt } li { margin: 0 0 2.6pt } li > p { margin: 0 }
strong { font-weight: 600 } a { color: #a83800; text-decoration: none }
code { font: 7.9pt/1.5 "DejaVu Sans Mono", "Noto Sans CJK TC", monospace; background: #F7F4EE; padding: .6pt 2.6pt; border-radius: 2pt; overflow-wrap: anywhere }
pre { background: #F7F4EE; border-left: 2.4pt solid #FF5500; padding: 7pt 9pt; margin: 4pt 0 10pt; break-inside: avoid; overflow: hidden }
pre code { font: 6.9pt/1.62 "DejaVu Sans Mono", Column, monospace; background: none; padding: 0; white-space: pre; overflow-wrap: normal }
table { width: 100%%; border-collapse: collapse; margin: 4pt 0 11pt; font-size: 8.7pt; line-height: 1.55 }
thead { display: table-header-group } th { text-align: left; font-weight: 600; background: #F7F4EE; border-bottom: 1pt solid #313638; padding: 4pt 6pt }
td { border-bottom: .5pt solid #ddd7ca; padding: 4.4pt 6pt; vertical-align: top } tr { break-inside: avoid }
th { white-space: nowrap } td:first-child { min-width: 66pt } td.short { white-space: nowrap } td code { font-size: 7.3pt }
figure { margin: 6pt 0 11pt; break-inside: avoid } img { width: 100%%; border: .6pt solid #cfc8ba; border-radius: 3pt; display: block }
figcaption { font-size: 8.4pt; color: #5c6467; margin-top: 3pt } blockquote { margin: 0 0 8pt; color: #5c6467 }
"""
FOOT = ('<div style="width:100%%;margin:0 17mm;font:7pt \'Noto Sans CJK TC\',sans-serif;color:#5c6467;display:flex;justify-content:space-between">'
        '<span>illumio-ops %s　%s</span><span class="pageNumber"></span></div>')


CUT = """[...document.querySelectorAll('pre, table, figure')].filter((e) => e.scrollWidth > e.clientWidth + 1
  || e.getBoundingClientRect().right > document.documentElement.clientWidth + 1).map((e) => e.innerText.slice(0, 80))"""


def built_at() -> datetime:
    epoch = os.environ.get("SOURCE_DATE_EPOCH") or subprocess.run(["git", "-C", str(REPO), "log", "-1", "--format=%ct"],
                                                                 capture_output=True, text=True, check=True).stdout
    return datetime.fromtimestamp(int(epoch), UTC)


def titles() -> dict[str, str]:
    return {p.name: re.search(r"^# (.+)$", p.read_text(encoding="utf-8"), re.MULTILINE)[1]  # type: ignore[index]
            for p in sorted(DOCS.glob("*.md"))}


def _links(text: str, names: dict[str, str]) -> str:
    """Another document is named, not linked: which file it is on the reader's side is not known."""
    return re.sub(r"\[([^\]]*)\]\(([\w-]+\.md)(?:#[^)]*)?\)", lambda m: f"《{names[m[2]]}》", text)


def page(path: Path, pages: dict[str, int]) -> tuple[str, str]:
    """(title, the document as one HTML page). `pages` holds each heading's page once it is known."""
    names = titles()
    text = re.sub(r"<!-- .*? -->\n", "", path.read_text(encoding="utf-8"))
    title, _, rest = _links(text, names).partition("\n")
    rest = rest.lstrip("\n")
    intro, _, rest = rest.partition("\n\n") if not rest.startswith(("#", ">", "|")) else ("", "", rest)
    md = MarkdownIt("commonmark").enable("table")
    body = md.render(rest)
    heads: list[tuple[str, str, str]] = []

    def head(m: re.Match[str]) -> str:
        heads.append((m[1], f"h{len(heads)}", m[2]))
        return f'<h{m[1]} id="{heads[-1][1]}">{m[2]}</h{m[1]}>'
    body = re.sub(r"<h([23])>(.*?)</h\1>", head, body)

    def image(m: re.Match[str]) -> str:
        data = base64.b64encode((DOCS / m[1]).read_bytes()).decode()
        return f'<figure><img alt="" src="data:image/png;base64,{data}"><figcaption>{m[2]}</figcaption></figure>'
    body = re.sub(r'<p><img src="([^"]+)" alt="([^"]*)" /></p>', image, body)
    # A column of short words (a severity, a number) keeps each on one line, however long its neighbours are.
    body = re.sub(r"<td>([^<]{1,9})</td>", r'<td class="short">\1</td>', body)
    subs = len(heads) <= 45  # a long reference lists its chapters only
    toc = "".join(f'<li{" class=sub" if level == "3" else ""}><a href="#{ref}">{name}</a><i></i><span>{pages.get(ref, "")}</span></li>'
                  for level, ref, name in heads if level == "2" or subs)
    name = title.removeprefix("# ")
    font = base64.b64encode((FONTS / "Montserrat-VF.woff2").read_bytes()).decode()
    return name, (f'<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><title>{html.escape(name)}</title><style>{CSS % {"font": font}}</style></head><body>'
                  f'<header><p class="name">illumio-ops</p><h1>{name}</h1><p>{md.renderInline(intro)}</p>'
                  f'<p>適用版本 {__version__}　{built_at().astimezone(TAIPEI):%Y-%m-%d}</p></header><nav{' class=short' if len(heads) < 10 else ''}><ol>{toc}</ol></nav><main>{body}</main></body></html>')


def _where(pdf: Path) -> dict[str, int]:
    """The page each heading is on (1 is the first), from the named destinations its contents list links to."""
    reader = PdfReader(pdf)
    return {name.lstrip("/"): reader.get_destination_page_number(d) + 1 for name, d in reader.named_destinations.items()}


def _need_chinese() -> None:
    """Without a Traditional Chinese font on the host every word is an empty box, and nothing else says so."""
    listed = shutil.which("fc-list")
    if listed and not subprocess.run([listed, ":lang=zh-tw"], capture_output=True, text=True, check=True).stdout.strip():
        raise SystemExit("no Traditional Chinese font on this host: install Noto Sans CJK (fonts-noto-cjk)")


def _renumber(value: Any, names: dict[str, str]) -> Any:
    """Chromium names a table's header cells by its own count of nodes, which is not the same twice."""
    if isinstance(value, dict):
        for k in value:
            value[k] = _renumber(value.raw_get(k), names)  # type: ignore[attr-defined]
    elif isinstance(value, list):
        value[:] = [_renumber(v, names) for v in value]
    elif isinstance(value, str) and re.fullmatch(r"node\d{8}", value):
        return TextStringObject(names.setdefault(value, f"cell{len(names):08d}"))
    return value


def _settle(pdf: Path, out: Path, title: str) -> None:
    """The same bytes for the same content: no time of its own, no random id."""
    writer = PdfWriter(clone_from=pdf)
    names: dict[str, str] = {}
    for made in writer._objects:
        _renumber(made, names)
    stamp = f"D:{built_at():%Y%m%d%H%M%S}+00'00'"
    writer.add_metadata({"/Title": f"illumio-ops {title}", "/CreationDate": stamp, "/ModDate": stamp, "/Producer": "illumio-ops", "/Creator": "illumio-ops"})
    writer._ID = None
    writer.write(out)


def build(out: Path) -> list[Path]:
    from playwright.sync_api import sync_playwright

    _need_chinese()
    out.mkdir(parents=True, exist_ok=True)
    made: list[Path] = []
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
        browser = p.chromium.launch()
        tab: Any = browser.new_page(viewport={"width": 665, "height": 990})  # what an A4 page has between its margins
        for path in sorted(DOCS.glob("*.md")):
            draft, pages = Path(tmp) / "draft.pdf", {}
            for _ in range(2):  # once to learn the pages, once with them in the contents list
                title, text = page(path, pages)
                tab.set_content(text, wait_until="load")
                tab.evaluate("document.fonts.ready")
                if cut := tab.evaluate(CUT):  # a line longer than the paper would lose its end, and nobody would know
                    raise SystemExit(f"{path.name}: wider than the page: {cut}")
                tab.pdf(path=draft, prefer_css_page_size=True, display_header_footer=True, header_template="<span></span>",
                        footer_template=FOOT % (__version__, title), outline=True, tagged=True, print_background=True)
                pages = _where(draft)
            made.append(out / f"{path.stem}.pdf")
            _settle(draft, made[-1], title)
        browser.close()
    return made


if __name__ == "__main__":
    for f in build(Path(sys.argv[1]) if len(sys.argv) > 1 else REPO / "build" / "docs"):
        print(f"{f}  {len(PdfReader(f).pages)} pages, {f.stat().st_size // 1024} KB")
