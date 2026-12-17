"""Shared domain logic: constants, grids, DAQ sessions, permissions, audit log, images."""
import hmac
import json
import math
import os
import re

from flask import abort, current_app, g, session
from markupsafe import Markup, escape
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from .db import get_db, now

STATUSES = ["Planned", "New", "Screened", "Collected", "Marked for Disposal", "Discarded"]
STATUS_COLORS = {"Planned": "#16a3a0", "New": "#3498db", "Screened": "#9b59b6", "Collected": "#2ecc71",
                 "Marked for Disposal": "#e67e22", "Discarded": "#e74c3c"}
ICE_OPTS = ["Excellent (Monolayer)", "Good", "Usable", "Too Thick", "Too Thin", "Empty / Damaged"]
MICRO_OPTS = ["Glacios 200kV", "Krios 300kV"]
FILE_TYPE_OPTS = ["EER", "TIFF", "MRC"]
MIN_PASSWORD = 8

# DAQ session fields: key -> (type, default, label)
SESSION_FIELDS = {
    "pixel_size": (float, 0.95, "Pixel Size"), "magnification": (int, 130000, "Magnification"),
    "dose": (float, 0.0, "Dose"), "defocus": (str, "", "Defocus Range"), "cs": (float, 2.7, "Spherical Aberration"),
    "tilt_angle": (float, 0.0, "Tilt Angle"), "acquisition_time": (float, 0.0, "Acquisition Time"),
    "file_type": (str, "EER", "File Type"), "frames": (int, 0, "Frames per Movie"), "raw_data_path": (str, "", "Raw Data Path"),
    "proc_data_path": (str, "", "Processing Path"), "microscopy_type": (str, "Glacios 200kV", "Microscope"),
    "aq_per_hole": (int, 0, "Exposures per hole"), "aq_total": (int, 0, "Exposures total"),
    "notes": (str, "", "Notes"),
    # processing outcome (0 / "" = not known yet)
    "outcome": (str, "", "Outcome"), "particles": (int, 0, "Final Particles"),
    "resolution": (float, 0.0, "Resolution (Å)"), "symmetry": (str, "", "Symmetry"),
    "result_path": (str, "", "Final map / result"),
    # cryo-ET sessions only (tilt series); left at their defaults for SPA
    "software": (str, "", "Collection Software"), "tilt_range": (str, "", "Tilt Range"),
    "tilt_step": (float, 0.0, "Tilt Step (°)"), "tilt_scheme": (str, "", "Tilt Scheme"),
    "dose_per_tilt": (float, 0.0, "Dose per Tilt"), "n_tilt_series": (int, 0, "Tilt Series Collected"),
    "n_tomograms": (int, 0, "Tomograms Reconstructed"),
}
TOMO_SESSION_KEYS = ("software", "tilt_range", "tilt_step", "tilt_scheme", "dose_per_tilt", "n_tilt_series", "n_tomograms")
SPA_SESSION_KEYS = ("aq_per_hole", "aq_total")   # per-hole exposures: not how tilt series are collected
TILT_SCHEMES = ["", "Dose-symmetric", "Bidirectional", "Unidirectional"]
OUTCOME_OPTS = ["", "Not Processed Yet", "Processing", "Usable Map", "Map Deposited / Published",
                "Low Resolution Only", "Not Usable", "Tomograms Reconstructed", "Subtomogram Average"]
SPA_OUTCOMES = [o for o in OUTCOME_OPTS if o not in ("Tomograms Reconstructed", "Subtomogram Average")]
TOMO_OUTCOMES = ["", "Not Processed Yet", "Processing", "Tomograms Reconstructed", "Subtomogram Average",
                 "Map Deposited / Published", "Not Usable"]
LEGACY_OUTCOME = {o.lower(): o for o in OUTCOME_OPTS if o}  # before v7 these were lower case ("Usable map")
DEFAULT_SESSION = {k: d for k, (_, d, _) in SESSION_FIELDS.items() if k not in TOMO_SESSION_KEYS}
# a new cryo-ET session: typical tilt-series settings to start from, no per-hole exposure counts
TOMO_DEFAULT_SESSION = {**{k: d for k, d in DEFAULT_SESSION.items() if k not in SPA_SESSION_KEYS},
                        **{k: SESSION_FIELDS[k][1] for k in TOMO_SESSION_KEYS},
                        "tilt_range": "-60 to +60", "tilt_step": 3.0, "tilt_scheme": "Dose-symmetric"}
# Vitrification methods. Each has its own conditions: (parameter key, form field, label, default). A grid stores
# its method under "vitrification" (left out for plunge freezing, so grids from before methods existed are plunge
# frozen) and only its own method's conditions. Humidity is shared by name, so it compares across methods.
VITRIFICATION = {
    "plunge": {"label": "Plunge Freezing", "icon": "🧊",
               "hint": "Blotting with filter paper, then plunging into liquid ethane (e.g. Vitrobot, Leica EM GP2, Gatan CP3).",
               "fields": [("blot_time", "time", "Blot Time (s)", 3.0),
                          ("blot_force", "force", "Blot Force", 0.0),
                          ("humidity", "hum", "Humidity (%)", 100.0)]},
    "blotless": {"label": "Blotless", "icon": "💧",
                 "hint": "Nanolitre volumes dispensed onto self-wicking grids while they plunge, without blotting paper "
                         "(e.g. SPT Chameleon, Spotiton).",
                 "fields": [("dispense_nl", "bl_volume", "Dispense Volume (nL)", 6.0),
                            ("wick_ms", "bl_wick", "Dispense-to-Plunge Time (ms)", 150.0),
                            ("glow_discharge_s", "bl_glow", "Glow Discharge (s)", 0.0),
                            ("humidity", "bl_hum", "Humidity (%)", 90.0)]},
    "jet": {"label": "Jet Vitrification", "icon": "🎯",
            "hint": "A thin sample layer is pin-printed onto the grid, which is then vitrified by jets of cryogen from "
                    "both sides (e.g. VitroJet).",
            "fields": [("standoff_um", "jet_standoff", "Pin Standoff (µm)", 10.0),
                       ("print_speed", "jet_speed", "Printing Speed (mm/s)", 1.0),
                       ("print_passes", "jet_passes", "Printing Passes", 1.0),
                       ("glow_discharge_s", "jet_glow", "Plasma Treatment (s)", 0.0)]},
}
METHOD_KEYS = {k for m in VITRIFICATION.values() for k, _, _, _ in m["fields"]}


def method_of(p):
    """The vitrification method of a grid's parameters ("plunge" for grids from before methods existed)."""
    m = (p or {}).get("vitrification") or "plunge"
    return m if m in VITRIFICATION else "plunge"


def method_conditions(p):
    """[(label, value)] of a grid's own method conditions, in the method's order (values as stored)."""
    return [(label, p.get(key)) for key, _, label, _ in VITRIFICATION[method_of(p)]["fields"] if p.get(key) not in (None, "")]


# ------------------------------------------------------------------ SPA / cryo-ET
# A grid is frozen for single-particle analysis (the default) or for cryo-electron tomography. Cryo-ET grids keep a
# few more details: what's on the grid (a purified sample or cells grown on it) and what the tomogram work needs.
MODES = {"spa": {"label": "SPA", "icon": "🔬",
                 "hint": "Single-particle analysis: a purified sample, many copies of the same particle."},
         "tomo": {"label": "Cryo-ET", "icon": "🌀",
                  "hint": "Cryo-electron tomography: 3D views of cells, organelles or purified assemblies, from tilted images."}}
TOMO_SAMPLES = {"purified": "Purified / in vitro", "cells": "Cells on grid"}
BLOT_SIDES = ("Both", "Front", "Back")
# (param key, form name, label, kind, default, applies to, hint). kind: text | number | choice | bool.
# Applies to: "all" cryo-ET grids, "plunge" freezing only, or grids with "cells". Text left blank isn't stored.
TOMO_FIELDS = [
    ("fiducials", "tomo_fid", "Fiducials", "text", "", "all",
     "Gold beads added to align the tilted images, e.g. 10 nm BSA-gold, 1:10. Leave blank if none."),
    ("blot_side", "tomo_side", "Blotting Side", "choice", "Both", "plunge",
     "Which side of the grid was blotted. Cells are usually blotted from the back only, so they aren't wiped off."),
    ("fluor_label", "tomo_label", "Fluorescent Label", "text", "", "all",
     "For correlative light microscopy (CLEM), e.g. GFP-tagged target, MitoTracker. Leave blank if none."),
    ("fib_planned", "tomo_fib", "For FIB milling", "bool", False, "all",
     "The grid will be thinned into lamellae by cryo-FIB (and clipped in a FIB AutoGrid)."),
    ("cell_line", "tomo_cells", "Cell Line / Organism", "text", "", "cells", "e.g. HeLa, HEK293T, S. cerevisiae"),
    ("grid_coating", "tomo_coat", "Grid Coating", "text", "", "cells",
     "Surface treatment before seeding, e.g. fibronectin, poly-L-lysine, micropatterned."),
    ("seeding", "tomo_seed", "Seeding Density", "text", "", "cells", "e.g. 20 000 cells per grid"),
    ("time_on_grid", "tomo_growth", "Time on Grid (h)", "number", None, "cells", "Hours the cells grew on the grid."),
    ("treatment", "tomo_treat", "Treatment", "text", "", "cells", "e.g. 1 µM drug for 2 h, transfected 24 h before"),
    ("cryoprotectant", "tomo_cryo", "Cryoprotectant", "text", "", "cells",
     "Added just before plunging, e.g. 10% glycerol. Leave blank if none."),
]
TOMO_KEYS = {"mode", "tomo_sample", *(f[0] for f in TOMO_FIELDS)}


