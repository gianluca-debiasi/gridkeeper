"""5. Grid Inventory — catalog, search, exports, import, bulk ops, inspector, history, trash."""
import os
import sqlite3

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, send_file, url_for

from .. import core
from .. import excel
from ..db import get_db, now

bp = Blueprint("inventory", __name__, url_prefix="/inventory")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _search_blob(gr, p, sessions):
    parts = [gr["grid_id"], gr.get("sample_name"), gr.get("status"), gr.get("ice_quality"), gr.get("notes"),
             gr.get("owner"), gr.get("author")]
    for k, v in p.items():
        if isinstance(v, dict):  # structured grid type
            parts += list(v.values())
            continue
        parts.append(v)
        if isinstance(v, float):
            parts.append(f"{v:g}")
    if core.mode_of(p) == "tomo":  # findable as "cryo-et" / "cells on grid", not only by the stored keys
        parts += [core.MODES["tomo"]["label"], core.TOMO_SAMPLES[core.tomo_sample_of(p)]]
    for sid, sp in sessions:
        parts.append(sid)
        parts += [v for v in sp.values()]
    return " ".join(str(x) for x in parts if x not in (None, "")).lower()


def _rows():
    sessions = core.all_sessions()
    out = []
    for gr in core.fetch_grids():
        p = core.load_json(gr.get("parameters"), {})
        ss = sessions.get(gr["grid_id"], [])
        gr["dataset_ids"] = ", ".join(sid for sid, _ in ss)
        gr["falcon"] = core.falcon_of(gr["grid_id"], p)
        box = core.to_int(gr.get("grid_box_id"), 0)
        gr["box_key"] = f"{gr['falcon']}-{box}" if box else gr["falcon"]
        pk = core.puck_of(gr["falcon"], box) if box else None
        gr["puck"] = pk[0] if pk else ""
        gr["mode"] = core.mode_of(p)
        home = core.parse_home(gr["grid_id"])
        gr["moved_from"] = f"{home[0]}-{home[1]} slot {home[2]}" if core.is_moved(gr["grid_id"], core.location_of(gr, p)) else ""
        gr["search"] = _search_blob(gr, p, ss)
        out.append(gr)
    return out


@bp.get("/")
def index():
    rows = _rows()
    n_trash = len(core.fetch_grids(deleted=True))
    return render_template("inventory.html", rows=rows, statuses=core.STATUSES, n_trash=n_trash,
                           authors=sorted({r["author"] for r in rows}))


@bp.get("/inspect/<grid_id>")
def inspect(grid_id):
    gr = core.fetch_grid(grid_id)
    if gr is None:
        return '<div class="alert error">Grid ID not found.</div>', 404
    p = core.load_json(gr.get("parameters"), {})
    sessions = core.grid_sessions(grid_id)
    falcon = core.falcon_of(grid_id, p)
    box = gr["grid_box_id"] if gr.get("grid_box_id") not in (None, 0, "") else p.get("grid_box_id", "N/A")
    slot = gr["slot_number"] if gr.get("slot_number") not in (None, 0, "") else p.get("slot_number", "N/A")
    loc, home = core.location_of(gr, p), core.parse_home(grid_id)
    stored = core.puck_of(*loc[:2]) if loc else None  # (puck, position) when its box is in a puck
    return render_template("inventory_inspect.html", g_=gr, p=p, box=box, slot=slot, falcon=falcon,
                           moved=core.is_moved(grid_id, loc), home=home, loc=loc, falcons=core.known_falcons(),
                           can_edit=core.can_edit(gr), stored=stored,
                           puck_contents=core.puck_contents(stored[0]) if stored else {},
                           sessions=sessions, occupancy=core.box_occupancy(falcon), history=core.history(grid_id, 8),
                           n_history=get_db().execute("SELECT COUNT(*) FROM audit_log WHERE grid_id=?", (grid_id,)).fetchone()[0])


