"""🛠️ Admin Control Panel — falcons, pucks, users, dataset ID floor, recent activity."""
import json
import os
import re
import sqlite3
import tempfile
import time

from flask import (Blueprint, abort, after_this_request, current_app, flash, g, jsonify, redirect, render_template,
                   render_template_string, request, send_file, url_for)

from .. import branding, core
from .. import gridtypes
from ..db import get_db

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.before_request
def _admin_only():
    if g.user is None or g.user["role"] != "admin":
        abort(403)


ACTIVITY_PAGE = 25


def _activity(before=None, who=None):
    """One page of the audit log, newest first, optionally only one member's entries; returns (rows, more)."""
    cond, args = [], []
    if before:
        cond.append("id < ?")
        args.append(before)
    if who:
        cond.append("lower(user_email) = lower(?)")
        args.append(who)
    sql = "SELECT * FROM audit_log" + (" WHERE " + " AND ".join(cond) if cond else "")
    rows = get_db().execute(sql + " ORDER BY id DESC LIMIT ?", (*args, ACTIVITY_PAGE + 1)).fetchall()
    return rows[:ACTIVITY_PAGE], len(rows) > ACTIVITY_PAGE


@bp.get("/")
def index():
    db = get_db()
    users = [dict(r) for r in db.execute(
        "SELECT u.id, u.email, u.initials, u.name, u.role, "
        "(SELECT COUNT(*) FROM grids g WHERE g.owner_id = u.id AND g.deleted_at IS NULL) AS n_grids, "
        "(SELECT COUNT(*) FROM grids g WHERE g.owner_id = u.id) AS n_all, "
        "(SELECT MAX(ts) FROM audit_log a WHERE lower(a.user_email) = lower(u.email)) AS last_seen "
        "FROM users u ORDER BY u.id")]
    initials = _initials(db)
    stored = {}
    for gr in _located_grids(db):
        stored[gr["loc"][0]] = stored.get(gr["loc"][0], 0) + 1
    falcons = [dict(r, n_grids=stored.get(r["falcon_id"], 0), is_user=r["falcon_id"] in initials)
               for r in db.execute("SELECT falcon_id, created_by FROM falcons ORDER BY falcon_id ASC")]
    held = {}
    for (puck, _pos) in core.puck_map().values():
        held[puck] = held.get(puck, 0) + 1
    pucks = [dict(r, n_boxes=held.get(r["puck_id"], 0), color=core.puck_color(r["puck_id"]))
             for r in db.execute("SELECT puck_id, created_by, rack_id, rack_level, lab_id, user_id FROM pucks "
                                 "ORDER BY rack_id IS NULL, rack_id COLLATE NOCASE, rack_level, puck_id")]
    max_existing, effective_next = core.next_session_id(db)
    activity, more = _activity()
    lab_list = _lab_overview(db)
    racks = core.racks()
    for r in racks:
        boxes = core.rack_boxes(r["id"])
        r["n_boxes"], r["why"] = len(boxes), core.rack_boxes_why(boxes) if boxes else ""
    return render_template("admin.html", users=users, falcons=falcons, pucks=pucks, racks=racks, lab_list=lab_list,
                           overview=_overview(db, users, pucks),
                           rack_levels=core.RACK_LEVELS, rack_max=core.RACK_MAX_LEVELS,
                           puck_types=core.PUCK_TYPES,
                           activity=activity, activity_more=more,
                           max_existing=max_existing, effective_next=effective_next, min_len=core.MIN_PASSWORD,
                           catalog_text=gridtypes.catalog_to_text(core.grid_catalog()))


def _lab_overview(db):
    """Every lab with its members, grid count and puck count, for the Labs tab (and the My Lab page)."""
    out = []
    for lab in core.labs().values():
        members = [dict(r) for r in db.execute(
            "SELECT u.id, u.email, u.initials, m.role FROM lab_members m JOIN users u ON u.id = m.user_id "
            "WHERE m.lab_id=? ORDER BY m.role DESC, lower(u.email)", (lab["id"],))]
        n_grids = db.execute("SELECT COUNT(*) FROM grids WHERE lab_id=? AND deleted_at IS NULL", (lab["id"],)).fetchone()[0]
        pucks = [r[0] for r in db.execute("SELECT puck_id FROM pucks WHERE lab_id=? ORDER BY puck_id", (lab["id"],))]
        out.append(dict(lab, members=members, n_grids=n_grids, pucks=pucks))
    return out


def _folder_size(path, limit=200_000):
    """Bytes in a folder (stops counting after `limit` files, so a huge image folder can't stall the page)."""
    total = n = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
            n += 1
            if n >= limit:
                return total
    return total


