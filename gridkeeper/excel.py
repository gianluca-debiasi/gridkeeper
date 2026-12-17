"""Excel/CSV export (one row per DAQ session), import template and bulk import."""
import csv
import io
import json

from flask import g
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from . import core
from . import gridtypes
from .db import get_db, now

# Who owns a grid isn't a column: grids are registered to the person uploading the file.
CORE = ["Grid ID", "Sample Name", "Status", "Storage Box No.", "Slot Position", "Puck ID", "Puck Position",
        "Freezing Date"]
GRID_COLS = {"Grid Film": "film", "Hole Pattern": "hole", "Grid Metal": "metal", "Mesh Number": "mesh"}
METHOD_COL = "Vitrification Method"
# the conditions of the other vitrification methods (plunge freezing's are the blot columns): column -> parameter key
METHOD_COLS = {"Dispense Volume (nL)": "dispense_nl", "Dispense-to-Plunge Time (ms)": "wick_ms",
               "Pin Standoff (µm)": "standoff_um", "Printing Speed (mm/s)": "print_speed",
               "Printing Passes": "print_passes", "Glow Discharge / Plasma (s)": "glow_discharge_s"}
# SPA / cryo-ET, and the cryo-ET details (column -> TOMO_FIELDS entry)
MODE_COL, TSAMPLE_COL = "Mode", "Cryo-ET Sample"
TOMO_COLS = {("For FIB Milling" if f[3] == "bool" else f[2]): f for f in core.TOMO_FIELDS}
FREEZE = [MODE_COL, METHOD_COL, "Grid Mesh Type", *GRID_COLS, "Buffer Composition", "Conc (mg/mL)",
          "Detergent / Additive", "Blot Time (s)", "Blot Force", "Humidity (%)", *METHOD_COLS,
          TSAMPLE_COL, *TOMO_COLS, "Freezing Notes"]
# cryo-ET screening (column -> TOMO_SCREEN entry), kept in the grid's parameters under "tomo_screen"
TOMO_SCREEN_COLS = {f[1]: f for f in core.TOMO_SCREEN}
SCREEN = ["Observed Ice Quality", "Screening Notes", *TOMO_SCREEN_COLS]
# DAQ column -> session field key
DAQ = {
    "Dataset Collection ID": None, "Microscope Used": "microscopy_type", "Pixel Size (Å/px)": "pixel_size",
    "Magnification": "magnification", "Total Dose (e⁻/Å²)": "dose", "Defocus Range (µm)": "defocus",
    "Spherical Aberration (mm)": "cs", "Tilt Angle (°)": "tilt_angle", "Acquisition Time (s)": "acquisition_time",
    "File Type": "file_type", "Frames per Movie": "frames", "Exposures/Hole": "aq_per_hole", "Total Exposures Saved": "aq_total",
    "Raw Data Path": "raw_data_path", "Processing Path": "proc_data_path", "DAQ Session Notes": "notes",
    "Collection Software": "software", "Tilt Range (°)": "tilt_range", "Tilt Step (°)": "tilt_step",
    "Tilt Scheme": "tilt_scheme", "Dose per Tilt (e⁻/Å²)": "dose_per_tilt", "Tilt Series Collected": "n_tilt_series",
    "Tomograms Reconstructed": "n_tomograms",
    "Outcome": "outcome", "Final Particles": "particles", "Resolution (Å)": "resolution", "Symmetry": "symmetry",
    "Final Map / Result Path": "result_path",
}
HEADERS = CORE + FREEZE + SCREEN + list(DAQ)
# Export-only (set by the app, ignored on import, not in the import template)
# (grids.uid, the permanent unique ID, stays internal: it isn't shown or exported)
DATES = {"Owner (info)": "author", "Date Created (UTC)": "created_at", "Last Modified (UTC)": "updated_at",
         "Date Discarded (UTC)": "discarded_at"}
EXPORT_HEADERS = HEADERS + list(DATES)
FREEZE_KEYS = {"Grid Mesh Type": "grid_mesh", "Buffer Composition": "buffer_conditions", "Conc (mg/mL)": "concentration",
               "Detergent / Additive": "detergent", "Blot Time (s)": "blot_time",
               "Blot Force": "blot_force", "Humidity (%)": "humidity", **METHOD_COLS, "Freezing Notes": "freezing_notes"}
MODE_BY_NAME = {"spa": "spa", "cryo-et": "tomo", "cryoet": "tomo", "cryo et": "tomo", "tomo": "tomo",
                "tomography": "tomo", "et": "tomo"}
TSAMPLE_BY_NAME = {**{label.lower(): k for k, label in core.TOMO_SAMPLES.items()}, **{k: k for k in core.TOMO_SAMPLES},
                   "cells": "cells", "purified": "purified"}
YES = ("yes", "y", "true", "1", "x")
METHOD_BY_NAME = {**{m["label"].lower(): k for k, m in core.VITRIFICATION.items()}, **{k: k for k in core.VITRIFICATION}}
FONT = "Segoe UI"
BANDS = [(len(CORE), "2C3E50"), (len(FREEZE), "16A085"), (len(SCREEN), "2980B9"), (len(DAQ), "8E44AD")]
COL = {h: get_column_letter(i) for i, h in enumerate(HEADERS, start=1)}


def _freeze_cell(h, p, gtype):
    """A grid's value in one of the freezing columns (export)."""
    tomo = core.mode_of(p) == "tomo"
    if h == MODE_COL:
        return core.MODES[core.mode_of(p)]["label"]
    if h == METHOD_COL:
        return core.VITRIFICATION[core.method_of(p)]["label"]
    if h in GRID_COLS:
        return gtype.get(GRID_COLS[h], "")
    if h == TSAMPLE_COL:
        return core.TOMO_SAMPLES[core.tomo_sample_of(p)] if tomo else ""
    if h in TOMO_COLS:
        x = p.get(TOMO_COLS[h][0]) if tomo else None
        return ("Yes" if x else "") if TOMO_COLS[h][3] == "bool" else "" if x is None else x
    return p.get(FREEZE_KEYS[h], "")


