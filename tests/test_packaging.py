"""The installable package: data folder and settings, the gridkeeper command, site appearance."""
import io
import os
import sqlite3
import subprocess
import sys

from PIL import Image

from conftest import ROOT, Client
from gridkeeper import config as cfg


def _cli(env, *args, data_dir=None):
    extra = ["--data-dir", str(data_dir)] if data_dir else []
    cmd, rest = args[0], list(args[1:])
    return subprocess.run([sys.executable, "-m", "gridkeeper", cmd, *extra, *rest], env=env, cwd=ROOT,
                          capture_output=True, text=True, input="")


def _clean_env(**kw):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CRYO_", "GRIDKEEPER_"))}
    env.update(kw)
    return env


def test_data_dir_resolution(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("CRYO_", "GRIDKEEPER_")):
            monkeypatch.delenv(k)
    assert cfg.data_dir() == cfg.default_data_dir()
    monkeypatch.setenv("CRYO_DB", str(tmp_path / "old" / "grids.db"))
    assert cfg.data_dir() == str(tmp_path / "old")                       # older installs: next to CRYO_DB
    monkeypatch.setenv("GRIDKEEPER_HOME", str(tmp_path / "home"))
    assert cfg.data_dir() == str(tmp_path / "home")
    assert cfg.data_dir(str(tmp_path / "x")) == str(tmp_path / "x")      # --data-dir wins
    monkeypatch.delenv("CRYO_DB")
    home = tmp_path / "home"
    home.mkdir()
    assert cfg.db_path(str(home)) == str(home / cfg.DB_NAME)
    (home / cfg.LEGACY_DB_NAME).write_bytes(b"")                          # a database from before the package
    assert cfg.db_path(str(home)) == str(home / cfg.LEGACY_DB_NAME)


def test_settings_file_and_environment(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("CRYO_", "GRIDKEEPER_")):
            monkeypatch.delenv(k)
    assert cfg.load(str(tmp_path))["port"] == 8080
    cfg.write_default_config(str(tmp_path))
    text = (tmp_path / "config.toml").read_text().replace("port = 8080", "port = 9000").replace(
        "behind_proxy = false", "behind_proxy = true")
    (tmp_path / "config.toml").write_text(text)
    s = cfg.load(str(tmp_path))
    assert s["port"] == 9000 and s["behind_proxy"] is True and s["host"] == "127.0.0.1"
    monkeypatch.setenv("GRIDKEEPER_PORT", "9100")
    monkeypatch.setenv("CRYO_BEHIND_PROXY", "0")
    s = cfg.load(str(tmp_path))
    assert s["port"] == 9100 and s["behind_proxy"] is False


def test_init_then_serve_app(tmp_path):
    home = tmp_path / "data"
    env = _clean_env(GRIDKEEPER_ADMIN_PASSWORD="first-admin-pw")
    r = _cli(env, "init", "--email", "Head@Example.org", "--initials", "hd", "--site-name", "Smith Lab Grids",
             data_dir=home)
    assert r.returncode == 0, r.stderr
    assert (home / "config.toml").is_file() and (home / cfg.DB_NAME).is_file() and (home / "uploaded_images").is_dir()
    c = sqlite3.connect(home / cfg.DB_NAME)
    assert c.execute("SELECT email, initials, role FROM users").fetchall() == [("head@example.org", "HD", "admin")]
    assert c.execute("SELECT COUNT(*) FROM falcons").fetchone()[0] == 0  # no lab-specific falcons
    c.close()
    # running init again leaves the accounts alone
    r = _cli(env, "init", data_dir=home)
    assert r.returncode == 0 and "already has an admin" in r.stdout

    from gridkeeper.app import create_app
    app = create_app(str(home))
    app.config["TESTING"] = True
    assert app.config["DATA_DIR"] == str(home) and os.path.isfile(home / ".secret_key")
    page = app.test_client().get("/login").get_data(as_text=True)
    assert "<title>Smith Lab Grids</title>" in page and "Smith Lab Grids" in page
    assert Client(app).login("head@example.org", "first-admin-pw").status_code == 302

    r = _cli(env, "info", data_dir=home)
    assert r.returncode == 0 and str(home) in r.stdout and "port = 8080" in r.stdout