def mode_of(p):
    """'tomo' for cryo-ET grids, else 'spa' (grids from before modes existed are SPA)."""
    return "tomo" if (p or {}).get("mode") == "tomo" else "spa"


def tomo_sample_of(p):
    s = (p or {}).get("tomo_sample")
    return s if s in TOMO_SAMPLES else "purified"


def tomo_applies(field, method, sample):
    """Whether a cryo-ET field belongs to a grid frozen with `method` holding a `sample` ("purified"/"cells")."""
    scope = field[5]
    return scope == "all" or (scope == "plunge" and method == "plunge") or (scope == "cells" and sample == "cells")


def tomo_details(p):
    """[(label, value)] of a cryo-ET grid's own details, for display ([] for SPA grids)."""
    if mode_of(p) != "tomo":
        return []
    out = [("Sample", TOMO_SAMPLES[tomo_sample_of(p)])]
    for f in TOMO_FIELDS:
        x = p.get(f[0])
        if x in (None, "", False):
            continue
        out.append((f[2], "Yes" if x is True else f"{x:g}" if isinstance(x, (int, float)) else x))
    return out


# Screening of cryo-ET grids: what to judge besides the ice, and the FIB milling of grids meant for lamellae.
# (key, label, kind, options, shown when: "all" | "cells" | "fiducials" | "label" | "fib", hint). Stored in the grid's
# parameters under "tomo_screen".
TOMO_SCREEN = [
    ("cell_coverage", "Cell Coverage", "choice", ["", "Good (a few cells per square)", "Sparse", "Too dense / clumped",
                                                  "No cells"], "cells", "How the cells are spread over the grid squares."),
    ("fid_spread", "Fiducial Distribution", "choice", ["", "Good", "Too few", "Too many / clumped", "None seen"], "fiducials",
     "Enough gold beads around the targets to align the tilted images?"),
    ("fluorescence", "Fluorescence (CLEM)", "choice", ["", "Good signal", "Weak", "No signal", "Not checked"], "label",
     "Cryo-fluorescence check of the label, to find the targets."),
    ("lamellae", "Lamellae Milled", "int", None, "fib", "Number of usable lamellae on this grid."),
    ("lamella_nm", "Lamella Thickness (nm)", "float", None, "fib", "Final thickness, e.g. 150–200 nm."),
    ("fib_instrument", "FIB Instrument", "text", None, "fib", "e.g. Aquilos 2, Arctis, Hydra"),
]


def tomo_screen_fields(p):
    """The cryo-ET screening fields that apply to a grid (by what it was frozen with), [] for SPA grids."""
    if mode_of(p) != "tomo":
        return []
    has = {"all": True, "cells": tomo_sample_of(p) == "cells", "fiducials": bool(p.get("fiducials")),
           "label": bool(p.get("fluor_label")), "fib": bool(p.get("fib_planned"))}
    return [f for f in TOMO_SCREEN if has[f[4]]]


FREEZE_LABELS = {"mode": "Mode", "tomo_sample": "Cryo-ET Sample", **{f[0]: f[2] for f in TOMO_FIELDS},
                 "vitrification": "Method", "buffer_conditions": "Buffer", "concentration": "Conc",
                 "detergent": "Detergent / Additive", "grid_mesh": "Grid Type",
                 **{k: label for m in VITRIFICATION.values() for k, _, label, _ in m["fields"]},
                 "freezing_notes": "Freezing Notes"}


# ---------------------------------------------------------------- grid types
def grid_catalog():
    from . import gridtypes
    row = get_db().execute("SELECT value FROM settings WHERE key='grid_catalog'").fetchone()
    return gridtypes.load_catalog(row[0] if row else None)


def recent_grid_types(user_id, limit=6):
    """The user's most recently used distinct grid types (newest first)."""
    from . import gridtypes
    cat, seen, out = grid_catalog(), set(), []
    for (raw,) in get_db().execute("SELECT parameters FROM grids WHERE owner_id=? ORDER BY rowid DESC LIMIT 200",
                                   (user_id,)):
        g_type = gridtypes.from_params(load_json(raw, {}), cat)
        label = gridtypes.compose(g_type)
        if label not in seen:
            seen.add(label)
            out.append({"label": label, "grid": g_type})
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- passwords
def hash_password(raw):
    return generate_password_hash(raw)


def is_hashed(stored):
    return bool(stored) and stored.startswith(("scrypt:", "pbkdf2:"))


def verify_password(stored, given):
    """Accepts hashed passwords and legacy plaintext ones (from the Streamlit version)."""
    if not stored:
        return False
    if is_hashed(stored):
        return check_password_hash(stored, given)
    return hmac.compare_digest(stored.encode(), given.encode())


# ---------------------------------------------------------------- small helpers
def load_json(raw, default):
    if isinstance(raw, (dict, list)):
        return raw
    try:
        val = json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default
    return val if isinstance(val, type(default)) else default


def to_float(val, default=0.0):
    """A finite float, or `default` for blanks, junk, inf and NaN (which would be stored as invalid JSON)."""
    try:
        f = float(val) if str(val).strip() else default
    except (TypeError, ValueError):
        return default
    return f if f is not None and math.isfinite(f) else default


def to_int(val, default=0):
    f = to_float(val, None)
    if f is None:
        return default
    try:
        n = int(f)
    except (OverflowError, ValueError):
        return default
    return n if -2**63 < n < 2**63 else default  # SQLite can't store anything bigger


MAX_DATASET_ID = 999_999_999  # keeps "next ID" arithmetic far from SQLite's integer limit


def dataset_id(raw):
    """A Dataset ID typed by a person or read from a file: 1..MAX_DATASET_ID as plain digits, else None.
    (str.isdigit() also accepts characters like "²" that int() then rejects.)"""
    raw = str(raw or "").strip()
    if not re.fullmatch(r"[0-9]{1,9}", raw):
        return None
    n = int(raw)
    return n if 1 <= n <= MAX_DATASET_ID else None


def parse_date(val):
    """'2026-11-28', '28.11.2026', '28/11/2026' or a date/datetime -> '2026-11-28'; None if not a date."""
    import datetime as dt
    if isinstance(val, (dt.date, dt.datetime)):
        return val.strftime("%Y-%m-%d")
    s = str(val or "").strip()[:19]
    for f in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            return dt.datetime.strptime(s if "%H" in f else s[:10], f).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def today():
    import datetime as dt
    return dt.date.today().strftime("%Y-%m-%d")


def coerce(kind, val, default):
    if kind is float:
        return to_float(val, default)
    if kind is int:
        return to_int(val, default)
    return "" if val is None else str(val)


def people():
    """Everyone with an account, for showing a person as their initials (click for name and email).
    {key: {initials, name, email}} keyed by lower-case email and by initials. Cached per request."""
    if "_people" not in g:
        g._people = {}
        for r in get_db().execute("SELECT email, initials, name FROM users"):
            p = {"initials": r["initials"], "name": r["name"] or "", "email": r["email"]}
            g._people[str(r["email"]).lower()] = p
            if r["initials"]:
                g._people.setdefault(str(r["initials"]).upper(), p)
    return g._people


def person(key):
    """The account behind an email or initials (None if there is none, e.g. a deleted account)."""
    return people().get(str(key or "").strip().lower()) or people().get(str(key or "").strip().upper())


def author_initials(email, user_initials=None):
    if user_initials:
        return str(user_initials).upper().strip()
    if email:
        prefix = str(email).split("@")[0]
        if "." in prefix:
            return "".join(p[0].upper() for p in prefix.split(".")[:3] if p)
        return prefix.upper().strip()
    return "N/A"


# Grid-box body colours, one per person (readable under white labels, distinct from status colours).
BOX_PALETTE = ["#3f5f8f", "#2e7d6f", "#7b4f8e", "#9a6a2f", "#4f6b2f",
               "#3d7fa6", "#8a4a6b", "#5b5f97", "#6b5b4b", "#a24f3f"]


def safe_back(fallback):
    """The page the user came from (same site only, never this page), else `fallback`."""
    from urllib.parse import urlsplit
    from flask import request
    ref = request.referrer
    if ref:
        r, here = urlsplit(ref), urlsplit(request.url)
        if r.netloc == here.netloc and r.path != here.path:
            return r.path + (f"?{r.query}" if r.query else "")
    return fallback