def _tomo_value(f, raw):
    """A cryo-ET cell from a file, as stored (None if it can't be read)."""
    if f[3] == "bool":
        return raw.lower() in YES
    if f[3] == "number":
        return core.to_float(raw, None)
    if f[3] == "choice":
        return next((o for o in core.BLOT_SIDES if o.lower() == raw.lower()), None)
    return " ".join(raw.split())


def _rows(grids, sessions_by_grid):
    """Yield one list per (grid, session); grids without sessions get one row with empty DAQ."""
    cat = core.grid_catalog()
    for gr in grids:
        p = core.load_json(gr.get("parameters"), {})
        gtype = gridtypes.from_params(p, cat)
        loc = core.location_of(gr, p)
        puck = core.puck_of(*loc[:2]) if loc else None  # where the grid's box is stored (blank: in its falcon)
        base = [str(gr["grid_id"]), gr.get("sample_name") or "", gr.get("status") or "New",
                gr["grid_box_id"] if gr.get("grid_box_id") is not None else "",
                gr["slot_number"] if gr.get("slot_number") is not None else "",
                puck[0] if puck else "", puck[1] if puck else "", gr.get("frozen_on") or ""]
        base += [_freeze_cell(h, p, gtype) for h in FREEZE]
        ts = p.get("tomo_screen") or {}
        base += [gr.get("ice_quality") or "Not Screened Yet", gr.get("notes") or "",
                 *[ts.get(f[0], "") for f in TOMO_SCREEN_COLS.values()]]
        dates = [gr.get(k) or "" if k == "author" else _ts(gr.get(k))
                 for k in DATES.values()]
        sessions = sessions_by_grid.get(gr["grid_id"]) or [None]
        for s in sessions:
            if s is None:
                yield base + [""] * len(DAQ) + dates
            else:
                sid, params = s
                yield base + [int(sid)] + [params.get(k, "") for k in list(DAQ.values())[1:]] + dates


def _ts(v):
    """'2026-11-27T19:53:45Z' -> '2026-11-27 19:53' (blank when not recorded)."""
    return str(v)[:16].replace("T", " ") if v else ""


def _header(ws, export=False):
    ws.append(EXPORT_HEADERS if export else HEADERS)
    font = Font(name=FONT, size=11, bold=True, color="FFFFFF")
    col = 1
    for width, color in BANDS + ([(len(DATES), "7F8C8D")] if export else []):
        fill = PatternFill(start_color=color, end_color=color, fill_type="solid")
        for c in range(col, col + width):
            cell = ws.cell(row=1, column=c)
            cell.font, cell.fill = font, fill
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        col += width
    ws.row_dimensions[1].height = 30
    ws.freeze_panes = "B2"


def _to_bytes(wb):
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def export_xlsx(grids, sessions_by_grid):
    wb = Workbook()
    ws = wb.active
    ws.title = "Grid Registry Master"
    _header(ws, export=True)
    data_font = Font(name=FONT, size=10, color="000000")
    side = Side(border_style="thin", color="D3D3D3")
    border = Border(left=side, right=side, top=side, bottom=side)
    for r_idx, row in enumerate(_rows(grids, sessions_by_grid), start=2):
        ws.append(row)
        for c_idx in range(1, len(EXPORT_HEADERS) + 1):
            cell = ws.cell(row=r_idx, column=c_idx)
            if cell.data_type == "f":  # text typed by a user that starts with "=": keep it text, never a formula
                cell.data_type = "s"
            cell.font, cell.border = data_font, border
            num = isinstance(cell.value, (int, float))
            cell.alignment = Alignment(horizontal="right" if num else "left", vertical="center")
    for col in ws.columns:
        width = max((len(line) for c in col if c.value for line in str(c.value).split("\n")), default=0)
        ws.column_dimensions[get_column_letter(col[0].column)].width = min(max(width + 3, 13), 60)
    return _to_bytes(wb)


FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(v):
    """Spreadsheets run a CSV cell starting with = + - @ as a formula. A leading ' makes them show it as
    text; the importer drops that ' again (see _s)."""
    return "'" + v if isinstance(v, str) and v.startswith(FORMULA_START) else v


def export_csv(grids, sessions_by_grid):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(EXPORT_HEADERS)
    w.writerows([_csv_safe(v) for v in row] for row in _rows(grids, sessions_by_grid))
    return io.BytesIO(buf.getvalue().encode("utf-8-sig"))  # BOM so Excel detects UTF-8 (Å, µ)


# ---------------------------------------------------------------- field rules
# One rule set for both the import template (Excel drop-downs / limits) and the importer (which
# rejects a file that breaks them), mirroring what the Freezing, Screening and Acquisition tabs allow.
NOT_SCREENED = "Not Screened Yet"
TEMPLATE_ROWS = 1000
# older exports/templates (an old "Dilution Factor" column is ignored: the app no longer records it)
LEGACY_HEADERS = {"Detergent": "Detergent / Additive", "Blotting Detergent": "Detergent / Additive"}
LEGACY_ICE = {"Crystalline/Devitrified": "Usable"}       # renamed ice grade (schema v6)