def test_backup(tmp_path):
    home = tmp_path / "data"
    env = _clean_env(GRIDKEEPER_ADMIN_PASSWORD="first-admin-pw")
    assert _cli(env, "init", "--email", "a@b.org", "--initials", "AB", "--site-name", "X", data_dir=home).returncode == 0
    (home / "uploaded_images" / "AB-1-1_atlas.jpg").write_bytes(b"jpeg")
    (home / "backups" / "keep-me").mkdir(parents=True)
    (home / "backups" / "keep-me" / "note.txt").write_text("not a backup")
    for _ in range(3):
        r = _cli(env, "backup", "--keep", "2", data_dir=home)
        assert r.returncode == 0, r.stderr
        import time
        time.sleep(1.05)  # backups are named by the second
    snaps = sorted(d for d in os.listdir(home / "backups") if d != "keep-me")
    assert len(snaps) == 2 and (home / "backups" / "keep-me" / "note.txt").is_file()  # --keep spares other folders
    last = home / "backups" / snaps[-1]
    assert (last / cfg.DB_NAME).is_file() and (last / "uploaded_images" / "AB-1-1_atlas.jpg").is_file()
    assert sqlite3.connect(last / cfg.DB_NAME).execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1


def _png(colour=(30, 120, 200)):
    buf = io.BytesIO()
    Image.new("RGB", (600, 300), colour).save(buf, "PNG")
    buf.seek(0)
    return buf


def test_site_appearance(app, admin, alice):
    r = admin.post("/admin/site", data={"name": "  Smith   Lab  ", "tagline": "Structural Biology", "accent": "#1F77B4",
                                        "login_note": "Ask Jo for an account.", "logo": (_png(), "logo.png")})
    assert r.status_code == 302
    page = Client(app).get("/login").get_data(as_text=True)
    assert "<title>Smith Lab</title>" in page and "Structural Biology" in page and "Ask Jo for an account." in page
    assert "--primary: #1f77b4" in page and "/site-logo" in page
    logo = Client(app).get("/site-logo")                      # public: the login page shows it
    assert logo.status_code == 200 and logo.mimetype == "image/png"
    assert max(Image.open(io.BytesIO(logo.data)).size) == 256  # scaled down
    inside = alice.get("/inventory/").get_data(as_text=True)
    assert "Smith Lab" in inside and "Debiasi" not in inside and "AGPL-3.0" in inside  # footer: version + source, no name

    # bad input is refused and changes nothing
    for bad in ({"name": "", "accent": "#123456"}, {"name": "X", "accent": "red"}, {"name": "X" * 61, "accent": "#123456"}):
        admin.post("/admin/site", data=bad)
        assert "<title>Smith Lab</title>" in Client(app).get("/login").get_data(as_text=True)
    admin.post("/admin/site", data={"name": "Y", "accent": "#123456", "logo": (io.BytesIO(b"<svg/>"), "x.svg")})
    assert "<title>Smith Lab</title>" in Client(app).get("/login").get_data(as_text=True)

    # only admins may change it
    assert alice.post("/admin/site", data={"name": "Mine", "accent": "#000000"}).status_code in (302, 403)
    assert "<title>Smith Lab</title>" in Client(app).get("/login").get_data(as_text=True)

    admin.post("/admin/site", data={"name": "Smith Lab", "accent": "#ffee00", "remove_logo": "1"})
    page = Client(app).get("/login").get_data(as_text=True)
    assert "/site-logo" not in page and "--primary-fg: #111111" in page  # dark text on a light accent
    assert Client(app).get("/site-logo").status_code == 404


