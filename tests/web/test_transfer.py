"""What a browser downloads (web/transfer.py)."""
import gzip
import json

import pytest

from illumio_ops.web import transfer

from .conftest import LOCAL, login

GZ = {"Accept-Encoding": "gzip, deflate, br"}


def get(client, path, **headers):
    return client.get(path, environ_overrides=LOCAL, headers=headers or GZ)


def test_the_words_are_sent_compressed_and_then_only_asked_about(client):
    plain = client.get("/api/i18n/zh_TW", environ_overrides=LOCAL)
    packed = get(client, "/api/i18n/zh_TW")
    assert "Content-Encoding" not in plain.headers and packed.headers["Content-Encoding"] == "gzip"
    assert gzip.decompress(packed.data) == plain.data and len(packed.data) * 3 < len(plain.data)
    assert packed.headers["Content-Length"] == str(len(packed.data)) and "Accept-Encoding" in packed.headers["Vary"]
    assert packed.headers["Cache-Control"] == "no-cache"
    again = get(client, "/api/i18n/zh_TW", **GZ, **{"If-None-Match": packed.headers["ETag"]})
    assert (again.status_code, again.data) == (304, b"")
    assert get(client, "/api/i18n/en", **{"If-None-Match": packed.headers["ETag"]}).status_code == 200  # other words


def test_an_asset_is_sent_compressed(client, static_dir):
    (static_dir / "assets").mkdir(exist_ok=True)
    (static_dir / "assets" / "big.js").write_text("console.log('x');\n" * 500)
    r = get(client, "/assets/big.js")
    assert r.headers["Content-Encoding"] == "gzip" and gzip.decompress(r.data) == (static_dir / "assets" / "big.js").read_bytes()
    assert "max-age=31536000" in r.headers["Cache-Control"]
    assert get(client, "/assets/big.js", **GZ, **{"If-None-Match": r.headers["ETag"]}).status_code == 304
    assert "Content-Encoding" not in get(client, "/assets/big.js", **{"Accept-Encoding": "gzip;q=0"}).headers


def test_answers_are_compressed_and_stay_behind_on_no_disk(client, monkeypatch):
    login(client)
    monkeypatch.setattr(transfer, "SMALLEST", 10)
    r = get(client, "/api/alerts")
    assert r.headers["Cache-Control"] == "no-store" and json.loads(gzip.decompress(r.data))["ok"]
    assert get(client, "/api/nope").headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("path", ["/api/auth/csrf", "/api/auth/me"])
def test_an_answer_that_may_carry_a_token_is_not_compressed(client, monkeypatch, path):
    login(client)
    monkeypatch.setattr(transfer, "SMALLEST", 10)
    assert "Content-Encoding" not in get(client, path).headers


def test_what_is_not_text_is_left_alone(client, static_dir):
    (static_dir / "assets").mkdir(exist_ok=True)
    (static_dir / "assets" / "f.woff2").write_bytes(b"\0" * 5000)
    r = get(client, "/assets/f.woff2")
    assert "Content-Encoding" not in r.headers and len(r.data) == 5000