def choices():
    """Allowed values for the list columns (live: users and the admin's grid catalog)."""
    cat = core.grid_catalog()
    return {
        "Status": list(core.STATUSES),
        METHOD_COL: [m["label"] for m in core.VITRIFICATION.values()],
        MODE_COL: [m["label"] for m in core.MODES.values()],
        TSAMPLE_COL: list(core.TOMO_SAMPLES.values()),
        "Blotting Side": list(core.BLOT_SIDES),
        "For FIB Milling": ["Yes", "No"],
        "Grid Film": [f["name"] for f in cat["films"]] + [gridtypes.OTHER],
        "Hole Pattern": list(cat["holes"]),
        "Grid Metal": list(cat["metals"]),
        "Mesh Number": list(cat["meshes"]),
        "Observed Ice Quality": [NOT_SCREENED] + list(core.ICE_OPTS),
        **{h: [o for o in f[3] if o] for h, f in TOMO_SCREEN_COLS.items() if f[2] == "choice"},
        "Tilt Scheme": [o for o in core.TILT_SCHEMES if o],
        "Microscope Used": list(core.MICRO_OPTS),
        "File Type": list(core.FILE_TYPE_OPTS),
        "Outcome": [o for o in core.OUTCOME_OPTS if o],
        "Puck ID": core.known_pucks(),
    }


# header -> (kind, min, max, required, help). kind: list | whole | decimal | date | text | derived
RULES = {
    "Grid ID": ("text", None, None, True, "Initials-Box-Slot, e.g. AB-3-2. Repeat it on several rows for several sessions."),
    "Sample Name": ("text", None, None, True, "Protein / sample name (required)."),
    "Status": ("list", None, None, False, "Workflow status. Blank = New."),
    "Storage Box No.": ("whole", 1, None, False, "Box number, 1 or more (new grids only; use Move to relocate existing ones)."),
    "Slot Position": ("whole", 1, 4, False, "Slot in the box, 1 to 4."),
    "Puck ID": ("list", None, None, False, "Puck the grid's box is stored in (e.g. SA006). Blank = loose in its "
                "falcon. Places a box that isn't in a puck yet; use Move to move a box between pucks."),
    "Puck Position": ("whole", 1, 12, False, "Position in the puck, 1 to 12: left to right, top to bottom."),
    "Freezing Date": ("date", None, None, False, "Day the grid was plunge-frozen (not in the future)."),
    "Grid Mesh Type": ("derived", None, None, False,
                       "Built from Film/Hole/Metal/Mesh. Only needed when Grid Film is 'Other': describe the grid here."),
    "Grid Film": ("list", None, None, True, "Film / product line from the grid catalog, or Other."),
    "Hole Pattern": ("list", None, None, False, "Hole pattern from the catalog (required unless Grid Film is Other)."),
    "Grid Metal": ("list", None, None, False, "Grid metal from the catalog. Some films allow only certain metals."),
    "Mesh Number": ("list", None, None, False, "Mesh number from the catalog (optional)."),
    "Buffer Composition": ("text", None, None, True, "Buffer composition (required)."),
    "Conc (mg/mL)": ("decimal", 0, None, False, "Protein concentration in mg/mL, 0 or more."),
    METHOD_COL: ("list", None, None, False, "Plunge Freezing (blotting), Blotless or Jet Vitrification. Blank = Plunge "
                                             "Freezing. Fill in only that method's conditions."),
    "Detergent / Additive": ("text", None, None, False, "Detergent or additive put into the sample just before "
                                                       "vitrification. Blank = None."),
    "Blot Time (s)": ("decimal", 0, None, False, "Blot time in seconds, 0 or more."),
    "Blot Force": ("decimal", None, None, False, "Blot force (any number)."),
    "Humidity (%)": ("decimal", 0, 100, False, "Relative humidity, 0 to 100 % (plunge freezing and blotless)."),
    "Dispense Volume (nL)": ("decimal", 0, None, False, "Blotless: sample volume dispensed onto the grid, in nL."),
    "Dispense-to-Plunge Time (ms)": ("decimal", 0, None, False, "Blotless: time from dispensing to plunging, in ms."),
    "Pin Standoff (µm)": ("decimal", 0, None, False, "Jet vitrification: pin-to-grid distance while printing, in µm."),
    "Printing Speed (mm/s)": ("decimal", 0, None, False, "Jet vitrification: printing speed, in mm/s."),
    "Printing Passes": ("whole", 1, None, False, "Jet vitrification: number of printing passes."),
    "Glow Discharge / Plasma (s)": ("decimal", 0, None, False, "Blotless or jet vitrification: glow discharge or "
                                                              "plasma treatment of the grid, in s."),
    MODE_COL: ("list", None, None, False, "SPA (single-particle analysis) or Cryo-ET (tomography). Blank = SPA. "
                                          "Cryo-ET grids are always plunge frozen; the cryo-ET columns are only read "
                                          "for Cryo-ET grids."),
    TSAMPLE_COL: ("list", None, None, False, "Cryo-ET: Purified / in vitro or Cells on grid. Blank = Purified / in vitro."),
    "Fiducials": ("text", None, None, False, "Cryo-ET: gold beads added for alignment, e.g. 10 nm BSA-gold, 1:10."),
    "Blotting Side": ("list", None, None, False, "Cryo-ET, plunge freezing: Both, Front or Back. Blank = Both."),
    "Fluorescent Label": ("text", None, None, False, "Cryo-ET: label for correlative light microscopy, e.g. GFP."),
    "For FIB Milling": ("list", None, None, False, "Cryo-ET: Yes if the grid will be FIB-milled into lamellae."),
    "Cell Line / Organism": ("text", None, None, False, "Cryo-ET, cells on grid: e.g. HeLa, S. cerevisiae."),
    "Grid Coating": ("text", None, None, False, "Cryo-ET, cells on grid: e.g. fibronectin, poly-L-lysine."),
    "Seeding Density": ("text", None, None, False, "Cryo-ET, cells on grid: e.g. 20 000 cells per grid."),
    "Time on Grid (h)": ("decimal", 0, None, False, "Cryo-ET, cells on grid: hours the cells grew on the grid."),
    "Treatment": ("text", None, None, False, "Cryo-ET, cells on grid: e.g. 1 µM drug for 2 h."),
    "Cryoprotectant": ("text", None, None, False, "Cryo-ET, cells on grid: e.g. 10% glycerol."),
    "Observed Ice Quality": ("list", None, None, False, "Ice quality from Screening. Blank = Not Screened Yet."),
    "Cell Coverage": ("list", None, None, False, "Cryo-ET screening, cells on grid: how the cells are spread."),
    "Fiducial Distribution": ("list", None, None, False, "Cryo-ET screening: enough gold beads around the targets?"),
    "Fluorescence (CLEM)": ("list", None, None, False, "Cryo-ET screening: cryo-fluorescence check of the label."),
    "Lamellae Milled": ("whole", 0, None, False, "Cryo-ET, FIB milling: number of usable lamellae."),
    "Lamella Thickness (nm)": ("decimal", 0, None, False, "Cryo-ET, FIB milling: final lamella thickness in nm."),
    "FIB Instrument": ("text", None, None, False, "Cryo-ET, FIB milling: e.g. Aquilos 2, Arctis."),
    "Collection Software": ("text", None, None, False, "Cryo-ET: e.g. SerialEM + PACEtomo, Tomo 5."),
    "Tilt Range (°)": ("text", None, None, False, "Cryo-ET: e.g. -60 to +60."),
    "Tilt Step (°)": ("decimal", 0, None, False, "Cryo-ET: tilt increment in degrees."),
    "Tilt Scheme": ("list", None, None, False, "Cryo-ET: Dose-symmetric, Bidirectional or Unidirectional."),
    "Dose per Tilt (e⁻/Å²)": ("decimal", 0, None, False, "Cryo-ET: dose on each tilted image."),
    "Tilt Series Collected": ("whole", 0, None, False, "Cryo-ET: number of tilt series."),
    "Tomograms Reconstructed": ("whole", 0, None, False, "Cryo-ET: number of tomograms reconstructed."),
    "Dataset Collection ID": ("whole", 1, None, False, "Leave blank to get a new ID. IDs are unique across all grids."),
    "Microscope Used": ("list", None, None, False, "Microscope."),
    "Pixel Size (Å/px)": ("decimal", 0, None, False, "Pixel size in Å/px, 0 or more."),
    "Magnification": ("whole", 0, None, False, "Magnification, a whole number."),
    "Total Dose (e⁻/Å²)": ("decimal", 0, None, False, "Total dose in e⁻/Å², 0 or more."),
    "Spherical Aberration (mm)": ("decimal", 0, None, False, "Cs in mm, 0 or more."),
    "Tilt Angle (°)": ("decimal", -90, 90, False, "Stage tilt, −90 to 90°."),
    "Acquisition Time (s)": ("decimal", 0, None, False, "Acquisition time in seconds, 0 or more."),
    "File Type": ("list", None, None, False, "Movie file type."),
    "Frames per Movie": ("whole", 0, None, False, "Frames (fractions) saved per movie, a whole number."),
    "Exposures/Hole": ("whole", 0, None, False, "Exposures per hole, a whole number."),
    "Total Exposures Saved": ("whole", 0, None, False, "Total exposures saved, a whole number."),
    "Outcome": ("list", None, None, False, "Processing outcome."),
    "Final Particles": ("whole", 0, None, False, "Final particle count, a whole number."),
    "Resolution (Å)": ("decimal", 0, None, False, "Final resolution in Å."),
}
GRID_LEVEL = set(CORE) | set(FREEZE) | set(SCREEN)  # one value per grid (taken from its first row)


