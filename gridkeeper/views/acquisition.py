"""3. Acquisition/Processing — DAQ sessions (stored in the daq_sessions table)."""
import json
import os

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, session, url_for

from .. import core
from ..db import get_db
from .common import box_nav, pick_grid

bp = Blueprint("acquisition", __name__, url_prefix="/acquisition")


def map_base(grid_id, sid):
    return f"{grid_id}_session_{sid}_map"


def _map_names(grid_id, sid):
    """Where a session's map may be: in the grid's folder (.jpg; .png from older versions) or, from versions
    before grid folders, directly in the image folder."""
    folder = core.grid_folder(grid_id)
    return [f"{folder}/{map_base(grid_id, sid)}{ext}" for ext in (".jpg", ".png")] + \
           [map_base(grid_id, sid) + ext for ext in (".jpg", ".png")]


def map_path(grid_id, sid):
    """Stored map image, or where a new one would go."""
    for name in _map_names(grid_id, sid):
        if core.image_exists(name):
            return "uploaded_images/" + name
    return "uploaded_images/" + _map_names(grid_id, sid)[0]


def _delete_map(grid_id, sid):
    for name in _map_names(grid_id, sid):
        core.delete_image(name)


def _session_row(db, grid_id, sid):
    if core.dataset_id(sid) is None:
        abort(404)
    row = db.execute("SELECT params_json FROM daq_sessions WHERE session_id=? AND grid_id=?",
                     (int(sid), grid_id)).fetchone()
    if row is None:
        abort(404)
    return core.load_json(row[0], {})


@bp.get("/")
def index():
    grids, users, sel_user, pucks, sel_puck, filtered, grid = pick_grid()
    ctx = dict(grids=grids, users=users, sel_user=sel_user, pucks=pucks, sel_puck=sel_puck, filtered=filtered, grid=grid, nav=box_nav(filtered, grid, grids))
    if grid:
        sessions = core.grid_sessions(grid["grid_id"])
        ids = list(sessions)
        key = f"daq_session_{grid['grid_id']}"
        sid = request.args.get("session") or session.get(key)
        if sid not in ids:
            sid = ids[-1] if ids else None
        if sid:
            session[key] = sid
        cur = sessions.get(sid, {}) if sid else {}
        vals = {k: core.coerce(t, cur.get(k, d), d) for k, (t, d, _) in core.SESSION_FIELDS.items()}
        vals["file_type"] = vals["file_type"].upper()
        tomo = core.mode_of(core.load_json(grid.get("parameters"), {})) == "tomo"
        ctx.update(session_ids=ids, sid=sid, s=vals, can_edit=core.can_edit(grid), tomo=tomo,
                   tilt_schemes=core.TILT_SCHEMES,
                   micro_opts=core.MICRO_OPTS, ft_opts=core.FILE_TYPE_OPTS,
                   outcome_opts=core.TOMO_OUTCOMES if tomo else core.SPA_OUTCOMES,
                   map_path=map_path(grid["grid_id"], sid) if sid else None)
    return render_template("acquisition.html", **ctx)


@bp.post("/<grid_id>/new")
def new_session(grid_id):
    db = get_db()
    grid = core.require_grid(grid_id)
    core.require_edit(grid)
    tomo = core.mode_of(core.load_json(grid.get("parameters"), {})) == "tomo"
    sid = str(core.allocate_session(db, grid_id, dict(core.TOMO_DEFAULT_SESSION if tomo else core.DEFAULT_SESSION)))
    core.audit(db, grid_id, "session created", f"Dataset ID {sid}")
    db.commit()
    session[f"daq_session_{grid_id}"] = sid
    flash(f"Generated Session ID: **{sid}**!", "success")
    return redirect(url_for(".index", grid=grid_id, session=sid))


@bp.post("/<grid_id>/<sid>/delete")
def delete_session(grid_id, sid):
    db = get_db()
    grid = core.require_grid(grid_id)
    core.require_edit(grid)
    _session_row(db, grid_id, sid)
    db.execute("DELETE FROM daq_sessions WHERE session_id=? AND grid_id=?", (int(sid), grid_id))
    _delete_map(grid_id, sid)
    core.audit(db, grid_id, "session deleted", f"Dataset ID {sid}")
    db.commit()
    session.pop(f"daq_session_{grid_id}", None)
    flash(f"Session {sid} successfully deleted!", "success")
    return redirect(url_for(".index", grid=grid_id))


