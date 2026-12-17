"""First-time installation: an empty database set up with the gridkeeper command, then the web app on top."""
import os
import sqlite3
import subprocess
import sys

from conftest import ROOT, Client


def _manage(env, *args):
    return subprocess.run([sys.executable, "-m", "gridkeeper", *args], env=env, cwd=ROOT,
                          capture_output=True, text=True)


def test_fresh_install_with_create_admin(tmp_path, monkeypatch):
    dbfile = str(tmp_path / "fresh.db")
    env = {**os.environ, "CRYO_DB": dbfile, "CRYO_ADMIN_PASSWORD": "lab-admin-pw-1"}

    r = _manage(env, "create-admin", "--email", "Boss@Lab.test", "--initials", "bs")
    assert r.returncode == 0, r.stderr
    assert "Admin account boss@lab.test (BS) created" in r.stdout

    monkeypatch.setenv("CRYO_DB", dbfile)
    monkeypatch.setenv("CRYO_IMAGES", str(tmp_path / "img"))
    monkeypatch.setenv("CRYO_SECRET_KEY", "test")
    from gridkeeper.app import create_app
    app = create_app()
    app.config["TESTING"] = True
    c = sqlite3.connect(dbfile)
    users = c.execute("SELECT email, initials, role FROM users").fetchall()
    assert users == [("boss@lab.test", "BS", "admin")]               # no admin@admin.de placeholder
    assert c.execute("PRAGMA user_version").fetchone()[0] == 17
    assert c.execute("SELECT COUNT(*) FROM grids").fetchone()[0] == 0
    assert not os.path.exists(dbfile + ".pre-v8") and not any(p.endswith(".bak") for p in os.listdir(tmp_path))

    client = Client(app)
    assert client.login("boss@lab.test", "lab-admin-pw-1").status_code == 302
    assert client.get("/admin/").status_code == 200
    assert "next will be <b>1001</b>" in client.get("/admin/").get_data(as_text=True)

    # running it again for the same email refuses; short passwords are refused
    assert _manage(env, "create-admin", "--email", "boss@lab.test", "--initials", "XY").returncode != 0
    assert _manage({**env, "CRYO_ADMIN_PASSWORD": "short"}, "create-admin", "--email", "a@b.c",
                   "--initials", "AB").returncode != 0

    # lost password
    r = _manage({**env, "CRYO_ADMIN_PASSWORD": "brand-new-pw-2"}, "set-password", "--email", "boss@lab.test")
    assert r.returncode == 0, r.stderr
    assert Client(app).login("boss@lab.test", "brand-new-pw-2").status_code == 302


def test_create_admin_removes_unused_placeholder(tmp_path, monkeypatch):
    """A database from an older version may hold the placeholder admin@admin.de; create-admin removes it."""
    dbfile = str(tmp_path / "fresh.db")
    monkeypatch.setenv("CRYO_DB", dbfile)
    monkeypatch.setenv("CRYO_IMAGES", str(tmp_path / "img"))
    monkeypatch.setenv("CRYO_SECRET_KEY", "test")
    from gridkeeper import db as dbm
    from gridkeeper.core import hash_password
    dbm.init_db(dbfile, hash_password, default_admin=True)  # what older versions did on first start
    c = sqlite3.connect(dbfile)
    assert c.execute("SELECT email FROM users").fetchall() == [("admin@admin.de",)]
    c.close()
    r = _manage({**os.environ, "CRYO_DB": dbfile, "CRYO_ADMIN_PASSWORD": "lab-admin-pw-1"},
                "create-admin", "--email", "boss@lab.test", "--initials", "BS")
    assert r.returncode == 0 and "Removed the placeholder account" in r.stdout
    c = sqlite3.connect(dbfile)
    assert c.execute("SELECT email FROM users").fetchall() == [("boss@lab.test",)]
