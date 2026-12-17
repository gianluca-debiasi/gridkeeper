"""6. Conditions Analysis — compare freezing conditions and see basic inventory statistics, per protein.

Click any condition value to drill down: the page then only counts grids with that value (filters stack,
e.g. conc 0.66 + blot time 4), and compares them with the rest of the selection.
"""
import re
from collections import Counter, OrderedDict
from urllib.parse import urlencode

from flask import Blueprint, render_template, request, url_for

from .. import core

bp = Blueprint("analysis", __name__, url_prefix="/analysis")

GOOD_ICE = {"Excellent (Monolayer)", "Good"}
OK_ICE = {"Usable"}  # not great, not terrible: shown separately, not counted as good
GOOD_OUTCOME = {"Usable Map", "Map Deposited / Published", "Tomograms Reconstructed", "Subtomogram Average"}
OUTCOME_RANK = ["Map Deposited / Published", "Usable Map", "Low Resolution Only", "Not Usable", "Processing",
                "Not Processed Yet"]

# condition key -> (label, record field, numeric?)
FACTORS = OrderedDict([
    ("mode", ("SPA / Cryo-ET", "mode", False)),
    ("method", ("Vitrification Method", "method", False)),
    ("grid", ("Grid Type", "grid_type", False)),
    ("time", ("Blot Time (s)", "time", True)),
    ("force", ("Blot Force", "force", True)),
    ("hum", ("Humidity (%)", "hum", True)),
    ("volume", ("Dispense Volume (nL)", "volume", True)),
    ("wick", ("Dispense-to-Plunge Time (ms)", "wick", True)),
    ("standoff", ("Pin Standoff (µm)", "standoff", True)),
    ("speed", ("Printing Speed (mm/s)", "speed", True)),
    ("passes", ("Printing Passes", "passes", True)),
    ("glow", ("Glow Discharge / Plasma (s)", "glow", True)),
    ("conc", ("Protein Conc. (mg/mL)", "conc", True)),
    ("deterg", ("Detergent / Additive", "deterg", False)),
    ("buffer", ("Buffer", "buffer", False)),
    # cryo-ET grids only ("—" for SPA grids)
    ("tsample", ("Cryo-ET Sample", "tsample", False)),
    ("fid", ("Fiducials", "fid", False)),
    ("side", ("Blotting Side", "side", False)),
    ("cells", ("Cell Line / Organism", "cells", False)),
    ("coat", ("Grid Coating", "coat", False)),
    ("growth", ("Time on Grid (h)", "growth", True)),
    ("cryo", ("Cryoprotectant", "cryo", False)),
])
FILTER_PREFIX = "c."  # ?c.conc=0.66&c.time=4


def _key(s):
    return " ".join(str(s or "").split()).lower()


def _num(v):
    f = core.to_float(v, None)
    return None if f is None else round(f, 3)


def norm_text(v):
    """'0,5% b-OG', '0.5% b-oG' and '0.5%  b-OG' are the same condition typed differently."""
    return re.sub(r"(\d),(\d)", r"\1.\2", " ".join(str(v).split())).lower()


def fvalue(key, r):
    """(normalised value used for grouping/filtering, as typed) of one condition for one grid."""
    _, field, numeric = FACTORS[key]
    v = r[field]
    if v is None or v == "":
        return "—", "—"
    if numeric:
        return f"{v:g}", f"{v:g}"
    return norm_text(v), str(v).strip()


