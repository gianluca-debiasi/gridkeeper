"""Handing a screened grid off for collection: the form, the PDF, and what's kept with the grid."""
import base64
import io
import json
import re
import sqlite3
import zlib

import pytest

from conftest import png


def pic(colour):
    """A small image of its own colour (identical images would be stored once in a PDF)."""
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (800, 600), colour).save(b, "PNG")
    b.seek(0)
    return b

G = "AL-1-1"


def db(app):
    c = sqlite3.connect(app.config["DB_PATH"])
    c.row_factory = sqlite3.Row
    return c


def fetch(c):
    return {"X-Requested-With": "fetch", "X-CSRF-Token": c.token()}


def pdf_text(data):
    """The text drawn in a PDF (built with Helvetica, so it's plain in the content streams)."""
    out = []
    for m in re.finditer(rb"stream\r?\n(.*?)\s*endstream", data, re.S):
        raw = m.group(1)
        for decode in (lambda x: zlib.decompress(base64.a85decode(x.strip().removesuffix(b"~>"))), zlib.decompress):
            try:
                body = decode(raw).decode("latin-1")
            except Exception:
                continue
            if " Tj" in body or " TJ" in body:  # page text, not image data
                out.append(body)
            break
    text = "".join(out)
    found = " ".join(re.findall(r"\((.*?)(?<!\\)\)", text))
    return re.sub(r"\\([()\\])", r"\1", found)


@pytest.fixture()
def helvetica(monkeypatch):
    from gridkeeper import handoff
    monkeypatch.setattr(handoff, "_fonts", ("Helvetica", "Helvetica-Bold", False))


@pytest.fixture()
def screened(app, alice):
    """AL-1-1 with an atlas, three grid squares (two on the atlas, close together) and images in two of them."""
    act = lambda d, files=None: alice.post(f"/screening/{G}/tree", data={**d, **(files or {})}, headers=fetch(alice))
    alice.post(f"/screening/{G}/atlas", data={"file": (png(1600, 1200), "atlas.png")})
    act({"action": "add_square_at", "x": "0.30", "y": "0.40"})
    act({"action": "add_square_at", "x": "0.36", "y": "0.44"})
    act({"action": "add_square"})                                               # Grid Square 3, not on the atlas
    act({"action": "upload", "sq": "Grid Square 1"}, {"file": (pic((10, 80, 160)), "sq1.png")})
    act({"action": "add_hole", "sq": "Grid Square 1"})
    act({"action": "upload", "sq": "Grid Square 1", "hole": "H1", "exp": "Exp 1"}, {"file": (pic((90, 90, 90)), "e1.png")})
    act({"action": "upload", "sq": "Grid Square 2"}, {"file": (pic((160, 120, 20)), "sq2.png")})
    tree = json.loads(db(app).execute("SELECT screening_images FROM grids WHERE grid_id=?", (G,)).fetchone()[0])
    return tree


def paths(tree):
    sq1, sq2 = tree["squares"][0], tree["squares"][1]
    return sq1["square_path"], sq1["holes"][0]["exposures"][0]["exposure_path"], sq2["square_path"]


def test_the_screening_page_offers_the_hand_off(alice, screened):
    html = alice.get(f"/screening/?grid={G}").get_data(as_text=True)
    assert f'href="/screening/{G}/handoff"' in html and "Hand Off for Collection" in html
    assert "Hand Off for Collection" not in alice.get(f"/acquisition/?grid={G}").get_data(as_text=True)


def add_session(app, sid, grid, params):
    c = db(app)
    c.execute("INSERT INTO daq_sessions (session_id, grid_id, params_json) VALUES (?, ?, ?)", (sid, grid, json.dumps(params)))
    c.commit()