def _fmt_limit(v):
    return f"{v:g}" if isinstance(v, (int, float)) else str(v)


def check_value(header, raw, opts):
    """None if `raw` (stripped, non-empty text) is allowed in `header`, else a short reason."""
    kind, lo, hi, _, _ = RULES.get(header, ("text", None, None, False, ""))
    if kind == "list":
        allowed = opts.get(header, [])
        if header == "Observed Ice Quality":
            raw = LEGACY_ICE.get(raw, raw)
        if header == METHOD_COL:
            return None if raw.lower() in METHOD_BY_NAME else "must be one of: " + ", ".join(allowed)
        if header == MODE_COL:
            return None if raw.lower() in MODE_BY_NAME else "must be one of: " + ", ".join(allowed)
        if header == TSAMPLE_COL:
            return None if raw.lower() in TSAMPLE_BY_NAME else "must be one of: " + ", ".join(allowed)
        if header in ("Blotting Side", "For FIB Milling"):
            ok = raw.lower() in [a.lower() for a in allowed] or (header == "For FIB Milling" and raw.lower() in YES)
            return None if ok else "must be one of: " + ", ".join(allowed)
        if header == "Outcome":
            raw = core.LEGACY_OUTCOME.get(raw.lower(), raw)
        if header == "Puck ID":
            if not core.puck_id(raw):
                return "must be two letters and three digits, e.g. SA006"
            return None if core.puck_id(raw) in allowed else "is not a known puck (an admin adds pucks in the Admin panel)"
        return None if raw in allowed else "must be one of: " + ", ".join(allowed)
    if kind in ("whole", "decimal"):
        f = core.to_float(raw, None)
        if f is None:
            return "must be a number"
        if kind == "whole" and not float(f).is_integer():
            return "must be a whole number"
        if lo is not None and f < lo:
            return f"must be at least {_fmt_limit(lo)}"
        if hi is not None and f > hi:
            return f"must be at most {_fmt_limit(hi)}"
        return None
    if kind == "date":
        d = core.parse_date(raw)
        if not d:
            return "must be a date (YYYY-MM-DD)"
        return "is in the future" if d > core.today() else None
    return None


