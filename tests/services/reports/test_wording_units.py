"""Ratio units and host-pair wording used in report labels and descriptions."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
EN = json.loads((ROOT / "illumio_ops/i18n/en.json").read_text())
ZH = json.loads((ROOT / "illumio_ops/i18n/zh_TW.json").read_text())


def test_shares_name_what_they_are_a_share_of():
    """A share says what it is a share of where its number is given: the Allowed share and the score's measures are
    of connections, and so is B005's coverage and its 30% threshold (of flow records until 6.22.0). Said once there, not in every
    sentence about it (6.19.0 reader test: the units were what made the two disagree)."""
    for lang, connection_unit in ((EN, "connections"), (ZH, "依連線次數")):
        assert connection_unit.casefold() in lang["rpt_sec_kpi_allowed_pct"].casefold()
        for key in ("rpt_sec_measures_policy", "rpt_sec_measures_lateral", "rpt_sec_measures_managed"):
            assert connection_unit.casefold() in lang[key].casefold()
        assert connection_unit.casefold() in lang["rpt_rule_b005_how"].casefold()
        for key in ("rpt_rule_b005_how", "rpt_rule_b005_desc", "rpt_rule_b005_rec"):
            assert "flow record" not in lang[key].casefold() and "流量紀錄" not in lang[key]
        assert "30%" in lang["rpt_rule_b005_how"]


def test_lateral_exposure_counts_host_pairs_in_every_count_label():
    keys = (
        "focus_title_cross_env_edges",
        "rpt_lat_kpi_cross_env",
        "rpt_lat_sec_cross_env",
        "rpt_lat_cross_env_none",
        "lat_cross_env_more",
        "lat_limit_cross_env",
        "rpt_conclusion_lateral_posture",
        "rpt_conclusion_lateral_posture_no_assets",
        "rpt_conclusion_lateral_posture_exposure_alerts",
        "rpt_conclusion_lateral_posture_no_assets_alerts",
    )
    # counted by direction, A→B and B→A two: "host pairs" read as each two hosts once (6.19.3 acceptance)
    assert all("source→destination" in EN[key] for key in keys)
    assert all("來源→目的" in ZH[key] for key in keys)
    counted_keys = {  # the sentences that give the count (the number's and the section's names do not)
        "focus_title_cross_env_edges",
        "lat_cross_env_more",
        "lat_limit_cross_env",
        "rpt_conclusion_lateral_posture",
        "rpt_conclusion_lateral_posture_no_assets",
        "rpt_conclusion_lateral_posture_exposure_alerts",
        "rpt_conclusion_lateral_posture_no_assets_alerts",
    }
    assert all("pairs" in EN[key] for key in counted_keys)
    assert all("組" in ZH[key] for key in counted_keys)