def test_the_form_starts_blank(app, alice, screened):
    """Nothing from earlier datasets sways the settings, and screened squares aren't chosen to collect on."""
    add_session(app, 999999, G, {"magnification": 165000, "pixel_size": 0.73, "defocus": "-0.8,-1.2", "aq_per_hole": 4,
                                 "microscopy_type": "Krios 300kV"})
    sq1, e1, sq2 = paths(screened)
    html = alice.get(f"/screening/{G}/handoff").get_data(as_text=True)
    form = html[html.index('id="ho-form"'):html.index("<script>", html.index('id="ho-form"'))]
    assert "165000" not in form and "0.73" not in form and "-0.8,-1.2" not in form
    assert not re.search(r'<input name="(magnification|pixel_size|defocus|aq_per_hole|microscope)"[^>]*value=', form)
    assert " selected" not in form and 'name="ice" value="Thin" checked' not in form
    assert [m for m in re.findall(r'name="ice" value="(\w+)"', form)] == ["Thick", "Medium", "Thin"]
    assert "Collected by" not in form and 'name="due"' not in form
    # screened squares are offered (two on the atlas, one not), none chosen; new ones are added on the atlas
    assert form.count('class="atlas-mark"') == 2 and 'title="Not on the atlas"' in form
    assert not re.search(r'name="squares" value="[^"]+" checked', form) and "Add New Squares" in form
    # each screened square's first image is ticked; the others can be added
    ticked = lambda path: re.search(rf'value="{re.escape(path)}" data-square="[^"]+"[^>]*\bchecked', form)
    assert ticked(sq1) and ticked(sq2) and not ticked(e1)
    # quick picks for every square and per square: all, the first hole, the square's own image, none
    assert form.count('data-pick="first"') == 1 + 2 and form.count('data-pick="square"') == 1 + 2
    assert 'data-sqall="Grid Square 1"' in form and 'data-sqall="Grid Square 2"' in form  # select/unselect a square
    assert re.search(rf'value="{re.escape(e1)}" data-square="Grid Square 1"\s+data-first="1"', form)
    assert re.search(rf'value="{re.escape(sq1)}" data-square="Grid Square 1"\s+data-sqimg="1"', form)
    # SPA grids are asked for micrographs, not tilt series; frames per movie follow from the dose, so aren't asked
    assert "Exposures to Take" in form and "tilt_step" not in form and "Frames per Movie" not in form
    assert '<select name="microscope"><option value="">—</option><option>200 kV (Glacios)</option><option>300 kV (Krios)</option></select>' in form
    assert '<select name="file_type"><option value="">—</option><option>EER</option><option>TIFF</option></select>' in form
    # the atlas zooms and pans, and new squares are added on it
    assert 'id="ho-view"' in form and 'id="ho-zoom-in"' in form


def test_settings_are_copied_from_another_dataset(app, alice, screened):
    add_session(app, 4242, "AL-1-2", {"magnification": 165000, "pixel_size": 0.73, "dose": 50.0, "frames": 0,
                                      "defocus": "-0.8,-1.2", "aq_per_hole": 4, "aq_total": 9000, "file_type": "TIFF",
                                      "microscopy_type": "Krios 300kV", "tilt_step": 3.0, "tilt_angle": 30.0})
    r = alice.get(f"/screening/{G}/handoff/dataset?id=4242")
    assert r.status_code == 200
    assert r.get_json() == {"ok": True, "grid": "AL-1-2", "settings": {
        "microscope": "300 kV (Krios)", "magnification": 165000, "pixel_size": 0.73, "dose": 50.0, "file_type": "TIFF",
        "defocus": "-0.8,-1.2", "stage_tilt": 30.0, "aq_per_hole": 4}}  # not frames per movie, nor how many were collected
    # an MRC dataset or an unknown microscope: those two aren't copied
    add_session(app, 4243, "AL-1-2", {"magnification": 105000, "file_type": "MRC", "microscopy_type": "Talos Arctica"})
    assert alice.get(f"/screening/{G}/handoff/dataset?id=4243").get_json()["settings"] == {"magnification": 105000}
    for bad in ("999998", "abc", "", "-1"):
        r = alice.get(f"/screening/{G}/handoff/dataset?id={bad}")
        assert r.status_code == 404 and r.get_json()["ok"] is False
    # a dataset of a grid in the Trash isn't offered
    alice.post("/inventory/bulk", data={"ids": ["AL-1-2"], "action": "trash"})
    if db(app).execute("SELECT deleted_at FROM grids WHERE grid_id='AL-1-2'").fetchone()[0]:
        assert alice.get(f"/screening/{G}/handoff/dataset?id=4242").status_code == 404


