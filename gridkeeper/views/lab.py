"""🧪 My Lab — for group admins: who is in the lab, which of its pucks are assigned to whom, and whether other labs
may see that the lab's grids exist. Group admins can make other members group admins and, where a facility admin
allows it (Admin → Labs), register new non-admin accounts in the lab. Taking the role away, adding existing accounts
and removing people stay with facility admins."""
import sqlite3

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .. import branding, core
from ..db import get_db
from .admin import _initials_problem

bp = Blueprint("lab", __name__, url_prefix="/lab")


def _managed():
    """Lab IDs the signed-in person may manage here: every lab for a facility admin, else those they group-admin."""
    if core.is_admin():
        return list(core.labs())
    return [lid for lid, role in core.my_labs().items() if role == "group_admin"]


@bp.before_request
def _group_admins_only():
    if g.user is None or not _managed():
        abort(403)


def _lab(lab_id):
    if lab_id not in _managed():
        abort(404)
    return core.labs()[lab_id]


@bp.get("/")
def index():
    db = get_db()
    labs = []
    for lid in _managed():
        lab = dict(core.labs()[lid])
        lab["members"] = [dict(r) for r in db.execute(
            "SELECT u.id, u.email, u.initials, m.role FROM lab_members m JOIN users u ON u.id = m.user_id "
            "WHERE m.lab_id=? ORDER BY m.role DESC, lower(u.email)", (lid,))]
        held = {}
        for (puck, _pos) in core.puck_map().values():
            held[puck] = held.get(puck, 0) + 1
        lab["pucks"] = [dict(r, n_boxes=held.get(r["puck_id"], 0)) for r in db.execute(
            "SELECT puck_id, user_id, rack_id, rack_level FROM pucks WHERE lab_id=? ORDER BY puck_id", (lid,))]
        lab["n_grids"] = db.execute("SELECT COUNT(*) FROM grids WHERE lab_id=? AND deleted_at IS NULL", (lid,)).fetchone()[0]
        labs.append(lab)
    want = core.to_int(request.args.get("lab"), 0)
    labs.sort(key=lambda lb: (lb["id"] != (want or core.active_lab()), lb["name"].lower()))
    return render_template("lab.html", lab_list=labs, min_len=core.MIN_PASSWORD)


@bp.post("/<int:lab_id>/visibility")
def visibility(lab_id):
    lab = _lab(lab_id)
    hidden = 1 if request.form.get("hidden") == "1" else 0
    db = get_db()
    db.execute("UPDATE labs SET hidden=? WHERE id=?", (hidden, lab_id))
    core.audit(db, None, "lab visibility", f"{lab['title']}: " + ("hidden from other labs" if hidden else "grid IDs visible to other labs"))
    db.commit()
    flash(f"{lab['title']}: " + ("other labs no longer see that your grids exist." if hidden
                                 else "other labs see your grid IDs (never their content)."), "success")
    return redirect(url_for(".index", lab=lab_id))


@bp.post("/<int:lab_id>/register")
def register(lab_id):
    """A new account in this lab: always a plain user, a member of this lab only. For group admins of a lab whose
    facility admin allows it (and for facility admins)."""
    lab = _lab(lab_id)
    if not (lab["may_register"] or core.is_admin()):
        abort(403)
    f = request.form
    email, initials = f.get("email", "").strip().lower(), f.get("initials", "").strip().upper()
    name, pw = " ".join(f.get("name", "").split())[:80] or None, f.get("password", "")
    back = redirect(url_for(".index", lab=lab_id))
    if not (email and initials and pw):
        flash("Email, initials and a first password are needed.", "error")
        return back
    if len(pw) < core.MIN_PASSWORD:
        flash(f"Passwords must be at least {core.MIN_PASSWORD} characters.", "error")
        return back
    db = get_db()
    problem = _initials_problem(db, initials)
    if problem:
        flash(problem, "error")
        return back
    try:
        cur = db.execute("INSERT INTO users (email, initials, password, role, name) VALUES (?, ?, ?, 'user', ?)",
                         (email, initials, core.hash_password(pw), name))
        branding.save_box_layout(initials, None)  # not the order of someone who had these initials before
    except sqlite3.IntegrityError:
        flash(f"{email} already has an account. A facility admin can add it to {lab['title']}.", "error")
        return back
    db.execute("INSERT INTO lab_members (user_id, lab_id, role) VALUES (?, ?, 'member')", (cur.lastrowid, lab_id))
    core.audit(db, None, "user registered", f"{email} ({initials}, user) · {lab['title']}")
    db.commit()
    flash(f"Registered {email} in {lab['title']}. Give them their first password; they can change it under ⚙️ Settings.",
          "success")
    return back


@bp.post("/<int:lab_id>/promote")
def promote(lab_id):
    """Make a member of this lab a group admin of it. (Only a facility admin takes the role away again.)"""
    lab = _lab(lab_id)
    db = get_db()
    uid = core.to_int(request.form.get("user_id"), 0)
    row = db.execute("SELECT u.email, m.role FROM lab_members m JOIN users u ON u.id = m.user_id "
                     "WHERE m.user_id=? AND m.lab_id=?", (uid, lab_id)).fetchone()
    if row is None:
        abort(404)
    if row["role"] != "group_admin":
        db.execute("UPDATE lab_members SET role='group_admin' WHERE user_id=? AND lab_id=?", (uid, lab_id))
        core.audit(db, None, "lab role", f"{row['email']} is now a group admin of {lab['title']}")
        db.commit()
        flash(f"{row['email']} is now a group admin of {lab['title']}.", "success")
    return redirect(url_for(".index", lab=lab_id))


@bp.post("/<int:lab_id>/puck")
def assign_puck(lab_id):
    """Give one of the lab's pucks to a member (only they and the group admins may then fill it), or share it with
    the whole lab again (user empty). Boxes already in it stay where they are."""
    lab = _lab(lab_id)
    db = get_db()
    puck = db.execute("SELECT puck_id, user_id FROM pucks WHERE puck_id=? AND lab_id=?",
                      (core.puck_id(request.form.get("puck")), lab_id)).fetchone()
    if puck is None:
        abort(404)
    uid = core.to_int(request.form.get("user_id"), 0) or None
    if uid is not None and not db.execute("SELECT 1 FROM lab_members WHERE user_id=? AND lab_id=?", (uid, lab_id)).fetchone():
        abort(400, "That person isn't in the lab.")
    db.execute("UPDATE pucks SET user_id=? WHERE puck_id=?", (uid, puck["puck_id"]))
    who = db.execute("SELECT email FROM users WHERE id=?", (uid,)).fetchone()[0] if uid else None
    what = f"Puck {puck['puck_id']} is " + (f"assigned to {who}" if who else f"shared by {lab['title']}")
    core.audit(db, None, "puck assigned", what)
    db.commit()
    core.forget_pucks()
    flash(what + ".", "success")
    return redirect(url_for(".index", lab=lab_id))
