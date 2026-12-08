"""Detections in words for the reports: each one as the sentence the home page's attention list says (focus_title_*),
and each kind with how it is judged (scn_det_*), so a reader of a report never meets a detector's name alone."""
from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from illumio_ops.domain.focus import DETECTION_TITLE_KEYS
from illumio_ops.domain.report import Column, TableBlock
from illumio_ops.domain.values import DetectorKind, Language
from illumio_ops.i18n import dictionary
from illumio_ops.services.reports.common import detector_name, tr

_LEFT = re.compile(r"\{[a-z_]+\}")


def detection_sentence(lang: Language, detector: str, summary: str | Mapping[str, Any], subject: str) -> str:
    """One detection as a sentence, with its host named (`subject`, as the report shows it). A fact an older
    detection was stored without shows as "?", never as a placeholder."""
    facts = json.loads(summary or "{}") if isinstance(summary, str) else dict(summary)
    try:
        key = DETECTION_TITLE_KEYS[DetectorKind(detector)]
    except ValueError:
        return detector_name(lang, detector)
    params = {k: ", ".join(map(str, v)) if isinstance(v, list | tuple) else v for k, v in facts.items()}
    text = tr(lang, key, **{**params, "host": subject, "account": subject, "user": facts.get("user") or subject,
                            "minutes": facts.get("window_minutes")})
    return _LEFT.sub("?", text)


def how_judged(lang: Language, kinds: Iterable[str]) -> TableBlock:
    """How each of these kinds is judged, in the order given."""
    words = dictionary(lang)
    rows = []
    for kind in dict.fromkeys(kinds):
        note = words.get(f"scn_det_{kind}_notes", "")
        rows.append((detector_name(lang, kind), words.get(f"scn_det_{kind}", ""), note or "—"))
    return TableBlock(
        title=tr(lang, "rpt_det_tbl_how"),
        columns=(Column(key="kind", label=tr(lang, "rpt_col_detector")),
                 Column(key="how", label=tr(lang, "rpt_det_col_how")),
                 Column(key="notes", label=tr(lang, "rpt_det_col_how_notes"))),
        rows=tuple(rows), total_rows=len(rows), empty_text=tr(lang, "rpt_det_none"))