def test_the_pdf_has_the_request_atlas_and_images(app, alice, screened, helvetica):
    sq1, e1, sq2 = paths(screened)
    form = {"microscope": "300 kV (Krios)", "magnification": "130000", "pixel_size": "0.95", "dose": "50", "frames": "40",
            "file_type": "EER", "defocus": "-0.8, -1.0, -1.2", "stage_tilt": "-30", "aq_per_hole": "4", "target": "6000", "ice": ["Thin", "Medium", "Slushy"],
            "ice_notes": "thinnest near the centres", "squares": ["Grid Square 2", "Grid Square 9"],
            "new_sq": ["0.5,0.5", "0.52,0.47", "2,0.5", "x,y", "0.1"],
            "images": [sq1, e1, "uploaded_images/BO-1-1/not-mine.jpg"], "atlas": "1",
            "notes": "Stop at 6000 micrographs.\nSave to /data/smith"}
    con = db(app)
    con.execute("UPDATE users SET name = 'Alice Smith' WHERE email = 'alice@lab.test'")
    con.commit()
    r = alice.post(f"/screening/{G}/handoff", data=form)
    assert r.status_code == 200 and r.mimetype == "application/pdf"
    assert r.headers["Content-Disposition"] == f'attachment; filename="{G}_collection_request.pdf"'
    data = r.get_data()
    assert data.startswith(b"%PDF")
    text = pdf_text(data)
    for want in ("Collection Request", G, "300 kV (Krios)", "130 000", "0.95 ", "-0.8, -1, -1.2", "6000",
                 "N1, N2 (orange on the atlas)", "Grid Square 2 (magenta on the atlas)", "Medium or Thin",
                 "thinnest near the centres", "Stop at 6000 micrographs.", "Save to /data/smith", "Grid Atlas",
                 "Close-Up", "Screening Images", "Grid Square 1 ", "Hole H1 ", "Exp 1", "Where the Grid Is"):
        assert want in text, want
    # who asks by name, then email; the grid by its ID, not its grid box
    assert "Stage Tilt -30" in text
    assert "Alice Smith (alice@lab.test)" in text and "Grid ID" in text and "Grid Box" not in text
    assert "Grid Square 9" not in text
    assert "Frames" not in text
    assert "N3" not in text
    assert "Any suitable squares" not in text
    assert len(re.findall(rb"/Type /Page\b", data)) >= 4     # request, atlas, close-up, images
    assert len(re.findall(rb"/Subtype /Image", data)) == 4    # atlas, close-up, two chosen images
    # noted in the grid's history; nothing else about the grid changes
    assert ("collection request", "PDF: 1 screened grid square and 2 new grid squares to collect on, 2 images") in [
        tuple(x) for x in db(app).execute("SELECT action, details FROM audit_log WHERE grid_id=?", (G,))]
    assert "handoff" not in json.loads(db(app).execute("SELECT parameters FROM grids WHERE grid_id=?", (G,)).fetchone()[0])


def test_bad_numbers_are_left_out_and_no_atlas_or_images_is_fine(app, alice, screened, helvetica):
    r = alice.post(f"/screening/{G}/handoff", data={"magnification": "-5", "pixel_size": "nan", "target": "lots",
                                                     "ice": "Crunchy", "file_type": "MRC", "microscope": "Talos",
                                                     "stage_tilt": "120"})
    assert r.status_code == 200
    data = r.get_data()
    text = pdf_text(data)
    assert "Grid Atlas" not in text and "Screening Images" not in text and "Any suitable squares" in text
    assert "None given." in text and "Stage Tilt" not in text and "Crunchy" not in text and "MRC" not in text and "Talos" not in text
    assert len(re.findall(rb"/Type /Page\b", data)) == 1
    # an odd number of images leaves the last row half empty
    one = alice.post(f"/screening/{G}/handoff", data={"images": [paths(screened)[0]]})
    assert one.status_code == 200 and "Screening Images" in pdf_text(one.get_data())


def test_readers_get_the_pdf_without_changing_the_grid_and_other_labs_nothing(app, alice, bob, screened):
    before = db(app).execute("SELECT count(*) FROM audit_log WHERE grid_id=?", (G,)).fetchone()[0]
    assert bob.get(f"/screening/{G}/handoff").status_code == 200
    r = bob.post(f"/screening/{G}/handoff", data={"ice": "Thin"})
    assert r.status_code == 200 and r.get_data().startswith(b"%PDF")
    assert db(app).execute("SELECT count(*) FROM audit_log WHERE grid_id=?", (G,)).fetchone()[0] == before
    assert alice.get("/screening/NOPE-1-1/handoff").status_code == 404
    assert alice.get("/screening/NOPE-1-1/handoff/dataset?id=1").status_code == 404


