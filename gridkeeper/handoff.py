"""Hand a screened grid to someone else to collect on: the request (settings, ice, grid squares, images) and the
PDF it becomes. Each request starts blank, so nothing from earlier sessions sways the settings; settings can be
copied from another dataset on purpose."""
import io
import math
import os
import re

from flask import g

from . import core

# (key, label, kind, unit). kind: int / float / text. Which ones a grid gets depends on its mode (SPA / cryo-ET).
SETTINGS = {
    "microscope": ("Microscope", "choice", ""),
    "magnification": ("Magnification", "int", "×"),
    "pixel_size": ("Pixel Size", "float", "Å/px"),
    "dose": ("Total Dose", "float", "e⁻/Å²"),
    "file_type": ("File Type", "choice", ""),
    "defocus": ("Defocus List", "text", "µm"),
    "stage_tilt": ("Stage Tilt", "angle", "°"),  # -90..90; 0 (untilted) is a value too
    "aq_per_hole": ("Exposures per Hole", "int", ""),
    "target": ("Exposures to Take", "int", ""),
    "tilt_range": ("Tilt Range", "text", "°"),
    "tilt_step": ("Tilt Step", "float", "°"),
    "tilt_scheme": ("Tilt Scheme", "choice", ""),
    "dose_per_tilt": ("Dose per Tilt", "float", "e⁻/Å²"),
}
SPA_KEYS = ["microscope", "magnification", "pixel_size", "dose", "file_type", "defocus", "stage_tilt", "aq_per_hole",
            "target"]
TOMO_KEYS = ["microscope", "magnification", "pixel_size", "file_type", "defocus", "tilt_range", "tilt_step",
             "tilt_scheme", "dose_per_tilt", "target"]
SESSION_KEY = {"microscope": "microscopy_type", "stage_tilt": "tilt_angle"}  # a setting's name in a dataset, where it differs
# the choices (frames per movie isn't asked: it follows from the dose and the exposure)
CHOICES = {"microscope": ["200 kV (Glacios)", "300 kV (Krios)"], "file_type": ["EER", "TIFF"],
           "tilt_scheme": [x for x in core.TILT_SCHEMES if x]}


def choice(key, raw):
    """A dataset's or form's value as one of the setting's choices, or None. Datasets name the microscope
    'Glacios 200kV' / 'Krios 300kV'."""
    raw = str(raw or "").strip()
    if key == "microscope":
        low = raw.lower()
        return next((c for c in CHOICES[key] if c == raw or c.split(" (")[1].rstrip(")").lower() in low
                     or c.split(" ")[0] + "kv" in low.replace(" ", "")), None)
    return raw if raw in CHOICES[key] else None
TARGET_LABEL = {"spa": "Exposures to Take", "tomo": "Tilt Series to Take"}
ICE = ["Thick", "Medium", "Thin"]
MAX_TEXT, MAX_NOTES, MAX_NEW = 200, 4000, 200


def setting_keys(grid):
    return TOMO_KEYS if core.mode_of(core.load_json(grid.get("parameters"), {})) == "tomo" else SPA_KEYS


def label(key, grid):
    if key == "target":
        return TARGET_LABEL[core.mode_of(core.load_json(grid.get("parameters"), {}))]
    return SETTINGS[key][0]


def tree_images(tree):
    """Every screening image of a grid, in page order: [{path, square, caption, label, first}]. "first" marks the
    first hole of each square that has images: its eucentric-height image and its first exposure."""
    out = []
    has = lambda p: bool(p) and core.image_exists(p)
    for sq in tree["squares"]:
        if has(sq.get("square_path")):
            out.append({"path": sq["square_path"], "square": sq["square_id"], "caption": sq["square_id"],
                        "label": "Grid square", "first": False})
        first_done = False
        for hole in sq.get("holes", []):
            got = False
            if has(hole.get("hole_path")):
                out.append({"path": hole["hole_path"], "square": sq["square_id"], "label": f"Hole {hole['hole_id']}",
                            "caption": f"{sq['square_id']} · Hole {hole['hole_id']} (eucentric height)", "first": not first_done})
                got = True
            exp_first = not first_done
            for exp in hole.get("exposures", []):
                if has(exp.get("exposure_path")):
                    out.append({"path": exp["exposure_path"], "square": sq["square_id"],
                                "label": f"Hole {hole['hole_id']} · {exp['exposure_id']}",
                                "caption": f"{sq['square_id']} · Hole {hole['hole_id']} · {exp['exposure_id']}",
                                "first": exp_first})
                    exp_first, got = False, True
            first_done = first_done or got
    return out