def _overview(db, users, pucks):
    """Numbers and to-dos for the Overview tab."""
    live = core.fetch_grids()
    by_status = {}
    for gr in live:
        by_status[gr.get("status") or "New"] = by_status.get(gr.get("status") or "New", 0) + 1
    n_trash = db.execute("SELECT COUNT(*) FROM grids WHERE deleted_at IS NOT NULL").fetchone()[0]
    n_sessions = db.execute("SELECT COUNT(*) FROM daq_sessions s JOIN grids g ON g.grid_id = s.grid_id "
                            "WHERE g.deleted_at IS NULL").fetchone()[0]
    week_ago = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 7 * 86400))
    active = db.execute("SELECT COUNT(DISTINCT lower(user_email)) FROM audit_log WHERE ts >= ?", (week_ago,)).fetchone()[0]
    used = sum(p["n_boxes"] for p in pucks)
    db_path = current_app.config["DB_PATH"]
    return {
        "members": len(users), "admins": sum(1 for u in users if u["role"] == "admin"), "active_week": active,
        "grids": len(live), "by_status": [(st, by_status.get(st, 0)) for st in core.STATUSES], "trash": n_trash,
        "datasets": n_sessions, "pucks": len(pucks), "positions_used": used, "positions": len(pucks) * 12,
        "db_bytes": os.path.getsize(db_path) if os.path.isfile(db_path) else 0,
        "img_bytes": _folder_size(current_app.config["IMAGE_DIR"]),
        "disposal": [gr["grid_id"] for gr in live if gr.get("status") == "Marked for Disposal"],
        "unboxed": [gr["grid_id"] for gr in live if not core.to_int(gr.get("grid_box_id"), 0)],
        "idle_members": [u["email"] for u in users if not u["n_grids"] and not u["last_seen"]],
    }


@bp.get("/backup")
def backup():
    """A consistent copy of the database (SQLite online backup), as a download. Images aren't included: they can be
    large; `gridkeeper backup` on the server copies both."""
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    src, dst = sqlite3.connect(current_app.config["DB_PATH"]), sqlite3.connect(tmp)
    try:
        with dst:
            src.backup(dst)
    finally:
        src.close()
        dst.close()

    @after_this_request
    def _cleanup(resp):
        resp.call_on_close(lambda: os.path.exists(tmp) and os.remove(tmp))
        return resp
    db = get_db()
    core.audit(db, None, "database backup downloaded", "")
    db.commit()
    return send_file(tmp, as_attachment=True, mimetype="application/vnd.sqlite3",
                     download_name=f"gridkeeper-{time.strftime('%Y-%m-%d_%H%M')}.db")


@bp.post("/check")
def health_check():
    """Database integrity and images the database points to that are missing on disk."""
    db = get_db()
    integrity = [r[0] for r in db.execute("PRAGMA integrity_check").fetchall()]
    fk = db.execute("PRAGMA foreign_key_check").fetchall()
    missing = []
    for gr in core.fetch_grids():
        tree = core.load_json(gr.get("screening_images"), {})
        paths = [gr.get("atlas_path")] + [p for sq in tree.get("squares", []) for p in
                 [sq.get("square_path")] + [x for h in sq.get("holes", []) for x in
                 [h.get("hole_path"), h.get("exposure_path")] + [e.get("exposure_path") for e in h.get("exposures", [])]]]
        for p in paths:
            if p and not core.image_exists(p):
                missing.append({"grid": gr["grid_id"], "file": core.image_name(p) or str(p)})
    return jsonify(ok=integrity == ["ok"] and not fk and not missing, integrity=integrity[:20],
                   foreign_keys=len(fk), missing=missing[:50], n_missing=len(missing))


@bp.get("/activity")
def activity_page():
    """'Load more' for Recent Activity: the next page of entries older than ?before=<id>, or (no ?before) the first
    page, optionally for one member (?who=<email>)."""
    rows, more = _activity(core.to_int(request.args.get("before"), 0) or None, request.args.get("who") or None)
    html = render_template_string('{% import "_history.html" as hist %}{{ hist.items(rows, true) }}', rows=rows)
    return jsonify(html=html, more=more, before=rows[-1]["id"] if rows else None)


@bp.post("/catalog")
def save_catalog():
    f = request.form
    db = get_db()
    if f.get("reset") == "1":
        db.execute("DELETE FROM settings WHERE key='grid_catalog'")
        core.audit(db, None, "grid catalog reset", "back to the built-in Quantifoil list")
        db.commit()
        flash("Grid catalog reset to the built-in list.", "success")
        return _back()
    try:
        cat = gridtypes.catalog_from_text(f.get("films"), f.get("holes"), f.get("metals"), f.get("meshes"))
    except ValueError as e:
        flash(str(e), "error")
        return _back()
    db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('grid_catalog', ?)", (json.dumps(cat),))
    core.audit(db, None, "grid catalog edited",
               f"{len(cat['films'])} films, {len(cat['holes'])} hole patterns, {len(cat['metals'])} metals, "
               f"{len(cat['meshes'])} meshes")
    db.commit()
    flash("Grid catalog saved. Existing grids keep their type.", "success")
    return _back()


def _back():
    return redirect(url_for(".index"))


@bp.post("/site")
def save_site():
    """Site appearance: the text settings and colour, plus an optional new logo or its removal."""
    f = request.form
    db = get_db()
    err = branding.save(f)
    if not err and f.get("remove_logo") == "1":
        branding.remove_logo()
    elif not err and request.files.get("logo") and request.files["logo"].filename:
        err = branding.save_logo(request.files["logo"])
    if err:
        db.rollback()
        flash(err, "error")
        return _back()
    core.audit(db, None, "site appearance changed", f"name '{f.get('name', '').strip()}', colour {f.get('accent')}")
    db.commit()
    flash("Site appearance saved.", "success")
    return redirect(url_for(".index") + "#site")


