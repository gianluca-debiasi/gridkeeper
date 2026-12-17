"""1. Vitrification — plan grids before freezing them: one plan is one sheet at the vitrification machine. It is edited one
grid at a time or as a table (plan.html, saved as it's typed), printed, and later turned into grids. Part of freezing.bp."""
import json
import re
import secrets
import sqlite3

from flask import abort, flash, g, jsonify, redirect, render_template, request, session, url_for

from .. import core, gridtypes
from ..db import get_db, now
from . import freezing as fz
from .freezing import bp

MAX_ROWS = 48            # 12 boxes: what fits in one puck
TITLE, LINE, TEXT = 120, 500, 2000   # longest texts kept
# Written on bench sheets, but not among a grid's own parameters: they go into its freezing notes.
BENCH = [("pl_temp", "Temperature (°C)", "Temp", "°C"), ("pl_wait", "Wait Time (s)", "Wait time", "s"),
         ("pl_drain", "Drain Time (s)", "Drain time", "s")]
HEAD = {"title": TITLE, "project": TITLE, "puck": TITLE, "puck_pos": TITLE, "notes": TEXT}
SHORT = {"time": "Blot time", "force": "Blot force", "hum": "Humidity", "bl_volume": "Volume (nL)", "bl_wick": "To plunge (ms)",
         "bl_glow": "Glow disch. (s)", "bl_hum": "Humidity", "jet_standoff": "Standoff (µm)", "jet_speed": "Speed (mm/s)",
         "jet_passes": "Passes", "jet_glow": "Plasma (s)"}
UNITS = {"time": ["s", "sec"], "hum": ["%"], "bl_hum": ["%"], "bl_volume": ["nl"], "bl_wick": ["ms"], "bl_glow": ["s", "sec"],
         "jet_standoff": ["µm", "um"], "jet_speed": ["mm/s"], "jet_glow": ["s", "sec"], "conc": ["mg/ml"],
         "pl_temp": ["°c", "c", "°"], "pl_wait": ["s", "sec"], "pl_drain": ["s", "sec"], "tomo_growth": ["h"]}


def _columns():
    """What a plan's table can show, in order. `when` says for which plans: every one of its entries must match."""
    def col(key, label, kind="text", when=None, short=None, **more):
        return {"key": key, "label": label, "short": short or label, "kind": kind, "when": when or {},
                "units": UNITS.get(key, []), **more}
    fields = {m: [col(form, label, "num", {"method": m}, SHORT.get(form)) for _, form, label, _ in spec["fields"]]
              for m, spec in core.VITRIFICATION.items()}
    bench = [col(k, label, "num", {"method": "plunge"}, short) for k, label, short, _ in BENCH]
    plunge = {c["key"]: c for c in fields.pop("plunge")}
    tomo = [col(form, label, {"number": "num", "bool": "bool", "choice": "choice"}.get(kind, "text"),
                {"mode": "tomo", **({"cells": True} if scope == "cells" else {})})
            for _, form, label, kind, _, scope, _ in core.TOMO_FIELDS]
    return [col("sample", "Sample"), col("conc", "Concentration (mg/mL)", "num", {"cells": False}, "Conc. (mg/mL)"),
            col("buffer", "Buffer"), col("deterg", "Detergent / Additive", short="Additive"),
            col("grid", "Grid Type", "grid"),
            bench[0], plunge["hum"], plunge["time"], plunge["force"], *bench[1:],
            *(c for m in fields.values() for c in m), *tomo, col("freezing_notes", "Comments")]


COLUMNS = _columns()
KIND = {c["key"]: c["kind"] for c in COLUMNS}


def shown_columns(plan):
    has = {"method": plan["method"], "mode": plan["mode"],
           "cells": plan["mode"] == "tomo" and plan["tomo_sample"] == "cells"}
    return [c for c in COLUMNS if all(has[k] == v for k, v in c["when"].items())]


# ------------------------------------------------------------------ a plan's data
def _text(x, limit=LINE):
    return str(x).strip()[:limit] if isinstance(x, (str, int, float)) and not isinstance(x, bool) else ""