def defaults(grid, tree):
    """The form's starting point: no settings, no ice, no squares to collect on (screened squares usually aren't
    collected on: add new ones on the atlas), the atlas, and each screened square's first image."""
    images, seen = [], set()
    for im in tree_images(tree):
        if im["square"] not in seen:
            images.append(im["path"])
            seen.add(im["square"])
    return {"settings": {k: None for k in setting_keys(grid)}, "ice": [], "ice_notes": "", "squares": [], "new": [],
            "images": images, "atlas": True, "notes": ""}


def dataset_settings(session_id, grid):
    """The settings of a dataset (an acquisition session) the user may see, for this grid's form:
    (settings, the dataset's grid ID), or None. The number to aim for isn't copied: that's this grid's own call."""
    sid = core.dataset_id(session_id)
    if sid is None:
        return None
    row = core.get_db().execute("SELECT grid_id, params_json FROM daq_sessions WHERE session_id=?", (sid,)).fetchone()
    if not row:
        return None
    src = core.fetch_grid(row["grid_id"])
    if not src:  # another lab's, or in the Trash
        return None
    params = core.load_json(row["params_json"], {})
    out = {}
    for key in setting_keys(grid):
        if key == "target":
            continue
        val = params.get(SESSION_KEY.get(key, key))
        if SETTINGS[key][1] == "choice":
            val = choice(key, val)
        if val not in (None, "", 0, 0.0):
            out[key] = val
    return out, row["grid_id"]


def _text(raw, limit=MAX_TEXT):
    return " ".join(str(raw or "").split())[:limit]


def _new_squares(form):
    """New grid squares to collect on, placed on the atlas in the form: [{"x", "y"}] as fractions (0..1)."""
    out = []
    for raw in form.getlist("new_sq")[:MAX_NEW]:
        try:
            x, y = (float(v) for v in str(raw).split(","))
        except ValueError:
            continue
        if 0 <= x <= 1 and 0 <= y <= 1:
            out.append({"x": round(x, 4), "y": round(y, 4)})
    return out


def parse(form, grid, tree):
    """The request from the submitted form. Unknown grid squares and images are dropped."""
    settings = {}
    for key in setting_keys(grid):
        kind = SETTINGS[key][1]
        raw = form.get(key, "").strip()
        if kind == "int":
            val = core.to_int(raw, None) if raw else None
            val = val if val is None or val >= 0 else None
        elif kind == "float":
            val = core.to_float(raw, None) if raw else None
            val = val if val is None or (math.isfinite(val) and val >= 0) else None
        elif kind == "angle":
            val = core.to_float(raw, None) if raw else None
            val = val if val is None or (math.isfinite(val) and -90 <= val <= 90) else None
        elif kind == "choice":
            val = choice(key, raw) or ""
        else:
            val = _text(raw)
        settings[key] = val
    sq_ids = [sq["square_id"] for sq in tree["squares"]]
    picked_sq = set(form.getlist("squares"))
    paths = [im["path"] for im in tree_images(tree)]
    picked_im = set(form.getlist("images"))
    return {
        "settings": settings, "ice": [x for x in ICE if x in form.getlist("ice")],  # any of them, in order
        "ice_notes": _text(form.get("ice_notes"), MAX_NOTES),
        "squares": [s for s in sq_ids if s in picked_sq], "new": _new_squares(form),
        "images": [p for p in paths if p in picked_im],
        "atlas": form.get("atlas") == "1", "notes": str(form.get("notes", "")).strip()[:MAX_NOTES],
    }


def plain_day(iso):
    """'2026-12-17' -> '17 Dec 2026' (the PDF can't show dates in each reader's own format)."""
    import datetime as dt
    try:
        d = dt.date.fromisoformat(str(iso)[:10])
    except ValueError:
        return str(iso or "")
    return f"{d.day} {d:%b %Y}"


