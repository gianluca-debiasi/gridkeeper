"""The `gridkeeper` command.

    gridkeeper init                  set up a data folder and the first admin account (asks questions)
    gridkeeper serve                 run the web server (Waitress; Windows, macOS and Linux)
    gridkeeper create-admin --email you@example.org --initials AB
    gridkeeper set-password --email you@example.org
    gridkeeper backup                copy the database and images into <data folder>/backups
    gridkeeper info                  show the version, data folder and settings in use

Every command takes --data-dir (default: see config.py). Passwords are asked for interactively, or read from
GRIDKEEPER_ADMIN_PASSWORD (or the older CRYO_ADMIN_PASSWORD) for scripted installs.
"""
import argparse
import getpass
import json
import os
import re
import shutil
import sqlite3
import sys
import time

from . import __version__, core
from . import config as cfg
from . import db as dbm

BACKUP_NAME = re.compile(r"\d{4}-\d{2}-\d{2}_\d{6}")
DEFAULT_ADMIN = "admin@admin.de"  # placeholder admin a fresh database gets if the web app starts first


# ---------------------------------------------------------------------------------------------- helpers
def _home(args):
    if args.data_dir:  # an explicit data folder wins over the older per-file variables
        for var in ("CRYO_DB", "CRYO_IMAGES"):
            if os.environ.pop(var, None):
                print(f"Note: ignoring {var} because --data-dir was given.", file=sys.stderr)
    return cfg.data_dir(args.data_dir)


def _password(prompt="Password: "):
    pw = os.environ.get("GRIDKEEPER_ADMIN_PASSWORD") or os.environ.get("CRYO_ADMIN_PASSWORD")
    if pw is None:
        pw = getpass.getpass(prompt)
        if getpass.getpass("Repeat password: ") != pw:
            sys.exit("Passwords don't match.")
    if len(pw) < core.MIN_PASSWORD:
        sys.exit(f"Passwords must be at least {core.MIN_PASSWORD} characters.")
    return pw


def _audit(conn, action, details):
    conn.execute("INSERT INTO audit_log (ts, user_email, grid_id, action, details) VALUES (?, 'system', NULL, ?, ?)",
                 (dbm.now(), action, details))


def _ask(question, default=""):
    try:
        ans = input(f"{question}{f' [{default}]' if default else ''}: ").strip()
    except EOFError:
        ans = ""
    return ans or default


# ---------------------------------------------------------------------------------------------- commands
def create_admin(home, email, initials):
    os.makedirs(home, exist_ok=True)
    path = cfg.db_path(home)
    dbm.init_db(path, core.hash_password, default_admin=False)  # creates/upgrades the schema, no placeholder admin
    email, initials = email.strip().lower(), initials.strip().upper()
    if not email or "@" not in email or not initials:
        sys.exit("Give a valid email and initials.")
    if not (1 <= len(initials) <= 4 and initials.isalnum() and initials.isascii()):
        sys.exit("Initials must be 1–4 letters or digits.")
    conn = dbm.connect(path)
    try:
        if conn.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            sys.exit(f"{email} already exists. Use set-password to change its password.")
        if conn.execute("SELECT 1 FROM users WHERE initials=?", (initials,)).fetchone():
            sys.exit(f"Initials {initials} are already taken.")
        conn.execute("INSERT INTO users (email, initials, password, role) VALUES (?, ?, ?, 'admin')",
                     (email, initials, core.hash_password(_password())))
        # The placeholder admin from an earlier start of the web app is no longer needed: remove it if unused.
        placeholder = conn.execute("SELECT id FROM users WHERE email=?", (DEFAULT_ADMIN,)).fetchone()
        if placeholder and email != DEFAULT_ADMIN and not conn.execute(
                "SELECT 1 FROM grids WHERE owner_id=?", (placeholder[0],)).fetchone():
            conn.execute("DELETE FROM users WHERE id=?", (placeholder[0],))
            print(f"Removed the placeholder account {DEFAULT_ADMIN}.")
        _audit(conn, "user registered", f"{email} ({initials}, admin) via the command line")
        conn.commit()
    except sqlite3.Error as e:
        sys.exit(f"Database error: {e}")
    finally:
        conn.close()
    print(f"Admin account {email} ({initials}) created in {path}.")


