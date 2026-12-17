"""1. Vitrification — create grids (plunge freezing, blotless or jet vitrification), edit grids, presets, copy from grid."""
import json
import re
import sqlite3

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, session, url_for

from .. import core
from .. import gridtypes
from ..db import get_db, now

bp = Blueprint("freezing", __name__, url_prefix="/freeze")

DEFAULT_GRID = {"film": "Quantifoil", "hole": "R 1.2/1.3", "metal": "Cu", "mesh": "", "custom": ""}
# every method's conditions by form field: (method, parameter key, default)
METHOD_FORM = {form: (m, key, default) for m, spec in core.VITRIFICATION.items() for key, form, _, default in spec["fields"]}
TOMO_FORM = {f[1]: f for f in core.TOMO_FIELDS}  # cryo-ET details by form field
CREATE_DEFAULTS = {"mode": "spa", "tomo_sample": "purified", **{form: f[4] for form, f in TOMO_FORM.items()},
                   "sample": "", "buffer": "", "conc": 0.0, "deterg": "None", "method": "plunge",
                   "grid": DEFAULT_GRID, **{form: d for form, (_, _, d) in METHOD_FORM.items()}, "freezing_notes": ""}
# persist after a save: SPA / cryo-ET and the vitrification set-up
STICKY = ("mode", "tomo_sample", "tomo_fid", "tomo_side", "tomo_fib", "grid", "method", *METHOD_FORM)


def _initials():
    return g.user["initials"].strip().upper()


def _frozen_on():
    """Freezing date from the form: a real date, not in the future (one day of slack for time zones)."""
    import datetime as dt
    d = core.parse_date(request.form.get("frozen_on"))
    if d and d <= (dt.date.today() + dt.timedelta(days=1)).strftime("%Y-%m-%d"):
        return d
    return None


# ------------------------------------------------------------------ value conversions
def method_values(p):
    """Form values of the method conditions: the grid's own method from its parameters, the others at their defaults."""
    m = core.method_of(p)
    return {"method": m, **{form: core.to_float(p.get(key), d) if meth == m else d
                            for form, (meth, key, d) in METHOD_FORM.items()}}


def tomo_values(p, only_given=False):
    """Form values of the cryo-ET details (defaults for what the grid doesn't have; with only_given, just its own)."""
    out = {"mode": core.mode_of(p), "tomo_sample": core.tomo_sample_of(p)}
    for form, f in TOMO_FORM.items():
        x = p.get(f[0])
        if only_given and x is None:
            continue
        if f[3] == "bool":
            out[form] = x is True
        elif f[3] == "number":
            out[form] = core.to_float(x, None)
        elif f[3] == "choice":
            out[form] = x if x in core.BLOT_SIDES else f[4]
        else:
            out[form] = "" if x is None else str(x)
    return out


def tomo_params(v):
    """The stored cryo-ET details: nothing for SPA grids; else the mode, the sample kind and the fields that apply
    to this grid's method and sample (blank text and unticked boxes are left out)."""
    if v.get("mode") != "tomo":
        return {}
    sample = v.get("tomo_sample") if v.get("tomo_sample") in core.TOMO_SAMPLES else "purified"
    out = {"mode": "tomo", "tomo_sample": sample}
    for form, f in TOMO_FORM.items():
        x = v.get(form)
        if core.tomo_applies(f, v.get("method"), sample) and x not in (None, "", False):
            out[f[0]] = x
    return out


def values_from_params(sample, p, cat):
    """Form values from a stored grid's sample + parameters."""
    return {**tomo_values(p), "sample": sample or "", "buffer": p.get("buffer_conditions", ""),
            "conc": core.to_float(p.get("concentration"), 0.0), "deterg": p.get("detergent") or "None", "grid": gridtypes.from_params(p, cat), **method_values(p),
            "freezing_notes": p.get("freezing_notes", "")}


def method_params(v):
    """The stored form of the chosen method: its name (left out for plunge freezing) and only its own conditions."""
    m = v["method"] if v.get("method") in core.VITRIFICATION else "plunge"
    out = {} if m == "plunge" else {"vitrification": m}
    out.update({key: v[form] for key, form, _, _ in core.VITRIFICATION[m]["fields"]})
    return out