def test_default_site_name(client):
    page = client.get("/login").get_data(as_text=True)
    assert "<title>GridKeeper</title>" in page
    assert "Debiasi" not in page and "AGPL-3.0" in page  # no personal name before login; licence link stays


def test_serve_needs_a_real_admin(tmp_path):
    """No more admin/admin placeholder on a server: serve refuses an empty database..."""
    env = _clean_env(GRIDKEEPER_PORT="1")  # never actually listens: it stops before
    r = _cli(env, "serve", data_dir=tmp_path / "d")
    assert r.returncode != 0 and "No accounts yet" in r.stderr
    c = sqlite3.connect(tmp_path / "d" / cfg.DB_NAME)
    assert c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    c.close()
    # ...unless the first admin comes from the environment (containers)
    from gridkeeper import cli
    os.environ.update(GRIDKEEPER_ADMIN_EMAIL="ops@example.org", GRIDKEEPER_ADMIN_INITIALS="OP",
                      GRIDKEEPER_ADMIN_PASSWORD="container-pw-1")
    try:
        cli._ensure_admin(str(tmp_path / "d"))
    finally:
        for k in ("GRIDKEEPER_ADMIN_EMAIL", "GRIDKEEPER_ADMIN_INITIALS", "GRIDKEEPER_ADMIN_PASSWORD"):
            os.environ.pop(k)
    c = sqlite3.connect(tmp_path / "d" / cfg.DB_NAME)
    assert c.execute("SELECT email, role FROM users").fetchall() == [("ops@example.org", "admin")]


def test_serve_refuses_only_placeholder_admin(tmp_path):
    """An old database whose only account is admin@admin.de / admin must not be served."""
    from gridkeeper import db as dbm
    from gridkeeper.core import hash_password
    home = tmp_path / "data"
    home.mkdir()
    dbm.init_db(str(home / cfg.DB_NAME), hash_password, default_admin=True)
    r = _cli(_clean_env(), "serve", data_dir=home)
    assert r.returncode != 0 and "placeholder" in r.stderr


def test_box_layout(app, admin, alice):
    # default: slot 1 top right, counter-clockwise
    page = admin.get("/admin/").get_data(as_text=True)
    assert 'data-slot="1" data-corner="TR"' in page and 'data-slot="4" data-corner="TL"' in page
    r = admin.post("/admin/box-layout", data={"layout": "TL,TR,BR,BL"})  # 1 top left, clockwise
    assert r.status_code == 302
    page = admin.get("/inventory/box-card/AL/1").get_data(as_text=True)
    assert 'data-slot="1" data-corner="TL"' in page and 'data-slot="2" data-corner="TR"' in page
    assert "slot 1 top left, slot 2 top right, slot 3 bottom right, slot 4 bottom left" in page
    # the site name and colour are kept when the layout changes, and the layout when they change
    admin.post("/admin/site", data={"name": "Smith Lab", "accent": "#123456"})
    page = admin.get("/admin/").get_data(as_text=True)
    assert 'data-slot="1" data-corner="TL"' in page and "<title>Smith Lab</title>" in page
    # invalid layouts are refused; only admins may change it
    for bad in ("TL,TL,BR,BL", "TL,TR,BR", "XX,TR,BR,BL", ""):
        admin.post("/admin/box-layout", data={"layout": bad})
        assert 'data-slot="1" data-corner="TL"' in admin.get("/admin/").get_data(as_text=True)
    assert alice.post("/admin/box-layout", data={"layout": "TR,BR,BL,TL"}).status_code in (302, 403)
    assert 'data-slot="1" data-corner="TL"' in admin.get("/admin/").get_data(as_text=True)
    admin.post("/admin/box-layout", data={"reset": "1"})
    assert 'data-slot="1" data-corner="TR"' in admin.get("/admin/").get_data(as_text=True)
