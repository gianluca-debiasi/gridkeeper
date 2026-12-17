"""2. Screening — ice quality, notes, atlas and the square/hole/exposure image tree."""
import json
import re

from flask import Blueprint, Response, abort, flash, jsonify, redirect, render_template, request, url_for

from .. import core, handoff
from ..db import get_db
from .common import box_nav, pick_grid

bp = Blueprint("screening", __name__, url_prefix="/screening")


def load_tree(grid):
    tree = core.load_json(grid.get("screening_images"), {})
    tree.setdefault("squares", [])
    # One outline for every grid square on this grid's atlas: they all share the mesh's size and orientation.
    # size = side length as a fraction of the atlas width; angle = clockwise rotation in degrees.
    tree["atlas_marker"] = {**ATLAS_MARKER, **(tree.get("atlas_marker") or {})}
    for sq in tree["squares"]:
        sq.setdefault("holes", [])
        for hole in sq["holes"]:
            if "exposures" not in hole:
                hole["exposures"] = [{"exposure_id": "Exp 1", "exposure_path": hole.pop("exposure_path", None)}]
    return tree


ATLAS_MARKER = {"size": 0.03, "angle": 0}


def square_preview(sq):
    """What the atlas hover card shows for a grid square: its image (or, without one, its first hole's eucentric
    height image), its first acquisition image, and how many more images it holds."""
    has = lambda path: bool(path) and core.image_exists(path)
    total, hole_img, first = 0, None, None
    for hole in sq.get("holes", []):
        if has(hole.get("hole_path")):
            total += 1
            hole_img = hole_img or hole
        for exp in hole.get("exposures", []):
            if has(exp.get("exposure_path")):
                total += 1
                first = first or (hole, exp)
    if has(sq.get("square_path")):
        pic, pic_label = sq["square_path"], "Grid square"
        total += 1
    elif hole_img:
        pic, pic_label = hole_img["hole_path"], f"Hole {hole_img['hole_id']}"
    else:
        pic, pic_label = None, ""
    shown = (1 if pic else 0) + (1 if first else 0)
    return {"square": pic, "sq_label": pic_label, "exposure": first[1]["exposure_path"] if first else None,
            "exp_label": f"Hole {first[0]['hole_id']} · {first[1]['exposure_id']}" if first else "",
            "more": total - shown}


def _bump_status(db, grid_id):
    db.execute("UPDATE grids SET status='Screened' WHERE grid_id=? AND (status IS NULL OR status IN ('Planned', 'New'))", (grid_id,))


def _next_num(labels, pattern):
    nums = [int(m.group(1)) for s in labels if (m := re.search(pattern, str(s)))]
    return max(nums, default=0) + 1


def _new_square(squares):
    n = _next_num([q["square_id"] for q in squares], r"Grid Square (\d+)$")
    sq = {"square_id": f"Grid Square {n}", "square_path": None, "holes": []}
    squares.append(sq)
    return sq


def _new_hole(sq):
    n = _next_num([x["hole_id"] for x in sq["holes"]], r"^H(\d+)$")
    hole = {"hole_id": f"H{n}", "hole_path": None, "exposures": [{"exposure_id": "Exp 1", "exposure_path": None}]}
    sq["holes"].append(hole)
    return hole


def _new_exposure(hole):
    n = _next_num([x["exposure_id"] for x in hole["exposures"]], r"^Exp (\d+)$")
    exp = {"exposure_id": f"Exp {n}", "exposure_path": None}
    hole["exposures"].append(exp)
    return exp


def _sq_tag(sq):
    return sq["square_id"].replace(" ", "_")


def _exp_base(grid_id, sq, hole, exp):
    num = re.search(r"(\d+)$", exp["exposure_id"])
    return f"{grid_id}_{_sq_tag(sq)}_{hole['hole_id']}_exposure_{num.group(1) if num else 1}"


def _atlas_pos(form):
    """{"x", "y"}: a spot on the atlas as fractions of its width and height (0..1)."""
    try:
        x, y = float(form.get("x", "")), float(form.get("y", ""))
    except ValueError:
        abort(400, "Bad atlas position.")
    if not (0 <= x <= 1 and 0 <= y <= 1):
        abort(400, "The position must be on the atlas.")
    return {"x": round(x, 4), "y": round(y, 4)}


def _store(grid_id, target, key, upload, base, saved=None):
    new_path = core.save_image(upload, grid_id, base)
    if saved is not None:
        saved.append(new_path)
    if target.get(key) and core.image_name(target[key]) != core.image_name(new_path):
        core.delete_image(target[key])
    target[key] = new_path


