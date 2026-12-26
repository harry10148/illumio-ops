"""The documents name what the program has: their tables are the program's own, the pages and reports they send a reader
to are on the menu under that name, and every link and picture is there. They go out with the installation bundle, so
nothing of the test environments is in them."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from markdown_it import MarkdownIt

from scripts import docs_pdf
from scripts.gen_docs import pages
from tests.gates._scan import REPO_ROOT

DOCS = REPO_ROOT / "docs"
README = REPO_ROOT / "README.md"
PAGES = [README, *sorted(DOCS.glob("*.md"))]
ZH: dict[str, str] = json.loads((REPO_ROOT / "illumio_ops" / "i18n" / "zh_TW.json").read_text(encoding="utf-8"))
_FENCE = re.compile(r"```.*?```", re.DOTALL)
_GENERATED = re.compile(r"<!-- gen:([a-z-]+) -->.*?<!-- /gen:\1 -->", re.DOTALL)


def _words(prefix: str) -> set[str]:
    return {v for k, v in ZH.items() if k.startswith(prefix)}


# What each menu item holds, by the name on it: a path in the documents starts with one and goes on with one of its own.
MENU = {ZH["nav_system"]: _words("nav_system_"), ZH["nav_reports"]: _words("gui_reports_tab_") | _words("rpt_tab_"),
        ZH["nav_alert_rules"]: _words("rules_tab_")}
NAV = _words("nav_")


def broken_paths(text: str) -> list[str]:
    out = []
    for path in re.findall(r"「([^「」]+ › [^「」]+)」", text):
        first, second, *rest = path.split(" › ")
        if second not in MENU.get(first, set()) or any(r not in ZH.values() for r in rest):
            out.append(path)
    return out


def broken_links(page: Path, text: str) -> list[str]:
    targets = re.findall(r"\[[^\]]*\]\(([^)\s]+)\)", _FENCE.sub("", text))
    return [t for t in targets if not re.match(r"[a-z][a-z0-9+.-]*:|#", t) and not (page.parent / t.split("#", 1)[0]).exists()]


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_links_pictures_pages_and_reports_exist(page: Path) -> None:
    text = page.read_text(encoding="utf-8")
    assert broken_links(page, text) == []
    assert broken_paths(text) == [], "not a path of the menu (illumio_ops/i18n/zh_TW.json has the names)"
    assert [n for n in re.findall(r"「([^「」]+)」頁(?![面首])", text) if n not in NAV] == [], "no page of that name"
    assert [n for n in re.findall(r"〈([^〉]+)〉", text) if n not in ZH.values()] == [], "no report of that name"


def test_the_path_check_sees_a_page_that_moved() -> None:
    assert broken_paths("到「系統 › 安全」變更密碼，再到「系統 › 帳號」，最後「報表 › 通知通道」") == ["系統 › 帳號", "報表 › 通知通道"]


def test_tables_and_the_api_reference_are_the_programs_own() -> None:
    stale = [p.name for p, text in pages().items() if not p.exists() or p.read_text(encoding="utf-8") != text]
    assert stale == [], "run: python scripts/gen_docs.py"


def test_the_readme_lists_every_document() -> None:
    readme = README.read_text(encoding="utf-8")
    assert [p.name for p in PAGES[1:] if f"(docs/{p.name})" not in readme] == []


def test_every_picture_is_used() -> None:
    text = "".join(p.read_text(encoding="utf-8") for p in PAGES)
    assert [p.name for p in sorted((DOCS / "images").iterdir()) if f"images/{p.name}" not in text] == []


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_bold_is_bold(page: Path) -> None:
    """`**「…」**有` is not bold to a Markdown reader, which shows the asterisks."""
    html = MarkdownIt("commonmark").enable("table").render(page.read_text(encoding="utf-8"))
    assert "**" not in re.sub(r"<(pre|code)>.*?</\1>", "", html, flags=re.DOTALL)


@pytest.mark.parametrize("page", PAGES[1:], ids=lambda p: p.name)
def test_the_pdf_has_all_of_the_page(page: Path) -> None:
    """The page as docs_pdf prints it (the printing itself needs a Chinese font, which the CI host has not)."""
    title, html = docs_pdf.page(page, {})
    text = page.read_text(encoding="utf-8")
    assert text.startswith(f"# {title}\n")
    assert html.count("<h2") == len(re.findall(r"^## ", _FENCE.sub("", text), re.MULTILINE)) == html.count("<li><a")
    assert html.count("<figure>") == text.count("](images/") and not re.search(r"<!-- /?gen|\]\([\w./-]+\)", html)


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_nothing_of_the_test_environments(page: Path) -> None:
    text = page.read_text(encoding="utf-8")
    assert re.findall(r"172\.16\.\d+\.\d+|192\.168\.\d+\.\d+|[\w-]+\.lab\.\w+|\blab\b", text, re.IGNORECASE) == []