@bp.post("/box-layout")
def save_box_layout():
    """Which corner of the grid box each slot number sits in (drawn that way everywhere)."""
    db = get_db()
    if request.form.get("reset") == "1":
        err = branding.save_slots(",".join(branding.DEFAULT_SLOTS))
    else:
        err = branding.save_slots(request.form.get("layout"))
    if err:
        db.rollback()
        flash(err, "error")
        return _back()
    core.audit(db, None, "grid box layout changed", branding.load()["slot_text"])
    db.commit()
    flash("Grid box layout saved.", "success")
    return redirect(url_for(".index") + "#box-layout")


# Initials and falcon names start grid IDs ("AB-3-2") and image file names, so: letters and digits only (a "-"
# would make "A-B-1-1" ambiguous).
INITIALS_RE, FALCON_RE = re.compile(r"[A-Z0-9]{1,4}"), re.compile(r"[A-Z0-9]{1,10}")


def _initials_problem(db, initials, uid=None):
    """Why these initials can't be used (None if they can). uid: the account being edited.
    Unchanged initials are never re-checked, so accounts with older-style initials stay editable."""
    current = db.execute("SELECT initials FROM users WHERE id=?", (uid,)).fetchone() if uid else None
    if current and current[0] == initials:
        return None
    if not INITIALS_RE.fullmatch(initials):
        return "Initials must be 1–4 letters or digits (no spaces, dashes or other characters)."
    if db.execute("SELECT 1 FROM users WHERE initials=? AND id IS NOT ?", (initials, uid)).fetchone():
        return f"❌ Structural Conflict: Initials prefix '{initials}' is already occupied."
    # A falcon of that name is fine while it's empty or only holds this person's own grids (e.g. their old
    # initials); only someone else's boxes would get merged into this person's.
    if any(gr["owner_id"] != uid for gr in _located_grids(db, initials)):
        return (f"'{initials}' is a falcon tube that holds other people's grids. Its boxes would be merged with "
                "this person's; pick other initials (or rename that falcon first).")
    return None


@bp.post("/falcon")
def add_falcon():
    name = request.form.get("falcon", "").strip().upper()
    if not FALCON_RE.fullmatch(name):
        flash("Falcon names are 1–10 letters or digits (no spaces or dashes).", "error")
        return _back()
    db = get_db()
    try:
        db.execute("INSERT INTO falcons VALUES (?, ?)", (name, g.user["email"]))
        db.commit()
        flash(f"Falcon '{name}' logged successfully.", "success")
    except sqlite3.IntegrityError:
        flash("Falcon ID already exists.", "error")
    return _back()


def _initials(db):
    return {str(r[0]).upper().strip() for r in db.execute("SELECT initials FROM users") if r[0]}


def _located_grids(db, falcon=None):
    """Grids (Trash included) currently stored in a box, optionally only those in one falcon."""
    out = []
    for r in db.execute("SELECT grid_id, owner_id, parameters, grid_box_id, slot_number FROM grids ORDER BY rowid"):
        gr = dict(r)
        gr["params"] = core.load_json(gr["parameters"], {})
        gr["loc"] = core.location_of(gr, gr["params"])
        if gr["loc"] and (falcon is None or gr["loc"][0] == falcon):
            out.append(gr)
    return out


def _falcon_or_404(db, name):
    row = db.execute("SELECT * FROM falcons WHERE falcon_id=?", (name.strip().upper(),)).fetchone()
    if row is None:
        abort(404)
    return row


@bp.post("/falcon/rename")
def rename_falcon():
    """Rename a falcon tube. The grids stored in it move with it (their IDs don't change). A falcon named after
    a user's initials is only relabelled in this list: those boxes belong to the user and keep their grids."""
    db = get_db()
    old = _falcon_or_404(db, request.form.get("falcon", ""))["falcon_id"]
    new = request.form.get("new_name", "").strip().upper()
    if not FALCON_RE.fullmatch(new):
        flash("Falcon names are 1–10 letters or digits (no spaces or dashes).", "error")
        return _back()
    if new == old:
        return _back()
    initials = _initials(db)
    if db.execute("SELECT 1 FROM falcons WHERE falcon_id=?", (new,)).fetchone() or new in initials:
        flash(f"'{new}' is already a falcon or someone's initials. Pick another name.", "error")
        return _back()
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("UPDATE falcons SET falcon_id=? WHERE falcon_id=?", (new, old))
        grids = [] if old in initials else _located_grids(db, old)
        if old not in initials:  # its boxes keep the slot order they were filled in
            branding.copy_box_layout(old, new)
            branding.save_box_layout(old, None)
        if grids:  # its boxes are now NEW-n: boxes stored in pucks keep their positions
            db.execute("UPDATE puck_slots SET falcon_id=? WHERE falcon_id=?", (new, old))
        for gr in grids:
            gr["params"]["falcon_id"] = new
            db.execute("UPDATE grids SET parameters=? WHERE grid_id=?", (json.dumps(gr["params"]), gr["grid_id"]))
            core.audit(db, gr["grid_id"], "moved",
                       f"{core.fmt_loc(gr['loc'])} → {core.fmt_loc((new, *gr['loc'][1:]))} (falcon renamed)")
        core.audit(db, None, "falcon renamed",
                   [f"{old} → {new}"] + ([f"{len(grids)} grid{'s' if len(grids) != 1 else ''} moved with it"] if grids else []))
        db.commit()
    except sqlite3.Error:
        db.rollback()
        raise
    flash(f"Falcon '{old}' renamed to '{new}'." +
          (f" Its {len(grids)} grid{'s' if len(grids) != 1 else ''} moved with it." if grids else ""), "success")
    return _back()