def _row(raw):
    """One planned grid: known fields only, blank where nothing (or nonsense) was given."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for key, kind in KIND.items():
        x = raw.get(key)
        if kind == "num":
            out[key] = None if isinstance(x, bool) else core.to_float(x, None)
        elif kind == "bool":
            out[key] = x is True
        elif kind == "choice":
            out[key] = x if x in core.BLOT_SIDES else core.BLOT_SIDES[0]
        elif kind == "grid":
            x = x if isinstance(x, dict) else {}
            out[key] = {k: _text(x.get(k)) for k in gridtypes.EMPTY}
        else:
            out[key] = _text(x, TEXT if key == "freezing_notes" else LINE)
    out["box"] = min(99999, max(1, core.to_int(raw.get("box"), 1)))
    out["slot"] = min(4, max(1, core.to_int(raw.get("slot"), 1)))
    key = raw.get("key")
    out["key"] = key if isinstance(key, str) and re.fullmatch(r"[a-z0-9]{4,16}", key) else secrets.token_hex(5)
    return out


def clean(raw, stored=None):
    """A plan as sent by the page, reduced to what a plan holds. A row that already became a grid stays as it was when
    that happened, whatever the page says."""
    raw = raw if isinstance(raw, dict) else {}
    plan = {k: _text(raw.get(k), n) for k, n in HEAD.items()}
    plan["date"] = core.parse_date(raw.get("date")) or ""
    plan["mode"] = "tomo" if raw.get("mode") == "tomo" else "spa"
    plan["tomo_sample"] = raw.get("tomo_sample") if raw.get("tomo_sample") in core.TOMO_SAMPLES else "purified"
    plan["method"] = raw.get("method") if raw.get("method") in core.VITRIFICATION and plan["mode"] != "tomo" else "plunge"
    done = {r["key"]: r for r in (stored or {}).get("rows", []) if r.get("grid_id")}
    rows, seen = [], set()
    for r in (raw.get("rows") if isinstance(raw.get("rows"), list) else [])[:MAX_ROWS]:
        r = _row(r)
        if r["key"] in seen:
            r["key"] = secrets.token_hex(5)
        seen.add(r["key"])
        rows.append(done.get(r["key"], r))
    plan["rows"] = rows
    return plan


def _plan_or_404(db, pid):
    row = db.execute("SELECT * FROM plans WHERE id=? AND owner_id=?", (pid, g.user["id"])).fetchone()
    if row is None:
        abort(404)
    return row


def _data(db, row):
    """A stored plan. Rows whose grid was deleted for good count as not created yet."""
    raw = core.load_json(row["data_json"], {})
    plan = clean(raw, raw)
    ids = [r["grid_id"] for r in plan["rows"] if r.get("grid_id")]
    there = {x[0] for x in db.execute(f"SELECT grid_id FROM grids WHERE grid_id IN ({','.join('?' * len(ids))})", ids)} if ids else set()
    for r in plan["rows"]:
        if r.get("grid_id") and r["grid_id"] not in there:
            del r["grid_id"]
    return plan


def plan_name(plan):
    return plan["title"] or "Untitled plan"


def _store(db, plan):
    cur = db.execute("INSERT INTO plans (owner_id, data_json, created_at, updated_at) VALUES (?, ?, ?, ?)",
                     (g.user["id"], json.dumps(plan), now(), now()))
    db.commit()
    return cur.lastrowid


def _free_slots(taken, box, slot):
    """Slots from (box, slot) on, leaving out the taken ones."""
    while True:
        if (box, slot) not in taken:
            yield box, slot
        box, slot = (box, slot + 1) if slot < 4 else (box + 1, 1)


# ------------------------------------------------------------------ pages
@bp.get("/plan")
def plan():
    db = get_db()
    rows = db.execute("SELECT * FROM plans WHERE owner_id=? ORDER BY id DESC", (g.user["id"],)).fetchall()
    ctx = dict(plans=[], plan=None, v=dict(fz.CREATE_DEFAULTS))
    if not rows:
        return render_template("plan.html", **ctx)
    wanted = core.to_int(request.args.get("plan") or session.get("last_plan"), 0)
    row = next((r for r in rows if r["id"] == wanted), rows[0])
    session["last_plan"] = row["id"]
    for r in rows:
        d = core.load_json(r["data_json"], {})
        ctx["plans"].append({"id": r["id"], "name": d.get("title") or "Untitled plan", "date": d.get("date"),
                             "n": len(d.get("rows") or [])})
    data, cat = _data(db, row), core.grid_catalog()
    values = {**json.loads(json.dumps(fz.CREATE_DEFAULTS)), **{k: data[k] for k in ("mode", "method", "tomo_sample")}}
    box, slot = fz.next_available_slot(db, fz._initials())
    return render_template(
        "plan.html", **{**ctx, "v": values, "plan": data}, pid=row["id"], rev=row["rev"], columns=COLUMNS, max_rows=MAX_ROWS,
        initials=fz._initials(), taken=sorted(f"{b}-{s}" for b, s in fz.taken_slots(db, fz._initials())), next_slot=[box, slot],
        catalog=cat, recent=core.recent_grid_types(g.user["id"]), other=gridtypes.OTHER, errors=set(),
        suggest=fz.field_suggestions(cat), presets=fz.visible_presets(db), sources=fz._grid_sources(), bench=BENCH,
        today=core.today())


@bp.post("/plan/new")
def plan_new():
    """A new plan with one grid in it, set up like the user's last one (SPA / cryo-ET, method, grid type)."""
    db = get_db()
    v = {**json.loads(json.dumps(fz.CREATE_DEFAULTS)), **{k: x for k, x in session.get("freeze_sticky", {}).items() if k in fz.STICKY}}
    box, slot = fz.next_available_slot(db, fz._initials())
    row = {**v, "deterg": "", "conc": None, "box": box, "slot": slot}
    session["last_plan"] = _store(db, clean({**v, "date": core.today(), "rows": [row]}))
    return redirect(url_for(".plan", plan=session["last_plan"]))