def summary(req):
    plural = lambda n, w: f"{n} {w}{'s' if n != 1 else ''}"
    return (f"PDF: {plural(len(req['squares']), 'screened grid square')} and {plural(len(req['new']), 'new grid square')}"
            f" to collect on, {plural(len(req['images']), 'image')}")


def fmt_setting(key, val):
    if val in (None, ""):
        return ""
    unit = SETTINGS[key][2]
    if key == "defocus":
        # a plain list of numbers is tidied up ("-0.8 -1.0" -> "-0.8, -1"); anything else, such as
        # "-3 to -1 in 0.3 steps", is kept as typed
        nums = [x for x in re.split(r"[\s,;]+", str(val).strip()) if x]
        try:
            val = ", ".join(f"{float(x):g}" for x in nums)
        except ValueError:
            val = str(val).strip()
    elif key == "magnification":
        return f"{int(val):,} ×".replace(",", " ")
    elif key == "tilt_range":
        return str(val) if "°" in str(val) else f"{val}°"
    elif isinstance(val, float):
        val = f"{val:g}"
    return f"{val}{unit}" if unit == "°" else f"{val} {unit}".strip()


# ------------------------------------------------------------------ atlas drawing
# Outline colours on the atlas. Microscope software already draws on atlases in green, yellow and red.
SCREENED = (0, 229, 255)    # cyan: screened, not to collect on
COLLECT = (255, 43, 214)    # magenta: screened, to collect on
NEW = (255, 140, 26)        # orange: not screened, to collect on
COLOUR_NAMES = {SCREENED: "cyan", COLLECT: "magenta", NEW: "orange"}


def marks(tree, req):
    """What to outline on the atlas: [(pos, label, colour)], drawn in this order (collect last, on top)."""
    placed = [s for s in tree["squares"] if s.get("atlas_pos")]
    out = [(s["atlas_pos"], s["square_id"].split(" ")[-1], SCREENED) for s in placed if s["square_id"] not in req["squares"]]
    out += [(s["atlas_pos"], s["square_id"].split(" ")[-1], COLLECT) for s in placed if s["square_id"] in req["squares"]]
    out += [(pos, f"N{n}", NEW) for n, pos in enumerate(req["new"], 1)]
    return out


def _open(path, max_side):
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = max(Image.MAX_IMAGE_PIXELS or 0, 1_500_000_000)
    im = Image.open(core.preview_file(core.image_name(path)))
    if im.format in ("JPEG", "MPO"):
        im.draft("RGB", (max_side, max_side))
    im.thumbnail((max_side, max_side))
    return im.convert("RGB")


def _corners(cx, cy, side, angle):
    a = math.radians(angle)
    h = side / 2
    return [(cx + dx * math.cos(a) - dy * math.sin(a), cy + dx * math.sin(a) + dy * math.cos(a))
            for dx, dy in ((-h, -h), (h, -h), (h, h), (-h, h))]


def _draw(im, tree, todo, box=None):
    """Outline the grid squares (see marks()) on (part of) the atlas: box = (left, top, right, bottom) of the part,
    as fractions of the whole atlas."""
    from PIL import ImageDraw, ImageFont
    W, H = im.size
    l, t, r, b = box or (0, 0, 1, 1)
    fw, fh = W / (r - l), H / (b - t)          # full-atlas size at this scale
    marker = tree["atlas_marker"]
    side = marker["size"] * fw
    lw = max(2, round(max(W, H) / 300))
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.load_default(size=max(12, round(max(W, H) / 45)))
    except TypeError:
        font = ImageFont.load_default()
    for pos, num, colour in todo:
        cx, cy = (pos["x"] - l) * fw, (pos["y"] - t) * fh
        pts = _corners(cx, cy, max(side, lw * 4), marker["angle"])
        d.line(pts + pts[:1], fill=colour, width=lw * (1 if colour == SCREENED else 2), joint="curve")
        x, y = min(p[0] for p in pts), min(p[1] for p in pts)
        tb = d.textbbox((0, 0), num, font=font)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        bx, by = x - tw - lw * 3, y - th - lw * 3
        d.rectangle((bx, by, bx + tw + lw * 2, by + th + lw * 2), fill=colour)
        d.text((bx + lw - tb[0], by + lw - tb[1]), num, fill=(0, 0, 0), font=font)
    return im