@bp.post("/falcon/delete")
def delete_falcon():
    """Remove a falcon tube from the list. Only an empty one: grids stored in it (Trash included) must be
    moved out first. A falcon named after a user's initials can always be removed; those boxes stay the user's."""
    db = get_db()
    name = _falcon_or_404(db, request.form.get("falcon", ""))["falcon_id"]
    grids = [] if name in _initials(db) else _located_grids(db, name)
    if grids:
        ids = ", ".join(gr["grid_id"] for gr in grids[:5]) + (", …" if len(grids) > 5 else "")
        flash(f"Falcon '{name}' still holds {len(grids)} grid{'s' if len(grids) != 1 else ''} ({ids}). "
              "Move them to another box first.", "error")
        return _back()
    db.execute("DELETE FROM falcons WHERE falcon_id=?", (name,))
    if name not in _initials(db):
        branding.save_box_layout(name, None)
    core.audit(db, None, "falcon deleted", name)
    db.commit()
    flash(f"Falcon '{name}' deleted.", "success")
    return _back()


# ---------------------------------------------------------------- racks and pucks
PUCK_FORMAT = "Puck IDs are two letters and three digits, e.g. SA006."
RACK_FORMAT = "Rack names are 1 to 24 characters, e.g. Rack A."


def _puck_or_404(db, name):
    row = db.execute("SELECT * FROM pucks WHERE puck_id=?", (str(name or "").strip().upper(),)).fetchone()
    if row is None:
        abort(404)
    return row


def _rack_or_404(db, name):
    row = db.execute("SELECT * FROM racks WHERE rack_id=?", (core.rack_name(name) or "",)).fetchone()
    if row is None:
        abort(404)
    return row


def _puck_boxes(db, puck):
    core.prune_pucks(db)
    return [f"{r[0]}-{r[1]}" for r in
            db.execute("SELECT falcon_id, box FROM puck_slots WHERE puck_id=? ORDER BY position", (puck,))]


def _where(placed):
    return f"rack {placed[0]}, level {placed[1]}" if placed else "no rack"