def _current_values(gids):
    """For grids that already exist: the list values they hold now, which stay acceptable on re-import even if
    the owner's account or a grid-type option has since been removed."""
    out, cat = {}, core.grid_catalog()
    for gid in gids:
        gr = core.fetch_grid(gid) or core.fetch_grid(gid, deleted=True)
        if gr:
            gt = gridtypes.from_params(core.load_json(gr.get("parameters"), {}), cat)
            out[gid] = {"Grid Film": gt.get("film", ""),
                        "Hole Pattern": gt.get("hole", ""), "Grid Metal": gt.get("metal", ""),
                        "Mesh Number": gt.get("mesh", "")}
    return out


def validate_rows(rows, opts):
    """Every problem in the file as (spreadsheet row, column, value, reason)."""
    problems = []
    restricted = {f["name"]: f.get("metals") or [] for f in core.grid_catalog()["films"]}
    current = _current_values({_s(r, "Grid ID") for r in rows if _s(r, "Grid ID")})
    seen_grid = set()
    for n, row in enumerate(rows, start=2):  # row 1 is the header
        gid = _s(row, "Grid ID")
        if not gid and not any(_s(row, h) for h in row):
            continue  # empty line
        first_of_grid = gid not in seen_grid
        seen_grid.add(gid)
        is_new = gid not in current
        for header, (kind, _, _, required, _) in RULES.items():
            if kind == "derived":
                continue
            if header not in row:
                # a missing column keeps an existing grid's value, but a new grid has no value to keep
                if is_new and required and first_of_grid and \
                        not (header == "Grid Film" and _s(row, "Grid Mesh Type")):
                    problems.append((n, header, "", "is required for new grids, but the column is missing"))
                continue
            if header in GRID_LEVEL and not first_of_grid:
                continue  # grid columns are read from the grid's first row only
            if header in ("Puck ID", "Puck Position") and not is_new:
                continue  # an update never moves a box (like Storage Box No.): an old export's puck is ignored
            raw = _s(row, header)
            if not raw:
                if required and not (header == "Grid Film" and _s(row, "Grid Mesh Type")):
                    problems.append((n, header, "", "is required"))
                continue
            keep = current.get(gid, {}).get(header)
            if keep and raw.lower() == keep.lower():
                continue  # unchanged value of an existing grid
            reason = check_value(header, raw, opts)
            if reason:
                problems.append((n, header, raw, reason))
        if first_of_grid:
            film, hole, metal = _s(row, "Grid Film"), _s(row, "Hole Pattern"), _s(row, "Grid Metal")
            if film and film != gridtypes.OTHER and "Hole Pattern" in row and not hole:
                problems.append((n, "Hole Pattern", "", "is required unless Grid Film is Other"))
            if film == gridtypes.OTHER and not _s(row, "Grid Mesh Type"):
                problems.append((n, "Grid Mesh Type", "", "describe the grid when Grid Film is Other"))
            if is_new and bool(_s(row, "Puck ID")) != bool(_s(row, "Puck Position")):
                missing = "Puck Position" if _s(row, "Puck ID") else "Puck ID"
                problems.append((n, missing, "", "Puck ID and Puck Position go together: fill in both or neither"))
            unchanged = metal == current.get(gid, {}).get("Grid Metal")
            if metal and restricted.get(film) and metal not in restricted[film] and not unchanged:
                problems.append((n, "Grid Metal", metal, f"{film} grids only come in " + ", ".join(restricted[film])))
    return problems


# ---------------------------------------------------------------- import template
def _dv(ws, header, rule_kw, title, prompt, error):
    dv = DataValidation(allow_blank=True, showErrorMessage=True, showInputMessage=True, errorStyle="stop", **rule_kw)
    dv.error, dv.errorTitle = error[:255], ("Invalid " + title)[:32]
    dv.prompt, dv.promptTitle = prompt[:255], title[:32]
    ws.add_data_validation(dv)
    dv.add(f"{COL[header]}2:{COL[header]}{TEMPLATE_ROWS + 1}")


def _allowed_text(header, kind, lo, hi, opts):
    if kind == "list":
        return ", ".join(opts.get(header, [])) or "—"
    if kind in ("whole", "decimal"):
        word = "whole number" if kind == "whole" else "number"
        if lo is not None and hi is not None:
            return f"{word} {_fmt_limit(lo)} to {_fmt_limit(hi)}"
        return f"{word} ≥ {_fmt_limit(lo)}" if lo is not None else word
    return {"date": "date, not in the future", "derived": "(filled in by the app)"}.get(kind, "free text")