def _record(gr, sessions):
    p = core.load_json(gr.get("parameters"), {})
    ice = gr.get("ice_quality") or ""
    screened = ice in core.ICE_OPTS
    sess = []
    for sid, s in sessions:
        res = core.to_float(s.get("resolution"), 0.0)
        sess.append({"sid": sid, "grid": gr["grid_id"], "microscope": s.get("microscopy_type") or "",
                     "pixel": core.to_float(s.get("pixel_size"), 0.0), "dose": core.to_float(s.get("dose"), 0.0),
                     "exposures": core.to_int(s.get("aq_total"), 0), "particles": core.to_int(s.get("particles"), 0),
                     "res": res if res > 0 else None, "outcome": s.get("outcome") or "",
                     "result": s.get("result_path") or "", "symmetry": s.get("symmetry") or ""})
    res = [s["res"] for s in sess if s["res"]]
    outcomes = [s["outcome"] for s in sess]
    return {
        "id": gr["grid_id"], "sample": gr.get("sample_name") or "", "author": gr["author"],
        "status": gr.get("status") or "New", "frozen_on": gr.get("frozen_on"),
        "method": core.VITRIFICATION[core.method_of(p)]["label"], "conditions": core.method_conditions(p),
        "mode": core.MODES[core.mode_of(p)]["label"], "tomo": core.tomo_details(p),
        "tsample": core.TOMO_SAMPLES[core.tomo_sample_of(p)] if core.mode_of(p) == "tomo" else "",
        **{k: (_num(p.get(key)) if k == "growth" else str(p.get(key) or "").strip()) if core.mode_of(p) == "tomo" else
           (None if k == "growth" else "")
           for k, key in (("fid", "fiducials"), ("side", "blot_side"), ("cells", "cell_line"),
                          ("coat", "grid_coating"), ("growth", "time_on_grid"), ("cryo", "cryoprotectant"))},
        "grid_type": p.get("grid_mesh") or "", "time": _num(p.get("blot_time")), "force": _num(p.get("blot_force")),
        "hum": _num(p.get("humidity")), "volume": _num(p.get("dispense_nl")), "wick": _num(p.get("wick_ms")),
        "standoff": _num(p.get("standoff_um")), "speed": _num(p.get("print_speed")),
        "passes": _num(p.get("print_passes")), "glow": _num(p.get("glow_discharge_s")), "conc": _num(p.get("concentration")),
        "deterg": str(p.get("detergent") or "").strip(), "buffer": str(p.get("buffer_conditions") or "").strip(),
        "ice": ice if screened else "", "screened": screened, "good_ice": ice in GOOD_ICE, "ok_ice": ice in OK_ICE,
        "sessions": sess, "n_sessions": len(sess), "best_res": min(res) if res else None,
        "usable": any(o in GOOD_OUTCOME for o in outcomes),
        "outcome": next((o for o in OUTCOME_RANK if o in outcomes), ""),
    }


def summarise(records):
    screened = [r for r in records if r["screened"]]
    good = sum(r["good_ice"] for r in screened)
    with_res = [r for r in records if r["best_res"]]
    return {"n": len(records), "screened": len(screened), "good": good,
            "rate": good / len(screened) if screened else None,
            "datasets": sum(r["n_sessions"] for r in records), "usable": sum(r["usable"] for r in records),
            "best": min(with_res, key=lambda r: r["best_res"]) if with_res else None}


def by_factor(records, key):
    groups, spellings = OrderedDict(), {}
    for r in records:
        norm, raw = fvalue(key, r)
        groups.setdefault(norm, []).append(r)
        spellings.setdefault(norm, Counter())[raw] += 1
    numeric = FACTORS[key][2]

    def order(v):
        if v == "—":
            return (2, 0, "")
        return (0, float(v), "") if numeric else (1, 0, v)
    rows = []
    for v in sorted(groups, key=order):
        sp = spellings[v]
        rows.append({"norm": v, "value": sp.most_common(1)[0][0], **summarise(groups[v]),
                     "ids": [r["id"] for r in groups[v]], "spellings": sorted(sp) if len(sp) > 1 else []})
    return rows


def ice_breakdown(records):
    c = Counter(r["ice"] if r["screened"] else "" for r in records)
    rows = [{"label": o, "n": c.get(o, 0), "good": o in GOOD_ICE, "ok": o in OK_ICE} for o in core.ICE_OPTS]
    rows.append({"label": "Not screened yet", "n": c.get("", 0), "good": None})
    return rows


def outcome_breakdown(sessions):
    c = Counter(s["outcome"] for s in sessions)
    rows = [{"label": o, "n": c.get(o, 0)} for o in OUTCOME_RANK]
    rows.append({"label": "Not set", "n": c.get("", 0)})
    return [r for r in rows if r["n"]]


def recipes(records, keys, limit=12):
    """Combinations of the conditions that vary, ranked by good-ice rate (then size, then resolution).
    Only meaningful within one protein: the protein itself changes what works, so the page never
    ranks combinations across proteins."""
    if not keys:
        return []
    groups = OrderedDict()
    for r in records:
        groups.setdefault(tuple(fvalue(k, r)[0] for k in keys), []).append(r)
    out = []
    for combo, recs in groups.items():
        s = summarise(recs)
        # the grid to copy when freezing again: good ice first, then best resolution
        pick = sorted(recs, key=lambda r: (not r["good_ice"], r["best_res"] is None, r["best_res"] or 0))[0]
        out.append({"values": [Counter(fvalue(k, r)[1] for r in recs).most_common(1)[0][0] for k in keys],
                    "filters": dict(zip(keys, combo)), "example": pick["id"], **s})
    out.sort(key=lambda x: (x["rate"] is None, -(x["rate"] or 0), -x["screened"], x["best"]["best_res"] if x["best"] else 99))
    return out[:limit]