def params_from_values(v):
    return {"buffer_conditions": v["buffer"], "concentration": v["conc"],
            "detergent": v["deterg"], "grid": v["grid"], "grid_mesh": gridtypes.compose(v["grid"]),
            **method_params(v), **tomo_params(v), "freezing_notes": v["freezing_notes"]}


def preset_config(kind, v):
    p = params_from_values(v)
    protein = {"sample_name": v["sample"], "buffer_conditions": p["buffer_conditions"],
               "concentration": p["concentration"]}
    grid = {"grid": p["grid"], "grid_mesh": p["grid_mesh"], "vitrification": v["method"], **method_params(v),
            "detergent": p["detergent"]}
    # cryo-ET presets carry their mode; SPA ones only when they are "everything" (so they switch a form back to SPA)
    tomo = tomo_params(v)
    if tomo:
        cells = {f[0] for f in core.TOMO_FIELDS if f[5] == "cells"}
        protein.update({k: x for k, x in tomo.items() if k in cells or k in ("mode", "tomo_sample", "fluor_label")})
        grid.update({k: x for k, x in tomo.items() if k not in cells and k not in ("tomo_sample", "fluor_label")})
    if kind == "protein":
        return protein
    if kind == "grid":
        return grid
    return {"mode": v["mode"], **protein, **grid, "freezing_notes": p["freezing_notes"]}


def fields_from_config(config, cat):
    """Partial form values for a preset (only the keys that preset defines)."""
    out = {}
    if "sample_name" in config or "buffer_conditions" in config:
        out.update(sample=config.get("sample_name", ""), buffer=config.get("buffer_conditions", ""),
                   conc=core.to_float(config.get("concentration"), 0.0))
    if "grid_mesh" in config or "grid" in config or "vitrification" in config or "blot_time" in config:
        out.update(grid=gridtypes.from_params(config, cat), **method_values(config))
    if "detergent" in config:  # detergent / additive (older protein presets stored it too)
        out["deterg"] = config.get("detergent") or "None"
    if "freezing_notes" in config:
        out["freezing_notes"] = config.get("freezing_notes", "")
    if "mode" in config:
        out.update({k: x for k, x in tomo_values(config, only_given=True).items()
                    if k == "mode" or k in TOMO_FORM or (k == "tomo_sample" and "tomo_sample" in config)})
    return out


def _form_values():
    f = request.form
    return {
        "sample": f.get("sample", ""), "buffer": f.get("buffer", ""),
        "conc": core.to_float(f.get("conc"), 0.0),
        "deterg": f.get("deterg", "").strip() or "None",  # optional: blank means none was added
        "grid": gridtypes.from_form(f),
        # (the field isn't called "method": that would hide the form's own method attribute from scripts)
        # cryo-ET grids are always plunge frozen
        "method": f.get("vitrification") if f.get("vitrification") in core.VITRIFICATION and f.get("em_mode") != "tomo"
        else "plunge",
        **{form: core.to_float(f.get(form), d) for form, (_, _, d) in METHOD_FORM.items()},
        "freezing_notes": f.get("freezing_notes", ""),
        "mode": "tomo" if f.get("em_mode") == "tomo" else "spa",
        "tomo_sample": f.get("tomo_sample") if f.get("tomo_sample") in core.TOMO_SAMPLES else "purified",
        **{form: (f.get(form) == "1") if t[3] == "bool" else core.to_float(f.get(form), None) if t[3] == "number"
           else (f.get(form) if f.get(form) in core.BLOT_SIDES else t[4]) if t[3] == "choice"
           else " ".join(f.get(form, "").split()) for form, t in TOMO_FORM.items()},
    }


def _missing(v):
    miss = [k for k in ("sample", "buffer") if not str(v.get(k, "")).strip()]
    gr = v.get("grid") or {}
    if gr.get("film") == gridtypes.OTHER:
        if not gr.get("custom"):
            miss.append("grid")
    elif not gr.get("film") or not gr.get("hole"):
        miss.append("grid")
    return miss


