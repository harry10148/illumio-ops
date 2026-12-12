"""A report keeps every label in the case it was written in (6.20.7): the shell's uppercase headings turned the fixed
terms into FULL and PROVISION in table headers, table labels and the cover line. The GUI keeps its labels' case
(test_shell_e2e.test_ui_labels_keep_their_authored_case); a report now does too, on screen and on paper."""
from datetime import UTC

import pytest

from illumio_ops.domain.report import Finding, Section
from illumio_ops.domain.values import Severity
from illumio_ops.services.reports.render_html import render_html
from tests.services.reports.conftest import make_doc, table

_UPPER = """() => [...document.querySelectorAll('body *')]
  .filter(el => getComputedStyle(el).textTransform === 'uppercase')
  .map(el => el.tagName.toLowerCase() + '.' + [...el.classList].join('.'))"""


@pytest.mark.parametrize("media", ["screen", "print"])
def test_no_label_is_turned_to_capitals(context, media):
    doc = make_doc(findings=(Finding(severity=Severity.HIGH, title="Hosts to move to Full", why="w", action="a"),),
                   sections=(Section(id="s", title="Provision", intro="", blocks=(table([("a", "b")], cols=2),)),))
    page = context.new_page()
    page.emulate_media(media=media)
    page.set_content(render_html(doc, tz=UTC))
    page.wait_for_timeout(200)
    assert page.locator("th").count() > 0
    assert page.evaluate(_UPPER) == []