@bp.post("/<grid_id>/<sid>/renumber")
def renumber_session(grid_id, sid):
    """Change a session's Dataset ID (e.g. to match an ID already used on the microscope/storage).
    IDs stay unique across all grids; the session map image is renamed with it."""
    db = get_db()
    grid = core.require_grid(grid_id)
    core.require_edit(grid)
    _session_row(db, grid_id, sid)
    raw = request.form.get("new_id", "").strip()
    back = redirect(url_for(".index", grid=grid_id, session=sid))
    new = core.dataset_id(raw)
    if new is None:
        flash(f"The Dataset ID must be a whole number from 1 to {core.MAX_DATASET_ID:,} (e.g. 1042).", "error")
        return back
    if new == int(sid):
        return back
    db.commit()
    db.execute("BEGIN IMMEDIATE")  # no new session can grab the ID between the check and the change
    other = db.execute("SELECT grid_id FROM daq_sessions WHERE session_id=?", (new,)).fetchone()
    if other:
        db.rollback()
        where = "this grid" if other[0] == grid_id else f"grid {other[0]}"
        flash(f"Dataset ID **{new}** is already used by {where}. Choose another number.", "error")
        return back
    _, next_before = core.next_session_id(db)
    db.execute("UPDATE daq_sessions SET session_id=? WHERE session_id=? AND grid_id=?", (new, int(sid), grid_id))
    for old_name, new_name in zip(_map_names(grid_id, sid), _map_names(grid_id, new)):  # keep the map with the session
        new_name = new_name if "/" in new_name else core.grid_folder(grid_id) + "/" + new_name
        src, dst = core.image_file(old_name), core.image_file(new_name)
        if os.path.isfile(src) and not os.path.exists(dst):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.replace(src, dst)
            core.drop_derived(old_name)
    core.audit(db, grid_id, "session renumbered", f"Dataset ID {sid} → {new}")
    db.commit()
    session[f"daq_session_{grid_id}"] = str(new)
    msg = f"Dataset ID changed from {sid} to **{new}**."
    if new >= next_before:
        msg += f" New sessions will now continue from **{new + 1}**."
    flash(msg, "success")
    return redirect(url_for(".index", grid=grid_id, session=new))


@bp.post("/<grid_id>/<sid>/save")
def save(grid_id, sid):
    db = get_db()
    grid = core.require_grid(grid_id)
    core.require_edit(grid)
    old = _session_row(db, grid_id, sid)
    cur = dict(old)
    for k, (t, d, _) in core.SESSION_FIELDS.items():
        if k in request.form:
            cur[k] = core.coerce(t, request.form[k], d)
    if cur.get("tilt_scheme", "") not in core.TILT_SCHEMES:
        cur["tilt_scheme"] = old.get("tilt_scheme", "")
    if cur.get("outcome") not in core.OUTCOME_OPTS:
        cur["outcome"] = old.get("outcome", "")
    db.execute("UPDATE daq_sessions SET params_json=? WHERE session_id=?", (json.dumps(cur), int(sid)))
    # Recording a session marks the grid Collected, but never revives a grid on its way out (or already discarded).
    status = grid.get("status") or "New"
    if status in ("Planned", "New", "Screened"):
        db.execute("UPDATE grids SET status='Collected' WHERE grid_id=?", (grid_id,))
        core.audit(db, grid_id, "status changed", f"{status} → Collected")
    changes = core.diff(old, cur, {k: lbl for k, (_, _, lbl) in core.SESSION_FIELDS.items()})
    if changes:
        core.audit(db, grid_id, f"session {sid} edited", changes)
    db.commit()
    return jsonify(ok=True)


@bp.post("/<grid_id>/<sid>/map")
def session_map(grid_id, sid):
    db = get_db()
    grid = core.require_grid(grid_id)
    core.require_edit(grid)
    _session_row(db, grid_id, sid)
    if request.form.get("action") == "delete":
        _delete_map(grid_id, sid)
        core.audit(db, grid_id, "image deleted", f"Session {sid} grid square map")
    else:
        f = request.files.get("file")
        if not f or not f.filename:
            abort(400, "No file selected.")
        _delete_map(grid_id, sid)  # drop an older .png map before saving the .jpg
        core.save_image(f, grid_id, map_base(grid_id, sid))
        core.audit(db, grid_id, "image uploaded", f"Session {sid} grid square map ({f.filename})")
    db.commit()
    return redirect(url_for(".index", grid=grid_id, session=sid))