def set_password(home, email):
    path = cfg.db_path(home)
    if not os.path.isfile(path):
        sys.exit(f"No database at {path}.")
    email = email.strip().lower()
    conn = dbm.connect(path)
    try:
        if not conn.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            sys.exit(f"No account {email}.")
        conn.execute("UPDATE users SET password=? WHERE email=?", (core.hash_password(_password()), email))
        _audit(conn, "user edited", f"{email}; password reset via the command line")
        conn.commit()
    finally:
        conn.close()
    print(f"Password for {email} updated.")


def set_site_name(home, name):
    conn = dbm.connect(cfg.db_path(home))
    try:
        row = conn.execute("SELECT value FROM settings WHERE key='site'").fetchone()
        site = json.loads(row[0]) if row else {}
        site["name"] = name
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('site', ?)", (json.dumps(site),))
        conn.commit()
    finally:
        conn.close()


def init(home, email=None, initials=None, site_name=None):
    """Interactive first-time setup: data folder, config.toml, database, first admin, site name."""
    print(f"Setting up GridKeeper {__version__} in {home}")
    os.makedirs(os.path.join(home, "uploaded_images"), exist_ok=True)
    conf = cfg.write_default_config(home)
    path = cfg.db_path(home)
    dbm.init_db(path, core.hash_password, default_admin=False)
    conn = dbm.connect(path)
    has_admin = conn.execute("SELECT 1 FROM users WHERE role='admin' AND email<>?", (DEFAULT_ADMIN,)).fetchone()
    conn.close()
    if has_admin:
        print("This data folder already has an admin account; leaving accounts as they are.")
    else:
        email = email or _ask("Admin email")
        initials = initials or _ask("Admin initials (1–4 letters; they start the grid IDs, e.g. AB-1-1)")
        create_admin(home, email, initials)
    if site_name is None and not has_admin:
        site_name = _ask("Site name", "GridKeeper")
    if site_name:
        set_site_name(home, site_name)
    print(f"\nDone. Settings: {conf}\nStart the server with:\n  gridkeeper serve"
          + ("" if home == cfg.default_data_dir() else f" --data-dir \"{home}\""))


def _ensure_admin(home):
    """A server never starts with a guessable placeholder admin: the database needs a real account first,
    made by `init`/`create-admin`, or from GRIDKEEPER_ADMIN_EMAIL/_INITIALS/_PASSWORD (for containers)."""
    os.makedirs(home, exist_ok=True)
    path = cfg.db_path(home)
    dbm.init_db(path, core.hash_password, default_admin=False)
    conn = dbm.connect(path)
    rows = conn.execute("SELECT email, password FROM users").fetchall()
    conn.close()
    # An older version created admin@admin.de with the password "admin"; that alone doesn't count as an account.
    real = [r for r in rows if not (r["email"] == DEFAULT_ADMIN and core.verify_password(r["password"], "admin"))]
    if real:
        return
    if rows:
        sys.exit(f"The only account in {path} is the placeholder {DEFAULT_ADMIN} with the password 'admin'.\n"
                 f"Create a real admin first (this also removes the placeholder):\n"
                 f"  gridkeeper create-admin --data-dir \"{home}\" --email you@example.org --initials AB")
    email, initials = os.environ.get("GRIDKEEPER_ADMIN_EMAIL"), os.environ.get("GRIDKEEPER_ADMIN_INITIALS")
    if email and initials and (os.environ.get("GRIDKEEPER_ADMIN_PASSWORD") or os.environ.get("CRYO_ADMIN_PASSWORD")):
        create_admin(home, email, initials)
        return
    sys.exit(f"No accounts yet in {path}. Create the first admin, then start again:\n"
             f"  gridkeeper init --data-dir \"{home}\"\n"
             "(or set GRIDKEEPER_ADMIN_EMAIL, GRIDKEEPER_ADMIN_INITIALS and GRIDKEEPER_ADMIN_PASSWORD).")


def serve(home, host=None, port=None, threads=None):
    from waitress import serve as waitress_serve

    from .app import UPLOAD_LIMIT, create_app
    _ensure_admin(home)
    app = create_app(home)
    s = app.config["SERVER"]
    host, port, threads = host or s["host"], port or s["port"], threads or s["threads"]
    shown = "localhost" if host in ("127.0.0.1", "0.0.0.0") else host
    print(f"GridKeeper {__version__} on http://{shown}:{port}"
          + ("  (reachable from other computers)" if host == "0.0.0.0" else "  (this computer only)"))
    print(f"Data folder: {home}")
    waitress_serve(app, host=host, port=port, threads=threads, max_request_body_size=UPLOAD_LIMIT)