def box_colors():
    """{initials: colour}: users get palette colours in registration order (stable as people are added)."""
    if "box_colors" not in g:
        rows = get_db().execute("SELECT initials FROM users ORDER BY id").fetchall()
        g.box_colors = {}
        for (ini,) in rows:
            ini = str(ini or "").upper().strip()
            if ini and ini not in g.box_colors:
                g.box_colors[ini] = BOX_PALETTE[len(g.box_colors) % len(BOX_PALETTE)]
    return g.box_colors


def box_color(falcon):
    falcon = str(falcon or "").upper().strip()
    known = box_colors().get(falcon)
    if known:
        return known
    return BOX_PALETTE[sum(map(ord, falcon)) % len(BOX_PALETTE)]  # falcon without a user account


def falcon_of(grid_id, params):
    explicit = params.get("falcon_id") if params else None
    if explicit:
        return str(explicit).upper().strip()
    return str(grid_id).split("-")[0].upper().strip()


def when(ts, date_only=False, empty="—"):
    """<time> element for a stored UTC timestamp; app.js shows it in the viewer's local time."""
    if not ts:
        return Markup(f'<span class="no-date" title="Not recorded (created before dates were tracked)">{empty}</span>')
    text = str(ts)[:10] if date_only else str(ts).replace("T", " ").replace("Z", " UTC")
    return Markup('<time datetime="{}"{}>{}</time>').format(ts, Markup(' data-date') if date_only else "", text)


def day(d):
    """<time> for a calendar day ('2026-11-28'), shown in the viewer's date format without time-zone shifts."""
    if not d:
        return when(None)
    return Markup('<time datetime="{}" data-date data-plain>{}</time>').format(d, d)


def fmt(v):
    """Compact display of numbers/strings in audit messages."""
    if isinstance(v, float):
        return f"{v:g}"
    s = "" if v is None else str(v)
    return (s[:60] + "…") if len(s) > 60 else (s or "∅")