@bp.post("/rack")
def add_rack():
    f = request.form
    name, color = core.rack_name(f.get("rack")), core.hex_color(f.get("color"))
    levels = core.to_int(f.get("levels"), core.RACK_LEVELS)
    ptype = f.get("puck_type") or core.PUCK_TYPE_DEFAULT
    if ptype not in core.PUCK_TYPES:
        flash("Pick one of the puck systems.", "error")
        return _back()
    if not name:
        flash(RACK_FORMAT, "error")
        return _back()
    if not color:
        flash("Pick a colour for the rack.", "error")
        return _back()
    if not 1 <= levels <= core.RACK_MAX_LEVELS:
        flash(f"A rack has 1 to {core.RACK_MAX_LEVELS} levels.", "error")
        return _back()
    # Racks are sold full of pucks: unless "Full of pucks" is unticked, every level gets one, numbered on from
    # the first ID given (or the next free IDs of the puck system's prefix, e.g. SA011).
    fill = f.get("fill") == "1"
    first = core.puck_id(f.get("first_puck")) if f.get("first_puck", "").strip() else None
    if fill and f.get("first_puck", "").strip() and not first:
        flash(PUCK_FORMAT, "error")
        return _back()
    db = get_db()
    if db.execute("SELECT 1 FROM racks WHERE rack_id = ? COLLATE NOCASE", (name,)).fetchone():
        flash(f"Rack '{name}' already exists.", "error")
        return _back()
    db.execute("BEGIN IMMEDIATE")
    try:
        ids = core.new_puck_ids(db, levels, first, core.PUCK_TYPES[ptype]["prefix"]) if fill else []
        db.execute("INSERT INTO racks (rack_id, color, levels, puck_type, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                   (name, color, levels, ptype, g.user["email"], core.now()))
        for level, puck in enumerate(ids, 1):
            db.execute("INSERT INTO pucks (puck_id, created_by, created_at, color, rack_id, rack_level) VALUES (?, ?, ?, ?, ?, ?)",
                       (puck, g.user["email"], core.now(), color, name, level))
    except ValueError as e:
        db.rollback()
        flash(str(e), "error")
        return _back()
    span = f"{ids[0]}–{ids[-1]}" if len(ids) > 1 else "".join(ids)
    core.audit(db, None, "rack added", f"{name} ({levels} levels, {core.PUCK_TYPES[ptype]['name']} pucks"
               + (f", full: {span})" if ids else ", empty)"))
    db.commit()
    core.forget_pucks()
    flash(f"Rack '{name}' added" + (f" with {len(ids)} puck{'s' if len(ids) != 1 else ''}, {span}." if ids else "."), "success")
    return _back()


@bp.post("/rack/edit")
def edit_rack():
    """Rename a rack, change its colour (and, if asked, its pucks' colour), its number of levels or its puck system
    (the boxes keep their position numbers)."""
    db = get_db()
    f = request.form
    old = _rack_or_404(db, f.get("rack"))
    name = core.rack_name(f.get("new_name") or old["rack_id"])
    color = core.hex_color(f.get("color") or old["color"])
    levels = core.to_int(f.get("levels"), old["levels"])
    ptype = f.get("puck_type") or old["puck_type"]
    if not name:
        flash(RACK_FORMAT, "error")
        return _back()
    if not color:
        flash("Pick a colour for the rack.", "error")
        return _back()
    if ptype not in core.PUCK_TYPES:
        flash("Pick one of the puck systems.", "error")
        return _back()
    used = db.execute("SELECT MAX(rack_level) FROM pucks WHERE rack_id=?", (old["rack_id"],)).fetchone()[0] or 0
    if not max(1, used) <= levels <= core.RACK_MAX_LEVELS:
        flash(f"Rack {old['rack_id']} needs at least {max(1, used)} levels (a puck sits at level {used}) and at most "
              f"{core.RACK_MAX_LEVELS}." if used else f"A rack has 1 to {core.RACK_MAX_LEVELS} levels.", "error")
        return _back()
    if name != old["rack_id"] and db.execute("SELECT 1 FROM racks WHERE rack_id = ? COLLATE NOCASE AND rack_id != ?",
                                             (name, old["rack_id"])).fetchone():
        flash(f"'{name}' is already a rack. Pick another name.", "error")
        return _back()
    changes = []
    if name != old["rack_id"]:
        db.execute("UPDATE racks SET rack_id=? WHERE rack_id=?", (name, old["rack_id"]))
        db.execute("UPDATE pucks SET rack_id=? WHERE rack_id=?", (name, old["rack_id"]))  # in case FKs are off
        changes.append(f"renamed to {name}")
    if color != old["color"]:
        db.execute("UPDATE racks SET color=? WHERE rack_id=?", (color, name))
        changes.append(f"colour {color}")
    if f.get("recolor") and db.execute("SELECT 1 FROM pucks WHERE rack_id=?", (name,)).fetchone():
        db.execute("UPDATE pucks SET color=? WHERE rack_id=?", (color, name))
        changes.append("its pucks recoloured")
    if levels != old["levels"]:
        db.execute("UPDATE racks SET levels=? WHERE rack_id=?", (levels, name))
        changes.append(f"{levels} levels")
    if ptype != old["puck_type"]:
        db.execute("UPDATE racks SET puck_type=? WHERE rack_id=?", (ptype, name))
        changes.append(f"{core.PUCK_TYPES[ptype]['name']} pucks")
    if changes:
        core.audit(db, None, "rack edited", [old["rack_id"]] + changes)
        db.commit()
        flash(f"Rack '{old['rack_id']}': " + ", ".join(changes) + ".", "success")
    return _back()


@bp.post("/rack/delete")
def delete_rack():
    """Remove a rack, and the pucks in it with it, as long as none of them holds a grid box (an empty rack, or one
    still full of the empty pucks it came with). Pucks holding boxes must be emptied or moved out first."""
    db = get_db()
    name = _rack_or_404(db, request.form.get("rack"))["rack_id"]
    inside = [r[0] for r in db.execute("SELECT puck_id FROM pucks WHERE rack_id=? ORDER BY rack_level", (name,))]
    core.prune_pucks(db)
    boxes = core.rack_boxes(name)
    if boxes:
        flash(f"Rack '{name}' can't be deleted: " + core.rack_boxes_why(boxes), "error")
        db.commit()
        return _back()
    db.execute("DELETE FROM pucks WHERE rack_id=?", (name,))
    db.execute("DELETE FROM racks WHERE rack_id=?", (name,))
    span = (f" with its {len(inside)} empty puck{'s' if len(inside) != 1 else ''} ({inside[0]}"
            + (f"–{inside[-1]}" if len(inside) > 1 else "") + ")") if inside else ""
    core.audit(db, None, "rack deleted", name + span)
    db.commit()
    core.forget_pucks()
    flash(f"Rack '{name}' deleted{span}.", "success")
    return _back()


@bp.post("/puck")
def add_puck():
    """A new puck, optionally straight into a rack (it then takes the rack's colour unless one is picked)."""
    f = request.form
    name = core.puck_id(f.get("puck"))
    if not name:
        flash(PUCK_FORMAT, "error")
        return _back()
    db = get_db()
    rack = db.execute("SELECT rack_id, color FROM racks WHERE rack_id=?", (core.rack_name(f.get("rack")) or "",)).fetchone()
    if f.get("rack") and rack is None:
        flash(f"Unknown rack '{f.get('rack')}'.", "error")
        return _back()
    color = core.hex_color(f.get("color")) if f.get("own_color") else None
    color = color or (rack["color"] if rack else core.hex_color(f.get("color")))
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("INSERT INTO pucks (puck_id, created_by, created_at, color) VALUES (?, ?, ?, ?)",
                   (name, g.user["email"], core.now(), color))
        placed = core.place_puck(db, name, rack["rack_id"], f.get("level")) if rack else None
    except sqlite3.IntegrityError:
        db.rollback()
        flash(f"Puck '{name}' already exists.", "error")
        return _back()
    except ValueError as e:
        db.rollback()
        flash(str(e), "error")
        return _back()
    core.audit(db, None, "puck added", f"{name} ({_where(placed)})")
    db.commit()
    flash(f"Puck '{name}' added" + (f" to rack {placed[0]}, level {placed[1]}." if placed else "."), "success")
    return _back()


@bp.post("/puck/edit")
@bp.post("/puck/rename")
def edit_puck():
    """Change a puck's ID, colour or rack level. Fields left out stay as they are. The boxes stored in it stay in
    their positions. Never renamed onto an existing puck: that would merge two pucks' boxes."""
    db = get_db()
    f = request.form
    row = _puck_or_404(db, f.get("puck"))
    row = db.execute("SELECT * FROM pucks WHERE puck_id=?", (row["puck_id"],)).fetchone()
    old = row["puck_id"]
    new = core.puck_id(f.get("new_name")) if f.get("new_name") is not None else old
    if not new:
        flash(PUCK_FORMAT, "error")
        return _back()
    if new != old and db.execute("SELECT 1 FROM pucks WHERE puck_id=?", (new,)).fetchone():
        flash(f"'{new}' is already a puck. Pick another ID.", "error")
        return _back()
    color = core.hex_color(f.get("color")) if f.get("color") is not None else row["color"]
    if f.get("color") is not None and not color:
        flash("Pick a colour for the puck.", "error")
        return _back()
    changes = []
    db.execute("BEGIN IMMEDIATE")
    try:
        if new != old:
            boxes = _puck_boxes(db, old)
            db.execute("UPDATE pucks SET puck_id=? WHERE puck_id=?", (new, old))  # positions follow (ON UPDATE CASCADE)
            for gr in _located_grids(db):
                if f"{gr['loc'][0]}-{gr['loc'][1]}" in boxes:
                    core.audit(db, gr["grid_id"], "box moved", f"Puck {old} renamed to {new}")
            changes.append(f"renamed to {new}" + (f" ({len(boxes)} box{'es' if len(boxes) != 1 else ''} stay in it)"
                                                  if boxes else ""))
        if color != (row["color"] or core.default_puck_color(old)):  # pucks from before racks have no colour yet
            db.execute("UPDATE pucks SET color=? WHERE puck_id=?", (color, new))
            changes.append(f"colour {color}")
        if "lab" in f:
            lab = core.to_int(f.get("lab"), 0) or None
            if lab is not None and lab not in core.labs():
                raise ValueError("Unknown lab.")
            if lab != row["lab_id"]:
                if _puck_boxes(db, new):
                    raise ValueError(f"Puck {old} holds boxes: move them out before giving it to another lab.")
                db.execute("UPDATE pucks SET lab_id=?, user_id=NULL WHERE puck_id=?", (lab, new))
                changes.append("now " + (core.labs()[lab]["title"] + "'s" if lab else "a general puck"))
        if "rack" in f:
            core.forget_pucks()
            before = core.puck_rack(new)
            rack = core.rack_name(f.get("rack"))
            level = f.get("level")
            if (rack or None) != (row["rack_id"] or None) and core.to_int(level, 0) == (row["rack_level"] or 0):
                level = None  # moved to another rack with the old level left in the field: take the top free level
            after = core.place_puck(db, new, rack, level)
            if after != before:
                changes.append(f"{_where(before)} → {_where(after)}")
    except ValueError as e:
        db.rollback()
        flash(str(e), "error")
        return _back()
    except sqlite3.Error:
        db.rollback()
        raise
    if changes:
        core.audit(db, None, "puck edited", [old] + changes)
        db.commit()
        flash(f"Puck '{old}': " + ", ".join(changes) + ".", "success")
    else:
        db.commit()
    core.forget_pucks()
    return _back()


@bp.post("/puck/delete")
def delete_puck():
    """Remove a puck from the list. Only an empty one: its boxes must be moved out first."""
    db = get_db()
    name = _puck_or_404(db, request.form.get("puck"))["puck_id"]
    boxes = _puck_boxes(db, name)
    if boxes:
        flash(f"Puck '{name}' still holds {len(boxes)} box{'es' if len(boxes) != 1 else ''} "
              f"({', '.join(boxes[:6])}{', …' if len(boxes) > 6 else ''}). Move them out first.", "error")
        db.commit()
        return _back()
    db.execute("DELETE FROM pucks WHERE puck_id=?", (name,))
    core.audit(db, None, "puck deleted", name)
    db.commit()
    flash(f"Puck '{name}' deleted.", "success")
    return _back()


@bp.post("/register")
def register():
    f = request.form
    email, initials = f.get("email", "").strip().lower(), f.get("initials", "").strip().upper()
    pw, role = f.get("password", ""), f.get("role", "user")
    name = " ".join(f.get("name", "").split())[:80] or None
    if role not in ("user", "admin"):
        role = "user"
    if not (email and initials and pw):
        flash("All registration fields are mandatory.", "error")
        return _back()
    if len(pw) < core.MIN_PASSWORD:
        flash(f"Passwords must be at least {core.MIN_PASSWORD} characters.", "error")
        return _back()
    db = get_db()
    problem = _initials_problem(db, initials)
    if problem:
        flash(problem, "error")
        return _back()
    try:
        cur = db.execute("INSERT INTO users (email, initials, password, role, name) VALUES (?, ?, ?, ?, ?)",
                         (email, initials, core.hash_password(pw), role, name))
        branding.save_box_layout(initials, None)  # not the order of someone who had these initials before
        chosen = [lid for lid in (core.to_int(x, 0) for x in f.getlist("labs")) if lid in core.labs()]
        if not chosen and len(core.labs()) == 1:
            chosen = list(core.labs())
        for lid in chosen:
            db.execute("INSERT OR IGNORE INTO lab_members (user_id, lab_id) VALUES (?, ?)", (cur.lastrowid, lid))
        core.audit(db, None, "user registered", f"{email} ({initials}, {role})"
                   + (f" · {', '.join(core.labs()[l]['title'] for l in chosen)}" if chosen else ""))
        db.commit()
        flash(f"Registered user profile for {email}!", "success")
    except sqlite3.IntegrityError:
        flash("❌ Conflict: An account with that email address already exists.", "error")
    return _back()


@bp.post("/user")
def edit_user():
    f = request.form
    uid = core.to_int(f.get("user_id"), 0)
    email, initials = f.get("email", "").strip().lower(), f.get("initials", "").strip().upper()
    role, pw = f.get("role", "user"), f.get("password", "")
    name = " ".join(f.get("name", "").split())[:80] or None
    db = get_db()
    old = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if old is None:
        abort(404)
    if role not in ("user", "admin") or not email or not initials:
        flash("Email, initials and role are required.", "error")
        return _back()
    if pw and len(pw) < core.MIN_PASSWORD:
        flash(f"Passwords must be at least {core.MIN_PASSWORD} characters.", "error")
        return _back()
    problem = _initials_problem(db, initials, uid)
    if problem:
        flash(problem, "error")
        return _back()
    if uid == g.user["id"] and role != "admin":
        flash("You can't remove your own admin role.", "error")
        return _back()
    try:
        db.execute("UPDATE users SET email=?, initials=?, role=?, name=? WHERE id=?", (email, initials, role, name, uid))
        if pw:
            db.execute("UPDATE users SET password=? WHERE id=?", (core.hash_password(pw), uid))
    except sqlite3.IntegrityError:
        flash("❌ Conflict: An account with that email address already exists.", "error")
        return _back()
    # Grids keep their IDs (and boxes) when the initials change. Keep the old initials as a falcon in the list,
    # otherwise those boxes belong to nobody and grids can't be moved back into them.
    kept = None
    if old["initials"] and old["initials"] != initials and _located_grids(db, old["initials"]):
        if not db.execute("SELECT 1 FROM falcons WHERE falcon_id=?", (old["initials"],)).fetchone():
            db.execute("INSERT INTO falcons VALUES (?, ?)", (old["initials"], g.user["email"]))
        kept = old["initials"]
    if old["initials"] != initials:  # their own slot order comes along; boxes left under the old initials keep it too
        branding.copy_box_layout(old["initials"], initials)
    changes = core.diff(dict(old), {"email": email, "initials": initials, "role": role, "name": name},
                        {"email": "Email", "initials": "Initials", "role": "Role", "name": "Name"})
    if pw:
        changes.append("password reset")
    if changes:
        core.audit(db, None, "user edited", [old["email"]] + changes)
    db.commit()
    flash("Profile updated! Grids stay linked to this account."
          + (f" Their boxes under the old initials stay as falcon **{kept}**." if kept else ""), "success")
    return _back()


@bp.post("/user/delete")
def delete_user():
    """Delete an account. Grids it owns (Trash included) must be handed to another account first; its presets and
    plans go with it. The audit log keeps the email, so the history stays readable."""
    f = request.form
    uid = core.to_int(f.get("user_id"), 0)
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if user is None:
        abort(404)
    if uid == g.user["id"]:
        flash("You can't delete your own account.", "error")
        return _back()
    grids = [r[0] for r in db.execute("SELECT grid_id FROM grids WHERE owner_id=? ORDER BY grid_id", (uid,))]
    target = None
    if grids:
        target = db.execute("SELECT * FROM users WHERE id=? AND id<>?",
                            (core.to_int(f.get("transfer_to"), 0), uid)).fetchone()
        if target is None:
            flash(f"{user['email']} owns {len(grids)} grid{'s' if len(grids) != 1 else ''}. "
                  "Choose who takes them over before deleting the account.", "error")
            return _back()
    db.execute("BEGIN IMMEDIATE")
    try:
        if target is not None:
            db.execute("UPDATE grids SET owner_id=? WHERE owner_id=?", (target["id"], uid))
            for gid in grids:
                core.audit(db, gid, "owner changed", f"{user['email']} → {target['email']} (account deleted)")
        n_presets = db.execute("SELECT COUNT(*) FROM presets WHERE owner_id=?", (uid,)).fetchone()[0]
        db.execute("DELETE FROM presets WHERE owner_id=?", (uid,))
        db.execute("DELETE FROM plans WHERE owner_id=?", (uid,))
        db.execute("DELETE FROM users WHERE id=?", (uid,))
        details = [f"{user['email']} ({user['initials']}, {user['role']})"]
        if target is not None:
            details.append(f"{len(grids)} grid{'s' if len(grids) != 1 else ''} transferred to {target['email']}")
        if n_presets:
            details.append(f"{n_presets} preset{'s' if n_presets != 1 else ''} removed")
        core.audit(db, None, "user deleted", details)
        db.commit()
    except sqlite3.Error:
        db.rollback()
        raise
    flash(f"Account {user['email']} deleted." +
          (f" Its grids now belong to {target['email']}." if target is not None else ""), "success")
    return _back()


@bp.post("/floor")
def set_floor():
    floor = max(1001, core.to_int(request.form.get("floor"), 1001))
    if floor > core.MAX_DATASET_ID:
        flash(f"The floor can be at most {core.MAX_DATASET_ID:,}.", "error")
        return _back()
    db = get_db()
    for key in ("dataset_id_floor", "next_dataset_id"):  # keep both floor keys in sync
        db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, str(floor)))
    core.audit(db, None, "dataset ID floor set", str(floor))
    db.commit()
    flash(f"Floor set — next Dataset ID will be at least **{floor}**.", "success")
    return _back()