def atlas_views(grid, tree, req):
    """(whole atlas, close-up of the marked area or None) as JPEG bytes, grid squares outlined."""
    todo = marks(tree, req)
    whole = _draw(_open(grid["atlas_path"], 1600), tree, todo)
    zoom = None
    if todo:
        big = _open(grid["atlas_path"], 4096)
        pad = tree["atlas_marker"]["size"] * 2.5
        ratio = big.size[0] / big.size[1]
        xs, ys = [m[0]["x"] for m in todo], [m[0]["y"] for m in todo]
        l, r = min(xs) - pad, max(xs) + pad
        t, b = min(ys) - pad * ratio, max(ys) + pad * ratio
        l, t, r, b = max(l, 0), max(t, 0), min(r, 1), min(b, 1)
        if (r - l) * (b - t) < 0.5:  # worth a close-up only if the marked area is a small part of the atlas
            W, H = big.size
            crop = big.crop((round(l * W), round(t * H), round(r * W), round(b * H)))
            crop.thumbnail((1600, 1600))
            if crop.size[0] < 1000 and crop.size[1] < 1000:  # small area: enlarge, so outlines and labels stay crisp
                k = 1000 / max(crop.size)
                crop = crop.resize((round(crop.size[0] * k), round(crop.size[1] * k)))
            zoom = _draw(crop, tree, todo, (l, t, r, b))
    return _jpeg(whole), _jpeg(zoom) if zoom else None


def _jpeg(im):
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def _image_jpeg(path, max_side=1400):
    return _jpeg(_open(path, max_side))


# ------------------------------------------------------------------ the PDF
FONT_FILES = [  # a font with Greek letters, µ, Å, ⁻ and friends; Helvetica (Latin-1 only) if none is found
    ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/TTF/DejaVuSans.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\arialbd.ttf"),
]
_fonts = None


def _font_names():
    global _fonts
    if _fonts is None:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        _fonts = ("Helvetica", "Helvetica-Bold", False)
        for reg, bold in FONT_FILES:
            if os.path.isfile(reg) and os.path.isfile(bold):
                try:
                    pdfmetrics.registerFont(TTFont("GK", reg))
                    pdfmetrics.registerFont(TTFont("GK-Bold", bold))
                    _fonts = ("GK", "GK-Bold", True)
                    break
                except Exception:
                    continue
    return _fonts


def _clean(text, unicode_font):
    """Text for a paragraph: XML-escaped; without a Unicode font, what Latin-1 lacks becomes its nearest ASCII."""
    from xml.sax.saxutils import escape
    text = str(text or "")
    text = re.sub(r"[\U0001F000-\U0001FFFF\u2600-\u27BF\uFE0F]", "", text).strip()  # emoji: no font has them all
    text = text.replace("⁻", "-")  # superscript minus (e⁻/Å²): missing from Arial too
    if not unicode_font:
        for a, b in (("⁻", "-"), ("−", "-"), ("–", "-"), ("—", "-"), ("…", "..."), ("’", "'"), ("“", '"'), ("”", '"')):
            text = text.replace(a, b)
        text = text.encode("latin-1", "replace").decode("latin-1")
    return escape(text)