def _tree_images(tree):
    """Every image file name the screening tree refers to."""
    out = set()
    for sq in tree["squares"]:
        out.add(sq.get("square_path"))
        for hole in sq.get("holes", []):
            out.add(hole.get("hole_path"))
            out.update(x.get("exposure_path") for x in hole.get("exposures", []))
    return {core.image_name(p) for p in out if p}


def _pick(items, key, ident, idx):
    """Position of the item the page meant. Pages send the item's name (square/hole/exposure id) besides its
    position; the name wins, so a page that's out of date (something before it was removed meanwhile) can't hit
    a different item. Returns -1 for "none given" and None for "no longer there"."""
    if ident:
        return next((n for n, x in enumerate(items) if x.get(key) == ident), None)
    if idx < 0:
        return -1
    return idx if idx < len(items) else None


@bp.get("/")
def index():
    grids, users, sel_user, pucks, sel_puck, filtered, grid = pick_grid()
    ctx = dict(grids=grids, users=users, sel_user=sel_user, pucks=pucks, sel_puck=sel_puck, filtered=filtered, grid=grid, nav=box_nav(filtered, grid, grids))
    if grid:
        tree = load_tree(grid)
        p = core.load_json(grid.get("parameters"), {})
        ctx.update(tomo_fields=core.tomo_screen_fields(p), ts=p.get("tomo_screen") or {}, tomo=core.mode_of(p) == "tomo")
        ctx.update(tree=tree, previews=[square_preview(sq) for sq in tree["squares"]], can_edit=core.can_edit(grid), ice_opts=core.ICE_OPTS,
                   open_sq=core.to_int(request.args.get("sq"), -1),
                   ice=grid.get("ice_quality") if grid.get("ice_quality") in core.ICE_OPTS else None)  # unscreened: none
    return render_template("screening.html", **ctx)


@bp.get("/<grid_id>/handoff")
def handoff_form(grid_id):
    """Hand the grid to someone else to collect on: settings, ice, grid squares and images, as a PDF."""
    grid = core.require_grid(grid_id)
    tree = load_tree(grid)
    return render_template("handoff.html", grid=grid, tree=tree, req=handoff.defaults(grid, tree),
                           images=handoff.tree_images(tree), keys=handoff.setting_keys(grid), SETTINGS=handoff.SETTINGS,
                           setting_label=lambda k: handoff.label(k, grid), ice_opts=handoff.ICE,
                           choices=handoff.CHOICES)


@bp.get("/<grid_id>/handoff/dataset")
def handoff_dataset(grid_id):
    """The settings of another dataset, to fill the hand-off form with."""
    grid = core.require_grid(grid_id)
    found = handoff.dataset_settings(request.args.get("id", ""), grid)
    if not found:
        return jsonify(ok=False, error=f"No dataset {request.args.get('id', '').strip()} that you can see."), 404
    settings, source = found
    return jsonify(ok=True, settings=settings, grid=source)


@bp.post("/<grid_id>/handoff")
def handoff_pdf(grid_id):
    """The request as a PDF download, noted in the grid's history (for those who may edit the grid)."""
    grid = core.require_grid(grid_id)
    tree = load_tree(grid)
    req = handoff.parse(request.form, grid, tree)
    pdf = handoff.build_pdf(grid, tree, req)
    if core.can_edit(grid):
        db = get_db()
        core.audit(db, grid_id, "collection request", handoff.summary(req))
        db.commit()
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{grid_id}_collection_request") + ".pdf"
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@bp.post("/<grid_id>/meta")
def save_meta(grid_id):
    db = get_db()
    grid = core.require_grid(grid_id)
    core.require_edit(grid)
    ice = request.form.get("ice_quality")
    if ice not in core.ICE_OPTS:
        ice = grid.get("ice_quality")
    notes = request.form.get("notes", grid.get("notes"))
    changes = core.diff({"ice": grid.get("ice_quality"), "notes": grid.get("notes") or ""},
                        {"ice": ice, "notes": notes or ""}, {"ice": "Ice quality", "notes": "Screening notes"})
    db.execute("UPDATE grids SET ice_quality=?, notes=? WHERE grid_id=?", (ice, notes, grid_id))
    # cryo-ET screening (cell coverage, fiducials, fluorescence, FIB milling): in the grid's parameters
    p = core.load_json(grid.get("parameters"), {})
    fields = [f for f in core.tomo_screen_fields(p) if f[0] in request.form]
    if fields:
        old_ts = p.get("tomo_screen") or {}
        ts = dict(old_ts)
        for key, label, kind, opts, _, _ in fields:
            raw = request.form.get(key, "").strip()
            if kind == "choice":
                val = raw if raw in opts else old_ts.get(key, "")
            elif kind == "int":
                val = core.to_int(raw, None) if raw else None
            elif kind == "float":
                val = core.to_float(raw, None) if raw else None
            else:
                val = " ".join(raw.split())
            if val in (None, ""):
                ts.pop(key, None)
            else:
                ts[key] = val
        if ts != old_ts:
            p["tomo_screen"] = ts
            db.execute("UPDATE grids SET parameters=? WHERE grid_id=?", (json.dumps(p), grid_id))
            changes += core.diff(old_ts, ts, {f[0]: f[1] for f in core.TOMO_SCREEN})
    _bump_status(db, grid_id)
    if changes:
        core.audit(db, grid_id, "screening edited", changes)
    db.commit()
    return jsonify(ok=True)