@bp.post("/plan/<int:pid>/copy")
def plan_copy(pid):
    """The same plan again, for the next session: not created yet, in the next free slots."""
    db = get_db()
    data = _data(db, _plan_or_404(db, pid))
    free = _free_slots(fz.taken_slots(db, fz._initials()), *fz.next_available_slot(db, fz._initials()))
    for r in data["rows"]:
        r.pop("grid_id", None)
        r["key"] = secrets.token_hex(5)
        r["box"], r["slot"] = next(free)
    data.update(title=(plan_name(data)[:TITLE - 7] + " (copy)"), date=core.today())
    session["last_plan"] = _store(db, clean(data))
    flash("Plan duplicated. Its grids are in your next free slots.", "success")
    return redirect(url_for(".plan", plan=session["last_plan"]))


@bp.post("/plan/<int:pid>/delete")
def plan_delete(pid):
    db = get_db()
    data = _data(db, _plan_or_404(db, pid))
    db.execute("DELETE FROM plans WHERE id=?", (pid,))
    db.commit()
    session.pop("last_plan", None)
    flash(f"Plan '{plan_name(data)}' deleted.", "success")
    return redirect(url_for(".plan"))


@bp.post("/plan/<int:pid>/save")
def plan_save(pid):
    """Autosave: {plan, rev, page, seq}. Saves from one open page always follow on from each other (an older one arriving
    late is dropped); a page that hasn't seen another page's save is refused, so it can't undo it."""
    db = get_db()
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("plan"), dict):
        abort(400, "Nothing to save.")
    page, seq = _text(body.get("page"), 40), core.to_int(body.get("seq"), 0)
    db.execute("BEGIN IMMEDIATE")
    try:
        row = _plan_or_404(db, pid)
        mine = bool(page) and row["saved_by"] == page
        if not mine and core.to_int(body.get("rev"), -1) != row["rev"]:
            db.rollback()
            return jsonify(ok=False, msg="This plan was changed in another window. Reload the page to see it."), 409
        if mine and seq <= row["seq"]:
            db.rollback()
            return jsonify(ok=True, rev=row["rev"])
        data = clean(body["plan"], _data(db, row))
        db.execute("UPDATE plans SET data_json=?, rev=rev+1, saved_by=?, seq=?, updated_at=? WHERE id=?",
                   (json.dumps(data), page, seq, now(), pid))
        db.commit()
    except sqlite3.Error:
        db.rollback()
        raise
    return jsonify(ok=True, rev=row["rev"] + 1)


@bp.get("/plan/grid-types")
def plan_grid_types():
    """Grid types typed into the table ('2/1 300 Cu') as structured ones, with the label to show."""
    cat = core.grid_catalog()
    out = [gridtypes.parse_short(q[:LINE], cat) if q.strip() else dict(gridtypes.EMPTY) for q in request.args.getlist("q")[:MAX_ROWS]]
    return jsonify([{"grid": x, "label": gridtypes.compose(x) if x["film"] else ""} for x in out])


