"""Site appearance: name, tagline, login note, accent colour and logo, editable under Admin -> Site Appearance.

Stored as one JSON row in the settings table; the logo is re-encoded as PNG into <data folder>/branding/, so
whatever was uploaded (metadata, odd formats, scripts in SVGs) never reaches visitors as-is.
"""
import io
import json
import os
import re

from flask import current_app, g

from .db import get_db

DEFAULTS = {"name": "GridKeeper", "tagline": "", "login_note": "", "accent": "#2563eb"}
LIMITS = {"name": 60, "tagline": 120, "login_note": 400}
HEX = re.compile(r"#[0-9a-fA-F]{6}")
# Grid box slot layout: which corner each slot number sits in, seen from above with the notch at the top.
# Boxes from different makers number their slots differently, so an admin can change it for the site, and each person
# for their own boxes (box_layouts).
CORNERS = {"TL": (59, 70), "TR": (141, 70), "BL": (59, 150), "BR": (141, 150)}
CORNER_NAMES = {"TL": "top left", "TR": "top right", "BL": "bottom left", "BR": "bottom right"}
DEFAULT_SLOTS = ["TR", "BR", "BL", "TL"]  # slots 1-4: counter-clockwise from the top right
LOGO = "logo.png"
LOGO_MAX_BYTES = 5 * 1024 * 1024


def brand_dir():
    return current_app.config["BRAND_DIR"]


def logo_path():
    return os.path.join(brand_dir(), LOGO)


def load():
    """This request's site settings (read once per request)."""
    if "site" not in g:
        stored = _stored()
        site = {k: stored.get(k) or v for k, v in DEFAULTS.items()}
        site["accent_fg"] = _readable_on(site["accent"])
        path = logo_path()
        site["logo_v"] = os.stat(path).st_mtime_ns if os.path.isfile(path) else None
        site["slots"] = _slot_layout(stored.get("slots"))
        site["slot_xy"] = {n: CORNERS[c] for n, c in enumerate(site["slots"], 1)}
        site["slot_text"] = slot_text(site["slots"])
        g.site = site
    return g.site


def _slot_layout(v):
    return list(v) if isinstance(v, list) and sorted(v) == sorted(CORNERS) else list(DEFAULT_SLOTS)


def slot_text(slots):
    """'slot 1 top right, slot 2 bottom right, ...' for screen readers and the audit log."""
    return ", ".join(f"slot {n} {CORNER_NAMES[c]}" for n, c in enumerate(slots, 1))


def save_slots(value):
    """Store the slot layout from 'TR,BR,BL,TL' (the corner of slots 1-4); returns an error message or None."""
    slots = _parse_slots(value)
    if not slots:
        return BAD_SLOTS
    _store(slots=slots)
    return None


BAD_SLOTS = "Choose a different corner for each of the four slots."


def _parse_slots(value):
    slots = [c.strip().upper() for c in (value or "").split(",")]
    return slots if sorted(slots) == sorted(CORNERS) else None


def _own_layouts():
    """{box name: its owner's slot order}, for everyone who chose one (read once per request)."""
    if "box_layouts" not in g:
        g.box_layouts = {r[0]: s for r in get_db().execute("SELECT falcon_id, slots FROM box_layouts")
                         if (s := _parse_slots(r[1]))}
    return g.box_layouts


def box_layout(falcon=None):
    """How to draw this person's grid boxes: their own slot order, or the site's (also with no falcon given)."""
    own = _own_layouts().get(_key(falcon))
    slots = own or load()["slots"]
    return {"slots": slots, "xy": {n: CORNERS[c] for n, c in enumerate(slots, 1)}, "text": slot_text(slots), "own": bool(own)}


def _key(falcon):
    return str(falcon or "").upper().strip()


def save_box_layout(falcon, value):
    """Set the slot order of one person's boxes (None: back to the site's); returns an error message or None."""
    slots = _parse_slots(value) if value is not None else None
    if value is not None and not slots:
        return BAD_SLOTS
    if slots:
        get_db().execute("INSERT OR REPLACE INTO box_layouts VALUES (?, ?)", (_key(falcon), ",".join(slots)))
    else:
        get_db().execute("DELETE FROM box_layouts WHERE falcon_id=?", (_key(falcon),))
    g.pop("box_layouts", None)
    return None


def copy_box_layout(old, new):
    """Give `new` boxes the slot order of `old` ones (someone's initials changed, or a falcon was renamed)."""
    own = _own_layouts().get(_key(old))
    save_box_layout(new, ",".join(own) if own else None)


def _stored():
    row = get_db().execute("SELECT value FROM settings WHERE key='site'").fetchone()
    try:
        v = json.loads(row[0]) if row else {}
    except ValueError:
        v = {}
    return v if isinstance(v, dict) else {}


def _store(**changes):
    vals = {**_stored(), **changes}
    get_db().execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('site', ?)", (json.dumps(vals),))
    g.pop("site", None)


def _readable_on(hex_colour):
    """White or near-black text, whichever reads better on this background colour."""
    r, gr, b = (int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5))
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, gr, b)]
    lum = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    return "#111111" if lum > 0.4 else "#ffffff"


def save(form):
    """Validate and store the text settings; returns an error message or None."""
    vals = {}
    for k, limit in LIMITS.items():
        v = " ".join(form.get(k, "").split()) if k != "login_note" else form.get(k, "").strip()
        if len(v) > limit:
            return f"The {k.replace('_', ' ')} can be at most {limit} characters."
        vals[k] = v
    if not vals["name"]:
        return "The site needs a name."
    accent = form.get("accent", "").strip()
    if not HEX.fullmatch(accent):
        return "The accent colour must look like #1f77b4."
    vals["accent"] = accent.lower()
    _store(**vals)
    return None


def save_logo(storage):
    """Store an uploaded logo (PNG/JPEG/WebP/GIF), scaled to at most 256 px; returns an error message or None."""
    from PIL import Image, UnidentifiedImageError
    data = storage.read(LOGO_MAX_BYTES + 1)
    if len(data) > LOGO_MAX_BYTES:
        return "The logo file is too large (limit 5 MB)."
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.format not in ("PNG", "JPEG", "WEBP", "GIF", "MPO"):
                return "Upload the logo as PNG, JPEG, WebP or GIF."
            im.seek(0)
            im = im.convert("RGBA")
            im.thumbnail((256, 256))
            os.makedirs(brand_dir(), exist_ok=True)
            tmp = logo_path() + ".tmp"
            im.save(tmp, "PNG", optimize=True)
            os.replace(tmp, logo_path())
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        return "That file isn't an image the logo can be made from."
    return None


def remove_logo():
    if os.path.isfile(logo_path()):
        os.remove(logo_path())