# ---------------------------------------------------------------------------------------------- labs
def _lab_or_404(db, lab_id):
    row = db.execute("SELECT * FROM labs WHERE id=?", (core.to_int(lab_id, 0),)).fetchone()
    if row is None:
        abort(404)
    return row


def _lab_fields(f):
    name = core.lab_surname(f.get("name"))
    code = re.sub(r"[^A-Za-z0-9]", "", f.get("code", "")).upper() or core.lab_code_for(name)
    color = core.hex_color(f.get("color")) or "#4b82b8"
    if not 1 <= len(name) <= 60:
        raise ValueError("Give the PI's surname: the lab is called after it (e.g. Smith → Smith Lab).")
    if not 1 <= len(code) <= 8:
        raise ValueError("Give the lab a short code: 1 to 8 letters or digits, e.g. SMITH.")
    return name, code, color


@bp.post("/lab")
def add_lab():
    db = get_db()
    try:
        name, code, color = _lab_fields(request.form)
        db.execute("INSERT INTO labs (name, code, color, created_at) VALUES (?, ?, ?, ?)", (name, code, color, core.now()))
    except ValueError as e:
        flash(str(e), "error")
        return _back()
    except sqlite3.IntegrityError:
        flash("A lab with that surname or code already exists.", "error")
        return _back()
    core.audit(db, None, "lab added", f"{core.lab_title(name)} ({code})")
    db.commit()
    flash(f"Added {core.lab_title(name)}. Add its members and give it pucks next.", "success")
    return _back()


