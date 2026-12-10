"""The v6 → v6 upgrade plan (python -m illumio_ops.migrate.v6, shown by install.sh before an upgrade)."""
import json

from illumio_ops.migrate import v6
from tests.services.collect.conftest import configured_ctx


def _schedule(sid: str, name: str, report_type: str) -> dict:
    return {"id": sid, "name": name, "enabled": True, "report_type": report_type, "lookback_days": 7,
            "frequency": "daily", "day_of_week": None, "day_of_month": None, "hour": 7, "minute": 0,
            "formats": ["html"], "email": False, "recipients": [], "lang": None, "keep": 10, "filter": None,
            "custom_id": None, "period": "days"}


def test_the_plan_names_the_schedules_the_upgrade_changes(tmp_path, capsys):
    """6.20.0 (customer-style upgrade on copies of .106 and .135): the plan said the settings were kept as they are,
    and the four rewritten and one removed schedule were only in the log after the first start."""
    ctx = configured_ctx(tmp_path / "a")
    path = ctx.paths.settings_file
    data = json.loads(path.read_text(encoding="utf-8"))
    data["schema_version"] = 16
    data["reports"]["schedules"] = [_schedule("a" * 32, "Weekly ransomware", "ransomware"),
                                    _schedule("b" * 32, "Policy as IPs", "policy_resolver"),
                                    _schedule("c" * 32, "Audit", "audit")]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert v6.main(["--root", str(ctx.paths.root)]) == 0
    out = capsys.readouterr().out
    assert "settings too, but for these report schedules" in out
    assert "'Weekly ransomware'" in out and "'security_risk'" in out
    assert "'Policy as IPs'" in out and "retired report 'policy_resolver' was removed" in out
    assert "'Audit'" not in out and "settings upgraded:" not in out


def test_nothing_to_change_keeps_the_settings_as_they_are(tmp_path, capsys):
    ctx = configured_ctx(tmp_path / "b")
    assert v6.main(["--root", str(ctx.paths.root)]) == 0
    assert "Kept as they are: settings, data, reports, logs and certificates." in capsys.readouterr().out