@bp.get("/boxes")
def boxes():
    """Puck inventory: the racks, one at a time; each puck in it can be brought up, and each box in a puck opened."""
    racks = core.racks()
    for r in racks:
        r["stack"] = [{"level": n, "puck": r["pucks"].get(n),
                       "contents": core.puck_contents(r["pucks"][n]) if n in r["pucks"] else None}
                      for n in range(1, r["levels"] + 1)]
    unracked = [pk for pk in core.known_pucks() if not core.puck_rack(pk)]
    if unracked:  # pucks in no rack get a shelf of their own, after the racks
        racks.append({"id": None, "color": "#7f8c8d", "levels": len(unracked), "pucks": dict(enumerate(unracked, 1)),
                      "stack": [{"level": n, "puck": pk, "contents": core.puck_contents(pk)}
                                for n, pk in enumerate(unracked, 1)]})
    # boxes not in any puck, loose in their falcon tubes: by falcon, each with its slots for the drawing
    loose = {}
    for gr in core.fetch_grids():
        loc = core.location_of(gr)
        if loc and not core.puck_of(*loc[:2]):
            loose.setdefault(loc[0], {}).setdefault(loc[1], {})[loc[2]] = core.slot_entry(gr, loc)
    falcons = []
    for f in sorted(loose):
        bxs = []
        for b in sorted(loose[f]):
            slots = loose[f][b]
            bxs.append({"box": b, "slots": slots, "free": 4 - len(slots),
                        "retired": all(x["status"] == "Discarded" for x in slots.values())})
        falcons.append({"falcon": f, "boxes": bxs})
    return render_template("boxes.html", racks=racks, falcons=falcons)


@bp.post("/retired-box")
def retired_box():
    """What to do with a box whose grids are all discarded: keep it as it is, take it out of its puck (back into
    its falcon tube), or empty it (its grids leave it, so the box and its puck position are free again)."""
    db = get_db()
    falcon, box = request.form.get("falcon", "").upper().strip(), core.to_int(request.form.get("box"), 0)
    action = request.form.get("action")
    key = f"{falcon}-{box}"
    grids = [gr for gr in core.fetch_grids("g.grid_box_id = ?", (box,), scope="all")
             if (core.location_of(gr) or ())[:2] == (falcon, box)]
    if action == "keep" or not grids:
        return jsonify(ok=True, message="")
    if any(gr["status"] != "Discarded" for gr in grids):
        return jsonify(ok=False, message=f"Box {key} holds grids that aren't discarded."), 409
    if not core.can_move_box(falcon, box):
        return jsonify(ok=False, message=f"You can't change box {key}: it holds grids you can't edit."), 409
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    try:
        if action == "unpuck":
            msg = core.store_box(db, falcon, box, None).replace("**", "")
        elif action == "empty":
            for gr in grids:
                old = core.set_location(db, gr, None)
                core.audit(db, gr["grid_id"], "taken out of box",
                           f"{core.fmt_loc(old)} (box {key} emptied: all its grids were discarded)")
            core.prune_pucks(db)
            msg = f"Emptied box {key}: its {len(grids)} discarded grid{'s' if len(grids) != 1 else ''} left it."
        else:
            raise ValueError("Unknown action.")
        db.commit()
    except (ValueError, PermissionError) as e:
        db.rollback()
        return jsonify(ok=False, message=str(e)), 409
    return jsonify(ok=True, message=msg)


def _back_to():
    return url_for("home") if request.form.get("back") == "home" else url_for(".boxes")