@bp.post("/lab/edit")
def edit_lab():
    db = get_db()
    row = _lab_or_404(db, request.form.get("lab"))
    try:
        name, code, color = _lab_fields(request.form)
        hidden = 1 if request.form.get("hidden") == "1" else 0
        may_register = 1 if request.form.get("may_register") == "1" else 0
        db.execute("UPDATE labs SET name=?, code=?, color=?, hidden=?, may_register=? WHERE id=?",
                   (name, code, color, hidden, may_register, row["id"]))
    except ValueError as e:
        flash(str(e), "error")
        return _back()
    except sqlite3.IntegrityError:
        flash("Another lab already has that surname or code.", "error")
        return _back()
    changes = [f"{k}: {row[k]} → {v}" for k, v in (("name", name), ("code", code), ("color", color)) if row[k] != v]
    if hidden != row["hidden"]:
        changes.append("hidden from other labs" if hidden else "visible to other labs")
    if may_register != row["may_register"]:
        changes.append("group admins may register users" if may_register else "only facility admins register users")
    if changes:
        core.audit(db, None, "lab edited", [core.lab_title(row["name"])] + changes)
    db.commit()
    flash(f"Saved {core.lab_title(name)}.", "success")
    return _back()


@bp.post("/lab/delete")
def delete_lab():
    """Only a lab without grids or pucks (move them to another lab first). Its memberships go with it."""
    db = get_db()
    row = _lab_or_404(db, request.form.get("lab"))
    n_grids = db.execute("SELECT COUNT(*) FROM grids WHERE lab_id=?", (row["id"],)).fetchone()[0]
    n_pucks = db.execute("SELECT COUNT(*) FROM pucks WHERE lab_id=?", (row["id"],)).fetchone()[0]
    if n_grids or n_pucks:
        flash(f"{core.lab_title(row['name'])} still has {n_grids} grid(s) and {n_pucks} puck(s): it can't be deleted.", "error")
        return _back()
    if len(core.labs()) == 1:
        flash("There must be at least one lab.", "error")
        return _back()
    db.execute("DELETE FROM labs WHERE id=?", (row["id"],))
    core.audit(db, None, "lab deleted", core.lab_title(row["name"]))
    db.commit()
    flash(f"Deleted {core.lab_title(row['name'])}.", "success")
    return _back()