def import_template():
    wb = Workbook()
    ws = wb.active
    ws.title = "Grid Import Template"
    _header(ws)
    opts = choices()

    # List values live on a hidden sheet (Excel caps inline lists at 255 characters).
    lists = wb.create_sheet("Lists")
    for i, (header, values) in enumerate(opts.items(), start=1):
        col = get_column_letter(i)
        lists.cell(row=1, column=i, value=header)
        for r, v in enumerate(values, start=2):
            lists.cell(row=r, column=i, value=v)
        if values:
            _dv(ws, header, {"type": "list", "formula1": f"Lists!${col}$2:${col}${len(values) + 1}"},
                header, RULES[header][4], "Choose a value from the drop-down list.")
    lists.sheet_state = "hidden"

    for header, (kind, lo, hi, _, help_) in RULES.items():
        if kind not in ("whole", "decimal", "date"):
            continue
        if kind == "date":  # 2000-01-01 .. today
            rule = {"type": "date", "operator": "between", "formula1": "36526", "formula2": "TODAY()"}
        elif lo is not None and hi is not None:
            rule = {"type": kind, "operator": "between", "formula1": str(lo), "formula2": str(hi)}
        elif lo is not None:
            rule = {"type": kind, "operator": "greaterThanOrEqual", "formula1": str(lo)}
        else:
            rule = {"type": kind, "operator": "between", "formula1": "-1000000", "formula2": "1000000"}
        _dv(ws, header, rule, header, help_, help_)

    # Required columns get a red header; app-filled columns are grey.
    req_fill = PatternFill(start_color="C0392B", end_color="C0392B", fill_type="solid")
    derived_fill = PatternFill(start_color="7F8C8D", end_color="7F8C8D", fill_type="solid")
    for header, (kind, _, _, required, _) in RULES.items():
        if required:
            ws[f"{COL[header]}1"].fill = req_fill
        elif kind == "derived":
            ws[f"{COL[header]}1"].fill = derived_fill
    for col in ws.columns:
        ws.column_dimensions[get_column_letter(col[0].column)].width = 18

    # Instructions: every column, what it accepts, and whether it's required.
    info = wb.create_sheet("Instructions", 0)
    info.append(["Column", "Required", "Allowed values", "Notes"])
    for c in info[1]:
        c.font = Font(name=FONT, bold=True, color="FFFFFF")
        c.fill = PatternFill(start_color="2C3E50", end_color="2C3E50", fill_type="solid")
    for header in HEADERS:
        kind, lo, hi, required, help_ = RULES.get(header, ("text", None, None, False, "Free text."))
        info.append([header, "yes" if required else "", _allowed_text(header, kind, lo, hi, opts), help_])
    for letter, width in zip("ABCD", (26, 10, 60, 70)):
        info.column_dimensions[letter].width = width
    for row in info.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    info.append([])
    info.append(["New grids are registered to you, the person uploading the file. Updating an existing grid "
                 "keeps its owner."])
    info.append(["Red headers are required; grey ones are filled in by the app. A file that breaks these rules is "
                 "rejected with a list of the problems, and nothing is imported."])
    wb.active = wb.index(ws)
    return _to_bytes(wb)


# ---------------------------------------------------------------- import
def _s(row, key):
    v = row.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    v = str(v).strip()
    if v[:1] == "'" and v[1:2] and v[1:].startswith(FORMULA_START):  # written by _csv_safe
        v = v[1:]
    return v


def _header_name(h):
    """Column name as the app knows it: no stray byte-order mark (files re-saved by some editors carry
    one inside the first header), and old names mapped to new ones."""
    h = str(h).replace("\ufeff", "").strip()
    return LEGACY_HEADERS.get(h, h)


def _read_rows(fileobj, filename):
    if filename.lower().endswith(".csv"):
        text = io.TextIOWrapper(fileobj, encoding="utf-8-sig", newline="")
        rows = [{k.strip(): v for k, v in r.items() if k} for r in csv.DictReader(text)]
        return [{_header_name(k): v for k, v in r.items()} for r in rows]
    wb = load_workbook(fileobj, read_only=True, data_only=True)
    # The data sheet is the one whose header row has "Grid ID" (the template opens with an Instructions sheet).
    for ws in wb.worksheets:
        it = ws.iter_rows(values_only=True)
        header = [_header_name(h) if h is not None else "" for h in next(it, [])]
        if "Grid ID" in header:
            return [dict(zip(header, vals)) for vals in it]
    it = wb.worksheets[0].iter_rows(values_only=True)
    header = [_header_name(h) if h is not None else "" for h in next(it, [])]
    return [dict(zip(header, vals)) for vals in it]


def _session_params(row):
    params = {}
    for col, key in DAQ.items():
        if key is None:
            continue
        raw = _s(row, col)
        if raw == "":
            continue
        kind, default, _ = core.SESSION_FIELDS[key]
        if key == "outcome":
            raw = core.LEGACY_OUTCOME.get(raw.lower(), raw)
        params[key] = core.coerce(kind, raw, default)
    return params


def _place_boxes(db, to_puck):
    """Put the boxes named in the file into their puck positions. A box already in a puck stays where it is
    (moving it is done with Move, like moving grids), and a position is never double-booked.
    Returns the reasons for the boxes that weren't placed."""
    out, wanted = [], {}
    for (falcon, box), (puck, pos, gid) in to_puck.items():
        wanted.setdefault((puck, pos), []).append(f"{falcon}-{box}")
    for (falcon, box), (puck, pos, gid) in to_puck.items():
        key = f"{falcon}-{box}"
        now_in = core.puck_of(falcon, box)
        if now_in == (puck, pos):
            continue
        if len(wanted[(puck, pos)]) > 1:
            out.append(f"{key} ({puck} position {pos} is given to {', '.join(wanted[(puck, pos)])} in this file)")
            continue
        if now_in:
            out.append(f"{key} (already in puck {now_in[0]} position {now_in[1]}; use Move)")
            continue
        try:
            core.store_box(db, falcon, box, (puck, pos))
        except (ValueError, PermissionError) as e:
            out.append(f"{key} ({str(e).rstrip('.')})")
    return out