@bp.post("/empty-boxes")
def empty_boxes():
    """What to do with boxes in pucks that hold no grids any more, for several at once: bin them (each leaves its
    puck position, which is free again; its grids in the Trash, if restored, come back without a box) or keep
    them, empty, where they are."""
    db = get_db()
    action = request.form.get("action")
    if action not in ("bin", "keep"):
        abort(400)
    picked = []
    for raw in request.form.getlist("box"):
        falcon, _, box = raw.partition("/")
        falcon, box = falcon.upper().strip(), core.to_int(box, 0)
        if (falcon, box) in core.puck_map() and (falcon, box) not in picked:
            picked.append((falcon, box))
    if not picked:
        flash("Tick the boxes first.", "error")
        return redirect(_back_to())
    for falcon, box in picked:
        key = f"{falcon}-{box}"
        if core.box_occupancy(falcon).get(box):
            flash(f"Box {key} holds grids again: nothing was changed.", "error")
            return redirect(_back_to())
        if not core.can_move_box(falcon, box):
            flash(f"You can't change box {key}: ask its owner or an admin.", "error")
            return redirect(_back_to())
    keys = ", ".join(f"{f}-{b}" for f, b in picked)
    n = len(picked)
    if action == "keep":
        for falcon, box in picked:
            puck, pos = core.puck_of(falcon, box)
            db.execute("UPDATE puck_slots SET kept_empty=1 WHERE falcon_id=? AND box=?", (falcon, box))
            core.audit(db, None, "box kept empty", f"Box {falcon}-{box} stays empty in puck {puck} pos {pos}")
        msg = f"Kept {n} empty box{'es' if n != 1 else ''} in {'their' if n != 1 else 'its'} puck position{'s' if n != 1 else ''}: {keys}."
    else:
        for falcon, box in picked:
            puck, pos = core.puck_of(falcon, box)
            for gr in core._box_grids(falcon, box, trashed=True):
                old = core.set_location(db, gr, None)
                core.audit(db, gr["grid_id"], "taken out of box", f"{core.fmt_loc(old)} (the empty box was binned)")
            db.execute("DELETE FROM puck_slots WHERE falcon_id=? AND box=?", (falcon, box))
            core.audit(db, None, "box binned", f"Empty box {falcon}-{box} from puck {puck} pos {pos}")
        msg = f"Binned {n} empty box{'es' if n != 1 else ''}: {keys}. Their puck positions are free."
    db.commit()
    core.forget_pucks()
    flash(msg, "success")
    return redirect(_back_to())


@bp.get("/box-card/<falcon>/<int:box>")
def box_card(falcon, box):
    """One box for the Storage page's details panel: its drawing, where it is stored and its grids."""
    falcon = falcon.upper().strip()
    slots = core.box_occupancy(falcon).get(box)
    stored = core.puck_of(falcon, box)
    if not slots and not stored:
        return '<p class="caption">This box holds no grids.</p>', 404
    slots = slots or {}
    kept = all(e["key"] != f"{falcon}-{box}" for e in core.empty_boxes())
    return render_template("_box_card.html", falcon=falcon, box=box, slots=slots, stored=stored, kept=kept,
                           can_change=core.can_move_box(falcon, box),
                           rack=core.puck_rack(stored[0]) if stored else None,
                           inspect_url=url_for(".index") + "?inspect=")


@bp.get("/box/<falcon>/<int:box>")
def box_preview(falcon, box):
    """Destination box for the Move panel: every slot is pickable."""
    falcon = falcon.upper().strip()
    moving = request.args.get("grid", "")
    cur = core.location_of(core.fetch_grid(moving) or {"grid_id": moving})
    return render_template("_move_box.html", falcon=falcon, box=box, moving=moving,
                           slots=core.box_occupancy(falcon).get(box, {}),
                           current=cur[2] if cur and cur[:2] == (falcon, box) else None)


@bp.post("/store-box")
def store_box():
    """Put a grid box into a puck position, or back into its falcon tube (empty puck field)."""
    db = get_db()
    falcon, box = request.form.get("falcon", "").upper().strip(), core.to_int(request.form.get("box"), 0)
    puck = request.form.get("puck", "").strip()
    target = (puck, core.to_int(request.form.get("position"), 0)) if puck else None
    db.commit()
    db.execute("BEGIN IMMEDIATE")  # nobody else can take the position between the check and the move
    try:
        msg = core.store_box(db, falcon, box, target, swap=request.form.get("swap") == "1")
        db.commit()
        ok = True
    except (ValueError, PermissionError) as e:
        db.rollback()
        msg, ok = str(e), False
    except sqlite3.IntegrityError:  # the database's own guard against double booking
        db.rollback()
        msg, ok = "That puck position was just taken. Pick another one.", False
    if request.headers.get("X-Requested-With") == "fetch":
        if ok and not request.form.get("quiet"):  # the Puck Inventory page shows the message itself
            flash(msg, "success")
        return jsonify(ok=ok, message=msg.replace("**", "")), (200 if ok else 409)
    flash(msg, "success" if ok else "error")
    return redirect(core.safe_back(url_for(".index")))


