"""Grid type catalog: film / hole pattern / metal / mesh, composing and parsing readable labels.

A grid type is stored as a dict {film, hole, metal, mesh, custom} plus a readable label such as
"Quantifoil R 1.2/1.3 Cu 300" or "Quantifoil R 2/1 Cu 300 + 2 nm C". The catalog is editable by
admins (stored in the settings table); this module has no Flask dependencies.
"""
import json
import re

OTHER = "Other"

# From supplier catalogs (EMS, SPI, Jena Bioscience, Ted Pella). Films may restrict metals.
DEFAULT_CATALOG = {
    "films": [
        {"name": "Quantifoil", "metals": []},
        {"name": "Quantifoil + 2 nm C", "metals": []},
        {"name": "UltrAuFoil", "metals": ["Au"]},
        {"name": "HexAuFoil", "metals": ["Au"]},
        {"name": "Quantifoil SiO2", "metals": []},
    ],
    "holes": ["R 0.6/1", "R 1/4", "R 1.2/1.3", "R 2/1", "R 2/2", "R 3.5/1", "R 10/20", "R 17/5",
              "S 7/2", "Multi A", "Hex 15"],
    "metals": ["Cu", "Au", "Ni", "Mo", "Cu/Rh"],
    "meshes": ["200", "300", "400"],
}
EMPTY = {"film": "", "hole": "", "metal": "", "mesh": "", "custom": ""}


def load_catalog(raw):
    try:
        cat = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        cat = None
    if not isinstance(cat, dict):
        return json.loads(json.dumps(DEFAULT_CATALOG))
    out = {}
    for key in ("films", "holes", "metals", "meshes"):
        out[key] = cat.get(key) or DEFAULT_CATALOG[key]
    return out


# ---------------------------------------------------------------- admin text format
def catalog_to_text(cat):
    films = "\n".join(f["name"] + (" | " + ", ".join(f["metals"]) if f.get("metals") else "") for f in cat["films"])
    return {"films": films, "holes": "\n".join(cat["holes"]), "metals": "\n".join(cat["metals"]),
            "meshes": "\n".join(cat["meshes"])}


def catalog_from_text(films, holes, metals, meshes):
    def lines(s):
        seen, out = set(), []
        for x in (s or "").splitlines():
            x = re.sub(r"\s+", " ", x).strip()
            if x and x.lower() not in seen and x != OTHER:
                seen.add(x.lower())
                out.append(x)
        return out

    film_list = []
    for line in lines(films):
        name, _, allowed = line.partition("|")
        film_list.append({"name": name.strip(), "metals": [m.strip() for m in allowed.split(",") if m.strip()]})
    cat = {"films": film_list, "holes": lines(holes), "metals": lines(metals), "meshes": lines(meshes)}
    for k in cat:
        if not cat[k]:
            raise ValueError(f"The {k} list can't be empty.")
    return cat


# ---------------------------------------------------------------- compose / parse
def compose(g):
    """Readable label from a grid-type dict."""
    g = {**EMPTY, **(g or {})}
    if not g["film"] or g["film"] == OTHER:
        return g["custom"].strip() or OTHER
    base, _, extra = g["film"].partition(" + ")
    label = " ".join(p for p in (base, g["hole"], g["metal"], g["mesh"]) if p)
    return f"{label} + {extra}" if extra else label


def _norm(s):
    return re.sub(r"\s+", "", s or "").lower()


def parse(label, cat):
    """Best-effort conversion of a free-text label (e.g. 'Quantifoil R 2/1 Cu 200') to a dict."""
    s = re.sub(r"\s+", " ", (label or "")).strip()
    if not s or s == OTHER:
        return dict(EMPTY, film=OTHER)
    main, _, extra = s.partition(" + ")
    film = None
    for f in sorted(cat["films"], key=lambda f: -len(f["name"])):
        base, _, f_extra = f["name"].partition(" + ")
        if _norm(f_extra) == _norm(extra) and _norm(main).startswith(_norm(base)):
            film = f
            break
    if film is None:
        return dict(EMPTY, film=OTHER, custom=s)
    rest = main[len(film["name"].partition(" + ")[0]):].strip()
    hole = next((h for h in sorted(cat["holes"], key=len, reverse=True) if _norm(h) in _norm(rest)), "")
    tokens = re.split(r"[\s,]+", rest)
    metal = next((m for m in cat["metals"] if any(_norm(t) == _norm(m) for t in tokens)), "")
    mesh = next((m for m in cat["meshes"] if m in tokens), "")
    if not metal and len(film.get("metals") or []) == 1:
        metal = film["metals"][0]
    if not hole:
        return dict(EMPTY, film=OTHER, custom=s)
    return {"film": film["name"], "hole": hole, "metal": metal, "mesh": mesh, "custom": ""}


def parse_short(text, cat):
    """Like parse, and also understands bench shorthand: '2/1 300 Cu', 'R1.2/1.3 au', '2/2 300 + 2 nm C' (the film is the
    catalog's first one unless it's named). Anything with a word it doesn't know is kept as typed, under "Other"."""
    g = parse(text, cat)
    s = re.sub(r"\s+", " ", text or "").strip()
    if g["film"] != OTHER or not s:
        return g
    main, _, extra = s.partition("+")
    films = [f for f in cat["films"] if _norm(f["name"].partition(" + ")[2]) == _norm(extra)]
    named = [f for f in films if _norm(main).startswith(_norm(f["name"].partition(" + ")[0]))]
    film = max(named, key=lambda f: len(f["name"])) if named else films[0] if films else None
    if film is None:
        return g
    out = dict(EMPTY, film=film["name"])
    rest = main.strip()
    if named:
        rest = re.sub(r"^" + r"\s*".join(map(re.escape, _norm(film["name"].partition(" + ")[0]))), "", rest, flags=re.I)
    rest = re.sub(r"\b([RS])\s+(?=\d)", r"\1", rest, flags=re.I)      # "R 2/1" is one word
    rest = re.sub(r"\s*/\s*", "/", rest)
    known = {"hole": {}, "metal": {_norm(m): m for m in cat["metals"]}, "mesh": {_norm(m): m for m in cat["meshes"]}}
    for h in reversed(cat["holes"]):
        known["hole"][_norm(h)] = h
        known["hole"][re.sub(r"^[rs](?=\d)", "", _norm(h))] = h
    for word in re.split(r"[\s,]+", rest):
        w = re.sub(r"mesh$", "", word.lower())
        if not w:
            continue
        key = next((k for k in known if w in known[k] and not out[k]), None)
        if key is None:
            return g
        out[key] = known[key][w]
    allowed = film.get("metals") or []
    if not out["hole"] or (out["metal"] and allowed and out["metal"] not in allowed):
        return g
    if not out["metal"] and len(allowed) == 1:
        out["metal"] = allowed[0]
    return out


def from_params(params, cat):
    """Grid-type dict for a stored parameters/preset dict (structured if present, else parsed)."""
    g = params.get("grid") if isinstance(params.get("grid"), dict) else None
    return {**EMPTY, **g} if g else parse(params.get("grid_mesh", ""), cat)


def from_form(form, prefix="grid_"):
    g = {k: (form.get(prefix + k) or "").strip() for k in EMPTY}
    if g["film"] == OTHER:
        g.update(hole="", metal="", mesh="")
    else:
        g["custom"] = ""
    return g
