"""The Flask application: create_app() builds it for one data folder (see config.py)."""
import io
import os
import secrets
import time

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template, request,
                   send_file, session, url_for)

from . import __author__, __version__, SOURCE_URL, branding, core
from . import config as cfg
from . import db as dbm
from . import gridtypes
from . import security

MONTH = 60 * 60 * 24 * 30


def _secret_key(path):
    env = os.environ.get("CRYO_SECRET_KEY")
    if env:
        return env
    if os.path.isfile(path):
        with open(path) as f:
            return f.read().strip()
    key = secrets.token_hex(32)
    with open(path, "w") as f:
        f.write(key)
    return key


UPLOAD_LIMIT = 4 * 1024 ** 3


def create_app(data_dir=None):
    """data_dir: the installation's data folder; by default the one config.data_dir() finds."""
    home = cfg.data_dir(data_dir)
    os.makedirs(home, exist_ok=True)
    settings = cfg.load(home)
    app = Flask(__name__)
    app.config.update(
        DATA_DIR=home,
        DB_PATH=cfg.db_path(home),
        IMAGE_DIR=cfg.image_dir(home),
        BRAND_DIR=os.path.join(home, "branding"),
        SERVER=settings,
        IDLE_MINUTES=settings["idle_minutes"],
        MAX_CONTENT_LENGTH=UPLOAD_LIMIT,  # raw EER movies can be several GB
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=settings["secure_cookies"],
        SEND_FILE_MAX_AGE_DEFAULT=MONTH,
    )
    app.secret_key = _secret_key(os.path.join(home, ".secret_key"))
    if settings["behind_proxy"]:  # trust X-Forwarded-* from a reverse proxy (Caddy/nginx)
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    os.makedirs(app.config["IMAGE_DIR"], exist_ok=True)
    dbm.init_db(app.config["DB_PATH"], core.hash_password, default_admin=False)
    with app.app_context():  # images stored flat by older versions move into a folder per grid
        moved = core.move_images_into_grid_folders(dbm.get_db(), app.config["IMAGE_DIR"])
        if moved:
            app.logger.warning("Moved %d image(s) into per-grid folders in %s", moved, app.config["IMAGE_DIR"])
    app.teardown_appcontext(dbm.close_db)
    limiter = security.LoginLimiter()
    app.after_request(security.security_headers)

    # ------------------------------------------------------------ template helpers
    def _url(endpoint, stored_path):
        name = core.image_name(stored_path) or "missing"
        full = core.image_file(name, app.config["IMAGE_DIR"])
        v = int(os.path.getmtime(full)) if os.path.isfile(full) else 0
        return url_for(endpoint, name=name, v=v)

    # the initials chip (_person.html) is used inside imported macros, which don't see the context below
    app.jinja_env.globals.update(person=core.person, box_color=core.box_color)

    @app.context_processor
    def _globals():
        return dict(
            min_password=core.MIN_PASSWORD,                 # the Settings menu's password form
            img_url=lambda p: _url("view_image", p),        # browser-viewable full size
            orig_url=lambda p: _url("image", p),            # original file (TIFF/MRC download)
            thumb_url=lambda p: _url("thumb", p),
            img_exists=core.image_exists,
            is_viewable=lambda p: core.is_viewable(core.image_name(p)),
            static_v=lambda f: url_for("static", filename=f, v=int(os.path.getmtime(os.path.join(app.static_folder, f)))),
            STATUS_COLORS=core.STATUS_COLORS, ACCEPT=core.ACCEPT, box_color=core.box_color, moved_away=core.moved_away,
            puck_of=core.puck_of, puck_color=core.puck_color, puck_rack=core.puck_rack, PUCK_XY=core.PUCK_XY, puck_type=core.puck_type, empty_boxes=core.empty_boxes, PUCK_TYPES=core.PUCK_TYPES, DISC_C=core.DISC_C, DISC_R=core.DISC_R,
            VITRIFICATION=core.VITRIFICATION, method_of=core.method_of, method_conditions=core.method_conditions,
            MODES=core.MODES, TOMO_SAMPLES=core.TOMO_SAMPLES, TOMO_FIELDS=core.TOMO_FIELDS, BLOT_SIDES=core.BLOT_SIDES,
            mode_of=core.mode_of, tomo_details=core.tomo_details,
            labs=core.labs, my_labs=core.my_labs, multi_lab=core.multi_lab, active_lab=core.active_lab,
            lab_code=core.lab_code, puck_tag=core.puck_tag, puck_access=core.puck_access,
            grid_params=lambda gr: core.load_json((gr or {}).get("parameters"), {}),
            csrf_token=security.csrf_token, user=g.get("user"), grid_label=gridtypes.compose,
            site=branding.load(), box_layout=branding.box_layout,
            about=dict(version=__version__, author=__author__, source=SOURCE_URL),
        )

    app.jinja_env.filters["md"] = core.md_bold
    app.jinja_env.filters["when"] = core.when
    app.jinja_env.filters["day"] = core.day

    # ------------------------------------------------------------ auth / request guard
    PUBLIC = {"login", "static", "site_logo"}

    @app.before_request
    def _guard():
        security.check_csrf()
        g.user = None
        uid = session.get("uid")
        if uid:
            idle = time.time() - session.get("seen", 0)
            if idle > app.config["IDLE_MINUTES"] * 60:
                session.clear()
                flash(f"You were logged out after {app.config['IDLE_MINUTES']} minutes of inactivity.", "info")
            else:
                row = dbm.get_db().execute("SELECT id, email, initials, role, theme, motion, name FROM users WHERE id=?", (uid,)).fetchone()
                if row:
                    g.user = row
                    session["seen"] = time.time()
                else:
                    session.clear()
        if g.user is None and request.endpoint not in PUBLIC:
            if request.method == "GET" and not request.headers.get("X-Requested-With"):
                return redirect(url_for("login"))
            abort(401)

    def _client_ip():
        return request.remote_addr or "?"

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            pw = request.form.get("password", "")
            ip = _client_ip()
            wait = limiter.retry_after(ip, email)
            if wait:
                flash(f"Too many failed attempts. Try again in {wait // 60 + 1} minutes.", "error")
                return render_template("login.html"), 429
            db = dbm.get_db()
            row = db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if row and core.verify_password(row["password"], pw):
                limiter.reset(ip, email)
                if not core.is_hashed(row["password"]):
                    db.execute("UPDATE users SET password=? WHERE id=?", (core.hash_password(pw), row["id"]))
                    db.commit()
                session.clear()
                session.update(uid=row["id"], seen=time.time())
                return redirect(url_for("home"))
            limiter.fail(ip, email)
            flash("Invalid email or password.", "error")
        return render_template("login.html")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.route("/account", methods=["GET", "POST"])
    def account():
        """Change one's own password. The form is in the Settings menu (sidebar); there is no page of its own."""
        if request.method == "POST":
            f = request.form
            db = dbm.get_db()
            row = db.execute("SELECT password FROM users WHERE id=?", (g.user["id"],)).fetchone()
            new, confirm = f.get("new_password", ""), f.get("confirm_password", "")
            if not core.verify_password(row["password"], f.get("current_password", "")):
                ok, msg = False, "Current password is incorrect."
            elif len(new) < core.MIN_PASSWORD:
                ok, msg = False, f"New password must be at least {core.MIN_PASSWORD} characters."
            elif new != confirm:
                ok, msg = False, "The two new passwords do not match."
            else:
                db.execute("UPDATE users SET password=? WHERE id=?", (core.hash_password(new), g.user["id"]))
                core.audit(db, None, "password changed", "by the account owner")
                db.commit()
                ok, msg = True, "Password changed."
            if request.headers.get("X-Requested-With"):   # from the Settings menu
                return jsonify(ok=ok, msg=msg), (200 if ok else 400)
            flash(msg, "success" if ok else "error")
        return redirect(url_for("home"))

    @app.post("/account/lab")
    def set_lab():
        """Which of their labs a person in several labs works for now: new grids go to it."""
        lab = core.to_int(request.form.get("lab"), 0)
        if lab not in core.my_labs():
            abort(400, "You're not a member of that lab.")
        session["lab"] = lab
        nxt = request.form.get("next", "")
        return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("home"))

    @app.post("/account/theme")
    def set_theme():
        """Remember the user's theme: light, dark, or system (follow the operating system)."""
        theme = request.form.get("theme", "")
        if theme not in (*dbm.THEMES, "system"):
            abort(400, "Unknown theme.")
        db = dbm.get_db()
        db.execute("UPDATE users SET theme=? WHERE id=?", (None if theme == "system" else theme, g.user["id"]))
        db.commit()
        if request.headers.get("X-Requested-With"):
            return "", 204
        nxt = request.form.get("next", "")
        return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("home"))

    @app.post("/account/name")
    def set_name():
        """Each person's own full name (optional), shown when their initials are clicked."""
        name = " ".join(request.form.get("name", "").split())[:80] or None
        db = dbm.get_db()
        db.execute("UPDATE users SET name=? WHERE id=?", (name, g.user["id"]))
        db.commit()
        if request.headers.get("X-Requested-With"):
            return jsonify(ok=True, name=name or "")
        return redirect(url_for("home"))

    @app.post("/account/motion")
    def set_motion():
        """Turn the app's animations off for this person (or follow the operating system again)."""
        reduce = request.form.get("motion") == "reduce"
        db = dbm.get_db()
        db.execute("UPDATE users SET motion=? WHERE id=?", ("reduce" if reduce else None, g.user["id"]))
        db.commit()
        if request.headers.get("X-Requested-With"):
            return "", 204
        return redirect(url_for("account"))

    @app.post("/account/box-layout")
    def set_box_layout():
        """Each person's own slot order: where slots 1-4 sit in the grid boxes named after their initials."""
        db, ini = dbm.get_db(), g.user["initials"]
        err = branding.save_box_layout(ini, None if request.form.get("reset") == "1" else request.form.get("layout", ""))
        if err:
            db.rollback()
            return jsonify(ok=False, error=err), 400
        lay = branding.box_layout(ini)
        core.audit(db, None, "own grid box layout changed", f"{ini}: {lay['text']}" + ("" if lay["own"] else " (site default)"))
        db.commit()
        if request.headers.get("X-Requested-With"):
            return jsonify(ok=True, slots=lay["slots"], text=lay["text"], own=lay["own"])
        return redirect(url_for("home"))

    @app.route("/")
    def home():
        """The start screen after logging in: the workflow's steps, each with what is waiting in it."""
        grids = core.fetch_grids("g.owner_id = ?", (g.user["id"],))
        count = lambda *st: sum(1 for r in grids if (r["status"] or "New") in st)
        waiting = {"freezing": count("Planned"), "screening": count("New"), "acquisition": count("Screened"),
                   "inventory": count("Marked for Disposal")}
        return render_template("home.html", waiting=waiting, n_mine=len(grids))

    @app.route("/site-logo")
    def site_logo():
        if not os.path.isfile(branding.logo_path()):
            abort(404)
        # Read into memory (the logo is small): an open file handle would stop Windows from replacing or
        # removing the logo while a browser is still downloading it.
        with open(branding.logo_path(), "rb") as f:
            data = f.read()
        return send_file(io.BytesIO(data), mimetype="image/png", max_age=MONTH)

    # ------------------------------------------------------------ images
    def _name(name):
        name = core.image_name(name)  # '<GRID-ID>/<file>' (or a bare '<file>' from older versions)
        if not name or not os.path.isfile(core.image_file(name, app.config["IMAGE_DIR"])):
            abort(404)
        if not core.may_see_image(name):  # another lab's grid: as if the file didn't exist
            abort(404)
        return name

    @app.route("/images/<path:name>")
    def image(name):
        name = _name(name)
        return send_file(core.image_file(name, app.config["IMAGE_DIR"]), max_age=MONTH,
                         as_attachment=not core.is_viewable(name), download_name=os.path.basename(name))

    @app.route("/view/<path:name>")
    def view_image(name):
        name = _name(name)
        try:
            return send_file(core.preview_file(name), max_age=MONTH)
        except Exception:
            abort(415)

    @app.route("/thumbs/<path:name>")
    def thumb(name):
        name = _name(name)
        dst = core.cache_file(".thumbs", name + ".jpg", app.config["IMAGE_DIR"])
        try:
            src = core.preview_file(name)
            if not os.path.isfile(dst) or os.path.getmtime(dst) < os.path.getmtime(src):
                from PIL import Image
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                # Atlas montages can be far bigger than Pillow's default limit; JPEG draft mode decodes them
                # at reduced size, so the thumbnail stays cheap.
                Image.MAX_IMAGE_PIXELS = max(Image.MAX_IMAGE_PIXELS or 0, 1_500_000_000)
                with Image.open(src) as im:
                    if im.format in ("JPEG", "MPO"):
                        im.draft("RGB", (1800, 1800))
                    im.thumbnail((900, 900))
                    if im.mode not in ("RGB", "L"):
                        im = im.convert("RGB")
                    im.save(dst, "JPEG", quality=85, optimize=True)
        except Exception:
            abort(415)
        return send_file(dst, max_age=MONTH)

    # ------------------------------------------------------------ errors
    def _wants_text():
        return bool(request.headers.get("X-Requested-With"))

    @app.errorhandler(400)
    def _bad(e):
        msg = getattr(e, "description", "Bad request")
        if _wants_text() or request.endpoint in (None, "login") and request.method == "GET":
            return msg, 400
        flash(msg, "error")
        return redirect(request.referrer or url_for("inventory.index"))

    @app.errorhandler(403)
    def _forbidden(_e):
        if _wants_text():
            return "Forbidden", 403
        flash("🔒 You do not have permission to modify this record.", "error")
        return redirect(request.referrer or url_for("inventory.index"))

    @app.errorhandler(413)
    def _too_big(_e):
        flash(f"That upload is too large (limit {UPLOAD_LIMIT // 1024 ** 3} GB).", "error")
        return redirect(request.referrer or url_for("inventory.index"))

    # ------------------------------------------------------------ pages
    from .views import acquisition, admin, analysis, freezing, inventory, lab, planner, screening  # noqa: F401 (planner adds to freezing.bp)
    for bp in (freezing.bp, screening.bp, acquisition.bp, inventory.bp, analysis.bp, admin.bp, lab.bp):
        app.register_blueprint(bp)

    return app


if __name__ == "__main__":  # development server; use `gridkeeper serve` in production
    create_app().run(debug=True, port=8080)
