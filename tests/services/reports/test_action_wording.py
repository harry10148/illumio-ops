"""The things to do say confirm-then-switch, in that order (6.19.1). The 6.19.0 reader test found the first page saying
"confirm with the service owners, write rules, then move to Full" while a finding of the same action said "move the
destination hosts to Full immediately": a reader acting on the finding would cut working services. Every text of the
"enforce" action, in both languages, confirms or writes rules before it says to switch, and none says to hurry."""
import re

import pytest

from illumio_ops.domain.findings_rules import ACTION_CODES, ACTION_SHORT_KEYS
from illumio_ops.domain.values import Language
from illumio_ops.services.reports.common import tr

ENFORCE = sorted({rec for (_, rec), code in ACTION_CODES.items() if code == "enforce"} | {ACTION_SHORT_KEYS["enforce"]})
SWITCH = {Language.ZH_TW: re.compile(r"(?:推進|切)到 Full"), Language.EN: re.compile(r"[Mm]ove [^.;:]*? to Full")}
FIRST = {Language.ZH_TW: re.compile(r"確認|寫規則|補上規則|補上允許規則"),
         Language.EN: re.compile(r"[Cc]onfirm|[Vv]erify|[Ww]rite allow rules|[Rr]eview")}
HURRY = {Language.ZH_TW: re.compile(r"盡快|立即|立刻"), Language.EN: re.compile(r"[Ii]mmediately|ASAP|at once")}


def test_there_are_enforce_texts():
    assert len(ENFORCE) >= 5


@pytest.mark.parametrize("lang", list(Language))
@pytest.mark.parametrize("key", ENFORCE)
def test_confirm_before_switching(key, lang):
    text = tr(lang, key, named_ports="22/TCP", top_apps="db", service="22/TCP")
    assert not HURRY[lang].search(text), text
    switch = SWITCH[lang].search(text)
    if switch is None:  # says what happens at Full, tells no one to switch
        return
    first = FIRST[lang].search(text)
    assert first is not None and first.start() < switch.start(), text


@pytest.mark.parametrize("lang", list(Language))
def test_the_side_to_switch_is_the_one_with_the_ven(lang):
    """A connection whose destination has no VEN is blocked by its source in Full (Illumio Admin/Security Policy
    26.1: Full enforces outbound too; an unmanaged workload has no VEN): the texts do not say "the destination"."""
    for key in (*ENFORCE, "rpt_gl_potentially_blocked_def", "rpt_kpi_meaning_wk_pb", "rpt_kpi_meaning_sec_pb",
                "rpt_sec_coverage_intro", "rpt_sec_pb_intro"):
        text = tr(lang, key, named_ports="22/TCP", top_apps="db", service="22/TCP")
        assert not re.search(r"目的端(?:主機)?(?:切|推進)到 Full|[Mm]ove the destination hosts? to Full|"
                             r"once (?:the|their) destination(?: host)? is in Full", text), (key, text)