def backup(home, dest=None, keep=None):
    """A consistent copy of the database (SQLite online backup) plus the image folder, in a dated folder."""
    src = cfg.db_path(home)
    if not os.path.isfile(src):
        sys.exit(f"No database at {src}.")
    root = os.path.abspath(dest or os.path.join(home, "backups"))
    out = os.path.join(root, time.strftime("%Y-%m-%d_%H%M%S"))
    os.makedirs(out)
    s, d = sqlite3.connect(src), sqlite3.connect(os.path.join(out, os.path.basename(src)))
    with d:
        s.backup(d)
    s.close(), d.close()
    imgs = cfg.image_dir(home)
    if os.path.isdir(imgs):
        shutil.copytree(imgs, os.path.join(out, "uploaded_images"), ignore=shutil.ignore_patterns(".thumbs"))
    for extra in ("config.toml", "branding"):
        p = os.path.join(home, extra)
        if os.path.isfile(p):
            shutil.copy2(p, out)
        elif os.path.isdir(p):
            shutil.copytree(p, os.path.join(out, extra))
    print(f"Backup written to {out}")
    if keep:
        # only folders this command made (named by their timestamp), never anything else in --dest
        ours = sorted(d for d in os.listdir(root)
                      if BACKUP_NAME.fullmatch(d) and os.path.isdir(os.path.join(root, d)))
        old = ours[:-keep]
        for d in old:
            shutil.rmtree(os.path.join(root, d))
        if old:
            print(f"Removed {len(old)} older backup(s), keeping the newest {keep}.")


def info(home):
    s = cfg.load(home)
    print(f"GridKeeper {__version__}\nData folder: {home}\nDatabase:    {cfg.db_path(home)}"
          f"{'' if os.path.isfile(cfg.db_path(home)) else '  (not created yet: run gridkeeper init)'}"
          f"\nImages:      {cfg.image_dir(home)}\nConfig:      {os.path.join(home, cfg.CONFIG_NAME)}")
    for k, v in s.items():
        print(f"  {k} = {v}")


# ---------------------------------------------------------------------------------------------- entry point
def main(argv=None):
    ap = argparse.ArgumentParser(prog="gridkeeper", description="Track cryo-EM grids from freezing to datasets.")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", help="data folder (default: GRIDKEEPER_HOME or a per-user folder)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", parents=[common], help="first-time setup: data folder, admin account, site name")
    p.add_argument("--email"), p.add_argument("--initials"), p.add_argument("--site-name")
    p = sub.add_parser("serve", parents=[common], help="run the web server")
    p.add_argument("--host", help='address to listen on; "0.0.0.0" for the whole network (default from config.toml)')
    p.add_argument("--port", type=int), p.add_argument("--threads", type=int)
    p = sub.add_parser("create-admin", parents=[common], help="create an admin account")
    p.add_argument("--email", required=True), p.add_argument("--initials", required=True)
    p = sub.add_parser("set-password", parents=[common], help="set a new password for an account")
    p.add_argument("--email", required=True)
    p = sub.add_parser("backup", parents=[common], help="back up the database and images")
    p.add_argument("--dest", help="folder for backups (default: <data folder>/backups)")
    p.add_argument("--keep", type=int, help="keep only this many newest backups (at least 1)")
    sub.add_parser("info", parents=[common], help="show version, data folder and settings")

    a = ap.parse_args(argv)
    home = _home(a)
    if a.cmd == "init":
        init(home, a.email, a.initials, a.site_name)
    elif a.cmd == "serve":
        serve(home, a.host, a.port, a.threads)
    elif a.cmd == "create-admin":
        create_admin(home, a.email, a.initials)
    elif a.cmd == "set-password":
        set_password(home, a.email)
    elif a.cmd == "backup":
        if a.keep is not None and a.keep < 1:
            ap.error("--keep must be at least 1")
        backup(home, a.dest, a.keep)
    else:
        info(home)


if __name__ == "__main__":
    main()
