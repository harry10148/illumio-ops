from .conftest import LOCAL, login


def test_download(client, ctx):
    url = "/system/diagnostics/export"
    assert client.get(url, environ_overrides=LOCAL).status_code == 401
    login(client)
    response = client.get(url + "?keep_names=1", environ_overrides=LOCAL)
    assert response.status_code == 200 and response.mimetype == "application/zip"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Content-Disposition"].startswith('attachment; filename="illumio-ops-diagnostics-')
    with ctx.db() as conn:
        assert (
            conn.execute("SELECT target FROM operator_log WHERE action='diagnostics.export'").fetchone()[0]
            == "keep_names=true"
        )
    ctx.settings.update(1, lambda d: d["web"].update(must_change_password=True))
    assert client.get(url, environ_overrides=LOCAL).status_code == 423


def test_blocked_export_names_only_the_file(client, monkeypatch):
    from illumio_ops.services import diagnostics

    def blocked(*args, **kwargs):
        raise diagnostics.SecretFound("jobs.json")

    monkeypatch.setattr(diagnostics, "build", blocked)
    login(client)
    response = client.get("/system/diagnostics/export", environ_overrides=LOCAL)
    assert response.status_code == 500
    assert response.get_json()["error"]["params"] == {"file": "jobs.json"}
