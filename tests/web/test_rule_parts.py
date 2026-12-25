"""web/src/pages/alerts/rules/diff.ts: what putting a built-in rule back changes in it, said before it is done."""
import json
import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[2] / "web" / "src"


def test_every_field_of_a_rule_is_compared():
    """The severity a detection rule notifies from was not: the page said that nothing would change, and put it back."""
    defs = json.loads((WEB / "api" / "contracts.json").read_text())["operations"]["alert_rules.create"]["request_schema"]["$defs"]
    fields = {f for name, d in defs.items() if name.endswith("Rule") for f in d["properties"]}
    source = (WEB / "pages" / "alerts" / "rules" / "diff.ts").read_text()
    compared = set(re.findall(r"\br\.(\w+)", source[source.index("const PARTS"):source.index("];", source.index("const PARTS"))]))
    assert len(fields) > 20 and fields - {"id", "pack_key"} <= compared