def timeline(records):
    months = OrderedDict()
    for r in sorted((r for r in records if r["frozen_on"]), key=lambda r: r["frozen_on"]):
        months.setdefault(r["frozen_on"][:7], []).append(r)
    return [{"month": m, **summarise(recs)} for m, recs in months.items()]


@bp.get("/")
def index():
    # Planned grids haven't been frozen yet, so they say nothing about the freezing conditions.
    all_grids = [g for g in core.fetch_grids() if g.get("status") != "Planned"]
    sessions = core.all_sessions()
    proteins = {}
    for gr in all_grids:
        k = _key(gr.get("sample_name"))
        if k:
            p = proteins.setdefault(k, {"key": k, "name": gr["sample_name"].strip(), "n": 0})
            p["n"] += 1
    proteins = sorted(proteins.values(), key=lambda p: (-p["n"], p["name"].lower()))
    authors = sorted({g["author"] for g in all_grids})

    sel = request.args.get("protein")
    if sel is None:
        sel = proteins[0]["key"] if proteins else ""
    who = request.args.get("user", "")
    filters = OrderedDict((k[len(FILTER_PREFIX):], v) for k, v in request.args.items(multi=False)
                          if k.startswith(FILTER_PREFIX) and k[len(FILTER_PREFIX):] in FACTORS)

    # Discarded grids count too: they were often discarded *because* of the ice, so leaving them out
    # would make every condition look better than it was.
    base = [_record(g, sessions.get(g["grid_id"], [])) for g in all_grids
            if (sel == "" or _key(g.get("sample_name")) == sel) and (not who or g["author"] == who)]
    records = [r for r in base if all(fvalue(k, r)[0] == v for k, v in filters.items())]
    rest = [r for r in base if r not in records] if filters else []
    records.sort(key=lambda r: (not r["usable"], not r["good_ice"], r["id"]))

    factors = [(k, FACTORS[k][0], by_factor(records, k)) for k in FACTORS]
    varied = [f for f in factors if len(f[2]) > 1]                     # one value tells you nothing
    # a condition no grid here has (e.g. blot time when everything was jet vitrified) isn't worth a line
    constant = [(k, label, rows[0]["value"]) for k, label, rows in factors
                if len(rows) == 1 and k not in filters and rows[0]["norm"] != "—"]
    datasets = sorted((s for r in records for s in r["sessions"]),
                      key=lambda s: (s["res"] is None, s["res"] or 0, s["sid"]))

    def url(add=None, drop=None, only=None):
        """This page's URL with a condition filter added/removed (or replaced by `only`)."""
        args = [("protein", sel)] + ([("user", who)] if who else [])
        f = dict(only) if only is not None else dict(filters)
        if drop:
            f.pop(drop, None)
        if add:
            f[add[0]] = add[1]
        args += [(FILTER_PREFIX + k, v) for k, v in f.items()]
        return url_for(".index") + "?" + urlencode(args)

    combos = recipes(records, [k for k, _, _ in varied]) if sel else []  # never rank across proteins
    for c in combos:
        c["focus"] = url(only={**filters, **c["filters"]})

    filter_chips = []
    for k, v in filters.items():
        shown = next((row["value"] for row in by_factor(base, k) if row["norm"] == v), v)
        filter_chips.append({"key": k, "label": FACTORS[k][0], "value": shown, "drop": url(drop=k)})

    return render_template(
        "analysis.html", proteins=proteins, sel=sel,
        sel_name=next((p["name"] for p in proteins if p["key"] == sel), ""), authors=authors, who=who, records=records,
        summary=summarise(records), rest=summarise(rest) if filters else None, base_n=len(base),
        varied=varied, constant=constant, good_ice=sorted(GOOD_ICE), filters=filter_chips, url=url,
        ice=ice_breakdown(records), outcomes=outcome_breakdown(datasets), datasets=datasets,
        recipes=combos, recipe_labels=[label for _, label, _ in varied],
        timeline=timeline(records), n_undated=sum(1 for r in records if not r["frozen_on"]))