def test_the_atlas_outlines_the_squares_and_zooms_in_on_them(app, screened):
    from PIL import Image
    from gridkeeper import handoff
    with app.test_request_context():
        from gridkeeper import core
        grid = core.fetch_grid(G, scope="all")
        tree = json.loads(grid["screening_images"])
        tree["atlas_marker"] = {"size": 0.03, "angle": 0}
        req = {"squares": ["Grid Square 2"], "new": [{"x": 0.42, "y": 0.48}]}
        whole, zoom = handoff.atlas_views(grid, tree, req)
    whole, zoom = Image.open(io.BytesIO(whole)).convert("RGB"), Image.open(io.BytesIO(zoom)).convert("RGB")
    W, H = whole.size
    side = 0.03 * W

    def near(im, x, y, colour):  # some pixel on the outline's left edge has (about) that colour
        return any(all(abs(a - b) < 60 for a, b in zip(im.getpixel((round(x - side / 2) + dx, round(y))), colour))
                   for dx in range(-3, 4))
    assert near(whole, 0.36 * W, 0.44 * H, handoff.COLLECT)       # Grid Square 2: screened, to collect on
    assert near(whole, 0.30 * W, 0.40 * H, handoff.SCREENED)      # Grid Square 1: screened only
    assert near(whole, 0.42 * W, 0.48 * H, handoff.NEW)           # a new square to collect on
    assert zoom.size[0] >= 1000 or zoom.size[1] >= 1000           # a small area, enlarged


def test_first_hole_is_each_squares_first_hole_with_images(app):
    """Its eucentric-height image and first exposure; holes without images are skipped."""
    from gridkeeper import core, handoff
    tree = {"squares": [
        {"square_id": "Grid Square 1", "square_path": "a/sq1.jpg", "holes": [
            {"hole_id": "H1", "hole_path": None, "exposures": [{"exposure_id": "Exp 1", "exposure_path": None}]},
            {"hole_id": "H2", "hole_path": "a/h2.jpg", "exposures": [{"exposure_id": "Exp 1", "exposure_path": "a/h2e1.jpg"},
                                                                    {"exposure_id": "Exp 2", "exposure_path": "a/h2e2.jpg"}]},
            {"hole_id": "H3", "hole_path": "a/h3.jpg", "exposures": [{"exposure_id": "Exp 1", "exposure_path": "a/h3e1.jpg"}]}]},
        {"square_id": "Grid Square 2", "square_path": None, "holes": [
            {"hole_id": "H1", "hole_path": None, "exposures": [{"exposure_id": "Exp 1", "exposure_path": "b/e1.jpg"},
                                                              {"exposure_id": "Exp 2", "exposure_path": "b/e2.jpg"}]}]}]}
    with app.test_request_context():
        orig = core.image_exists
        core.image_exists = lambda p: bool(p)
        try:
            images = handoff.tree_images(tree)
        finally:
            core.image_exists = orig
    assert [im["path"] for im in images if im["first"]] == ["a/h2.jpg", "a/h2e1.jpg", "b/e1.jpg"]
    assert [im["label"] for im in images][:3] == ["Grid square", "Hole H2", "Hole H2 · Exp 1"]


def test_defocus_text_is_kept_as_typed():
    from gridkeeper import handoff
    assert handoff.fmt_setting("defocus", "-0.8 -1.0;-1.2") == "-0.8, -1, -1.2 µm"
    assert handoff.fmt_setting("defocus", "-3 to -1 (0.3 increments)") == "-3 to -1 (0.3 increments) µm"


def test_stage_tilt_takes_zero_and_negative_angles(app, screened):
    from gridkeeper import handoff
    from werkzeug.datastructures import MultiDict
    with app.test_request_context():
        grid = {"grid_id": G, "parameters": "{}"}
        tree = {"squares": []}
        get = lambda v: handoff.parse(MultiDict({"stage_tilt": v}), grid, tree)["settings"].get("stage_tilt")
        assert get("0") == 0 and get("-35.5") == -35.5 and get("90") == 90
        assert get("91") is None and get("-91") is None and get("tilted") is None and get("") is None
    assert handoff.fmt_setting("stage_tilt", 0.0) == "0°" and handoff.fmt_setting("stage_tilt", -30.0) == "-30°"