# ------------------------------------------------------------------ slots
def taken_slots(db, initials):
    """Box-slot pairs that can't take a new grid: their ID is used (including grids in the Trash
    and grids since moved elsewhere), or a grid is physically there now (e.g. moved in).
    A discarded grid still sitting in a slot doesn't block it physically, but its ID does."""
    out = set()
    for (gid,) in db.execute("SELECT grid_id FROM grids WHERE grid_id LIKE ?", (f"{initials}-%",)):
        home = core.parse_home(gid)
        if home and home[0] == initials:
            out.add(home[1:])
    for gr in core.fetch_grids(scope="all"):  # physically there, whoever's it is
        loc = core.location_of(gr)
        if loc and loc[0] == initials and gr.get("status") != "Discarded":
            out.add(loc[1:])
    return out


def taken_reasons(db, initials):
    """{"box-slot": why} for slots whose grid ID is already used although the slot itself is empty."""
    out = {}
    for gid in [r[0] for r in db.execute("SELECT grid_id FROM grids WHERE grid_id LIKE ?", (f"{initials}-%",))]:
        home = core.parse_home(gid)
        if not home or home[0] != initials:
            continue
        gr = core.fetch_grid(gid) or core.fetch_grid(gid, deleted=True)
        if gr is None:
            continue
        key = f"{home[1]}-{home[2]}"
        if gr.get("deleted_at"):
            out[key] = f"{gid} exists in the Trash (restore or purge it there)."
        else:
            loc = core.location_of(gr)
            where = f"{loc[0]}-{loc[1]} slot {loc[2]}" if loc else "no box"
            out[key] = f"The ID {gid} is already used: that grid was moved and is now in {where}."
    return out


def next_available_slot(db, initials):
    taken = taken_slots(db, initials)
    if not taken:
        return 1, 1
    box, slot = max(taken)
    return (box, slot + 1) if slot < 4 else (box + 1, 1)


# ------------------------------------------------------------------ presets
# "Shared" means shared with the owner's labs: someone sees a shared preset when they share a lab with its owner.
SHARED_WITH_ME = ("p.owner_id IN (SELECT m.user_id FROM lab_members m WHERE m.lab_id IN "
                  "(SELECT lab_id FROM lab_members WHERE user_id = ?))")


def visible_presets(db):
    cat = core.grid_catalog()
    rows = db.execute(
        "SELECT p.*, u.initials AS owner_initials FROM presets p JOIN users u ON u.id = p.owner_id "
        "WHERE p.owner_id = ? OR (p.shared = 1 AND " + SHARED_WITH_ME + ") ORDER BY p.kind, lower(p.name)",
        (g.user["id"], g.user["id"])).fetchall()
    out = []
    for r in rows:
        mine = r["owner_id"] == g.user["id"]
        out.append({"id": r["id"], "kind": r["kind"], "name": r["name"], "shared": bool(r["shared"]),
                    "owner": r["owner_initials"], "mine": mine,
                    "can_manage": mine or g.user["role"] == "admin",
                    "fields": fields_from_config(core.load_json(r["config_json"], {}), cat)})
    return out


def _preset_or_404(db, pid):
    row = db.execute("SELECT * FROM presets WHERE id=?", (pid,)).fetchone()
    if row is None:
        abort(404)
    if row["owner_id"] != g.user["id"] and g.user["role"] != "admin":
        abort(403)
    return row


def _presets_reply(ok, msg, **extra):
    return jsonify(ok=ok, msg=msg, presets=visible_presets(get_db()), **extra)