@bp.post("/lab/member")
def lab_member():
    """Put someone in a lab, change their role in it (member / group admin), or take them out (role empty).
    Taking someone out changes nothing about their grids: those stay with the lab, and their owner still sees them."""
    db = get_db()
    lab = _lab_or_404(db, request.form.get("lab"))
    user = db.execute("SELECT id, email FROM users WHERE id=?", (core.to_int(request.form.get("user_id"), 0),)).fetchone()
    if user is None:
        abort(404)
    role = request.form.get("role", "")
    if role not in ("", "member", "group_admin"):
        abort(400)
    if role:
        db.execute("INSERT INTO lab_members (user_id, lab_id, role) VALUES (?, ?, ?) "
                   "ON CONFLICT (user_id, lab_id) DO UPDATE SET role=excluded.role", (user["id"], lab["id"], role))
        what = f"{user['email']} is {'a group admin' if role == 'group_admin' else 'a member'} of {core.lab_title(lab['name'])}"
    else:
        db.execute("DELETE FROM lab_members WHERE user_id=? AND lab_id=?", (user["id"], lab["id"]))
        db.execute("UPDATE pucks SET user_id=NULL WHERE user_id=? AND lab_id=?", (user["id"], lab["id"]))
        what = f"{user['email']} left {core.lab_title(lab['name'])} (their grids stay with the lab)"
    core.audit(db, None, "lab membership", what)
    db.commit()
    flash(what + ".", "success")
    return _back()