@bp.post("/move/<grid_id>")
def move(grid_id):
    db = get_db()
    grid = core.require_grid(grid_id)
    core.require_edit(grid)
    target = (request.form.get("falcon", "").upper().strip(), core.to_int(request.form.get("box"), 0),
              core.to_int(request.form.get("slot"), 0))
    db.commit()
    db.execute("BEGIN IMMEDIATE")  # nobody else can grab the slot between the check and the move
    try:
        occupant = "trash" if request.form.get("occupant") == "trash" else "swap"
        msg = core.move_grid(db, core.require_grid(grid_id), target, occupant)
        db.commit()
        ok = True
    except (ValueError, PermissionError) as e:
        db.rollback()
        msg, ok = str(e), False
    if request.headers.get("X-Requested-With") == "fetch":  # the Move panel reloads on success, shows errors inline
        if ok:
            flash(msg, "success")
        return jsonify(ok=ok, message=msg.replace("**", "")), (200 if ok else 409)
    flash(msg, "success" if ok else "error")
    return redirect(url_for(".index"))


@bp.get("/history/<grid_id>")
def history(grid_id):
    gr = core.fetch_grid(grid_id) or core.fetch_grid(grid_id, deleted=True)
    if gr is None and not core.is_admin():
        if core.fetch_grid(grid_id, scope="all") or core.fetch_grid(grid_id, deleted=True, scope="all"):
            abort(404)  # another lab's grid
        # deleted for good: its history may name its sample, so only for people who share a lab with whoever wrote it
        db = get_db()
        mine = db.execute(
            "SELECT 1 FROM audit_log a JOIN users u ON lower(u.email) = lower(a.user_email) "
            "JOIN lab_members m ON m.user_id = u.id WHERE a.grid_id = ? AND m.lab_id IN "
            "(SELECT lab_id FROM lab_members WHERE user_id = ?) LIMIT 1", (grid_id, g.user["id"])).fetchone()
        if not mine:
            abort(404)
    return render_template("history.html", grid_id=grid_id, grid=gr, history=core.history(grid_id),
                           back_url=core.safe_back(url_for(".index")))


def _ids():
    return [i for i in request.form.getlist("ids") if i]


@bp.post("/export")
def export():
    ids = set(_ids())
    grids = [x for x in core.fetch_grids() if x["grid_id"] in ids]
    sessions = core.all_sessions()
    stem = "CryoGrid_Selected_Inventory" if request.form.get("kind") == "selected" else "CryoGrid_Filtered_Inventory"
    if request.form.get("format") == "csv":
        return send_file(excel.export_csv(grids, sessions), mimetype="text/csv", as_attachment=True,
                         download_name=stem + ".csv")
    return send_file(excel.export_xlsx(grids, sessions), mimetype=XLSX, as_attachment=True,
                     download_name=stem + ".xlsx")


@bp.get("/template")
def template():
    return send_file(excel.import_template(), mimetype=XLSX, as_attachment=True,
                     download_name="grid_bulk_import_template.xlsx")


@bp.post("/import")
def bulk_import():
    f = request.files.get("file")
    if not f or not f.filename:
        flash("Choose a filled template (.xlsx or .csv) first.", "error")
        return redirect(url_for(".index"))
    ok, msg = excel.process_import(f.stream, f.filename, get_db(), request.form.get("mode", "skip"),
                                   g.user["role"] == "admin")
    flash(msg, "success" if ok else "error")
    return redirect(url_for(".index"))