def build_pdf(grid, tree, req):
    """The collection request as PDF bytes."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import (BaseDocTemplate, Frame, Image, KeepTogether, PageBreak, PageTemplate, Paragraph,
                                    Spacer, Table, TableStyle)

    font, bold, uni = _font_names()
    c = lambda s: _clean(s, uni)
    INK, MUTED, LINE, TINT = colors.HexColor("#1d2330"), colors.HexColor("#5d6675"), colors.HexColor("#d5d9e0"), colors.HexColor("#f2f4f7")
    st = {
        "title": ParagraphStyle("title", fontName=bold, fontSize=18, leading=22, textColor=INK),
        "sub": ParagraphStyle("sub", fontName=font, fontSize=10, leading=13, textColor=MUTED),
        "h": ParagraphStyle("h", fontName=bold, fontSize=12, leading=15, textColor=INK, spaceBefore=12, spaceAfter=5),
        "key": ParagraphStyle("key", fontName=font, fontSize=9, leading=12, textColor=MUTED),
        "k": ParagraphStyle("k", fontName=font, fontSize=10, leading=13, textColor=MUTED),
        "v": ParagraphStyle("v", fontName=font, fontSize=10, leading=13, textColor=INK),
        "vb": ParagraphStyle("vb", fontName=bold, fontSize=10, leading=13, textColor=INK),
        "cap": ParagraphStyle("cap", fontName=font, fontSize=8.5, leading=11, textColor=MUTED, alignment=TA_CENTER),
    }
    p = core.load_json(grid.get("parameters"), {})
    gid = grid["grid_id"]
    margin = 18 * mm
    width = A4[0] - 2 * margin  # the frame has no inner padding, so headings, text and tables share one left edge
    story = []

    def table(rows, widths=(48 * mm, None)):
        rows = [(Paragraph(c(k), st["k"]), Paragraph(v if raw else c(v), st["v"])) for k, v, raw in
                ((r[0], r[1], len(r) > 2 and r[2]) for r in rows if r[1] not in (None, ""))]
        if not rows:
            return Spacer(1, 0)
        t = Table(rows, colWidths=[widths[0], widths[1] or width - widths[0]], hAlign="LEFT")
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -2), 0.4, LINE),
                               ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                               ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]))
        return t

    def section(title, *flow):
        flow = [f for f in flow if f is not None]
        story.append(KeepTogether([Paragraph(c(title), st["h"]), *flow]))

    def multiline(text):
        return "<br/>".join(c(line) for line in str(text).splitlines())

    # ---- title
    # who asks: their name, then their email (just the email when the account has no name)
    email = g.user["email"] if g.get("user") else ""
    name = ((core.person(email) or {}).get("name") or "").strip() if email else ""
    who = f"{name} ({email})" if name else email
    story.append(Paragraph(c(f"Collection Request · {gid}"), st["title"]))
    story.append(Paragraph(c(" · ".join(x for x in (grid.get("sample_name"), f"from {who}" if who else "",
                                                        f"made {plain_day(core.today())}") if x)), st["sub"]))
    story.append(Spacer(1, 4 * mm))

    # ---- where the grid is
    loc = core.location_of(grid, p)
    store = [("Grid ID", gid)]
    pk = core.puck_of(loc[0], loc[1]) if loc else None
    if pk:
        rack = core.puck_rack(pk[0])
        store.append(("Puck", f"{pk[0]}, position {pk[1]}" + (f" (rack {rack[0]}, level {rack[1]})" if rack else "")))
    section("Where the Grid Is", table([*store, ("Questions to", who)]))

    # ---- settings
    rows = [(label(k, grid), fmt_setting(k, req["settings"].get(k))) for k in setting_keys(grid)]
    section("Collection Settings", table(rows) if any(r[1] for r in rows) else Paragraph(c("None given."), st["v"]))

    # ---- where on the grid
    new = ", ".join(f"N{n}" for n in range(1, len(req["new"]) + 1))
    section("Where to Collect", table([
        ("New grid squares", f"{new} (orange on the atlas)" if new else ""),
        ("Screened grid squares", f"{', '.join(req['squares'])} (magenta on the atlas)" if req["squares"] else ""),
        ("Grid squares", "" if new or req["squares"] else "Any suitable squares"),
        ("Ice to target", " or ".join(filter(None, [", ".join(req["ice"][:-1]), *req["ice"][-1:]]))), ("About the ice", req["ice_notes"]),
    ]))
    if req["notes"]:
        section("Instructions", Paragraph(multiline(req["notes"]), st["v"]))

    # ---- the grid
    em, vm = core.MODES[core.mode_of(p)], core.VITRIFICATION[core.method_of(p)]
    conc = p.get("concentration")
    section("The Grid", table([
        ("Sample", grid.get("sample_name")), ("Mode", em["label"]), ("Grid type", p.get("grid_mesh")),
        ("Vitrification", vm["label"]), ("Buffer", p.get("buffer_conditions")),
        ("Concentration", f"{conc:g} mg/mL" if isinstance(conc, (int, float)) and conc else ""),
        ("Detergent / additive", p.get("detergent") if p.get("detergent") not in ("none", "None") else ""),
        ("Frozen on", plain_day(grid["frozen_on"]) if grid.get("frozen_on") else ""),
        ("Ice at screening", grid.get("ice_quality")),
        ("Screening notes", multiline(grid.get("notes") or ""), True),
    ]))

    # ---- atlas
    has_atlas = req["atlas"] and grid.get("atlas_path") and core.image_exists(grid["atlas_path"])
    if has_atlas:
        try:
            whole, zoom = atlas_views(grid, tree, req)
        except Exception:
            whole = zoom = None
        if whole:
            story.append(PageBreak())
            story.append(Paragraph(c("Grid Atlas"), st["h"]))
            legend = [(NEW, "new, to collect on"), (COLLECT, "screened, to collect on"), (SCREENED, "screened")]
            key = " &nbsp; ".join((f"<font color='#{r:02x}{g_:02x}{b:02x}'>■</font> {text}" if uni
                                   else f"{COLOUR_NAMES[(r, g_, b)]}: {text}") for (r, g_, b), text in legend)
            story.append(Paragraph(key if uni else "Outlines: " + key, st["key"]))
            story.append(Spacer(1, 2 * mm))
            for data, cap, frac in ((whole, "The whole atlas", 0.9), (zoom, "Close-up of the marked grid squares", 0.9)):
                if not data:
                    continue
                if zoom and data is zoom:
                    story.append(PageBreak())
                    story.append(Paragraph(c("Close-Up"), st["h"]))
                ir = ImageReader(io.BytesIO(data))
                iw, ih = ir.getSize()
                max_h = (A4[1] - 40 * mm) * frac
                k = min(width / iw, max_h / ih)
                story.append(Image(io.BytesIO(data), iw * k, ih * k))
                story.append(Paragraph(c(cap), st["cap"]))

    # ---- images, two by two
    imgs = {im["path"]: im for im in tree_images(tree)}
    picked = [imgs[x] for x in req["images"] if x in imgs]
    if picked:
        story.append(PageBreak())
        story.append(Paragraph(c("Screening Images"), st["h"]))
        cell = (width - 6 * mm) / 2
        cells = []
        for im in picked:
            try:
                data = _image_jpeg(im["path"])
            except Exception:
                continue
            ir = ImageReader(io.BytesIO(data))
            iw, ih = ir.getSize()
            k = min(cell / iw, (cell * 1.05) / ih)
            cells.append([Image(io.BytesIO(data), iw * k, ih * k), Paragraph(c(im["caption"]), st["cap"])])
        rows = [cells[i:i + 2] + [""] * (2 - len(cells[i:i + 2])) for i in range(0, len(cells), 2)]
        if rows:
            t = Table(rows, colWidths=[cell + 3 * mm] * 2, hAlign="LEFT")
            t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                                   ("LEFTPADDING", (0, 0), (0, -1), 0), ("RIGHTPADDING", (0, 0), (0, -1), 3 * mm),
                                   ("LEFTPADDING", (1, 0), (1, -1), 3 * mm), ("RIGHTPADDING", (1, 0), (1, -1), 0),
                                   ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 10)]))
            story.append(t)

    def frame(canvas, doc):
        canvas.saveState()
        canvas.setFont(font, 8)
        canvas.setFillColor(MUTED)
        canvas.setStrokeColor(LINE)
        canvas.setLineWidth(0.4)
        canvas.line(margin, 13 * mm, A4[0] - margin, 13 * mm)
        canvas.drawString(margin, 9 * mm, _plain(f"GridKeeper · Collection request {gid}", uni))
        canvas.drawRightString(A4[0] - margin, 9 * mm, f"Page {doc.page}")
        canvas.restoreState()

    buf = io.BytesIO()
    doc = BaseDocTemplate(buf, pagesize=A4, leftMargin=margin, rightMargin=margin, topMargin=16 * mm,
                          bottomMargin=18 * mm, title=f"Collection Request {gid}", author="GridKeeper",
                          subject=f"Collection request for grid {gid}")
    body = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id="body",
                 leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates([PageTemplate(id="page", frames=[body], onPage=frame)])
    doc.build(story)
    return buf.getvalue()


def _plain(text, unicode_font):
    return text if unicode_font else text.replace("·", "-").encode("latin-1", "replace").decode("latin-1")