@bp.post("/presets/save")
def save_preset():
    db = get_db()
    kind = request.form.get("kind", "recipe")
    if kind not in ("protein", "grid", "recipe"):
        return _presets_reply(False, "Unknown preset type.")
    name = request.form.get("preset_name", "").strip()
    v = _form_values()
    if not name:
        return _presets_reply(False, "Give the preset a name.")
    if kind in ("protein", "recipe") and not v["sample"].strip():
        return _presets_reply(False, "Fill in the Protein Name before saving a protein or recipe preset.")
    config = json.dumps(preset_config(kind, v))
    shared = 1 if request.form.get("shared") == "1" else 0
    exists = db.execute("SELECT id FROM presets WHERE kind=? AND owner_id=? AND name=?",
                        (kind, g.user["id"], name)).fetchone()
    if exists and request.form.get("overwrite") != "1":
        return _presets_reply(False, f"You already have a preset called '{name}'. Tick 'Overwrite' to replace it.",
                              conflict=True)
    if exists:
        db.execute("UPDATE presets SET config_json=?, shared=? WHERE id=?", (config, shared, exists["id"]))
        msg = f"Preset '{name}' updated."
    else:
        db.execute("INSERT INTO presets (kind, owner_id, name, config_json, shared, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                   (kind, g.user["id"], name, config, shared, now()))
        msg = f"Preset '{name}' saved" + (" and shared with the lab." if shared else ".")
    db.commit()
    return _presets_reply(True, msg)


@bp.post("/presets/<int:pid>/<action>")
def preset_action(pid, action):
    db = get_db()
    row = _preset_or_404(db, pid)
    if action == "delete":
        db.execute("DELETE FROM presets WHERE id=?", (pid,))
        msg = f"Preset '{row['name']}' deleted."
    elif action == "share":
        shared = 1 if request.form.get("shared") == "1" else 0
        db.execute("UPDATE presets SET shared=? WHERE id=?", (shared, pid))
        msg = f"'{row['name']}' is now " + ("shared with the lab." if shared else "private.")
    elif action == "rename":
        name = request.form.get("name", "").strip()
        if not name:
            return _presets_reply(False, "The name can't be empty.")
        try:
            db.execute("UPDATE presets SET name=? WHERE id=?", (name, pid))
        except sqlite3.IntegrityError:
            return _presets_reply(False, f"There is already a preset called '{name}' of that type.")
        msg = f"Renamed to '{name}'."
    else:
        abort(400)
    db.commit()
    return _presets_reply(True, msg)


# ------------------------------------------------------------------ create
def _grid_sources():
    """The grids one can copy parameters from: just ID and sample, newest first. Their parameters are fetched when
    one is picked (source), so the page stays small however many grids there are."""
    out = [{"id": gr["grid_id"], "sample": gr.get("sample_name") or ""} for gr in core.fetch_grids()]
    return out[::-1]


@bp.get("/source/<grid_id>")
def source(grid_id):
    """One grid's parameters as the form's fields, for Copy from a grid, Previous grid and the protein offer."""
    gr = core.fetch_grid(grid_id)
    if gr is None:
        abort(404)
    return jsonify(id=gr["grid_id"], sample=gr.get("sample_name") or "",
                   fields=values_from_params(gr.get("sample_name"), core.load_json(gr.get("parameters"), {}),
                                             core.grid_catalog()))


SUGGEST_TEXT = ("sample", "buffer", "deterg", *(f[1] for f in core.TOMO_FIELDS if f[3] == "text"))
SUGGEST_LIMIT = 12


def field_suggestions(cat):
    """{form field: [values]} from the current user's own grids, most used first (then most recent), for the
    form's type-ahead lists. Text that differs only in case or spacing counts as one value (its most common spelling
    is shown); numbers are listed as typed, e.g. 4 rather than 4.00. Defaults nobody typed (None) aren't suggested."""
    from collections import Counter
    counts, spelling, latest = {}, {}, {}
    rows = core.fetch_grids("g.owner_id = ?", (g.user["id"],))
    for n, gr in enumerate(rows):          # oldest first, so later grids win "latest"
        v = values_from_params(gr.get("sample_name"), core.load_json(gr.get("parameters"), {}), cat)
        own = {form for form, (m, _, _) in METHOD_FORM.items() if m == v["method"]}
        for f in (*SUGGEST_TEXT, "conc", "tomo_growth", *own):
            x = v.get(f)
            if f in SUGGEST_TEXT:
                x = " ".join(str(x or "").split())
                if not x or (f == "deterg" and x.lower() == "none"):
                    continue
                key = re.sub(r"(\d),(\d)", r"\1.\2", x).lower()   # "0,5% b-OG" is "0.5% b-OG"
            else:
                if x is None or (f == "conc" and not x):           # concentration 0 = not recorded
                    continue
                x = key = f"{x:g}"
            counts.setdefault(f, Counter())[key] += 1
            spelling.setdefault(f, {}).setdefault(key, Counter())[x] += 1
            latest.setdefault(f, {})[key] = n
    return {f: [spelling[f][k].most_common(1)[0][0]
                for k in sorted(c, key=lambda k: (-c[k], -latest[f][k]))[:SUGGEST_LIMIT]]
            for f, c in counts.items()}


def protein_last_grids():
    """{protein name, lower case: grid ID} of the current user's most recent grid of each protein."""
    out = {}
    for gr in core.fetch_grids("g.owner_id = ?", (g.user["id"],)):   # oldest first: the newest grid wins
        name = " ".join(str(gr.get("sample_name") or "").split()).lower()
        if name:
            out[name] = gr["grid_id"]
    return out


def _previous_grid(db):
    """The ID of the last grid this user created (for "Previous grid"), or None."""
    row = db.execute("SELECT grid_id FROM grids WHERE owner_id=? AND deleted_at IS NULL ORDER BY created_at DESC, rowid DESC "
                     "LIMIT 1", (g.user["id"],)).fetchone()
    return row[0] if row else None


def _render_create(values, box, slot, errors=(), error_msg=None, frozen_on=None):
    db = get_db()
    cat = core.grid_catalog()
    initials = _initials()
    taken = sorted(f"{b}-{s}" for b, s in taken_slots(db, initials))
    return render_template(
        "freezing_create.html", v=values, box=box, slot=slot, errors=set(errors), error_msg=error_msg,
        initials=initials, occupancy=core.box_occupancy(initials), taken=taken,
        taken_why=taken_reasons(db, initials), catalog=cat,
        recent=core.recent_grid_types(g.user["id"]), presets=visible_presets(db), sources=_grid_sources(),
        other=gridtypes.OTHER, keep=session.get("freeze_keep", False), previous=_previous_grid(db),
        suggest=field_suggestions(cat), protein_last=protein_last_grids(),
        frozen_on=frozen_on or request.form.get("frozen_on") or core.today(), today=core.today())


def insert_grid(db, v, box, slot, frozen_on):
    """Add a grid with these form values to one of the user's own boxes (the caller checks the slot and commits).
    Returns its ID."""
    initials = _initials()
    grid_id = f"{initials}-{box}-{slot}"
    core.free_discarded_slot(db, (initials, box, slot), grid_id)
    db.execute(
        "INSERT INTO grids (grid_id, sample_name, ice_quality, created_by, owner_id, created_at, parameters, "
        "screening_images, status, grid_box_id, slot_number, frozen_on, lab_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'New', ?, ?, ?, ?)",
        (grid_id, v["sample"], "Not Screened Yet", g.user["email"], g.user["id"], now(),
         json.dumps(params_from_values(v)), json.dumps({"squares": []}), box, slot, frozen_on, core.active_lab()))
    core.box_filled(db, initials, box)
    core.audit(db, grid_id, "created", f"{v['sample']} · box {box}, slot {slot} · frozen {frozen_on}")
    return grid_id


@bp.get("/")
def create():
    db = get_db()
    values = json.loads(json.dumps(CREATE_DEFAULTS))
    values.update(session.get("freeze_sticky", {}))
    src = request.args.get("from")
    if src:
        gr = core.fetch_grid(src)
        if gr:
            values = values_from_params(gr.get("sample_name"), core.load_json(gr.get("parameters"), {}),
                                        core.grid_catalog())
            flash(f"Parameters copied from {src}. Adjust what's different and save.", "info")
    box, slot = next_available_slot(db, _initials())
    return _render_create(values, box, slot)


@bp.post("/")
def create_post():
    db = get_db()
    v = _form_values()
    initials = _initials()
    box = max(1, core.to_int(request.form.get("box"), 1))
    slot = min(4, max(1, core.to_int(request.form.get("slot"), 1)))
    missing = _missing(v)
    frozen_on = _frozen_on() if request.form.get("frozen_on", "").strip() else core.today()
    if not frozen_on:
        missing.append("frozen_on")
    if missing:
        return _render_create(v, box, slot, missing, "❌ Cannot save: Please fill in all highlighted mandatory fields."), 400

    grid_id = f"{initials}-{box}-{slot}"
    existing = db.execute("SELECT deleted_at FROM grids WHERE grid_id=?", (grid_id,)).fetchone()
    if existing:
        msg = (f"Error: Grid '{grid_id}' is in the Trash. Restore it or delete it permanently first."
               if existing["deleted_at"] else f"Error: Grid '{grid_id}' already exists!")
        return _render_create(v, box, slot, (), msg), 409
    occ = core.occupant(initials, box, slot)
    if occ and occ.get("status") != "Discarded":
        return _render_create(v, box, slot, (), f"Error: {initials}-{box} slot {slot} currently holds grid "
                              f"'{occ['grid_id']}' (moved there). Pick another slot."), 409
    try:
        insert_grid(db, v, box, slot, frozen_on)
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        return _render_create(v, box, slot, (), "Another grid was created in that slot just now — try again."), 409
    # "Keep parameters for next grid" keeps the whole form; otherwise only the vitrification set-up carries over
    keep = request.form.get("keep") == "1"
    session["freeze_keep"] = keep
    session["freeze_sticky"] = {k: x for k, x in v.items()} if keep else {k: v[k] for k in STICKY}
    flash(f"Grid '{grid_id}' saved successfully!", "success")
    return redirect(url_for(".create"))


# ------------------------------------------------------------------ edit mode
def _edit_ctx(grid, values, errors=(), error_msg=None, frozen_on=None):
    p = core.load_json(grid["parameters"], {})
    falcon = core.falcon_of(grid["grid_id"], p)
    return dict(grids=core.fetch_grids(), grid=grid, v=values, can_edit=core.can_edit(grid),
                errors=set(errors), error_msg=error_msg, falcon=falcon, occupancy=core.box_occupancy(falcon),
                catalog=core.grid_catalog(), recent=core.recent_grid_types(g.user["id"]), other=gridtypes.OTHER,
                suggest=field_suggestions(core.grid_catalog()),
                frozen_on=frozen_on if frozen_on is not None else (grid.get("frozen_on") or ""), today=core.today())


@bp.get("/edit")
def edit():
    grids = core.fetch_grids()
    if not grids:
        return render_template("freezing_edit.html", grids=[], grid=None)
    ids = [x["grid_id"] for x in grids]
    wanted = request.args.get("grid") or session.get("last_freeze_grid")
    grid = grids[ids.index(wanted)] if wanted in ids else grids[0]
    session["last_freeze_grid"] = grid["grid_id"]
    values = values_from_params(grid.get("sample_name"), core.load_json(grid["parameters"], {}), core.grid_catalog())
    return render_template("freezing_edit.html", **_edit_ctx(grid, values))


@bp.post("/edit/<grid_id>")
def edit_post(grid_id):
    db = get_db()
    grid = core.require_grid(grid_id)
    core.require_edit(grid)
    v = _form_values()
    missing = _missing(v)
    raw_date = request.form.get("frozen_on", "").strip()
    frozen_on = _frozen_on() if raw_date else None  # blank = not recorded (older grids)
    if raw_date and not frozen_on:
        missing.append("frozen_on")
    if missing:
        return render_template("freezing_edit.html", **_edit_ctx(
            grid, v, missing, "❌ Update failed: Please fill in all highlighted mandatory fields.", raw_date)), 400
    old = core.load_json(grid["parameters"], {})
    # keep unknown keys (e.g. falcon_id from imports), but not another method's conditions
    params = {k: x for k, x in old.items()
              if k not in core.METHOD_KEYS and k not in core.TOMO_KEYS and k != "vitrification"}
    params.update(params_from_values(v))
    shown = lambda p: {**p, "vitrification": core.VITRIFICATION[core.method_of(p)]["label"],
                       "mode": core.MODES[core.mode_of(p)]["label"],
                       **({"tomo_sample": core.TOMO_SAMPLES[core.tomo_sample_of(p)]} if core.mode_of(p) == "tomo" else {}),
                       **({"fib_planned": "Yes"} if p.get("fib_planned") else {})}
    changes = core.diff(shown(old), shown(params), core.FREEZE_LABELS)
    if (grid["sample_name"] or "") != v["sample"]:
        changes.insert(0, f"Sample: {core.fmt(grid['sample_name'])} → {core.fmt(v['sample'])}")
    if (grid.get("frozen_on") or None) != frozen_on:
        changes.insert(0, f"Freezing date: {core.fmt(grid.get('frozen_on'))} → {core.fmt(frozen_on)}")
    db.execute("UPDATE grids SET sample_name=?, parameters=?, frozen_on=? WHERE grid_id=?",
               (v["sample"], json.dumps(params), frozen_on, grid_id))
    if changes:
        core.audit(db, grid_id, "freezing parameters edited", changes)
    db.commit()
    flash(f"Grid entry '{grid_id}' updated successfully!", "success")
    return redirect(url_for(".edit", grid=grid_id))