def _unauthorized(grids):
    return [x["grid_id"] for x in grids if not core.can_edit(x)]


@bp.post("/bulk")
def bulk():
    db = get_db()
    ids = set(_ids())
    grids = [x for x in core.fetch_grids() if x["grid_id"] in ids]
    if not grids:
        return redirect(url_for(".index"))
    bad = _unauthorized(grids)
    action = request.form.get("action")
    if action == "wipe":
        if bad:
            flash(f"❌ Batch Wipe Aborted: You do not have permission to delete entries: {', '.join(bad)}.", "error")
        else:
            for x in grids:
                db.execute("UPDATE grids SET deleted_at=?, deleted_by=? WHERE grid_id=?", (now(), g.user["email"], x["grid_id"]))
                core.audit(db, x["grid_id"], "moved to trash")
            db.commit()
            flash(f"Moved {len(grids)} grid(s) to the Trash. You can restore them from there.", "success")
    else:
        status = request.form.get("status")
        if status not in core.STATUSES:
            flash("Unknown status.", "error")
        elif bad:
            flash(f"❌ Batch Update Aborted: You do not own all selected entries ({', '.join(bad)}).", "error")
        else:
            discarded = []
            for x in grids:
                if x.get("status") != status:
                    db.execute("UPDATE grids SET status=? WHERE grid_id=?", (status, x["grid_id"]))
                    core.audit(db, x["grid_id"], "status changed", f"{x.get('status')} → {status}")
                    if status == "Discarded" and core.location_of(x):
                        discarded.append(core.location_of(x)[:2])
            db.commit()
            core.ask_about_retired_boxes(discarded)
            flash("Modified batch successfully!", "success")
    return redirect(url_for(".index", clear=1))


# ------------------------------------------------------------------ trash
@bp.get("/trash")
def trash():
    rows = core.fetch_grids(deleted=True)
    for r in rows:
        r["can_edit"] = core.can_edit(r)
    return render_template("trash.html", rows=rows)


@bp.post("/trash/<grid_id>/<action>")
def trash_action(grid_id, action):
    db = get_db()
    gr = core.fetch_grid(grid_id, deleted=True)
    if gr is None:
        abort(404)
    core.require_edit(gr)
    if action == "restore":
        db.execute("UPDATE grids SET deleted_at=NULL, deleted_by=NULL WHERE grid_id=?", (grid_id,))
        # While it was in the Trash its slot counted as free; if another grid has taken it since,
        # bring this one back without a box rather than putting two grids in one slot.
        loc = core.location_of(gr)
        other = core.occupant(*loc, exclude=grid_id) if loc else None
        if other:
            db.execute("UPDATE grids SET grid_box_id=NULL, slot_number=NULL WHERE grid_id=?", (grid_id,))
            where = f"{loc[0]}-{loc[1]} slot {loc[2]}"
            core.audit(db, grid_id, "restored from trash", f"not in a box: {where} is now used by {other['grid_id']}")
            flash(f"Grid '{grid_id}' restored, but not into a box: {where} now holds **{other['grid_id']}**. "
                  "Use Move to give it a slot.", "warning")
        else:
            if loc:
                core.box_filled(db, loc[0], loc[1])
            core.audit(db, grid_id, "restored from trash")
            flash(f"Grid '{grid_id}' restored.", "success")
    elif action == "purge":
        for p in core.grid_image_paths(gr):
            core.delete_image(p)
        db.execute("DELETE FROM daq_sessions WHERE grid_id=?", (grid_id,))
        db.execute("DELETE FROM grids WHERE grid_id=?", (grid_id,))
        core.audit(db, grid_id, "permanently deleted", f"{gr.get('sample_name')} (owner {gr.get('owner')})")
        core.prune_pucks(db)
        flash(f"Grid '{grid_id}' permanently deleted.", "success")
    else:
        abort(400)
    db.commit()
    return redirect(url_for(".trash"))