# ------------------------------------------------------------------ the printed sheet
def _cell(row, col):
    x = row.get(col["key"])
    if col["kind"] == "grid":
        return gridtypes.compose(x) if x and x.get("film") and (x["film"] != gridtypes.OTHER or x.get("custom")) else ""
    if col["kind"] == "bool":
        return "Yes" if x else ""
    if col["kind"] == "num":
        return "" if x is None else f"{x:g}"
    return x or ""


@bp.get("/plan/<int:pid>/print")
def plan_print(pid):
    """The sheet for the bench, as a page of its own: printed or saved as PDF from the browser."""
    db = get_db()
    data = _data(db, _plan_or_404(db, pid))
    rows = data["rows"]
    once, cols = [], []     # what is the same for every grid and long is written once, above the table
    for c in shown_columns(data):
        vals = [_cell(r, c) for r in rows]
        long_text = c["key"] in ("buffer", "deterg") or c["key"].startswith("tomo_")
        if long_text and not any(vals):
            continue
        if long_text and len(set(vals)) == 1:
            once.append((c["label"], vals[0]))
            continue
        cols.append({**c, "vals": vals})
    units = {k: u for k, _, _, u in BENCH} | {"time": "s", "hum": "%", "bl_hum": "%"}
    return render_template("plan_print.html", plan=data, rows=rows, cols=cols, once=once, units=units,
                           initials=fz._initials(), me=g.user["name"] or g.user["initials"], pid=pid)


# ------------------------------------------------------------------ turning a plan into grids
def _values(plan, row):
    """A planned grid as the Create form's values. The bench settings a grid has no field for go into its notes."""
    v = {**row, **{k: plan[k] for k in ("mode", "method", "tomo_sample")}}
    v["deterg"] = v["deterg"] or "None"
    v["conc"] = v["conc"] or 0.0
    extra = [f"{label.split(' (')[0].lower()} {v[k]:g} {unit}" for k, label, _, unit in BENCH if v[k] is not None]
    if extra and plan["method"] == "plunge":
        text = ", ".join(extra)
        v["freezing_notes"] = "\n".join(x for x in (v["freezing_notes"], text[0].upper() + text[1:] + ".") if x)
    return v


def problems(plan, row, taken):
    """Why a planned grid can't be created yet, as short phrases ([] = it can)."""
    v = _values(plan, row)
    names = {"sample": "sample name", "buffer": "buffer", "grid": "grid type"}
    out = [names[k] + " missing" for k in fz._missing(v)]
    out += [label.split(" (")[0].lower() + " missing" for _, form, label, _ in core.VITRIFICATION[plan["method"]]["fields"] if v[form] is None]
    if (row["box"], row["slot"]) in taken:
        out.append(f"box {row['box']} slot {row['slot']} is already used")
    if sum((r["box"], r["slot"]) == (row["box"], row["slot"]) for r in plan["rows"]) > 1:
        out.append(f"box {row['box']} slot {row['slot']} is in the plan twice")
    return out


@bp.post("/plan/<int:pid>/create")
def plan_create(pid):
    """Create the ticked rows as grids: all of them, or none if one can't be."""
    db = get_db()
    back = redirect(url_for(".plan", plan=pid))
    frozen_on = fz._frozen_on()
    keys = set(request.form.getlist("row"))
    if not frozen_on:
        flash("Enter the date the grids were frozen (not in the future).", "error")
        return back
    db.execute("BEGIN IMMEDIATE")   # nobody takes a slot between the check and the insert
    try:
        data = _data(db, _plan_or_404(db, pid))
        todo = [r for r in data["rows"] if r["key"] in keys and not r.get("grid_id")]
        taken = fz.taken_slots(db, fz._initials())
        bad = [f"Grid {data['rows'].index(r) + 1}: {', '.join(p)}." for r in todo if (p := problems(data, r, taken))]
        if bad or not todo:
            db.rollback()
            flash("No grids were created. " + (" ".join(bad) or "Tick the grids you froze."), "error")
            return back
        for r in todo:
            r["grid_id"] = fz.insert_grid(db, _values(data, r), r["box"], r["slot"], frozen_on)
        db.execute("UPDATE plans SET data_json=?, rev=rev+1, saved_by='', updated_at=? WHERE id=?", (json.dumps(data), now(), pid))
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        flash("Another grid was created in one of those slots just now. No grids were created; try again.", "error")
        return back
    flash(f"{len(todo)} grid{'s' if len(todo) != 1 else ''} created: {', '.join(r['grid_id'] for r in todo)}.", "success")
    return back
