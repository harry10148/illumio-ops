"""A refused value is said in words: which rule it broke, never the value (interface review of 2026-12-22)."""
import ast
from pathlib import Path

import pytest
from pydantic import ValidationError

import illumio_ops
from illumio_ops.domain.values import Language
from illumio_ops.i18n import translate
from illumio_ops.pce.client import PceBudgetExhausted, PceTransportError
from illumio_ops.services.ondemand import OnDemandFailed
from illumio_ops.settings.schema import SmtpChannel, default_settings
from illumio_ops.settings.secrets import hash_password
from illumio_ops.settings.store import SettingsInvalid, validate_settings
from illumio_ops.web import contract, invalid

ROOT = Path(illumio_ops.__file__).parent
# written by the program itself, not typed into a form: the general words are enough
_NOT_TYPED = {"must be 32 lowercase hexadecimal characters", "must be an argon2 hash",
              "must be at least 64 lowercase hex characters", "rule ids must be unique", "schedule ids must be unique",
              "day_of_week is set for a weekly schedule and only for one",
              "day_of_month is set for a monthly schedule and only for one",
              "the previous month is a monthly schedule's period"}


def test_every_reason_a_form_can_meet_has_words():
    texts = set()
    for path in ("settings/schema.py", "domain/alertrules.py", "domain/filter.py"):
        for node in ast.walk(ast.parse((ROOT / path).read_text())):
            if (isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) and getattr(node.exc.func, "id", "") == "ValueError"
                    and node.exc.args and isinstance(node.exc.args[0], ast.Constant)):
                texts.add(node.exc.args[0].value)
    assert len(texts) > 30
    assert texts - set(invalid._BY_TEXT) - _NOT_TYPED == set()


@pytest.mark.parametrize("key", sorted({*invalid._BY_TEXT.values(), *contract.UNREACHABLE_KEYS.values(),
                                        "err_v_channel_incomplete", "err_v_too_long", "err_v_number", "err_v_min", "err_v_max"}))
def test_every_key_is_in_both_dictionaries(key):
    assert translate(Language.EN, key) != key and translate(Language.ZH_TW, key) != key


def _reason(model, data):
    with pytest.raises(ValidationError) as e:
        model.model_validate(data)
    return invalid.reason(e.value.errors(include_input=False))


def test_a_channel_turned_on_half_filled_names_what_is_missing():
    smtp = {"enabled": True, "min_severity": "low", "host": "", "port": 25, "username": "", "password": "", "sender": "", "recipients": [],
            "security": "none"}
    assert _reason(SmtpChannel, smtp) == ("err_v_channel_incomplete", {"missing": "host, sender, recipients"})
    key, params = _reason(SmtpChannel, {**smtp, "enabled": False, "port": 70000})
    assert (key, params) == ("err_v_max", {"max": "65535"})
    assert _reason(SmtpChannel, {**smtp, "enabled": False, "port": "x"})[0] == "err_v_number"


def test_a_refused_setting_says_its_rule():
    data = default_settings(password_hash=hash_password("x" * 12), secret_key="a" * 64).model_dump(mode="json")
    data["pce"]["url"] = "pce.lab"
    with pytest.raises(SettingsInvalid) as e:
        validate_settings(data)
    assert invalid.reason(e.value.details) == ("err_v_http_url", {})
    assert "pce.lab" not in str(e.value.details)


def test_why_the_pce_was_not_reached_survives_the_layers_above_it():
    try:
        try:
            raise PceTransportError("/traffic_flows/async_queries", "refused")
        except PceTransportError as exc:
            raise OnDemandFailed(f"the PCE could not answer: {exc}") from exc
    except OnDemandFailed as exc:
        f = contract.pce_failure(exc, "pull_failed", "wb_pull_failed")
    assert (f.status, f.code, f.message_key, f.params) == (502, "pull_failed", "err_pce_refused", {})
    assert contract.pce_failure(PceBudgetExhausted(), "c", "k").message_key == "err_pce_busy"
    other = contract.pce_failure(OnDemandFailed("HTTP 406"), "c", "wb_pull_failed")
    assert (other.message_key, other.params) == ("wb_pull_failed", {"error": "HTTP 406"})