@bp.post("/<grid_id>/atlas")
def atlas(grid_id):
    db = get_db()
    grid = core.require_grid(grid_id)
    core.require_edit(grid)
    if request.form.get("action") == "delete":
        core.delete_image(grid.get("atlas_path"))
        db.execute("UPDATE grids SET atlas_path=NULL WHERE grid_id=?", (grid_id,))
        core.audit(db, grid_id, "image deleted", "Screening atlas")
    else:
        f = request.files.get("file")
        if not f or not f.filename:
            abort(400, "No file selected.")
        new_path = core.save_image(f, grid_id, f"{grid_id}_screening_atlas")
        old = grid.get("atlas_path")
        if old and core.image_name(old) != core.image_name(new_path):
            core.delete_image(old)
        db.execute("UPDATE grids SET atlas_path=? WHERE grid_id=?", (new_path, grid_id))
        core.audit(db, grid_id, "image uploaded", f"Screening atlas ({f.filename})")
    db.commit()
    return redirect(url_for(".index", grid=grid_id))


@bp.post("/<grid_id>/tree")
def tree_action(grid_id):
    """Every square/hole/exposure mutation goes through here; the tree is re-read from the DB."""
    db = get_db()
    core.require_edit(core.require_grid(grid_id))
    f = request.form
    action = f.get("action", "")
    uploads = [u for u in request.files.getlist("file") if u and u.filename]
    for u in uploads:
        if not core.safe_ext(u.filename):
            abort(400, f"'{u.filename}' is not a {core.FORMATS} image.")
    # One change at a time: the tree is a single JSON value, so two requests reading it at once would each
    # write back their own copy and one change would be lost. The write lock queues them; re-read inside it.
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    grid = core.require_grid(grid_id)
    tree = load_tree(grid)
    squares = tree["squares"]
    s = _pick(squares, "square_id", f.get("sq"), core.to_int(f.get("s"), -1))
    sq = squares[s] if s is not None and s >= 0 else None
    h = _pick(sq["holes"], "hole_id", f.get("hole"), core.to_int(f.get("h"), -1)) if sq is not None else -1
    hole = sq["holes"][h] if h is not None and h >= 0 else None
    e = _pick(hole["exposures"], "exposure_id", f.get("exp"), core.to_int(f.get("e"), -1)) if hole is not None else -1
    exp = hole["exposures"][e] if e is not None and e >= 0 else None
    if None in (s, h, e):  # the page is out of date: change nothing
        db.rollback()
        msg = "This grid's screening images were changed elsewhere, so nothing was changed. The page shows the current state now."
        if request.headers.get("X-Requested-With"):
            return jsonify(ok=False, error=msg), 409
        flash(msg, "warning")
        return redirect(url_for(".index", grid=grid_id))
    before = _tree_images(tree)
    saved = []  # images written by this request (removed again if a later file in a batch fails)
    try:
        return _apply(db, grid_id, grid, tree, f, action, uploads, s, sq, h, hole, e, exp, before, saved)
    except Exception:
        db.rollback()
        if action.startswith("bulk_"):
            for p in saved:
                core.delete_image(p)
        raise