def md_bold(text):
    return Markup(re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", str(escape(text))))


# ---------------------------------------------------------------- labs and who sees what
# A facility can be shared by several labs. One rule decides what a person may read (can_read) and edit (can_edit);
# fetch_grids applies it in SQL. Other labs' grids are never listed; in a shared puck or box they appear only as
# their ID (or, for a lab that hides itself, as an anonymous occupied slot): see slot_entry.

def is_admin(u=None):
    u = u if u is not None else g.get("user")
    return bool(u) and u["role"] == "admin"


def lab_surname(raw):
    """A lab is named after its PI: 'Smith', 'smith lab ' -> 'Smith' (what is stored; shown as 'Smith Lab')."""
    s = " ".join(str(raw or "").split())
    s = re.sub(r"\s*\blab$", "", s, flags=re.I).strip()
    return s[:1].upper() + s[1:] if s else ""


def lab_title(name):
    """How a lab is always written: '<PI surname> Lab'."""
    return f"{lab_surname(name) or name} Lab"


def lab_code_for(surname):
    """Default short code from the PI's surname: 'Smith' -> 'SMITH' (letters and digits, up to 8)."""
    return re.sub(r"[^A-Za-z0-9]", "", str(surname or "")).upper()[:8]


def labs():
    """{lab_id: {id, name (the PI's surname), title ('Smith Lab'), code, color, hidden, may_register}} for every lab.
    may_register: its group admins may register new accounts in it. Cached per request."""
    if "_labs" not in g:
        g._labs = {r["id"]: dict(r, title=lab_title(r["name"])) for r in get_db().execute(
            "SELECT id, name, code, color, hidden, may_register FROM labs ORDER BY name COLLATE NOCASE")}
    return g._labs


def multi_lab():
    """More than one lab: only then do the pages show lab names, switchers and locks."""
    return len(labs()) > 1


def my_labs():
    """{lab_id: role} of the signed-in person ('member' or 'group_admin'). Cached per request."""
    if "_my_labs" not in g:
        u = g.get("user")
        g._my_labs = {r[0]: r[1] for r in get_db().execute(
            "SELECT lab_id, role FROM lab_members WHERE user_id=?", (u["id"],))} if u else {}
    return g._my_labs


def active_lab():
    """The lab the signed-in person works for now (picked in the sidebar when they are in several): new grids go
    to it. None for someone in no lab."""
    mine = my_labs()
    if not mine:
        return None
    chosen = to_int(session.get("lab"), 0)
    return chosen if chosen in mine else min(mine, key=lambda i: labs().get(i, {}).get("name", "").lower())


def is_group_admin(lab_id):
    return my_labs().get(lab_id) == "group_admin"


def lab_code(lab_id):
    return (labs().get(lab_id) or {}).get("code", "")


def can_read(grid):
    """Facility admins read everything; others the grids of their labs, and their own wherever they are."""
    u = g.get("user")
    if u is None:
        return False
    if is_admin(u):
        return True
    if grid.get("owner_id") and grid["owner_id"] == u["id"]:
        return True
    return grid.get("lab_id") in my_labs()



# ---------------------------------------------------------------- grids
GRID_SELECT = ("SELECT g.*, u.email AS owner_email, u.initials AS user_initials FROM grids g "
               "LEFT JOIN users u ON u.id = g.owner_id ")


def shows_id(grid):
    """Whether someone who can't read a grid may still see that it exists and its ID (not if its lab hides itself)."""
    return can_read(grid) or not (labs().get(grid.get("lab_id")) or {}).get("hidden")


def _decorate(row):
    d = dict(row)
    d["owner"] = d.get("owner_email") or d.get("created_by") or ""
    d["author"] = author_initials(d["owner"], d.get("user_initials"))
    return d


def fetch_grids(where="", args=(), deleted=False, scope="read"):
    """Grids, oldest first. scope="read" (the default) returns only those the signed-in person may read (nothing
    without one); scope="all" every grid, for bookkeeping that must see the whole facility (who occupies a slot,
    what is in a box) — anything shown from those must go through slot_entry or can_read."""
    cond = "g.deleted_at IS NOT NULL" if deleted else "g.deleted_at IS NULL"
    sql = GRID_SELECT + f"WHERE {cond} " + (f"AND ({where}) " if where else "")
    args = tuple(args)
    if scope != "all":
        u = g.get("user")
        if u is None:
            return []
        if not is_admin(u):
            sql += "AND (g.owner_id = ? OR g.lab_id IN (SELECT lab_id FROM lab_members WHERE user_id = ?)) "
            args += (u["id"], u["id"])
    return [_decorate(r) for r in get_db().execute(sql + "ORDER BY g.rowid", args)]


def fetch_grid(grid_id, deleted=False, scope="read"):
    rows = fetch_grids("g.grid_id = ?", (grid_id,), deleted=deleted, scope=scope)
    return rows[0] if rows else None


def require_grid(grid_id):
    grid = fetch_grid(grid_id)
    if grid is None:
        abort(404)
    return grid


def can_edit(grid):
    """Facility admins, the grid's owner, and the group admins of its lab."""
    u = g.get("user")
    if u is None:
        return False
    if is_admin(u):
        return True
    if grid.get("lab_id") and is_group_admin(grid["lab_id"]):
        return True
    if grid.get("owner_id"):
        return grid["owner_id"] == u["id"]
    return (grid.get("created_by") or "").lower() == u["email"].lower()


def require_edit(grid):
    if not can_edit(grid):
        abort(403)


# ---------------------------------------------------------------- physical location
# A grid's ID ("AB-3-2") is permanent and records where it was first stored (its "home").
# Its current location is (falcon, box, slot): falcon = params["falcon_id"] (else the ID prefix),
# box/slot = the grid_box_id / slot_number columns. Moving a grid changes only the location.
def parse_home(grid_id):
    """'AB-3-2' -> ('AB', 3, 2); None for IDs that don't follow the pattern."""
    parts = str(grid_id).split("-")
    if len(parts) >= 3:
        try:
            return "-".join(parts[:-2]).upper(), int(parts[-2]), int(parts[-1])
        except ValueError:
            return None
    return None


def location_of(gr, params=None):
    """(falcon, box, slot) of a grid row, or None when it isn't in a box."""
    p = params if params is not None else load_json(gr.get("parameters"), {})
    box, slot = to_int(gr.get("grid_box_id"), 0), to_int(gr.get("slot_number"), 0)
    if not box or slot not in (1, 2, 3, 4):
        return None
    return falcon_of(gr["grid_id"], p), box, slot


def is_moved(grid_id, loc):
    home = parse_home(grid_id)
    return bool(home and loc and home != loc)


def slot_entry(gr, loc):
    """What a grid-box drawing needs to know about the grid in a slot. Another lab's grid shows only its ID (or
    nothing but "occupied" if that lab hides itself): no sample, no status."""
    if not can_read(gr):
        return {"id": gr["grid_id"] if shows_id(gr) else "", "sample": "", "status": "Other lab", "moved": False,
                "home": "", "foreign": True, "lab": lab_code(gr.get("lab_id"))}
    home = parse_home(gr["grid_id"])
    return {"id": gr["grid_id"], "sample": gr.get("sample_name") or "", "status": gr.get("status") or "New",
            "moved": is_moved(gr["grid_id"], loc), "home": f"{home[0]}-{home[1]} slot {home[2]}" if home else ""}


def fmt_loc(loc):
    return f"{loc[0]}-{loc[1]} slot {loc[2]}" if loc else "no box"


def occupant(falcon, box, slot, exclude=None):
    """The (non-trashed) grid currently stored at a location, if any."""
    for gr in fetch_grids("g.grid_box_id = ? AND g.slot_number = ?", (box, slot), scope="all"):
        if gr["grid_id"] != exclude and location_of(gr) == (falcon, box, slot):
            return gr
    return None


def occupied_slots(falcon):
    """{(box, slot)} physically holding a (non-trashed) grid in this falcon's boxes."""
    out = set()
    for gr in fetch_grids(scope="all"):
        loc = location_of(gr)
        if loc and loc[0] == falcon:
            out.add(loc[1:])
    return out


def set_location(db, grid, loc):
    """Store a new location (None = take it out of its box). Returns the old location."""
    g.pop("_occupancy", None)
    p = load_json(grid.get("parameters"), {})
    old = location_of(grid, p)
    if loc:
        p["falcon_id"] = loc[0]
        db.execute("UPDATE grids SET grid_box_id=?, slot_number=?, parameters=? WHERE grid_id=?",
                   (loc[1], loc[2], json.dumps(p), grid["grid_id"]))
        box_filled(db, loc[0], loc[1])
    else:
        db.execute("UPDATE grids SET grid_box_id=NULL, slot_number=NULL WHERE grid_id=?", (grid["grid_id"],))
    return old


def free_discarded_slot(db, loc, by):
    """A discarded grid is no longer physically in its box: when its slot is reused, take it out
    (its history keeps where it was). Returns the live occupant, if the slot is truly taken."""
    occ = occupant(*loc, exclude=by)
    if occ and occ.get("status") == "Discarded":
        set_location(db, occ, None)
        audit(db, occ["grid_id"], "removed from box", f"{fmt_loc(loc)} reused by {by} (grid was discarded)")
        return None
    return occ


def known_falcons():
    """Box owners grids can be moved to: everyone's initials plus the admin's falcon list."""
    db = get_db()
    names = {str(r[0]).upper().strip() for r in db.execute("SELECT initials FROM users") if r[0]}
    names |= {str(r[0]).upper().strip() for r in db.execute("SELECT falcon_id FROM falcons") if r[0]}
    return sorted(names)


def move_grid(db, grid, target, occupant="swap"):
    """Move a grid to target=(falcon, box, slot). An empty slot (or one whose grid was discarded)
    just takes it. For a slot holding another grid, occupant says what happens to that grid: "swap" (it takes
    this grid's old slot) or "trash" (it goes to the Trash, from where it can be restored). Records both in the
    history. Raises ValueError (bad move) or PermissionError (not allowed to move the other grid).
    Returns a short summary for the user. Caller commits."""
    falcon, box, slot = target
    if falcon not in known_falcons():
        raise ValueError(f"Unknown box owner '{falcon}'.")
    if box < 1 or slot not in (1, 2, 3, 4):
        raise ValueError("Pick a box number of 1 or more and a slot from 1 to 4.")
    gid = grid["grid_id"]
    old = location_of(grid)
    if old == target:
        raise ValueError(f"{gid} is already in {fmt_loc(target)}.")
    others = {gr.get("lab_id") for gr in _box_grids(falcon, box, trashed=True)} - {grid.get("lab_id")}
    if others and not (old and old[:2] == (falcon, box)):
        raise PermissionError(f"Box {falcon}-{box} belongs to another lab: pick one of your lab's boxes.")
    occ = free_discarded_slot(db, target, gid)
    if occ and occupant == "trash":
        if not can_edit(occ):
            raise PermissionError(f"{fmt_loc(target)} holds {occ['grid_id']}, which you can't move to the Trash"
                                  + (f" (owner: {occ['owner']})." if can_read(occ) else "."))
        db.execute("UPDATE grids SET deleted_at=?, deleted_by=? WHERE grid_id=?",
                   (now(), g.user["email"] if g.get("user") else None, occ["grid_id"]))
        audit(db, occ["grid_id"], "moved to trash", f"to free {fmt_loc(target)} for {gid}")
        set_location(db, grid, target)
        audit(db, gid, "moved", f"{fmt_loc(old)} → {fmt_loc(target)} ({occ['grid_id']} moved to the Trash)")
        prune_pucks(db)
        return f"Moved **{gid}** to {fmt_loc(target)}; **{occ['grid_id']}** is in the Trash."
    if occ:
        if not old:
            raise ValueError(f"{fmt_loc(target)} holds {occ['grid_id']}. {gid} isn't in a box, so they can't swap; "
                             "move the other grid out first.")
        if not can_edit(occ):
            raise PermissionError(f"{fmt_loc(target)} holds {occ['grid_id']}, which you can't move"
                                  + (f" (owner: {occ['owner']})" if can_read(occ) else "") + ". Ask them or an admin to swap.")
        set_location(db, occ, old)
        audit(db, occ["grid_id"], "moved", f"{fmt_loc(target)} → {fmt_loc(old)} (swapped with {gid})")
    set_location(db, grid, target)
    audit(db, gid, "moved", f"{fmt_loc(old)} → {fmt_loc(target)}" + (f" (swapped with {occ['grid_id']})" if occ else ""))
    prune_pucks(db)  # the box it left may now be empty
    if occ:
        return f"Swapped **{gid}** ({fmt_loc(target)}) and **{occ['grid_id']}** ({fmt_loc(old)})."
    return f"Moved **{gid}** to {fmt_loc(target)}."


def moved_away(falcon, box):
    """{slot: {id, to, sample}} for grids whose ID names a slot in this box but which are now stored
    in another box or slot, so the drawing can mark the slot they left. Computed once per request."""
    cache = g.get("_moved_away")
    if cache is None:
        cache = {}
        for gr in fetch_grids(scope="all"):
            home, loc = parse_home(gr["grid_id"]), location_of(gr)
            if home and loc and home != loc and shows_id(gr):
                mine = can_read(gr)
                cache.setdefault(home[:2], {})[home[2]] = {"id": gr["grid_id"], "to": fmt_loc(loc) if mine else "another box",
                                                           "sample": (gr.get("sample_name") or "") if mine else "",
                                                           "foreign": not mine}
        g._moved_away = cache
    return cache.get((str(falcon).upper(), to_int(box, 0)), {})


def box_occupancy(falcon):
    """{box: {slot: grid}} for the grids currently stored in a falcon's boxes. Built for every falcon in one pass
    and cached for the request (a page with many pucks asks for many boxes); set_location and forget_pucks drop it."""
    if "_occupancy" not in g:
        occ = {}
        for gr in fetch_grids(scope="all"):
            loc = location_of(gr)
            if loc:
                occ.setdefault(loc[0], {}).setdefault(loc[1], {})[loc[2]] = slot_entry(gr, loc)
        g._occupancy = occ
    return {b: dict(slots) for b, slots in g._occupancy.get(falcon, {}).items()}


# ---------------------------------------------------------------- pucks
# A grid box (falcon/owner + number, "TK-3") is stored either loosely in its falcon tube (the default: no
# puck_slots row) or in one of a puck's 12 positions. Seen from above,
# the positions run left to right, top to bottom in rows of 2, 3, 4 and 3 (hex-packed):
#
#          1   2
#        3   4   5
#      6   7   8   9
#       10  11  12
#          (notch)
PUCK_RE = re.compile(r"[A-Z]{2}[0-9]{3}")
PUCK_ROWS = ((1, 2), (3, 4, 5), (6, 7, 8, 9), (10, 11, 12))
PUCK_SIZE = 12
PUCK_PITCH = 64  # drawing units between neighbouring holes (rows are hex-packed: pitch * sin 60° apart)
PUCK_XY = {pos: (150 + (i - (len(row) - 1) / 2) * PUCK_PITCH, round(50 + r * PUCK_PITCH * 0.866, 1))
           for r, row in enumerate(PUCK_ROWS) for i, pos in enumerate(row)}
# The round pucks: a disc of radius DISC_R around DISC_C. Angles are degrees clockwise from the top.
DISC_C, DISC_R = (150, 141), 136


def _on_disc(deg, r):
    a = math.radians(deg)
    return (round(DISC_C[0] + r * math.sin(a), 1), round(DISC_C[1] - r * math.cos(a), 1))


# Three puck systems are common; all hold 12 grid boxes, so storage is the same for all and only the drawing (and
# which hole has which number) differs. A rack holds one kind (Admin -> Storage); a puck in no rack is drawn as
# SubAngstrom.
#   MiTeGen: 8 round the edge (1 just right of the top, clockwise) and 4 in the middle (9 top right, clockwise).
#   Jena Bioscience: 9 round the edge (1 just left of the top, clockwise) and 3 in the middle (10 at the top).
PUCK_TYPES = {
    "subangstrom": {"name": "SubAngstrom", "prefix": "SA", "xy": PUCK_XY,
                    "order": "Positions 1 to 12 run left to right, top to bottom."},
    "mitegen": {"name": "MiTeGen", "prefix": "MT", "xy": {**{k + 1: _on_disc(22.5 + 45 * k, 99) for k in range(8)},
                                          **{k + 9: _on_disc(45 + 90 * k, 45) for k in range(4)}},
                "notches": [_on_disc(d, 124) for d in (0, 135, 225)],
                "order": "Positions 1 to 8 run clockwise round the edge from the top, 9 to 12 clockwise round the middle."},
    "jena": {"name": "Jena Bioscience", "prefix": "JB", "xy": {**{k + 1: _on_disc(-20 + 40 * k, 99) for k in range(9)},
                                               **{k + 10: _on_disc(120 * k, 40) for k in range(3)}},
             "notches": [_on_disc(d, 124) for d in (40, 160, 280)],
             "order": "Positions 1 to 9 run clockwise round the edge from the top, 10 to 12 clockwise round the middle."},
}
PUCK_TYPE_DEFAULT = "subangstrom"
# Anodised colours like the real pucks; each puck gets one from its ID (stable, so a puck is recognisable).
PUCK_PALETTE = ["#5a52c7", "#c9922b", "#9aa1ab", "#3f7a3a", "#b8352d", "#2c3f7c", "#3a3d44", "#c7a640", "#4b82b8"]


RACK_LEVELS = 10  # levels in a new rack unless the admin says otherwise
RACK_MAX_LEVELS = 40
HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


def default_puck_color(puck):
    """Colour for a puck that has none of its own (one from the palette, picked from its ID)."""
    return PUCK_PALETTE[sum(map(ord, str(puck or ""))) % len(PUCK_PALETTE)]


def hex_color(raw):
    """'#a1b2c3' as typed -> '#a1b2c3' (lower case), or None if it isn't a 6-digit hex colour."""
    s = str(raw or "").strip()
    return s.lower() if HEX_COLOR.fullmatch(s) else None


def rack_name(raw):
    """A rack name as typed, trimmed (any text, 1-24 characters), or None."""
    s = " ".join(str(raw or "").split())
    return s if 1 <= len(s) <= 24 else None


def puck_rows():
    """{puck_id: {color, rack_id, rack_level}} for every puck. Cached per request."""
    if "_puck_rows" not in g:
        g._puck_rows = {r["puck_id"]: dict(r) for r in
                        get_db().execute("SELECT puck_id, color, rack_id, rack_level, lab_id, user_id FROM pucks")}
    return g._puck_rows


def forget_pucks():
    """Drop this request's cached puck and rack data (after a change)."""
    for k in ("_puck_rows", "_puck_map", "_occupancy", "_rack_types", "_empty_boxes"):
        g.pop(k, None)


def puck_access(puck):
    """None if the signed-in person may put boxes into this puck, else why not. A general puck (no lab) is open to
    everyone; a lab's puck to that lab's members, unless it's assigned to one person: then only to them and the lab's
    group admins. Facility admins may use any puck."""
    row = puck_rows().get(puck)
    if row is None or row["lab_id"] is None or is_admin():
        return None
    lab = labs().get(row["lab_id"]) or {}
    if row["lab_id"] not in my_labs():
        return f"Puck {puck} belongs to {lab.get('title', 'another lab')}."
    if row["user_id"] and row["user_id"] != g.user["id"] and not is_group_admin(row["lab_id"]):
        return f"Puck {puck} is assigned to another member of {lab.get('title', 'your lab')}."
    return None


def puck_tag(puck):
    """Short owner label for a puck: '' (general), the lab code, or 'CODE · initials' when assigned to a person."""
    row = puck_rows().get(puck)
    if not row or row["lab_id"] is None:
        return ""
    tag = lab_code(row["lab_id"])
    if row["user_id"]:
        u = get_db().execute("SELECT initials FROM users WHERE id=?", (row["user_id"],)).fetchone()
        tag += f" · {u[0]}" if u else ""
    return tag


def check_puck_for_box(puck, falcon, box):
    """Raise PermissionError unless box (falcon, box) may go into this puck: the person may use the puck, and a lab's
    puck only takes boxes of that lab's grids (even from a facility admin: re-allocate the puck first)."""
    why = puck_access(puck)
    if why:
        raise PermissionError(why)
    row = puck_rows().get(puck)
    if row and row["lab_id"] is not None:
        foreign = {gr.get("lab_id") for gr in _box_grids(falcon, box, trashed=True)} - {row["lab_id"]}
        if foreign:
            raise PermissionError(f"Box {falcon}-{box} holds another lab's grids; puck {puck} belongs to "
                                  f"{(labs().get(row['lab_id']) or {}).get('title', 'a lab')}.")


def puck_color(puck):
    row = puck_rows().get(puck)
    return (row and row["color"]) or default_puck_color(puck)


def rack_types():
    """{rack_id: puck type} for every rack. Cached per request."""
    if "_rack_types" not in g:
        g._rack_types = {r[0]: (r[1] if r[1] in PUCK_TYPES else PUCK_TYPE_DEFAULT)
                         for r in get_db().execute("SELECT rack_id, puck_type FROM racks")}
    return g._rack_types


def puck_type(puck):
    """The kind of puck (a key of PUCK_TYPES): its rack's, or SubAngstrom when it's in no rack."""
    row = puck_rows().get(puck)
    return rack_types().get(row["rack_id"], PUCK_TYPE_DEFAULT) if row and row["rack_id"] else PUCK_TYPE_DEFAULT


def puck_rack(puck):
    """(rack, level) of a puck, or None when it's in no rack."""
    row = puck_rows().get(puck)
    return (row["rack_id"], row["rack_level"]) if row and row["rack_id"] else None


def racks():
    """Every rack with its pucks: [{id, color, levels, pucks: {level: puck_id}}], by name."""
    by_rack = {}
    for pk, row in puck_rows().items():
        if row["rack_id"]:
            by_rack.setdefault(row["rack_id"], {})[row["rack_level"]] = pk
    return [{"id": r["rack_id"], "color": r["color"], "levels": r["levels"], "pucks": by_rack.get(r["rack_id"], {}),
             "type": r["puck_type"] if r["puck_type"] in PUCK_TYPES else PUCK_TYPE_DEFAULT}
            for r in get_db().execute("SELECT rack_id, color, levels, puck_type FROM racks ORDER BY rack_id COLLATE NOCASE")]


def new_puck_ids(db, n, first=None, prefix="SA"):
    """n puck IDs not in use yet, numbered upwards from `first` (e.g. SA011; IDs already taken are skipped) or,
    without one, from after the highest number in use with `prefix`. Raises ValueError past 999."""
    taken = {r[0] for r in db.execute("SELECT puck_id FROM pucks")}
    if first:
        prefix, num = first[:2], int(first[2:])
    else:
        nums = [int(p[2:]) for p in taken if p[:2] == prefix]
        num = max(nums, default=0) + 1
    out = []
    while len(out) < n:
        if num > 999:
            raise ValueError(f"Not enough free puck IDs from {prefix}{num - len(out):03d} on: pick another first ID.")
        if f"{prefix}{num:03d}" not in taken:
            out.append(f"{prefix}{num:03d}")
        num += 1
    return out


def place_puck(db, puck, rack, level):
    """Put a puck at a rack level (level None/0: the top free level), or in no rack with rack=None.
    Never double-books a level. Raises ValueError. Returns (rack, level) or None. Caller commits."""
    if not rack:
        db.execute("UPDATE pucks SET rack_id=NULL, rack_level=NULL WHERE puck_id=?", (puck,))
        forget_pucks()
        return None
    row = db.execute("SELECT levels FROM racks WHERE rack_id=?", (rack,)).fetchone()
    if row is None:
        raise ValueError(f"Unknown rack '{rack}'.")
    taken = {r[0]: r[1] for r in db.execute("SELECT rack_level, puck_id FROM pucks WHERE rack_id=?", (rack,))}
    level = to_int(level, 0)
    if not level:
        if puck_rack(puck) and puck_rack(puck)[0] == rack:
            return puck_rack(puck)
        free = [n for n in range(1, row[0] + 1) if n not in taken]
        if not free:
            raise ValueError(f"Rack {rack} is full ({row[0]} levels).")
        level = free[0]
    if not 1 <= level <= row[0]:
        raise ValueError(f"Rack {rack} has levels 1 to {row[0]}.")
    if taken.get(level) not in (None, puck):
        raise ValueError(f"Level {level} of rack {rack} already holds puck {taken[level]}.")
    db.execute("UPDATE pucks SET rack_id=?, rack_level=? WHERE puck_id=?", (rack, level, puck))
    forget_pucks()
    return rack, level


def puck_id(raw):
    """A puck ID as typed ('sa006 ') -> 'SA006', or None if it isn't two letters and three digits."""
    s = str(raw or "").strip().upper()
    return s if PUCK_RE.fullmatch(s) else None


def known_pucks():
    return [r[0] for r in get_db().execute("SELECT puck_id FROM pucks ORDER BY puck_id")]


def _boxes_with_grids(db):
    """{(falcon, box)} holding at least one grid (Trash included: a restored grid comes back to its box)."""
    out = set()
    for r in db.execute("SELECT grid_id, parameters, grid_box_id, slot_number FROM grids"):
        loc = location_of(dict(r))
        if loc:
            out.add(loc[:2])
    return out


def puck_map():
    """{(falcon, box): (puck, position)} for boxes stored in pucks. A box whose grids have all left it no longer
    counts (boxes exist only while they hold grids, as everywhere else in the app), unless someone chose to keep it
    there empty (kept_empty). Cached per request."""
    if "_puck_map" not in g:
        db = get_db()
        live = _boxes_with_grids(db)
        g._puck_map = {(r["falcon_id"], r["box"]): (r["puck_id"], r["position"])
                       for r in db.execute("SELECT * FROM puck_slots")
                       if (r["falcon_id"], r["box"]) in live or r["kept_empty"]}
    return g._puck_map


def rack_boxes(rack):
    """Every grid box GridKeeper still counts in a rack's pucks, with why: [{puck, pos, key, live, trash, kept}].
    live/trash: its grids in use / in the Trash (a trashed grid keeps its box until the Trash is emptied);
    kept: someone chose to keep the empty box in its position. Used to explain why a rack can't be deleted."""
    db = get_db()
    in_rack = {r[0] for r in db.execute("SELECT puck_id FROM pucks WHERE rack_id=?", (rack,))}
    kept = {(r[0], r[1]) for r in db.execute("SELECT falcon_id, box FROM puck_slots WHERE kept_empty=1")}
    out = []
    for (falcon, box), (puck, pos) in sorted(puck_map().items(), key=lambda kv: kv[1]):
        if puck in in_rack:
            live = len(box_occupancy(falcon).get(box, {}))
            out.append({"puck": puck, "pos": pos, "key": f"{falcon}-{box}", "live": live,
                        "trash": len(_box_grids(falcon, box, trashed=True)) - len(_box_grids(falcon, box)),
                        "kept": (falcon, box) in kept})
    return out


def rack_boxes_why(boxes):
    """A short sentence on what keeps a rack's pucks from being empty (see rack_boxes), with what to do about it."""
    def few(keys):
        return f" ({', '.join(keys[:4])}{', …' if len(keys) > 4 else ''})"
    n = len(boxes)
    with_grids = sum(1 for b in boxes if b["live"])
    trash_only = [b["key"] for b in boxes if not b["live"] and b["trash"]]
    kept = [b["key"] for b in boxes if not b["live"] and not b["trash"]]
    parts, todo = [], []
    if with_grids:
        parts.append(f"{with_grids} with grids in {'it' if with_grids == 1 else 'them'}")
        todo.append("move those boxes to other pucks")
    if trash_only:
        parts.append(f"{len(trash_only)} with only grids in the 🗑️ Trash" + few(trash_only))
        todo.append("empty the Trash (or bin those boxes)")
    if kept:
        parts.append(f"{len(kept)} empty box{'es' if len(kept) != 1 else ''} kept in place" + few(kept))
        todo.append("bin the empty boxes")
    what = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    if len(parts) == 1 and with_grids:
        what = "all with grids in them" if n > 1 else "with grids in it"
    return (f"its pucks still hold {n} grid box{'es' if n != 1 else ''} in GridKeeper, {what}. "
            f"To delete it, first {'; '.join(todo)} (Puck Inventory).")


def box_filled(db, falcon, box):
    """A grid went into box (falcon, box). If the box was being kept empty in its puck, it no longer is: the next
    time it empties, the app asks again what to do with it."""
    db.execute("UPDATE puck_slots SET kept_empty=0 WHERE falcon_id=? AND box=? AND kept_empty=1",
               (str(falcon or "").upper().strip(), to_int(box, 0)))


def empty_boxes():
    """Boxes in pucks that hold no grids any more (theirs were deleted, so they sit in the Trash, or moved out)
    and that nobody has decided about yet: bin the box, or keep it empty in its position. Only those the
    signed-in person may change. [{falcon, box, key, puck, pos, n_trash}], by puck and position. Cached per request."""
    if "_empty_boxes" not in g:
        out = []
        kept = {(r[0], r[1]) for r in get_db().execute("SELECT falcon_id, box FROM puck_slots WHERE kept_empty=1")}
        for (falcon, box), (puck, pos) in sorted(puck_map().items(), key=lambda kv: kv[1]):
            if (falcon, box) in kept or box_occupancy(falcon).get(box) or not can_move_box(falcon, box):
                continue
            out.append({"falcon": falcon, "box": box, "key": f"{falcon}-{box}", "puck": puck, "pos": pos,
                        "n_trash": len(_box_grids(falcon, box, trashed=True))})
        g._empty_boxes = out
    return g._empty_boxes


def puck_of(falcon, box):
    """(puck, position) of a box, or None when it's loose in its falcon."""
    return puck_map().get((str(falcon or "").upper().strip(), to_int(box, 0)))


def fmt_store(falcon, box):
    p = puck_of(falcon, box)
    return f"puck {p[0]} pos {p[1]}" if p else f"falcon {falcon}"


def puck_contents(puck):
    """{position: {falcon, box, key, slots: {slot: grid entry}}} for one puck (trashed grids aren't shown)."""
    out = {}
    for (falcon, box), (pk, pos) in puck_map().items():
        if pk == puck:
            out[pos] = {"falcon": falcon, "box": box, "key": f"{falcon}-{box}",
                        "slots": box_occupancy(falcon).get(box, {}),
                        "undecided": any(e["key"] == f"{falcon}-{box}" for e in empty_boxes())}
    return out


def can_move_box(falcon, box):
    """Admins, the box's owner (falcon named after their initials), or someone who may edit every grid in it."""
    u = g.get("user")
    if u is None:
        return False
    if u["role"] == "admin" or str(u["initials"] or "").upper().strip() == falcon:
        return True
    grids = _box_grids(falcon, box, trashed=True)
    return bool(grids) and all(can_edit(gr) for gr in grids)


def prune_pucks(db):
    """Free the puck positions of boxes that hold no grids any more (not those kept there empty on purpose)."""
    live = _boxes_with_grids(db)
    for r in db.execute("SELECT falcon_id, box FROM puck_slots WHERE kept_empty=0").fetchall():
        if (r[0], r[1]) not in live:
            db.execute("DELETE FROM puck_slots WHERE falcon_id=? AND box=?", (r[0], r[1]))
    g.pop("_puck_map", None)


def _box_grids(falcon, box, trashed=False):
    """The grids in box (falcon, box); with trashed=True also those in the Trash, which keep the box (and its puck
    position) alive until they are purged, so a box holding only trashed grids can still be moved."""
    rows = fetch_grids("g.grid_box_id = ?", (box,), scope="all")
    if trashed:
        rows += fetch_grids("g.grid_box_id = ?", (box,), deleted=True, scope="all")
    return [gr for gr in rows if (location_of(gr) or ())[:2] == (falcon, box)]


def ask_about_retired_boxes(locs):
    """After grids were discarded: of the boxes (falcon, box) they were in, remember the ones whose grids are now
    all discarded, so the next page asks what to do with each (keep it, take it out of its puck, or empty it)."""
    asked = list(session.get("box_questions", []))
    for f, b in sorted(set(locs)):
        grs = _box_grids(f, b)
        key = f"{f}/{b}"
        if grs and all(gr["status"] == "Discarded" for gr in grs) and key not in asked:
            asked.append(key)
    if asked:
        session["box_questions"] = asked


def store_box(db, falcon, box, target, swap=False):
    """Put box (falcon, box) into target=(puck, position), or back into its falcon tube with target=None.
    Never double-books a position: with swap=True a box already in the target position trades places with this
    one (both must be in pucks and movable), otherwise that is an error. Each grid in a moved box gets a history
    entry. Raises ValueError (bad move) or PermissionError. Returns a short summary for the user. Caller commits."""
    falcon, box = str(falcon or "").upper().strip(), to_int(box, 0)
    key = f"{falcon}-{box}"
    grids = _box_grids(falcon, box, trashed=True)
    if not grids and (falcon, box) not in puck_map():
        raise ValueError(f"Box {key} holds no grids.")
    if not can_move_box(falcon, box):
        raise PermissionError(f"You can't move box {key}: it holds grids you can't edit. Ask its owner or an admin.")
    prune_pucks(db)
    old = puck_of(falcon, box)
    if target is None:
        if not old:
            raise ValueError(f"Box {key} is already loose in falcon {falcon}.")
        db.execute("DELETE FROM puck_slots WHERE falcon_id=? AND box=?", (falcon, box))
    else:
        puck, pos = puck_id(target[0]), to_int(target[1], 0)
        if not puck or not db.execute("SELECT 1 FROM pucks WHERE puck_id=?", (puck,)).fetchone():
            raise ValueError(f"Unknown puck '{target[0]}'.")
        if not 1 <= pos <= PUCK_SIZE:
            raise ValueError(f"Pick a puck position from 1 to {PUCK_SIZE}.")
        if old == (puck, pos):
            raise ValueError(f"Box {key} is already in puck {puck} position {pos}.")
        other = db.execute("SELECT falcon_id, box FROM puck_slots WHERE puck_id=? AND position=?", (puck, pos)).fetchone()
        okey = f"{other[0]}-{other[1]}" if other else None
        if other and not (swap and old):
            raise ValueError(f"Puck {puck} position {pos} already holds box {okey}.")
        if other and not can_move_box(other[0], other[1]):
            raise PermissionError(f"You can't move box {okey}: it holds grids you can't edit. Ask its owner or an admin.")
        check_puck_for_box(puck, falcon, box)
        if other:  # in a swap the other box goes to this one's old puck position
            check_puck_for_box(old[0], other[0], other[1])
        who = g.user["email"] if g.get("user") else None
        db.execute("DELETE FROM puck_slots WHERE falcon_id=? AND box=?", (falcon, box))
        if other:
            db.execute("DELETE FROM puck_slots WHERE falcon_id=? AND box=?", (other[0], other[1]))
        db.execute("INSERT INTO puck_slots (puck_id, position, falcon_id, box, placed_at, placed_by) "
                   "VALUES (?, ?, ?, ?, ?, ?)", (puck, pos, falcon, box, now(), who))
        if other:  # the swap: the other box takes this one's old position
            db.execute("INSERT INTO puck_slots (puck_id, position, falcon_id, box, placed_at, placed_by) "
                       "VALUES (?, ?, ?, ?, ?, ?)", (old[0], old[1], other[0], other[1], now(), who))
            g.pop("_puck_map", None)
            for gr in _box_grids(other[0], other[1]):
                audit(db, gr["grid_id"], "box moved",
                      f"Box {okey}: puck {puck} pos {pos} → {fmt_store(other[0], other[1])} (swapped with {key})")
    g.pop("_puck_map", None)
    src = f"puck {old[0]} pos {old[1]}" if old else f"falcon {falcon}"
    dst = fmt_store(falcon, box)
    for gr in grids:
        audit(db, gr["grid_id"], "box moved", f"Box {key}: {src} → {dst}" + (f" (swapped with {okey})" if target and okey else ""))
    if not grids:
        audit(db, None, "box moved", f"Empty box {key}: {src} → {dst}" + (f" (swapped with {okey})" if target and okey else ""))
    n = f"({len(grids)} grid{'s' if len(grids) != 1 else ''})"
    if target and okey:
        return f"Swapped box **{key}** {n} with box **{okey}**: {key} is now in {dst}."
    return f"Moved box **{key}** {n} to {dst}."


# ---------------------------------------------------------------- DAQ sessions
def grid_sessions(grid_id):
    """Ordered {session_id(str): params} for one grid."""
    rows = get_db().execute("SELECT session_id, params_json FROM daq_sessions WHERE grid_id=? ORDER BY session_id",
                            (grid_id,))
    return {str(r[0]): load_json(r[1], {}) for r in rows}


def all_sessions():
    """{grid_id: [(session_id(str), params), ...]} for every grid."""
    out = {}
    for r in get_db().execute("SELECT session_id, grid_id, params_json FROM daq_sessions ORDER BY session_id"):
        out.setdefault(r[1], []).append((str(r[0]), load_json(r[2], {})))
    return out


def session_floor(db):
    floors = [int(v) for (v,) in db.execute(
        "SELECT value FROM settings WHERE key IN ('dataset_id_floor', 'next_dataset_id')")
        if v and str(v).strip().isdigit()]
    return max(floors) if floors else None


def next_session_id(db):
    max_id = db.execute("SELECT COALESCE(MAX(session_id), 1000) FROM daq_sessions").fetchone()[0]
    max_id = max(max_id, 1000)
    floor = session_floor(db)
    return max_id, max(max_id + 1, floor or 0)


def allocate_session(db, grid_id, params, session_id=None):
    """Insert a session atomically. The write lock (BEGIN IMMEDIATE) makes concurrent requests
    queue up, and the PRIMARY KEY guarantees an ID can never be handed out twice."""
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    try:
        sid = session_id if session_id is not None else next_session_id(db)[1]
        db.execute("INSERT INTO daq_sessions (session_id, grid_id, params_json, created_at, created_by) "
                   "VALUES (?, ?, ?, ?, ?)", (sid, grid_id, json.dumps(params), now(),
                                              g.user["email"] if g.get("user") else None))
        db.commit()
        return sid
    except Exception:
        db.rollback()
        raise


# ---------------------------------------------------------------- audit log
def audit(db, grid_id, action, details=None):
    email = g.user["email"] if g.get("user") else None
    if isinstance(details, (list, tuple)):
        details = "; ".join(details)
    db.execute("INSERT INTO audit_log (ts, user_email, grid_id, action, details) VALUES (?, ?, ?, ?, ?)",
               (now(), email, grid_id, action, details or None))


def diff(old, new, labels):
    """Human readable list of changed fields."""
    out = []
    for k, label in labels.items():
        a, b = old.get(k), new.get(k)
        if k in new and fmt(a) != fmt(b):
            out.append(f"{label}: {fmt(a)} → {fmt(b)}")
    return out


def history(grid_id, limit=None):
    """One grid's log. A grid ID can be used again after the old grid was permanently deleted: the new grid's
    history starts after that deletion (the full log stays in the admin activity view)."""
    sql = ("SELECT * FROM audit_log WHERE grid_id=? AND id > COALESCE((SELECT MAX(id) FROM audit_log "
           "WHERE grid_id=? AND action='permanently deleted'), 0) ORDER BY id DESC"
           + (f" LIMIT {int(limit)}" if limit else ""))
    return get_db().execute(sql, (grid_id, grid_id)).fetchall()


# ---------------------------------------------------------------- images
# Every image lives in a folder named after its grid: <image folder>/<GRID-ID>/<file>.jpg, stored in the DB as
# 'uploaded_images/<GRID-ID>/<file>.jpg'. Older versions kept them all in the image folder itself; those are moved
# into grid folders at startup (move_images_into_grid_folders).
VIEWABLE = {".png", ".jpg", ".jpeg"}
MICROSCOPE = {".tif", ".tiff", ".mrc", ".eer"}  # converted to JPG on upload
UPLOADABLE = VIEWABLE | MICROSCOPE
ACCEPT = ",".join(sorted(UPLOADABLE))
FORMATS = "JPG, PNG, TIFF, MRC or EER"


def image_dir():
    return current_app.config["IMAGE_DIR"]


def image_name(stored_path):
    """The image's place inside the image folder: '<GRID-ID>/<file>', or just '<file>' for an image an older
    version stored without a grid folder. DB rows keep paths like 'uploaded_images/DM-1-2/x.jpg' (older ones
    'uploaded_images/x.png', sometimes with backslashes or a full path). None if empty or not a safe path."""
    if not stored_path:
        return None
    parts = [x for x in str(stored_path).replace("\\", "/").split("/") if x]
    if "uploaded_images" in parts:
        parts = parts[len(parts) - parts[::-1].index("uploaded_images"):]
    parts = parts[-2:]
    if not parts or any(x in (".", "..") or x.startswith(".") or "\0" in x or ":" in x for x in parts):
        return None
    return "/".join(parts)


def grid_folder(grid_id):
    return secure_filename(str(grid_id)) or "_unsorted"


def image_grid(name):
    """The grid an image belongs to, from its image_name(): the grid whose folder it is in, or (an image an older
    version stored flat) whose ID its file name starts with. Looks in the Trash too. None if no grid claims it."""
    db = get_db()
    if "/" in name:
        folder = name.split("/")[0]
        ids = [r[0] for r in db.execute("SELECT grid_id FROM grids") if grid_folder(r[0]) == folder]
    else:
        ids = sorted((r[0] for r in db.execute("SELECT grid_id FROM grids")
                      if name.startswith(f"{r[0]}_") or name.startswith(f"{grid_folder(r[0])}_")), key=len, reverse=True)
    if not ids:
        return None
    return fetch_grid(ids[0], scope="all") or fetch_grid(ids[0], deleted=True, scope="all")


def may_see_image(name):
    """Images are grid content: only someone who may read the grid gets them (facility admins: any image)."""
    if is_admin():
        return True
    gr = image_grid(name)
    return bool(gr) and can_read(gr)


def image_file(name, base=None):
    """Full path of an image given its image_name()."""
    return os.path.join(base or image_dir(), *name.split("/"))


def image_exists(stored_path):
    name = image_name(stored_path)
    return bool(name) and os.path.isfile(image_file(name))


def is_viewable(name):
    return os.path.splitext(name or "")[1].lower() in VIEWABLE


def safe_ext(filename):
    ext = os.path.splitext(filename or "")[1].lower()
    return ext if ext in UPLOADABLE else None


def cache_file(kind, name, base=None):
    return os.path.join(base or image_dir(), kind, *name.split("/"))


def preview_file(name):
    """Path of a browser-viewable version of an image (generated for TIFF/MRC kept by older versions)."""
    src = image_file(name)
    if is_viewable(name):
        return src
    dst = cache_file(".previews", name + ".png")
    if not os.path.isfile(dst) or os.path.getmtime(dst) < os.path.getmtime(src):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        convert_to_png(src, dst)
    return dst


def convert_to_png(src, dst, max_side=4096):
    """Legacy previews for TIFF/MRC files stored by earlier versions."""
    im = _to_8bit(src)
    im.thumbnail((max_side, max_side))
    im.save(dst, "PNG", optimize=True)


def _sum_frames(frames):
    """Add up a movie's frames (an iterable of 2-D arrays) without holding them all in memory."""
    import numpy as np
    total = None
    for fr in frames:
        fr = np.asarray(fr, dtype=np.float32)
        total = fr.copy() if total is None else total + fr
    return total


def _read_eer(src):
    """An EER movie (Falcon 4/4i counting mode): every frame holds a few electron events, so the frames are summed
    into one image, as motion correction would before alignment."""
    import tifffile
    with tifffile.TiffFile(src) as t:
        total = _sum_frames(page.asarray() for page in t.pages)
    # 2 x 2 binning: a raw sum is grainy at full (4K) size; binned it reads like the microscope's preview
    h, w = (total.shape[0] // 2) * 2, (total.shape[1] // 2) * 2
    return total[:h, :w].reshape(h // 2, 2, w // 2, 2).sum(axis=(1, 3))


def _read_tiff(src):
    """A TIFF as a float array (greyscale; frames of a movie are summed) or, for an RGB picture, None."""
    import numpy as np
    import tifffile
    with tifffile.TiffFile(src) as t:
        pages = t.pages
        first = pages[0]
        if first.samplesperpixel > 1:  # colour picture or screenshot: let Pillow handle it
            return None
        if len(pages) == 1:
            arr = first.asarray()
            return np.asarray(arr[0] if arr.ndim == 3 else arr, dtype=np.float32)
        return _sum_frames(p.asarray() for p in pages)


def _read_mrc(src):
    """An MRC image, movie (frames summed) or volume (middle slice) as a float array."""
    import numpy as np
    import mrcfile
    with mrcfile.mmap(src, permissive=True) as m:
        data = m.data
        if data.ndim == 2:
            arr = np.asarray(data, dtype=np.float32)
        elif m.is_volume():  # a tomogram or map: its middle slice
            arr = np.asarray(data[data.shape[0] // 2], dtype=np.float32)
        else:  # a stack of movie frames
            arr = _sum_frames(data[i] for i in range(data.shape[0]))
    return np.flipud(arr)  # MRC origin is bottom-left


def _to_8bit(src):
    """Open PNG/TIFF/MRC/EER (8/16-bit, float, movies) as an 8-bit RGB or greyscale image (contrast-stretched)."""
    import numpy as np
    from PIL import Image

    ext = os.path.splitext(src)[1].lower()
    arr = im = None
    if ext == ".eer":
        arr = _read_eer(src)
    elif ext == ".mrc":
        arr = _read_mrc(src)
    elif ext in (".tif", ".tiff"):
        try:
            arr = _read_tiff(src)
        except Exception:
            arr = None  # tifffile can't read it: try Pillow below
    if arr is None:
        im = Image.open(src)
        im.seek(0)
        if im.mode.startswith(("I", "F")):  # 16-bit / 32-bit integer or float greyscale
            arr = np.asarray(im, dtype=np.float32)
            im = None
        else:
            im = im.convert("L" if im.mode in ("L", "LA", "1") else "RGB")
    if im is None:
        finite = arr[np.isfinite(arr)]
        lo, hi = (np.percentile(finite, (0.5, 99.5)) if finite.size else (0.0, 1.0))
        if hi <= lo:
            hi = lo + 1
        arr = np.nan_to_num((np.clip(arr, lo, hi) - lo) / (hi - lo) * 255)
        im = Image.fromarray(arr.astype(np.uint8), "L")
    return im


def save_image(file_storage, grid_id, base_name):
    """Store an upload as <grid folder>/<base_name>.jpg and return the path string kept in the DB.
    JPGs are stored byte-for-byte; PNG/TIFF/MRC/EER are converted to JPG (quality 92; movies are summed first).
    The upload is written to a temporary file and checked first, so a broken or mislabelled file never replaces
    a good image."""
    from PIL import Image

    ext = safe_ext(file_storage.filename)
    if not ext:
        abort(400, f"Only {FORMATS} images are accepted.")
    folder = grid_folder(grid_id)
    os.makedirs(os.path.join(image_dir(), folder), exist_ok=True)
    name = folder + "/" + secure_filename(base_name + ".jpg")
    dst = image_file(name)
    tmp_in = os.path.join(image_dir(), folder, secure_filename(f".upload-{os.urandom(6).hex()}{ext}"))
    tmp_out = tmp_in + ".jpg"
    file_storage.save(tmp_in)
    try:
        if ext in (".jpg", ".jpeg"):
            # A real JPEG (phones save multi-picture JPEGs as "MPO"), not just a file named .jpg.
            try:
                with Image.open(tmp_in) as im:
                    if im.format not in ("JPEG", "MPO"):
                        raise ValueError(im.format)
                    im.verify()
            except Image.DecompressionBombError:
                # a huge atlas montage: Pillow won't open it by default, but it's stored as-is anyway
                with open(tmp_in, "rb") as fh:
                    if fh.read(3) != b"\xff\xd8\xff":
                        raise
            os.replace(tmp_in, dst)
        else:
            _to_8bit(tmp_in).save(tmp_out, "JPEG", quality=92, optimize=True)
            os.replace(tmp_out, dst)
    except Exception:
        abort(400, f"Could not read '{file_storage.filename}' as an image.")
    finally:
        for t in (tmp_in, tmp_out):
            if os.path.isfile(t):
                os.remove(t)
    drop_derived(name)
    return "uploaded_images/" + name


def drop_derived(name, base=None):
    """Remove cached thumbnail/preview so they are rebuilt from the new file."""
    for p in (cache_file(".thumbs", name + ".jpg", base), cache_file(".previews", name + ".png", base)):
        if os.path.isfile(p):
            try:
                os.remove(p)
            except OSError:
                pass


def delete_image(stored_path):
    """Remove an image and its cached copies; a grid folder left empty goes too."""
    name = image_name(stored_path)
    if not name:
        return
    for p in (image_file(name), cache_file(".thumbs", name + ".jpg"), cache_file(".previews", name + ".png")):
        if os.path.isfile(p):
            try:
                os.remove(p)
            except OSError:
                pass
        if "/" in name:
            try:
                os.rmdir(os.path.dirname(p))  # only succeeds when empty
            except OSError:
                pass


def move_images_into_grid_folders(db, base):
    """Upgrade from versions that kept every image directly in the image folder: move each grid's images into
    <image folder>/<GRID-ID>/ and update the paths in the DB. Safe to run at every start (does nothing once done)
    and to re-run after an interruption: a path whose file already sits in the grid folder is just updated."""
    moved = 0

    def relocate(stored, gid):
        nonlocal moved
        name = image_name(stored)
        if not name or "/" in name:
            return stored
        new = grid_folder(gid) + "/" + name
        src, dst = image_file(name, base), image_file(new, base)
        if os.path.isfile(src) and not os.path.exists(dst):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.replace(src, dst)
            drop_derived(name, base)
            moved += 1
        return "uploaded_images/" + new if os.path.isfile(dst) else stored

    rows = db.execute("SELECT grid_id, atlas_path, screening_images FROM grids").fetchall()
    for gid, atlas, raw in rows:
        new_atlas = relocate(atlas, gid) if atlas else atlas
        tree = load_json(raw, {})
        changed = new_atlas != atlas
        if tree:
            for sq in tree.get("squares", []):
                items = [(sq, "square_path")]
                for hole in sq.get("holes", []):
                    items += [(hole, "hole_path"), (hole, "exposure_path")]
                    items += [(x, "exposure_path") for x in hole.get("exposures", [])]
                for obj, key in items:
                    if obj.get(key):
                        new = relocate(obj[key], gid)
                        changed |= new != obj[key]
                        obj[key] = new
        if changed:
            db.execute("UPDATE grids SET atlas_path=?, screening_images=? WHERE grid_id=?",
                       (new_atlas, json.dumps(tree) if tree else raw, gid))
    # session grid-square maps are found by name (<GRID>_session_<id>_map.jpg), not stored in the DB
    for (gid,) in db.execute("SELECT DISTINCT grid_id FROM daq_sessions").fetchall():
        prefix = f"{gid}_session_"
        for f in os.listdir(base):
            if f.startswith(prefix) and re.fullmatch(r"\d+_map\.(jpg|png)", f[len(prefix):]):
                relocate(f, gid)
    db.commit()
    return moved


def grid_image_paths(grid):
    """Every image file referenced by a grid (atlas, screening tree, session maps)."""
    paths = [grid.get("atlas_path")]
    tree = load_json(grid.get("screening_images"), {})
    for sq in tree.get("squares", []):
        paths.append(sq.get("square_path"))
        for hole in sq.get("holes", []):
            paths.append(hole.get("hole_path"))
            paths.append(hole.get("exposure_path"))
            paths += [e.get("exposure_path") for e in hole.get("exposures", [])]
    folder = grid_folder(grid["grid_id"])
    for sid in grid_sessions(grid["grid_id"]):
        for ext in (".jpg", ".png"):
            name = f"{grid['grid_id']}_session_{sid}_map{ext}"
            paths += [f"{folder}/{name}", name]  # in the grid folder, or where older versions kept it
    return [p for p in paths if p]
