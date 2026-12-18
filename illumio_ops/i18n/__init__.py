"""UI dictionaries (en, zh_TW). Keys are flat; placeholders are {name}.

An English count takes its noun from {name|one|other}: "{n} {n|line|lines}" reads "1 line" and "2 lines" (the
value "1" picks the first form). zh_TW needs no such form. web/src/i18n/index.ts reads the same syntax."""
from __future__ import annotations

import json
import re
from functools import cache
from importlib import resources

from illumio_ops.domain.values import Language


@cache
def dictionary(lang: Language) -> dict[str, str]:
    raw = resources.files("illumio_ops.i18n").joinpath(f"{lang.value}.json").read_text(encoding="utf-8")
    data: dict[str, str] = json.loads(raw)
    return data


PLURAL = re.compile(r"\{(\w+)\|([^{}|]*)\|([^{}|]*)\}")


def plural_forms(text: str, params: dict[str, str]) -> str:
    """{name|one|other}: the first form when the value is "1", else the second (also when the value is missing)."""
    return PLURAL.sub(lambda m: m.group(2) if params.get(m.group(1)) == "1" else m.group(3), text)


def translate(lang: Language, key: str, params: dict[str, str] | None = None) -> str:
    """Server-side text (rescue and migration reports). A missing key shows the key itself."""
    text = plural_forms(dictionary(lang).get(key, key), params or {})
    for name, value in (params or {}).items():
        text = text.replace("{" + name + "}", value)
    return text