def process_import(fileobj, filename, db, mode, is_admin):
    """Rows sharing a Grid ID are one grid with several sessions. Returns (ok, message)."""
    try:
        rows = _read_rows(fileobj, filename)
        if rows and not {"Grid ID", "Sample Name"} <= set(rows[0]):
            missing = [c for c in ("Grid ID", "Sample Name") if c not in rows[0]]
            return False, f"Missing mandatory template column: '{missing[0]}'"
        problems = validate_rows(rows, choices())
        if problems:  # all-or-nothing: fix the file and upload it again
            shown = "; ".join(f"row {n}, {col}" + (f" '{val}'" if val else "") + f": {why}"
                              for n, col, val, why in problems[:12])
            more = f" … and {len(problems) - 12} more" if len(problems) > 12 else ""
            return False, (f"Nothing was imported. {len(problems)} value{'s' if len(problems) != 1 else ''} "
                           f"{'are' if len(problems) != 1 else 'is'} not allowed: {shown}{more}")
        grouped = {}
        for row in rows:
            gid = _s(row, "Grid ID")
            if gid:
                grouped.setdefault(gid, []).append(row)
        cat = core.grid_catalog()
        n_grids = n_sessions = skipped = denied = conflicts = 0
        refused = []  # new grids that can't be created as given, with the reason
        unboxed = []  # new grids created without a box because their slot is taken
        me = g.user
        placed = set()  # (falcon, box, slot) given to new grids earlier in this file
        to_puck = {}  # (falcon, box) -> (puck, position, grid ID): boxes the file puts into pucks
        not_pucked_rows = []  # boxes given two different puck positions in the file
        discarded = []  # (falcon, box) of grids the file discards: asked about afterwards if the box is all discarded
        for gid, grows in grouped.items():
            first = grows[0]
            sample = _s(first, "Sample Name")
            if not sample:
                continue
            existing = db.execute("SELECT owner_id, created_by, deleted_at, grid_box_id, slot_number, parameters, "
                                  "sample_name, status, ice_quality, notes FROM grids WHERE grid_id=?", (gid,)).fetchone()
            if existing:
                if mode == "skip" or existing["deleted_at"]:
                    skipped += 1
                    continue
                own = existing["owner_id"] == me["id"] if existing["owner_id"] else \
                    (existing["created_by"] or "").lower() == me["email"].lower()
                if not is_admin and not own:
                    denied += 1
                    continue
            else:
                # Image files are named after the grid ID, and macOS/Windows file names ignore case:
                # "bo-1-1" next to "BO-1-1" would share (and overwrite) each other's images.
                twin = db.execute("SELECT grid_id FROM grids WHERE upper(grid_id)=upper(?)", (gid,)).fetchone()
                if twin:
                    refused.append(f"{gid} (same as existing {twin[0]} apart from upper/lower case)")
                    continue
                prefix = gid.split("-")[0].upper() if "-" in gid else "UNK"
                if not is_admin and prefix != str(me["initials"] or "").upper():
                    refused.append(f"{gid} (new grids must use your own initials, {me['initials']})")
                    continue
            # An update only changes what the file fills in: missing columns and empty cells keep the current value.
            given = lambda h: _s(first, h) != ""
            old_p = core.load_json(existing["parameters"], {}) if existing else {}
            params = dict(old_p) if existing else {k: "" for k in FREEZE_KEYS.values()}
            for h, k in FREEZE_KEYS.items():
                if not existing or given(h):
                    params[k] = _s(first, h)
            # the method: blank on a new grid = plunge freezing; only its own conditions are kept
            m = METHOD_BY_NAME.get(_s(first, METHOD_COL).lower(), "plunge") if not existing or given(METHOD_COL) \
                else core.method_of(old_p)
            params.pop("vitrification", None)
            if m != "plunge":
                params["vitrification"] = m
            own = {key for key, _, _, _ in core.VITRIFICATION[m]["fields"]}
            for k in core.METHOD_KEYS - own:
                params.pop(k, None)
            # SPA / cryo-ET: blank keeps an existing grid's mode; a new grid is SPA unless cryo-ET columns are filled
            old_tomo = {k: old_p[k] for k in core.TOMO_KEYS if k in old_p}
            raw_mode = _s(first, MODE_COL).lower()
            tomo = MODE_BY_NAME.get(raw_mode) == "tomo" if raw_mode else \
                core.mode_of(old_p) == "tomo" if existing else any(given(h) for h in (TSAMPLE_COL, *TOMO_COLS))
            for k in core.TOMO_KEYS:
                params.pop(k, None)
            if tomo and m != "plunge":  # cryo-ET grids are always plunge frozen
                m = "plunge"
                params.pop("vitrification", None)
                for k in core.METHOD_KEYS - {key for key, _, _, _ in core.VITRIFICATION["plunge"]["fields"]}:
                    params.pop(k, None)
            if tomo:
                # (its own name: `sample` is the grid's sample name, saved below)
                tsample = TSAMPLE_BY_NAME.get(_s(first, TSAMPLE_COL).lower()) or core.tomo_sample_of(old_tomo)
                params.update(mode="tomo", tomo_sample=tsample)
                for h, f in TOMO_COLS.items():
                    x = _tomo_value(f, _s(first, h)) if given(h) else old_tomo.get(f[0])
                    if f[3] == "choice" and x is None:
                        x = f[4]
                    if core.tomo_applies(f, m, tsample) and x not in (None, "", False):
                        params[f[0]] = x
            if tomo and any(given(h) for h in TOMO_SCREEN_COLS):   # cryo-ET screening: the filled-in cells change
                ts = dict(old_p.get("tomo_screen") or {})
                for h, f in TOMO_SCREEN_COLS.items():
                    if given(h):
                        raw = _s(first, h)
                        ts[f[0]] = core.to_int(raw, 0) if f[2] == "int" else core.to_float(raw, 0.0) \
                            if f[2] == "float" else raw
                params["tomo_screen"] = ts
            if not existing and not str(params.get("detergent") or "").strip():
                params["detergent"] = "None"  # optional: blank means none was added
            if not existing or given("Conc (mg/mL)"):
                params["concentration"] = core.to_float(params["concentration"], 0.0)
            if existing and any(given(h) for h in GRID_COLS):
                # only the grid-type cells that are filled in change; the rest of the grid type stays
                gtype = {**gridtypes.EMPTY, **gridtypes.from_params(old_p, cat),
                         **{k: _s(first, h) for h, k in GRID_COLS.items() if given(h)}}
                params["grid"], params["grid_mesh"] = gtype, gridtypes.compose(gtype)
            elif not existing or given("Grid Mesh Type"):
                gtype = {k: _s(first, h) for h, k in GRID_COLS.items()}
                if gtype["film"] and gtype["film"] != gridtypes.OTHER:
                    gtype = {**gridtypes.EMPTY, **gtype}
                else:  # older files: only the readable label
                    gtype = gridtypes.parse(params.get("grid_mesh", ""), cat)
                params["grid"], params["grid_mesh"] = gtype, gridtypes.compose(gtype)
            if existing:
                # An update never moves a grid: location changes go through "Move" (and its history).
                params["falcon_id"] = core.falcon_of(gid, old_p)
                box, slot = existing["grid_box_id"], existing["slot_number"]
            else:
                params["falcon_id"] = prefix
                box = core.to_int(_s(first, "Storage Box No."), 0) or None
                slot = core.to_int(_s(first, "Slot Position"), 0) or None
                if box and slot:
                    spot = (prefix, box, slot)
                    taken = core.occupant(*spot)
                    if taken or spot in placed:  # never two grids in one slot: create it without a box
                        by = taken["grid_id"] if taken else "an earlier row in this file"
                        unboxed.append(f"{gid} ({prefix}-{box} slot {slot} is used by {by})")
                        box = slot = None
                    else:
                        placed.add(spot)
            puck = core.puck_id(_s(first, "Puck ID")) if not existing else None
            if puck and box and slot:
                want = (puck, core.to_int(_s(first, "Puck Position"), 0))
                had = to_puck.setdefault((params["falcon_id"], int(box)), (*want, gid))
                if had[:2] != want:
                    not_pucked_rows.append(f"{params['falcon_id']}-{box} ({gid} puts it in {want[0]} position {want[1]}, "
                                           f"{had[2]} in {had[0]} position {had[1]}; the first one is used)")
            frozen = core.parse_date(first.get("Freezing Date"))  # blank/unreadable: keep what's there
            ice_in = LEGACY_ICE.get(_s(first, "Observed Ice Quality"), _s(first, "Observed Ice Quality"))
            if existing:
                status = _s(first, "Status") or existing["status"] or "New"
                ice = ice_in or existing["ice_quality"] or "Not Screened Yet"
                notes = _s(first, "Screening Notes") if given("Screening Notes") else existing["notes"]
            else:
                status, ice, notes = _s(first, "Status") or "New", ice_in or "Not Screened Yet", _s(first, "Screening Notes")
            if status == "Discarded" and box and slot and not (existing and existing["status"] == "Discarded"):
                discarded.append((params["falcon_id"], int(box)))
            vals = (sample, status, box, slot, json.dumps(params), ice, notes, frozen, gid)
            if existing:
                # the owner stays as is: updating someone's grid never takes it over
                db.execute("UPDATE grids SET sample_name=?, status=?, grid_box_id=?, "
                           "slot_number=?, parameters=?, ice_quality=?, notes=?, frozen_on=COALESCE(?, frozen_on) "
                           "WHERE grid_id=?", vals)
                core.audit(db, gid, "updated by import")
            else:
                # new grids belong to the person uploading the file
                db.execute("INSERT INTO grids (sample_name, status, grid_box_id, slot_number, "
                           "parameters, ice_quality, notes, frozen_on, grid_id, screening_images, created_at, "
                           "created_by, owner_id, lab_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           vals + (json.dumps({"squares": []}), now(), me["email"], me["id"], core.active_lab()))
                core.audit(db, gid, "created by import")
            if box:
                core.box_filled(db, params.get("falcon_id") or gid.split("-")[0], box)
            n_grids += 1
            for row in grows:
                sid_raw, params_s = _s(row, "Dataset Collection ID"), _session_params(row)
                if not sid_raw and not params_s:
                    continue
                if sid_raw and core.dataset_id(sid_raw) is None:
                    conflicts += 1
                    continue
                sid_raw = str(core.dataset_id(sid_raw)) if sid_raw else sid_raw
                if sid_raw:
                    other = db.execute("SELECT grid_id, params_json FROM daq_sessions WHERE session_id=?", (int(sid_raw),)).fetchone()
                    if other and other["grid_id"] != gid:
                        conflicts += 1
                        continue
                    if other:
                        merged = core.load_json(other["params_json"], {})
                        merged.update(params_s)
                        db.execute("UPDATE daq_sessions SET params_json=? WHERE session_id=?", (json.dumps(merged), int(sid_raw)))
                    else:
                        db.execute("INSERT INTO daq_sessions (session_id, grid_id, params_json, created_at, created_by) "
                                   "VALUES (?, ?, ?, ?, ?)", (int(sid_raw), gid, json.dumps(params_s), now(), me["email"]))
                else:
                    sid_raw = str(core.next_session_id(db)[1])
                    db.execute("INSERT INTO daq_sessions (session_id, grid_id, params_json, created_at, created_by) "
                               "VALUES (?, ?, ?, ?, ?)", (int(sid_raw), gid, json.dumps(params_s), now(), me["email"]))
                core.audit(db, gid, "session imported", f"Dataset ID {sid_raw}")
                n_sessions += 1
        not_pucked = not_pucked_rows + _place_boxes(db, to_puck)
        db.commit()
        core.ask_about_retired_boxes(discarded)
        msg = (f"Import process completed successfully! Loaded: **{n_grids}** grids and **{n_sessions}** sessions. "
               f"Skipped: **{skipped}** existing. No Permission: **{denied}** records.")
        if conflicts:
            msg += f" Session ID conflicts skipped: **{conflicts}** (ID belongs to another grid or isn't a number)."
        if unboxed:
            msg += (f" Created without a box (use Move to place them): **{len(unboxed)}** — "
                    + "; ".join(unboxed[:8]) + (" …" if len(unboxed) > 8 else "") + ".")
        if not_pucked:
            msg += (f" Boxes not put into a puck: **{len(not_pucked)}** — " + "; ".join(not_pucked[:8])
                    + (" …" if len(not_pucked) > 8 else "") + ".")
        if refused:
            msg += f" Not created: **{len(refused)}** — " + "; ".join(refused[:8]) + (" …" if len(refused) > 8 else "") + "."
        return True, msg
    except Exception as exc:  # malformed workbook etc.
        db.rollback()
        return False, f"Failed to parse the file: {exc}"