def _apply(db, grid_id, grid, tree, f, action, uploads, s, sq, h, hole, e, exp, before, saved):
    squares = tree["squares"]
    log, result = None, {}
    if action == "add_square":
        log = f"added {_new_square(squares)['square_id']}"
    elif action == "remove_square" and sq is not None:
        squares.pop(s)
        log = f"removed {sq['square_id']}"
    elif action == "add_hole" and sq is not None:
        log = f"added {sq['square_id']} hole {_new_hole(sq)['hole_id']}"
    elif action == "remove_hole" and hole is not None:
        sq["holes"].pop(h)
        log = f"removed {sq['square_id']} hole {hole['hole_id']}"
    elif action == "add_exposure" and hole is not None:
        _new_exposure(hole)
    elif action == "remove_exposure" and exp is not None and len(hole["exposures"]) > 1:
        hole["exposures"].pop(e)
    elif action == "bulk_squares" and uploads:
        for u in uploads:
            new = _new_square(squares)
            _store(grid_id, new, "square_path", u, f"{grid_id}_{_sq_tag(new)}", saved)
        log = f"added {len(uploads)} grid squares from images"
    elif action == "bulk_holes" and sq is not None and uploads:
        for u in uploads:
            new = _new_hole(sq)
            _store(grid_id, new, "hole_path", u, f"{grid_id}_{_sq_tag(sq)}_{new['hole_id']}_eucentric", saved)
        log = f"added {len(uploads)} holes to {sq['square_id']} from images"
    elif action == "bulk_exposures" and hole is not None and uploads:
        empty = [x for x in hole["exposures"] if not x.get("exposure_path")]
        for u in uploads:
            target = empty.pop(0) if empty else _new_exposure(hole)
            _store(grid_id, target, "exposure_path", u, _exp_base(grid_id, sq, hole, target), saved)
        log = f"added {len(uploads)} exposures to {sq['square_id']} hole {hole['hole_id']}"
    elif action == "add_square_at":
        new = _new_square(squares)
        new["atlas_pos"] = _atlas_pos(f)
        result = {"s": len(squares) - 1, "square_id": new["square_id"]}
        log = f"added {new['square_id']} on the atlas"
    elif action == "set_pos" and sq is not None:
        pos = _atlas_pos(f)
        moved = bool(sq.get("atlas_pos"))
        sq["atlas_pos"] = pos
        log = f"{'moved' if moved else 'marked'} {sq['square_id']} on the atlas"
    elif action == "set_shape":
        try:
            size, angle = float(f.get("size", "")), float(f.get("angle", ""))
        except ValueError:
            abort(400, "Bad outline size or angle.")
        if not (0.005 <= size <= 0.5) or not (-180 <= angle <= 180):
            abort(400, "Outline size or angle out of range.")
        tree["atlas_marker"] = {"size": round(size, 4), "angle": round(angle, 1)}
    elif action == "clear_pos" and sq is not None:
        if sq.pop("atlas_pos", None):
            log = f"removed {sq['square_id']} from the atlas"
    elif action in ("upload", "delete_image"):
        if exp is not None:
            target, key, base = exp, "exposure_path", _exp_base(grid_id, sq, hole, exp)
            what = f"{sq['square_id']} hole {hole['hole_id']} {exp['exposure_id']}"
        elif hole is not None:
            target, key, base = hole, "hole_path", f"{grid_id}_{_sq_tag(sq)}_{hole['hole_id']}_eucentric"
            what = f"{sq['square_id']} hole {hole['hole_id']} eucentric image"
        elif sq is not None:
            target, key, base = sq, "square_path", f"{grid_id}_{_sq_tag(sq)}"
            what = f"{sq['square_id']} image"
        else:
            abort(400)
        if action == "delete_image":
            core.delete_image(target.get(key))
            target[key] = None
            if exp is not None:  # an exposure is just its image: deleting the image removes the exposure
                hole["exposures"].pop(e)
            log = f"deleted {what}"
        else:
            if not uploads:
                abort(400, "No file selected.")
            _store(grid_id, target, key, uploads[0], base)
            log = f"uploaded {what} ({uploads[0].filename})"
    else:
        abort(400)

    db.execute("UPDATE grids SET screening_images=? WHERE grid_id=?", (json.dumps(tree), grid_id))
    _bump_status(db, grid_id)
    if log:
        core.audit(db, grid_id, "screening images", log)
    db.commit()
    # Images of a removed grid square/hole/acquisition: nothing refers to them any more, and a later item with
    # the same name would silently overwrite them, so remove them with it.
    for name in before - _tree_images(tree):
        core.delete_image(name)
    if request.headers.get("X-Requested-With"):
        return jsonify(ok=True, **result)
    # Changes made inside a grid square's pop-up reopen that pop-up after the reload.
    keep = sq is not None and action != "remove_square"
    return redirect(url_for(".index", grid=grid_id, sq=s if keep else None))
