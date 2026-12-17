"""Freezing, screening, acquisition, inventory, trash, history, export/import, uploads."""
import io
import json
import re
import sqlite3
import threading

from openpyxl import load_workbook

from conftest import Client, mrc, png, tiff16


def db(app):
    c = sqlite3.connect(app.config["DB_PATH"])
    c.row_factory = sqlite3.Row
    return c


def history(app, gid):
    return [r["action"] for r in db(app).execute("SELECT action FROM audit_log WHERE grid_id=? ORDER BY id", (gid,))]


def test_every_page_renders(alice):
    for url in ["/inventory/", "/inventory/trash", "/freeze/", "/freeze/edit?grid=AL-1-1", "/screening/?grid=AL-1-1",
                "/acquisition/?grid=AL-1-2", "/inventory/inspect/AL-1-1", "/inventory/history/AL-1-1", "/",
                "/inventory/template", "/analysis/", "/analysis/?protein=", "/inventory/boxes", "/inventory/boxes?user=BO",
                "/inventory/?inspect=AL-1-2"]:
        assert alice.get(url).status_code == 200, url


def test_admin_page(admin):
    html = admin.get("/admin/").get_data(as_text=True)
    assert "next will be <b>1061</b>" in html
    assert "Recent Activity" in html
    assert "Current Registrations" not in html and 'class="simple members"' in html
    assert html.index("Lab Members") < html.index("Register New Lab Member")
    # each member row carries their box colour
    assert re.search(r'data-uid="\d+".*?box-chip" style="background: #[0-9a-f]{6}">AL<', html, re.S)


def test_activity_load_more(app, admin):
    con = db(app)
    con.executemany("INSERT INTO audit_log (ts, user_email, grid_id, action) VALUES (?, 'x', 'AL-1-1', ?)",
                    [(f"2026-01-01T00:00:{i:02d}Z", f"act {i}") for i in range(60)])
    con.commit()
    html = admin.get("/admin/").get_data(as_text=True)
    assert 'id="activity-more"' in html and "act 59" in html and "act 30" not in html
    before = re.search(r'data-before="(\d+)"', html).group(1)
    d = admin.get(f"/admin/activity?before={before}").get_json()
    assert "act 34" in d["html"] and "act 35" not in d["html"] and d["more"]
    assert d["html"].count("<li") == 25


def test_box_colours_differ_per_person(alice):
    html = alice.get("/inventory/").get_data(as_text=True)
    al = re.search(r'box-chip" style="background: (#\w+)"\s*>AL-1', html).group(1)
    bo = re.search(r'box-chip" style="background: (#\w+)"\s*>BO-1', html).group(1)
    assert al != bo


def test_history_back_goes_to_previous_page(alice):
    html = alice.get("/inventory/history/AL-1-1", headers={"Referer": "http://localhost/screening/?grid=AL-1-1"}).get_data(as_text=True)
    assert 'href="/screening/?grid=AL-1-1" data-back' in html
    html = alice.get("/inventory/history/AL-1-1", headers={"Referer": "http://evil.example/x"}).get_data(as_text=True)
    assert 'href="/inventory/" data-back' in html


# ------------------------------------------------------------------ freezing
GRID = {"grid_film": "Quantifoil", "grid_hole": "R 2/1", "grid_metal": "Cu", "grid_mesh": "300"}


def test_create_grid_and_history(app, alice):
    data = {"box": 1, "slot": 4, "sample": "S", "buffer": "B", "deterg": "none", "conc": "1.5", **GRID}
    assert alice.post("/freeze/", data={"box": 1, "slot": 4, "sample": ""}).status_code == 400
    assert alice.post("/freeze/", data={**data, "grid_hole": ""}).status_code == 400  # grid type incomplete
    assert alice.post("/freeze/", data=data).status_code == 302
    assert alice.post("/freeze/", data=data).status_code == 409
    assert 'value="1"' in alice.get("/freeze/").get_data(as_text=True)  # next box/slot = 2-1
    assert history(app, "AL-1-4") == ["created"]
    p = json.loads(db(app).execute("SELECT parameters FROM grids WHERE grid_id='AL-1-4'").fetchone()[0])
    assert p["grid_mesh"] == "Quantifoil R 2/1 Cu 300" and p["grid"]["hole"] == "R 2/1"
    alice.post("/freeze/edit/AL-1-4", data={**data, "sample": "S2", "conc": "2", "grid_film": "Quantifoil + 2 nm C"})
    row = db(app).execute("SELECT details FROM audit_log WHERE grid_id='AL-1-4' ORDER BY id DESC").fetchone()
    assert "Sample: S → S2" in row["details"] and "Conc: 1.5 → 2" in row["details"]
    assert "Grid Type: Quantifoil R 2/1 Cu 300 → Quantifoil R 2/1 Cu 300 + 2 nm C" in row["details"]


def test_custom_grid_type(app, alice):
    data = {"box": 3, "slot": 1, "sample": "S", "buffer": "B", "deterg": "none", "grid_film": "Other",
            "grid_custom": "C-flat 1.2/1.3 Au 300", "grid_hole": "R 2/1"}
    assert alice.post("/freeze/", data=data).status_code == 302
    p = json.loads(db(app).execute("SELECT parameters FROM grids WHERE grid_id='AL-3-1'").fetchone()[0])
    assert p["grid_mesh"] == "C-flat 1.2/1.3 Au 300" and p["grid"]["hole"] == ""


def test_copy_from_grid(alice):
    html = alice.get("/freeze/?from=AL-1-2").get_data(as_text=True)
    assert "Parameters copied from AL-1-2" in html
    assert 'value="Protein A"' in html and "25 mM HEPES" in html
    assert re.search(r'<option\s+selected>R 2/1</option>', html)


def test_grid_box_illustration(alice):
    html = alice.get("/inventory/inspect/AL-1-2").get_data(as_text=True)
    assert 'class="gridbox"' in html
    assert re.search(r'gb-slot occupied current[^"]*"\s+data-slot="2"', html)
    assert "Slot 3: AL-1-3" in html and "Slot 4: empty" in html


def test_sidebar_box_picker(alice):
    for page in ("/screening/", "/acquisition/"):
        html = alice.get(page + "?grid=AL-1-2").get_data(as_text=True)
        assert re.search(r'class="car-item" data-key="AL-1"\s+data-current', html)  # AL box 1 is open
        assert 'href="?grid=AL-1-3"' in html                       # neighbouring slot is a link
        assert re.search(r'gb-slot occupied current[^"]*"\s+data-slot="2"', html)
        assert "All Grids as a List" in html


def test_selection_shared_between_screening_and_acquisition(alice):
    alice.get("/screening/?grid=AL-1-3")
    html = alice.get("/acquisition/").get_data(as_text=True)
    assert "<code>AL-1-3</code>" in html and 'href="/screening/?grid=AL-1-3"' in html   # the Screening / Acquisition toggle
    alice.get("/acquisition/?grid=AL-1-1")
    html = alice.get("/screening/").get_data(as_text=True)
    assert "<code>AL-1-1</code>" in html and 'href="/acquisition/?grid=AL-1-1"' in html


def test_presets_save_share_manage(app, alice, bob):
    save = lambda c, **kw: c.post("/freeze/presets/save", data={**GRID, "sample": "X", "buffer": "B", **kw}).get_json()
    r = save(alice, preset_name="Std", kind="protein")
    assert not r["ok"] and r["conflict"]  # migrated preset with that name exists
    assert save(alice, preset_name="Std", kind="protein", overwrite="1")["ok"]
    r = save(alice, preset_name="Full", kind="recipe", shared="1", freezing_notes="ethane ok")
    full = next(p for p in r["presets"] if p["name"] == "Full")
    assert full["fields"]["grid"]["hole"] == "R 2/1" and full["fields"]["freezing_notes"] == "ethane ok"
    g_only = next(p for p in save(alice, preset_name="Blot", kind="grid")["presets"] if p["name"] == "Blot")
    assert "sample" not in g_only["fields"] and g_only["fields"]["time"] == 3.0

    # bob sees alice's shared recipe (not her private ones) and can't manage it
    bob_view = bob.get("/freeze/").get_data(as_text=True)
    assert '"name": "Full"' in bob_view and '"name": "Blot"' not in bob_view
    pid = full["id"]
    assert bob.post(f"/freeze/presets/{pid}/delete", headers={"X-Requested-With": "x"}).status_code == 403
    # owner renames, unshares, deletes
    assert alice.post(f"/freeze/presets/{pid}/rename", data={"name": "Full v2"}).get_json()["ok"]
    assert alice.post(f"/freeze/presets/{pid}/share", data={"shared": "0"}).get_json()["ok"]
    assert '"name": "Full v2"' not in bob.get("/freeze/").get_data(as_text=True)
    r = alice.post(f"/freeze/presets/{pid}/delete").get_json()
    assert r["ok"] and all(p["id"] != pid for p in r["presets"])


def test_admin_grid_catalog(app, admin, alice):
    r = admin.post("/admin/catalog", data={"films": "Quantifoil\nUltrAuFoil | Au\nC-flat", "holes": "R 2/1\nR 1.2/1.3",
                                           "metals": "Cu\nAu", "meshes": "300"})
    assert r.status_code == 302
    html = alice.get("/freeze/").get_data(as_text=True)
    assert "<option >C-flat</option>" in html or "<option>C-flat</option>" in html
    admin.post("/admin/catalog", data={"films": "", "holes": "x", "metals": "x", "meshes": "x"})
    assert "can&#39;t be empty" in admin.get("/admin/").get_data(as_text=True)
    admin.post("/admin/catalog", data={"reset": "1"})
    assert "HexAuFoil" in alice.get("/freeze/").get_data(as_text=True)


# ------------------------------------------------------------------ acquisition
def test_new_sessions_respect_floor_and_are_unique(app, alice):
    sids = []
    for _ in range(2):
        loc = alice.post("/acquisition/AL-1-1/new").headers["Location"]
        sids.append(int(re.search(r"session=(\d+)", loc).group(1)))
    assert sids == [1061, 1062]


def test_concurrent_session_requests_get_distinct_ids(app):
    from conftest import Client
    results, clients = [], []
    for _ in range(6):
        c = Client(app)
        c.login("alice@lab.test")
        clients.append(c)

    def go(c):
        loc = c.post("/acquisition/AL-1-1/new").headers["Location"]
        results.append(int(re.search(r"session=(\d+)", loc).group(1)))

    threads = [threading.Thread(target=go, args=(c,)) for c in clients]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(results) == 6 and len(set(results)) == 6


def test_session_save_delete_and_history(app, alice):
    alice.post("/acquisition/AL-1-1/1001/save", data={"pixel_size": "0.83", "defocus": "-1,-2"})
    p = db(app).execute("SELECT params_json FROM daq_sessions WHERE session_id=1001").fetchone()[0]
    assert '"pixel_size": 0.83' in p
    assert "session 1001 edited" in history(app, "AL-1-1")
    alice.post("/acquisition/AL-1-1/1001/delete")
    assert db(app).execute("SELECT COUNT(*) FROM daq_sessions WHERE session_id=1001").fetchone()[0] == 0
    assert alice.post("/acquisition/AL-1-2/1001/save", data={}).status_code == 404  # wrong grid


def test_renumber_session(app, alice, bob):
    import os
    alice.post("/acquisition/AL-1-1/1001/map", data={"file": (png(), "m.png")})
    img = os.path.join(app.config["IMAGE_DIR"], "AL-1-1")  # each grid's images are in a folder named after it
    assert os.path.isfile(os.path.join(img, "AL-1-1_session_1001_map.jpg"))
    taken = db(app).execute("SELECT session_id FROM daq_sessions WHERE grid_id='AL-1-2' LIMIT 1").fetchone()[0]

    r = alice.post("/acquisition/AL-1-1/1001/renumber", data={"new_id": str(taken)})   # used by another grid
    assert r.status_code == 302
    assert "already used by grid AL-1-2" in alice.get("/acquisition/?grid=AL-1-1").get_data(as_text=True)
    alice.post("/acquisition/AL-1-1/1001/renumber", data={"new_id": "abc"})
    assert db(app).execute("SELECT COUNT(*) FROM daq_sessions WHERE session_id=1001").fetchone()[0] == 1
    bob.post("/acquisition/AL-1-1/1001/renumber", data={"new_id": "1500"})             # not bob's grid
    assert not db(app).execute("SELECT 1 FROM daq_sessions WHERE session_id=1500").fetchone()

    r = alice.post("/acquisition/AL-1-1/1001/renumber", data={"new_id": "1500"})
    assert r.headers["Location"].endswith("session=1500")
    row = db(app).execute("SELECT grid_id, params_json FROM daq_sessions WHERE session_id=1500").fetchone()
    assert row[0] == "AL-1-1" and '"pixel_size": 0.95' in row[1]                     # parameters kept
    assert not db(app).execute("SELECT 1 FROM daq_sessions WHERE session_id=1001").fetchone()
    assert os.path.isfile(os.path.join(img, "AL-1-1_session_1500_map.jpg"))           # map follows the session
    assert not os.path.exists(os.path.join(img, "AL-1-1_session_1001_map.jpg"))
    assert history(app, "AL-1-1")[-1] == "session renumbered"
    html = alice.get("/acquisition/?grid=AL-1-1").get_data(as_text=True)
    assert "New sessions will now continue from <b>1501</b>" in html
    alice.post("/acquisition/AL-1-1/new")
    assert db(app).execute("SELECT MAX(session_id) FROM daq_sessions").fetchone()[0] == 1501


# ------------------------------------------------------------------ screening + uploads
def test_screening_tree_and_formats(app, alice):
    g = "AL-1-1"
    up = lambda d: alice.post(f"/screening/{g}/tree", data=d)
    assert up({"action": "bulk_squares", "file": [(png(), "a.png"), (tiff16(), "b.tif")]}).status_code == 302
    assert up({"action": "bulk_holes", "s": 0, "file": [(png(), "h1.png"), (png(), "h2.png")]}).status_code == 302
    assert up({"action": "bulk_exposures", "s": 0, "h": 1, "file": [(mrc(), "e1.mrc"), (png(), "e2.png")]}).status_code == 302
    html = alice.get(f"/screening/?grid={g}").get_data(as_text=True)
    for label in ("Grid Square 1", "Grid Square 2", "Hole H1", "Hole H2", "Grid Square 1 - Hole H2 Exp 2"):
        assert label in html
    thumbs = re.findall(r'src="(/thumbs/[^"]+)"', html)
    assert len(thumbs) == 6  # 2 grid square + 2 hole + 2 exposure images
    for t in thumbs:
        r = alice.get(t)
        assert r.status_code == 200 and r.mimetype == "image/jpeg", t
    views = set(re.findall(r'data-lightbox="(/view/[^"]+)"', html))
    for v in views:
        assert alice.get(v).mimetype == "image/jpeg", v
    # everything is stored as JPG, whatever was uploaded
    import os
    assert [f for f in os.listdir(app.config["IMAGE_DIR"]) if not f.startswith(".")] == [g]  # one folder per grid
    files = [f for f in sorted(os.listdir(os.path.join(app.config["IMAGE_DIR"], g))) if not f.startswith(".")]
    assert len(files) == 6 and all(f.endswith(".jpg") for f in files), files
    assert up({"action": "upload", "s": 0, "file": (io.BytesIO(b"not an image"), "x.txt")}).status_code == 302
    assert db(app).execute("SELECT status FROM grids WHERE grid_id=?", (g,)).fetchone()[0] == "Collected"


def test_jpg_kept_byte_for_byte_and_maps_are_jpg(app, alice):
    import os
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (300, 200), (10, 120, 200)).save(buf, "JPEG", quality=77)
    raw = buf.getvalue()
    alice.post("/screening/AL-1-1/atlas", data={"action": "upload", "file": (io.BytesIO(raw), "atlas.jpeg")})
    with open(os.path.join(app.config["IMAGE_DIR"], "AL-1-1", "AL-1-1_screening_atlas.jpg"), "rb") as f:
        assert f.read() == raw
    alice.post("/acquisition/AL-1-1/1001/map", data={"action": "upload", "file": (png(), "map.png")})
    assert os.path.isfile(os.path.join(app.config["IMAGE_DIR"], "AL-1-1", "AL-1-1_session_1001_map.jpg"))
    assert "AL-1-1_session_1001_map.jpg" in alice.get("/acquisition/?grid=AL-1-1&session=1001").get_data(as_text=True)


def test_bad_mrc_rejected(alice):
    r = alice.post("/screening/AL-1-1/atlas", data={"action": "upload", "file": (io.BytesIO(b"garbage"), "a.mrc")})
    assert r.status_code == 302
    assert "Could not read" in alice.get("/inventory/").get_data(as_text=True)


# ------------------------------------------------------------------ inventory
def test_search_blob_covers_buffer_and_session_notes(alice):
    html = alice.get("/inventory/").get_data(as_text=True)
    row = re.search(r'data-id="AL-1-1".*?data-text="([^"]*)"', html, re.S).group(1)
    for term in ("25 mm hepes", "b-og", "0.33", "good run", "1001", "quantifoil"):
        assert term in row, term


def test_export_one_row_per_session_and_reimport(app, alice):
    r = alice.post("/inventory/export", data={"ids": ["AL-1-2", "BO-1-1"], "format": "xlsx"})
    ws = load_workbook(io.BytesIO(r.data)).active
    rows = list(ws.iter_rows(values_only=True))
    header = rows[0]
    gid = header.index("Grid ID")
    ds = header.index("Dataset Collection ID")
    assert [(x[gid], x[ds]) for x in rows[1:]] == [("AL-1-2", 1002), ("AL-1-2", rows[2][ds]), ("BO-1-1", None)]
    csv = alice.post("/inventory/export", data={"ids": ["AL-1-2"], "format": "csv"}).data.decode("utf-8-sig")
    assert csv.splitlines()[0].startswith("Grid ID,Sample Name") and len(csv.strip().splitlines()) == 3

    # re-import into a renamed grid: new sessions get fresh IDs, existing IDs on other grids conflict
    text = csv.replace("AL-1-2", "AL-9-1")
    r = alice.post("/inventory/import", data={"file": (io.BytesIO(text.encode("utf-8-sig")), "x.csv"), "mode": "skip"})
    assert r.status_code == 302
    msg = alice.get("/inventory/").get_data(as_text=True)
    assert "Loaded: <b>1</b> grids and <b>0</b> sessions" in msg and "conflicts skipped: <b>2</b>" in msg
    import csv as csvmod
    table = list(csvmod.reader(io.StringIO(text)))
    col = table[0].index("Dataset Collection ID")
    for row in table[1:]:
        row[col] = ""  # blank IDs -> new ones are allocated
    out = io.StringIO()
    csvmod.writer(out).writerows(table)
    alice.post("/inventory/import", data={"file": (io.BytesIO(out.getvalue().encode("utf-8-sig")), "y.csv"),
                                          "mode": "overwrite"})
    n = db(app).execute("SELECT COUNT(*) FROM daq_sessions WHERE grid_id='AL-9-1'").fetchone()[0]
    assert n == 2


def _loc(app, gid):
    r = db(app).execute("SELECT parameters, grid_box_id, slot_number FROM grids WHERE grid_id=?", (gid,)).fetchone()
    return (json.loads(r[0]).get("falcon_id") or gid.split("-")[0], r[1], r[2])


def _move(client, gid, falcon, box, slot):
    return client.post(f"/inventory/move/{gid}", data={"falcon": falcon, "box": box, "slot": slot},
                       headers={"X-Requested-With": "fetch"})


def test_move_grid_to_empty_slot_keeps_id(app, alice):
    r = _move(alice, "AL-1-3", "AL", 4, 2)
    assert r.status_code == 200 and r.get_json()["ok"]
    assert _loc(app, "AL-1-3") == ("AL", 4, 2)
    assert history(app, "AL-1-3")[-1] == "moved"
    assert "AL-1 slot 3 → AL-4 slot 2" in db(app).execute(
        "SELECT details FROM audit_log WHERE grid_id='AL-1-3' ORDER BY id DESC").fetchone()[0]
    inv = alice.get("/inventory/").get_data(as_text=True)
    assert 'title="Moved here, originally AL-1 slot 3">AL-4 ↪' in inv
    insp = alice.get("/inventory/inspect/AL-1-3").get_data(as_text=True)
    assert "Originally AL-1 slot 3" in insp and 'class="gb-moved"' in insp
    # the slot it left stays taken (AL-1-3 still names it) and the slot it now fills is taken too
    taken = json.loads(re.search(r"const taken = new Set\((\[.*?\])\)", alice.get("/freeze/").get_data(as_text=True)).group(1))
    assert "1-3" in taken and "4-2" in taken

    # the slot it left in AL-1 is marked as moved out, with where it went in the tooltip
    for url in ("/inventory/inspect/AL-1-1", "/screening/?grid=AL-1-1", "/inventory/box-card/AL/1"):
        html = alice.get(url).get_data(as_text=True)
        assert "Slot 3: empty · AL-1-3 (Protein B) was moved to AL-4 slot 2" in html, url
        assert "gb-slot empty moved-out" in html and "gb-moved-out" in html, url
    # in the sidebar picker the marked slot links to the grid it went to
    assert re.search(r'href="\?grid=AL-1-3"[^>]*>\s*<g class="gb-slot empty moved-out',
                     alice.get("/screening/?grid=AL-1-1").get_data(as_text=True))
    # the Move panel still offers it as an empty target
    prev = alice.get("/inventory/box/AL/1?grid=AL-1-1").get_data(as_text=True)
    assert 'data-pick="3" data-occupant=""' in prev


def test_move_into_other_persons_box_and_swap(app, alice, bob):
    assert _move(alice, "AL-1-2", "BO", 1, 2).get_json()["ok"]     # empty slot in bob's box
    assert _loc(app, "AL-1-2") == ("BO", 1, 2)
    r = _move(alice, "AL-1-1", "BO", 1, 1)                          # BO-1-1 is there and alice can't move it
    assert r.status_code == 409 and "can't move" in r.get_json()["message"]
    assert _loc(app, "AL-1-1") == ("AL", 1, 1)                      # nothing changed
    assert _move(alice, "AL-1-1", "AL", 1, 3).get_json()["ok"]      # swap with her own AL-1-3
    assert _loc(app, "AL-1-1") == ("AL", 1, 3) and _loc(app, "AL-1-3") == ("AL", 1, 1)
    assert "swapped with AL-1-1" in db(app).execute(
        "SELECT details FROM audit_log WHERE grid_id='AL-1-3' ORDER BY id DESC").fetchone()[0]
    assert _move(bob, "AL-1-1", "BO", 2, 1).status_code == 403     # not bob's grid
    assert _move(alice, "AL-1-1", "NOPE", 1, 1).status_code == 409  # unknown box owner
    # bob's box view (filter BO) includes alice's grid stored there
    html = bob.get("/screening/?user=BO").get_data(as_text=True)
    assert 'href="?grid=AL-1-2"' in html


def test_new_grid_skips_slot_holding_moved_grid(app, alice):
    _move(alice, "AL-1-3", "AL", 2, 1)
    r = alice.post("/freeze/", data={"box": 2, "slot": 1, "sample": "S", "buffer": "B", "deterg": "d", **GRID})
    assert r.status_code == 409 and "currently holds grid" in r.get_data(as_text=True)


def test_discarded_grid_gives_up_its_slot(app, alice):
    alice.post("/inventory/bulk", data={"ids": ["AL-1-3"], "action": "status", "status": "Discarded"})
    _move(alice, "AL-1-3", "AL", 3, 1)                              # discarded grid sits in AL-3 slot 1
    assert _move(alice, "AL-1-2", "AL", 3, 1).get_json()["ok"]      # reusing it takes the discarded grid out
    assert _loc(app, "AL-1-2") == ("AL", 3, 1)
    assert _loc(app, "AL-1-3")[1:] == (None, None)
    assert history(app, "AL-1-3")[-1] == "removed from box"


def test_import_update_never_moves(app, alice):
    _move(alice, "AL-1-3", "AL", 7, 4)
    csv_text = alice.post("/inventory/export", data={"kind": "filtered", "format": "csv", "ids": ["AL-1-3"]}).get_data(as_text=True)
    alice.post("/inventory/import", data={"file": (io.BytesIO(csv_text.encode("utf-8-sig")), "x.csv"), "mode": "overwrite"})
    assert _loc(app, "AL-1-3") == ("AL", 7, 4)


def test_grid_dates_tracked(app, alice):
    alice.post("/freeze/", data={"box": 5, "slot": 1, "sample": "Dated", "buffer": "B", "deterg": "d", **GRID})
    row = lambda: db(app).execute("SELECT created_at, updated_at, discarded_at FROM grids WHERE grid_id='AL-5-1'").fetchone()
    created, updated, discarded = row()
    assert created and updated >= created and discarded is None
    db(app).execute("UPDATE grids SET updated_at='2000-01-01T00:00:00Z' WHERE grid_id='AL-5-1'").connection.commit()
    alice.post("/screening/AL-5-1/meta", data={"ice_quality": "Good", "notes": "n"})
    assert row()[1] > "2000"                                           # any audited change bumps it
    alice.post("/inventory/bulk", data={"ids": ["AL-5-1"], "action": "status", "status": "Discarded"})
    assert row()[2]                                                    # discarded date set
    html = alice.get("/screening/?grid=AL-5-1").get_data(as_text=True)
    assert "Discarded <time" in html and "Last modified <time" in html
    alice.post("/inventory/bulk", data={"ids": ["AL-5-1"], "action": "status", "status": "Screened"})
    assert row()[2] is None                                            # cleared when un-discarded
    csv_text = alice.post("/inventory/export", data={"kind": "filtered", "format": "csv", "ids": ["AL-5-1"]}).get_data(as_text=True)
    assert "Date Created (UTC)" in csv_text.splitlines()[0]


def test_bulk_status_trash_restore_purge(app, alice, bob):
    assert bob.post("/inventory/bulk", data={"ids": ["AL-1-1"], "action": "wipe"}).status_code == 302
    assert db(app).execute("SELECT deleted_at FROM grids WHERE grid_id='AL-1-1'").fetchone()[0] is None
    alice.post("/inventory/bulk", data={"ids": ["AL-1-3"], "action": "status", "status": "Discarded"})
    assert history(app, "AL-1-3")[-1] == "status changed"
    alice.post("/inventory/bulk", data={"ids": ["AL-1-1"], "action": "wipe"})
    assert "AL-1-1" not in alice.get("/inventory/").get_data(as_text=True).split("🗑️ Trash")[1]
    assert "AL-1-1" in alice.get("/inventory/trash").get_data(as_text=True)
    r = alice.post("/freeze/", data={"box": 1, "slot": 1, "sample": "S", "buffer": "B", "deterg": "d", **GRID})
    assert r.status_code == 409 and "in the Trash" in r.get_data(as_text=True)
    alice.post("/inventory/trash/AL-1-1/restore")
    assert db(app).execute("SELECT deleted_at FROM grids WHERE grid_id='AL-1-1'").fetchone()[0] is None
    alice.post("/inventory/bulk", data={"ids": ["AL-1-1"], "action": "wipe"})
    alice.post("/inventory/trash/AL-1-1/purge")
    assert db(app).execute("SELECT COUNT(*) FROM grids WHERE grid_id='AL-1-1'").fetchone()[0] == 0
    assert db(app).execute("SELECT COUNT(*) FROM daq_sessions WHERE grid_id='AL-1-1'").fetchone()[0] == 0
    assert history(app, "AL-1-1")[-1] == "permanently deleted"
    assert "no longer exists" in alice.get("/inventory/history/AL-1-1").get_data(as_text=True)


# ------------------------------------------------------------------ freezing date, outcomes, analysis, storage
def test_freezing_date(app, alice):
    r = alice.post("/freeze/", data={"box": 6, "slot": 1, "sample": "D", "buffer": "B", "deterg": "d", **GRID,
                                     "frozen_on": "2026-03-04"})
    assert r.status_code == 302
    q = lambda gid: db(app).execute("SELECT frozen_on FROM grids WHERE grid_id=?", (gid,)).fetchone()[0]
    assert q("AL-6-1") == "2026-03-04"
    bad = alice.post("/freeze/", data={"box": 6, "slot": 2, "sample": "D", "buffer": "B", "deterg": "d", **GRID,
                                       "frozen_on": "2999-01-01"})
    assert bad.status_code == 400                                   # future dates rejected
    alice.post("/freeze/", data={"box": 6, "slot": 2, "sample": "D", "buffer": "B", "deterg": "d", **GRID})
    assert q("AL-6-2") is not None                                  # blank -> today
    # edit: change it, and it's in the history; legacy grids (no date) can stay blank
    alice.post("/freeze/edit/AL-6-1", data={"sample": "D", "buffer": "B", "deterg": "d", **GRID, "frozen_on": "2026-03-05"})
    assert q("AL-6-1") == "2026-03-05"
    assert "Freezing date: 2026-03-04 → 2026-03-05" in db(app).execute(
        "SELECT details FROM audit_log WHERE grid_id='AL-6-1' ORDER BY id DESC").fetchone()[0]
    assert q("AL-1-1") is None
    alice.post("/freeze/edit/AL-1-1", data={"sample": "Protein A", "buffer": "B", "deterg": "d", **GRID, "frozen_on": ""})
    assert q("AL-1-1") is None
    assert 'datetime="2026-03-05" data-date data-plain' in alice.get("/inventory/").get_data(as_text=True)
    csv_text = alice.post("/inventory/export", data={"kind": "filtered", "format": "csv", "ids": ["AL-6-1"]}).get_data(as_text=True)
    assert "Freezing Date" in csv_text.splitlines()[0] and "2026-03-05" in csv_text


def test_session_outcome_fields(app, alice):
    alice.post("/acquisition/AL-1-1/1001/save", data={"outcome": "Usable Map", "resolution": "3.1", "particles": "250000",
                                                      "symmetry": "C2", "result_path": "EMD-12345"})
    p = json.loads(db(app).execute("SELECT params_json FROM daq_sessions WHERE session_id=1001").fetchone()[0])
    assert p["outcome"] == "Usable Map" and p["resolution"] == 3.1 and p["particles"] == 250000
    alice.post("/acquisition/AL-1-1/1001/save", data={"outcome": "made up"})
    p = json.loads(db(app).execute("SELECT params_json FROM daq_sessions WHERE session_id=1001").fetchone()[0])
    assert p["outcome"] == "Usable Map"                              # unknown outcome ignored
    assert "<b>3.1 Å</b>" in alice.get("/inventory/inspect/AL-1-1").get_data(as_text=True)
    assert 'name="resolution"' in alice.get("/acquisition/?grid=AL-1-1").get_data(as_text=True)


def test_conditions_analysis(app, alice):
    # Protein A: AL-1-1 (good ice, 3.1 A) and AL-1-2 (thick ice) differ in blot time
    alice.post("/screening/AL-1-1/meta", data={"ice_quality": "Good", "notes": ""})
    alice.post("/screening/AL-1-2/meta", data={"ice_quality": "Too Thick", "notes": ""})
    alice.post("/freeze/edit/AL-1-2", data={"sample": "Protein A", "buffer": "25 mM HEPES", "deterg": "0.5% b-OG",
                                            **GRID, "time": "6", "conc": "0.33", "force": "4", "hum": "95"})
    alice.post("/freeze/edit/AL-1-1", data={"sample": "Protein A", "buffer": "25 mM HEPES", "deterg": "0.5% b-OG",
                                            **GRID, "time": "4", "conc": "0.33", "force": "4", "hum": "95"})
    alice.post("/acquisition/AL-1-1/1001/save", data={"resolution": "3.1", "outcome": "Usable Map"})
    html = alice.get("/analysis/?protein=protein+a").get_data(as_text=True)
    assert "Blot Time (s)" in html and "By Condition" in html
    assert "3.1 Å" in html and "Protein B" not in html.split("By Condition")[1]
    assert "Same for every grid here" in html and "Humidity (%)</b> 95" in html
    assert 'href="/inventory/?inspect=AL-1-1"' in html and 'href="/inventory/?inspect=AL-1-2"' in html
    link = re.search(r'<a href="(/analysis/\?[^"]*c\.time=4)"', html)
    assert link, "blot time values link to a drill-down"
    drill = alice.get(link.group(1).replace("&amp;", "&")).get_data(as_text=True)
    assert "Only grids with" in drill and "Blot Time (s): <b>4</b>" in drill and "1 of 2 grids" in drill
    assert "vs <b>0%</b> for the other 1 grid" in drill and "▲ 100 pts" in drill
    assert "AL-1-2" not in drill.split("Every Grid")[1]
    # text conditions typed differently still drill down together
    alice.post("/freeze/edit/AL-1-2", data={"sample": "Protein A", "buffer": "25 mM HEPES", "deterg": "0,5% B-OG",
                                            **GRID, "time": "6", "conc": "0.33", "force": "4", "hum": "95"})
    both = alice.get("/analysis/?protein=protein+a&c.deterg=0.5%25+b-og").get_data(as_text=True)
    assert "2 of 2 grids" in both
    # ice + outcome breakdowns and the dataset table
    assert "Ice Quality" in html and "Dataset Outcomes" in html and "Usable Map" in html
    assert re.search(r'<code>1001</code>.*?<b>3.1 Å</b>.*?Usable Map', html, re.S)


def test_analysis_combinations_and_timeline(app, alice):
    for slot, (t_, d) in enumerate([("3", "2026-01-10"), ("3", "2026-01-20"), ("5", "2026-02-03")], start=1):
        alice.post("/freeze/", data={"box": 8, "slot": slot, "sample": "Combo", "buffer": "B", "deterg": "d", **GRID,
                                     "time": t_, "frozen_on": d})
    alice.post("/screening/AL-8-1/meta", data={"ice_quality": "Good", "notes": ""})
    alice.post("/screening/AL-8-3/meta", data={"ice_quality": "Too Thick", "notes": ""})
    html = alice.get("/analysis/?protein=combo").get_data(as_text=True)
    assert "Combinations Tried" not in html           # only one condition varies: the per-condition table says it all
    assert "Over Time" in html and "2026-01" in html and "2026-02" in html
    alice.post("/freeze/edit/AL-8-2", data={"sample": "Combo", "buffer": "B", "deterg": "d", **GRID, "time": "3",
                                            "force": "2", "frozen_on": "2026-01-20"})
    html = alice.get("/analysis/?protein=combo").get_data(as_text=True)
    assert "Combinations Tried for Combo" in html
    best = html.split("Combinations Tried for Combo")[1].split("</tbody>")[0]
    assert best.index("100%") < best.index("0%")       # good-ice rate ranks first
    assert 'href="/freeze/?from=AL-8-1"' in best
    # across all proteins: no ranking of combinations, and a warning that proteins are mixed
    everyone = alice.get("/analysis/?protein=").get_data(as_text=True)
    assert "Combinations Tried" not in everyone and "These numbers mix different proteins" in everyone
    assert "These numbers mix different proteins" not in html


def test_detergent_is_optional_and_old_columns_import(app, alice):
    html = alice.get("/freeze/").get_data(as_text=True)
    assert "Detergent / Additive" in html and "Blotting Detergent" not in html and "Dilution" not in html
    vitri = html.split("❄️ Vitrification</h3>")[1]
    assert 'name="deterg"' in vitri                      # sits with the vitrification conditions
    # left blank, the detergent is recorded as None
    assert alice.post("/freeze/", data={"box": 9, "slot": 1, "sample": "S", "buffer": "B", **GRID}).status_code == 302
    p = json.loads(db(app).execute("SELECT parameters FROM grids WHERE grid_id='AL-9-1'").fetchone()[0])
    assert p["detergent"] == "None" and "dilution_factor" not in p
    csv_text = alice.post("/inventory/export", data={"kind": "filtered", "format": "csv", "ids": ["AL-1-1"]}).get_data(as_text=True)
    assert "Detergent / Additive" in csv_text.splitlines()[0] and "Dilution" not in csv_text.splitlines()[0]
    # old files with a "Blotting Detergent" or "Detergent" column (and a Dilution Factor) still import
    for n, name in ((4, "Blotting Detergent"), (3, "Detergent")):
        old = csv_text.replace("Detergent / Additive", name + ",Dilution Factor", 1).replace("AL-1-1", f"AL-9-{n}")
        old = old.replace("0.5% b-OG", "0.5% b-OG,2", 1).replace("0.5% b-OG", "0.01% LMNG")
        alice.post("/inventory/import", data={"file": (io.BytesIO(old.encode("utf-8-sig")), "old.csv"), "mode": "skip"})
        p = json.loads(db(app).execute(f"SELECT parameters FROM grids WHERE grid_id='AL-9-{n}'").fetchone()[0])
        assert p["detergent"] == "0.01% LMNG", name
    # a new grid imported without a detergent gets None
    head = "Grid ID,Sample Name,Storage Box No.,Slot Position,Grid Film,Hole Pattern,Buffer Composition\n"
    alice.post("/inventory/import", data={"file": (io.BytesIO((head + "AL-9-2,S,9,2,Quantifoil,R 2/1,B\n").encode()), "n.csv"),
                                          "mode": "skip"})
    p = json.loads(db(app).execute("SELECT parameters FROM grids WHERE grid_id='AL-9-2'").fetchone()[0])
    assert p["detergent"] == "None"


def test_box_panel(app, alice):
    _move(alice, "AL-1-3", "BO", 2, 1)                               # one of alice's grids sits in bob's box
    html = alice.get("/inventory/box-card/AL/1").get_data(as_text=True)
    assert "Loose in falcon tube <b>AL</b>" in html and 'href="/inventory/?inspect=AL-1-1"' in html
    html = alice.get("/inventory/box-card/BO/2").get_data(as_text=True)
    assert 'href="/inventory/?inspect=AL-1-3"' in html


def test_frames_per_movie_and_usable_ice(app, alice):
    html = alice.get("/acquisition/?grid=AL-1-1").get_data(as_text=True)
    assert "Frames per Movie" in html
    assert html.index('name="file_type"') < html.index('name="frames"') < html.index('name="raw_data_path"')
    alice.post("/acquisition/AL-1-1/1001/save", data={"file_type": "EER", "frames": "40"})
    p = json.loads(db(app).execute("SELECT params_json FROM daq_sessions WHERE session_id=1001").fetchone()[0])
    assert p["frames"] == 40
    csv_text = alice.post("/inventory/export", data={"kind": "filtered", "format": "csv", "ids": ["AL-1-1"]}).get_data(as_text=True)
    assert "Frames per Movie" in csv_text.splitlines()[0]

    screen = alice.get("/screening/?grid=AL-1-1").get_data(as_text=True)
    assert 'value="Usable"' in screen and "Crystalline" not in screen
    alice.post("/screening/AL-1-1/meta", data={"ice_quality": "Usable", "notes": ""})
    assert db(app).execute("SELECT ice_quality FROM grids WHERE grid_id='AL-1-1'").fetchone()[0] == "Usable"
    an = alice.get("/analysis/?protein=protein+a").get_data(as_text=True)
    assert '<span class="ice-ok">~ Usable</span>' in an          # shown, but not counted as good ice
    # an old spreadsheet that still says Crystalline/Devitrified imports as Usable
    old = csv_text.lstrip("\ufeff").replace("AL-1-1", "AL-9-3").replace(",Not Screened Yet,", ",Crystalline/Devitrified,")
    alice.post("/inventory/import", data={"file": (io.BytesIO(old.encode("utf-8-sig")), "old.csv"), "mode": "skip"})
    assert db(app).execute("SELECT ice_quality FROM grids WHERE grid_id='AL-9-3'").fetchone()[0] == "Usable"


# ------------------------------------------------------------------ import template rules
def _template(alice):
    return load_workbook(io.BytesIO(alice.get("/inventory/template").data))


def test_template_has_dropdowns_and_limits(alice):
    wb = _template(alice)
    assert wb.sheetnames[:2] == ["Instructions", "Grid Import Template"] and wb["Lists"].sheet_state == "hidden"
    ws = wb["Grid Import Template"]
    header = [c.value for c in ws[1]]
    col = {h: openpyxl_letter(i) for i, h in enumerate(header, start=1)}
    rules = {}
    for dv in ws.data_validations.dataValidation:
        for rng in str(dv.sqref).split():
            rules[rng.split("2:")[0]] = dv
    lists = wb["Lists"]
    list_cols = {lists.cell(1, c).value: [lists.cell(r, c).value for r in range(2, lists.max_row + 1) if lists.cell(r, c).value]
                 for c in range(1, lists.max_column + 1)}
    assert list_cols["Observed Ice Quality"] == ["Not Screened Yet", "Excellent (Monolayer)", "Good", "Usable",
                                                 "Too Thick", "Too Thin", "Empty / Damaged"]
    assert "Other" in list_cols["Grid Film"] and "R 2/1" in list_cols["Hole Pattern"]
    assert "Owner Account" not in header and "User Initials" not in header and "Owner Account" not in list_cols
    assert list_cols["Outcome"][0] == "Not Processed Yet" and "" not in list_cols["Outcome"]
    for h in ("Status", "Grid Film", "Hole Pattern", "Grid Metal", "Mesh Number",
              "Observed Ice Quality", "Microscope Used", "File Type", "Outcome"):
        assert rules[col[h]].type == "list" and rules[col[h]].formula1.startswith("Lists!"), h
    assert rules[col["Slot Position"]].operator == "between" and rules[col["Slot Position"]].formula2 == "4"
    assert rules[col["Humidity (%)"]].formula2 == "100"
    assert "Dilution Factor" not in col
    assert rules[col["Frames per Movie"]].type == "whole"
    assert rules[col["Freezing Date"]].formula2 == "TODAY()"
    assert all(dv.errorStyle == "stop" for dv in ws.data_validations.dataValidation)
    assert ws[f'{col["Buffer Composition"]}1'].fill.start_color.rgb.endswith("C0392B")   # required = red
    info = {r[0].value: r for r in wb["Instructions"].iter_rows(min_row=2) if r[0].value}
    assert info["Detergent / Additive"][1].value != "yes" and "0 to 100" in info["Humidity (%)"][2].value


def openpyxl_letter(i):
    from openpyxl.utils import get_column_letter
    return get_column_letter(i)


def _fill(alice, rows):
    """A filled-in template (xlsx) with the given {header: value} rows."""
    wb = _template(alice)
    ws = wb["Grid Import Template"]
    header = [c.value for c in ws[1]]
    for r in rows:
        ws.append([r.get(h) for h in header])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


GOOD_ROW = {"Grid ID": "AL-20-1", "Sample Name": "Imp", "Storage Box No.": 20, "Slot Position": 1,
            "Grid Film": "Quantifoil", "Hole Pattern": "R 2/1", "Grid Metal": "Cu", "Mesh Number": "300",
            "Buffer Composition": "HEPES", "Detergent / Additive": "None", "Humidity (%)": 95, "Freezing Date": "2026-01-05"}


def test_import_rejects_values_the_tabs_dont_allow(app, alice):
    bad = [{**GOOD_ROW, "Observed Ice Quality": "Kinda ok"},
           {**GOOD_ROW, "Grid ID": "AL-20-2", "Slot Position": 5},
           {**GOOD_ROW, "Grid ID": "AL-20-3", "Grid Film": "UltrAuFoil", "Grid Metal": "Cu", "Humidity (%)": 120},
           {**GOOD_ROW, "Grid ID": "AL-20-4", "Buffer Composition": None, "Freezing Date": "2999-01-01",
            "Dataset Collection ID": "abc", "File Type": "AVI"}]
    alice.post("/inventory/import", data={"file": (_fill(alice, bad), "t.xlsx"), "mode": "skip"})
    msg = alice.get("/inventory/").get_data(as_text=True)
    assert "Nothing was imported" in msg
    for snippet in ("row 2, Observed Ice Quality &#39;Kinda ok&#39;", "row 3, Slot Position &#39;5&#39;: must be at most 4",
                    "UltrAuFoil grids only come in Au", "must be at most 100",
                    "row 5, Buffer Composition: is required", "is in the future", "must be a number",
                    "File Type &#39;AVI&#39;"):
        assert snippet in msg, snippet
    assert db(app).execute("SELECT COUNT(*) FROM grids WHERE grid_id LIKE 'AL-20-%'").fetchone()[0] == 0

    ok = [GOOD_ROW, {"Grid ID": "AL-20-1", "Dataset Collection ID": None, "Microscope Used": "Krios 300kV",
                     "File Type": "EER", "Frames per Movie": 40, "Outcome": "Usable map", "Resolution (Å)": 3.2}]
    alice.post("/inventory/import", data={"file": (_fill(alice, ok), "t.xlsx"), "mode": "skip"})
    assert "Loaded: <b>1</b> grids and <b>1</b> sessions" in alice.get("/inventory/").get_data(as_text=True)
    p = json.loads(db(app).execute("SELECT params_json FROM daq_sessions WHERE grid_id='AL-20-1'").fetchone()[0])
    assert p["frames"] == 40 and p["outcome"] == "Usable Map"   # old lower-case spelling still imports
    owner = db(app).execute("SELECT u.email FROM grids g JOIN users u ON u.id = g.owner_id WHERE g.grid_id='AL-20-1'").fetchone()[0]
    assert owner == "alice@lab.test"                                   # the uploader owns new grids


def test_import_ownership_follows_uploader(app, alice, admin):
    """An old file's Owner Account column is ignored; updates never change who owns a grid."""
    csv_text = admin.post("/inventory/export", data={"kind": "filtered", "format": "csv", "ids": ["AL-1-1"]}).get_data(as_text=True)
    csv_text = csv_text.lstrip("\ufeff")
    head = csv_text.splitlines()[0]
    assert "Owner Account" not in head and "Owner (info)" in head
    lines = csv_text.replace("Grid ID,", "Owner Account,Grid ID,", 1).splitlines()
    lines[1] = "bob@lab.test," + lines[1]
    old = "\n".join(lines)
    admin.post("/inventory/import", data={"file": (io.BytesIO(old.encode("utf-8-sig")), "o.csv"), "mode": "overwrite"})
    q = "SELECT u.email FROM grids g JOIN users u ON u.id = g.owner_id WHERE g.grid_id=?"
    assert db(app).execute(q, ("AL-1-1",)).fetchone()[0] == "alice@lab.test"   # admin's update kept alice as owner
    new = "\n".join([lines[0], lines[1].replace("AL-1-1", "ADM-5-1")])
    admin.post("/inventory/import", data={"file": (io.BytesIO(new.encode("utf-8-sig")), "n.csv"), "mode": "skip"})
    assert db(app).execute(q, ("ADM-5-1",)).fetchone()[0] == "admin@lab.test"  # not bob: the uploader


def test_full_export_reimports_cleanly(app, admin):
    """An export of everything (including a grid whose owner no longer has an account) passes the checks."""
    ids = [r[0] for r in db(app).execute("SELECT grid_id FROM grids WHERE deleted_at IS NULL")]
    data = admin.post("/inventory/export", data={"kind": "filtered", "format": "xlsx", "ids": ids}).data
    admin.post("/inventory/import", data={"file": (io.BytesIO(data), "all.xlsx"), "mode": "overwrite"})
    msg = admin.get("/inventory/").get_data(as_text=True)
    assert "Nothing was imported" not in msg and "Import process completed successfully" in msg


def test_admin_deletes_account(app, admin):
    con = db(app)
    uid = lambda e: con.execute("SELECT id FROM users WHERE email=?", (e,)).fetchone()[0]
    alice_id, bob_id, admin_id = uid("alice@lab.test"), uid("bob@lab.test"), uid("admin@lab.test")
    html = admin.get("/admin/").get_data(as_text=True)
    assert 'id="delete-user"' in html and '<option value="user">User</option>' in html

    # can't delete yourself
    admin.post("/admin/user/delete", data={"user_id": admin_id})
    assert db(app).execute("SELECT 1 FROM users WHERE id=?", (admin_id,)).fetchone()
    # alice owns grids: refused until someone takes them over
    r = admin.post("/admin/user/delete", data={"user_id": alice_id}, follow_redirects=True)
    assert "Choose who takes them over" in r.get_data(as_text=True)
    assert db(app).execute("SELECT 1 FROM users WHERE id=?", (alice_id,)).fetchone()
    owned = [r[0] for r in db(app).execute("SELECT grid_id FROM grids WHERE owner_id=?", (alice_id,))]
    assert owned
    r = admin.post("/admin/user/delete", data={"user_id": alice_id, "transfer_to": bob_id}, follow_redirects=True)
    assert "Account alice@lab.test deleted" in r.get_data(as_text=True)
    c = db(app)
    assert not c.execute("SELECT 1 FROM users WHERE id=?", (alice_id,)).fetchone()
    assert all(c.execute("SELECT owner_id FROM grids WHERE grid_id=?", (g,)).fetchone()[0] == bob_id for g in owned)
    assert "owner changed" in history(app, owned[0])
    assert c.execute("SELECT details FROM audit_log WHERE action='user deleted'").fetchone()[0].startswith("alice@lab.test (AL")


def test_deleted_user_is_logged_out(app, admin, alice):
    bob_id = db(app).execute("SELECT id FROM users WHERE email='bob@lab.test'").fetchone()[0]
    alice_id = db(app).execute("SELECT id FROM users WHERE email='alice@lab.test'").fetchone()[0]
    admin.post("/admin/user/delete", data={"user_id": alice_id, "transfer_to": bob_id})
    assert alice.get("/inventory/").status_code == 302


def test_theme_is_remembered_per_user(app, alice, bob):
    """The theme defaults to the system's, and a user's choice is kept on the server for their next visit."""
    assert b"data-theme=" not in alice.get("/inventory/").data
    r = alice.post("/account/theme", data={"theme": "light", "next": "/screening/"})
    assert r.status_code == 302 and r.headers["Location"] == "/screening/"
    assert b'<html lang="en" data-theme="light">' in alice.get("/inventory/").data
    assert b"data-theme=" not in bob.get("/inventory/").data  # per user
    c = Client(app)  # a new login (another browser) gets the saved theme
    c.login("alice@lab.test")
    assert b'data-theme="light"' in c.get("/inventory/").data
    assert alice.post("/account/theme", data={"theme": "dark"},
                      headers={"X-Requested-With": "fetch", "X-CSRF-Token": alice.token()}).status_code == 204
    assert b'data-theme="dark"' in alice.get("/inventory/").data
    alice.post("/account/theme", data={"theme": "system"})
    assert b"data-theme=" not in alice.get("/inventory/").data
    assert alice.post("/account/theme", data={"theme": "purple"},
                      headers={"X-Requested-With": "fetch", "X-CSRF-Token": alice.token()}).status_code == 400
    assert alice.post("/account/theme", data={"theme": "light", "next": "//evil.test"}).headers["Location"] == "/"


def _falcons(app):
    return {r[0] for r in db(app).execute("SELECT falcon_id FROM falcons")}


def test_admin_renames_and_deletes_falcons(app, admin, alice):
    admin.post("/admin/falcon", data={"falcon": "XX"})  # XX-1-1 (seeded) is stored in falcon XX
    r = admin.post("/admin/falcon/rename", data={"falcon": "XX", "new_name": "yy"})
    assert r.status_code == 302 and {"YY"} <= _falcons(app) and "XX" not in _falcons(app)
    assert _loc(app, "XX-1-1") == ("YY", 1, 1)  # the grid moved with its falcon; its ID stays
    assert "falcon renamed" in admin.get("/inventory/history/XX-1-1").get_data(as_text=True)
    # names already in use (a falcon or someone's initials) are refused
    admin.post("/admin/falcon", data={"falcon": "ZZ"})
    admin.post("/admin/falcon/rename", data={"falcon": "YY", "new_name": "ZZ"})
    admin.post("/admin/falcon/rename", data={"falcon": "YY", "new_name": "AL"})
    assert {"YY", "ZZ"} <= _falcons(app) and "AL" not in _falcons(app)
    # a falcon that still holds grids can't be deleted; an empty one can
    admin.post("/admin/falcon/delete", data={"falcon": "YY"})
    assert "YY" in _falcons(app)
    admin.post("/admin/falcon/delete", data={"falcon": "ZZ"})
    assert "ZZ" not in _falcons(app)
    # a falcon named after a member's initials is only a list entry: alice's grids stay in her boxes
    db(app).execute("INSERT INTO falcons VALUES ('AL', 'system')").connection.commit()
    admin.post("/admin/falcon/rename", data={"falcon": "AL", "new_name": "ZZ"})
    assert "ZZ" in _falcons(app) and _loc(app, "AL-1-1") == ("AL", 1, 1)
    db(app).execute("INSERT INTO falcons VALUES ('AL', 'system')").connection.commit()
    admin.post("/admin/falcon/delete", data={"falcon": "AL"})
    assert "AL" not in _falcons(app) and _loc(app, "AL-1-1") == ("AL", 1, 1)
    # admins only
    assert alice.post("/admin/falcon/delete", data={"falcon": "ZZ"}).status_code in (302, 403)
    assert "ZZ" in _falcons(app)
    assert admin.post("/admin/falcon/delete", data={"falcon": "NOPE"}).status_code in (302, 404)


def test_atlas_first_screening_workflow(app, alice, bob):
    """Upload the atlas, click it to add the screened grid squares, open a square to add its images."""
    g = "AL-1-1"
    page = lambda c=alice, q="": c.get(f"/screening/?grid={g}{q}").get_data(as_text=True)
    tree = lambda: json.loads(db(app).execute("SELECT screening_images FROM grids WHERE grid_id=?", (g,)).fetchone()[0])
    fetch = lambda c=alice: {"X-Requested-With": "fetch", "X-CSRF-Token": c.token()}
    act = lambda d, c=alice: c.post(f"/screening/{g}/tree", data=d, headers=fetch(c))

    html = page()  # 1) no atlas yet: only the upload, no grid square tools
    assert "Start by uploading the grid atlas" in html and 'class="atlas-frame"' not in html
    assert "Add Grid Squares" not in html
    alice.post(f"/screening/{g}/atlas", data={"file": (png(), "atlas.png")})

    # 2) clicking the atlas adds a grid square at that spot
    r = act({"action": "add_square_at", "x": "0.25", "y": "0.6"})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "s": 0, "square_id": "Grid Square 1"}
    assert act({"action": "add_square_at", "x": "0.7", "y": "0.2"}).get_json()["s"] == 1
    assert [q["atlas_pos"] for q in tree()["squares"]] == [{"x": 0.25, "y": 0.6}, {"x": 0.7, "y": 0.2}]
    html = page()
    assert 'style="left: 25.0%; top: 60.0%"' in html and "2 grid squares</span>" in html
    assert html.count('class="preview"') == 0  # the atlas is drawn once, as the map; squares have no images yet
    assert "From images" not in html and "View Image</button>" not in html and "Add Grid Squares from Images" not in html
    assert 'aria-label="Delete the atlas image"' in html and 'aria-label="Replace the atlas image"' in html
    assert 'id="atlas-edit"' in html and 'id="atlas-edit"' not in page(bob)  # edit mode only for editors
    # every outline on the atlas shares one size and rotation, saved for the grid
    assert 'style="--sq: 0.03; --rot: 0deg"' in html
    assert act({"action": "set_shape", "size": "0.05", "angle": "-12.5"}).status_code == 200
    assert tree()["atlas_marker"] == {"size": 0.05, "angle": -12.5}
    assert 'style="--sq: 0.05; --rot: -12.5deg"' in page()
    for bad in ({"size": "0", "angle": "0"}, {"size": "0.05", "angle": "200"}, {"size": "x", "angle": "0"}):
        assert act({"action": "set_shape", **bad}).status_code == 400
    assert act({"action": "set_shape", "size": "0.1", "angle": "0"}, bob).status_code == 403
    assert tree()["atlas_marker"]["size"] == 0.05
    for bad in ({"x": "1.5", "y": "0.5"}, {"x": "abc", "y": "0.5"}):
        assert act({"action": "add_square_at", **bad}).status_code == 400
    assert act({"action": "add_square_at", "x": "0.1", "y": "0.1"}, bob).status_code == 403  # not bob's grid
    assert len(tree()["squares"]) == 2

    # 3) a change inside a square's pop-up reloads the page with that pop-up open again
    r = alice.post(f"/screening/{g}/tree", data={"action": "upload", "s": 1, "file": (png(), "sq.png")})
    assert r.status_code == 302 and r.headers["Location"].endswith(f"grid={g}&sq=1")
    assert "const reopen = 1;" in page(q="&sq=1")
    r = alice.post(f"/screening/{g}/tree", data={"action": "remove_square", "s": 0})
    assert "sq=" not in r.headers["Location"]

    # squares that aren't on the atlas (bulk image upload, older grids) are listed under it and can be placed
    alice.post(f"/screening/{g}/tree", data={"action": "bulk_squares", "file": [(png(), "a.png")]})
    html = page()
    assert "Grid Squares Not on the Atlas" in html and 'data-open="1"' in html
    act({"action": "set_pos", "s": 1, "x": "0.5", "y": "0.5"})
    assert "Grid Squares Not on the Atlas" not in page()
    act({"action": "set_pos", "s": 1, "x": "0.4", "y": "0.5"})
    act({"action": "clear_pos", "s": 1})
    hist = alice.get(f"/inventory/history/{g}").get_data(as_text=True)
    for text in ("added Grid Square 1 on the atlas", "marked Grid Square 3 on the atlas",
                 "moved Grid Square 3 on the atlas", "removed Grid Square 3 from the atlas"):
        assert text in hist, text


def test_squares_without_atlas_stay_reachable(app, alice):
    """Grids screened before the atlas workflow (squares, no atlas) still list their squares."""
    g = "AL-1-2"
    alice.post(f"/screening/{g}/tree", data={"action": "add_square"})
    html = alice.get(f"/screening/?grid={g}").get_data(as_text=True)
    assert "Grid Squares Not on the Atlas" in html and 'data-open="0"' in html
    assert "Upload an atlas to place them on it." in html and "Start by uploading" not in html


def test_square_hover_preview(app, alice):
    """Hovering a grid square shows its image and first exposure, and counts the images not shown."""
    from gridkeeper.views.screening import square_preview
    g = "AL-1-1"
    up = lambda d: alice.post(f"/screening/{g}/tree", data=d)
    tree = lambda: json.loads(db(app).execute("SELECT screening_images FROM grids WHERE grid_id=?", (g,)).fetchone()[0])
    up({"action": "add_square"})
    with app.app_context():
        assert square_preview(tree()["squares"][0]) == {"square": None, "sq_label": "", "exposure": None, "exp_label": "", "more": 0}
    up({"action": "bulk_holes", "s": 0, "file": [(png(), "h1.png"), (png(), "h2.png")]})
    up({"action": "bulk_exposures", "s": 0, "h": 1, "file": [(png(), "e1.png"), (png(), "e2.png")]})
    with app.app_context():
        p = square_preview(tree()["squares"][0])
    assert p["square"].endswith("H1_eucentric.jpg") and p["sq_label"] == "Hole H1"
    assert p["exposure"].endswith("H2_exposure_1.jpg") and p["exp_label"] == "Hole H2 · Exp 1"
    assert p["more"] == 2  # the second hole image + the second exposure
    html = alice.get(f"/screening/?grid={g}").get_data(as_text=True)
    assert "const PREVIEW = [" in html and "label: \"Hole H2 \\u00b7 Exp 1\", more: 2" in html
    # once the grid square has its own image, the card shows that instead of the hole image
    up({"action": "upload", "s": 0, "file": (png(), "sq.png")})
    with app.app_context():
        p = square_preview(tree()["squares"][0])
    assert p["sq_label"] == "Grid square" and p["more"] == 3  # both hole images + the second exposure


def test_exposures_are_added_by_upload_and_removed_with_their_image(app, alice):
    """A hole's exposures come from its upload zone; deleting an exposure's image removes the exposure."""
    g = "AL-1-1"
    up = lambda d: alice.post(f"/screening/{g}/tree", data=d)
    tree = lambda: json.loads(db(app).execute("SELECT screening_images FROM grids WHERE grid_id=?", (g,)).fetchone()[0])
    up({"action": "add_square"})
    up({"action": "add_hole", "s": 0})
    up({"action": "bulk_exposures", "s": 0, "h": 0, "file": [(png(), "e1.png"), (png(), "e2.png"), (png(), "e3.png")]})
    exps = tree()["squares"][0]["holes"][0]["exposures"]
    assert [x["exposure_id"] for x in exps] == ["Exp 1", "Exp 2", "Exp 3"] and all(x["exposure_path"] for x in exps)
    html = alice.get(f"/screening/?grid={g}").get_data(as_text=True)
    assert 'value="bulk_exposures"' in html and "Add acquisition images" in html
    assert "remove_exposure" not in html and "Add Exposure" not in html
    # quadrants: the grid square, then the hole (eucentric image + acquisitions split into quadrants), then "add holes"
    assert html.count('class="quad"') == 2 and 'class="quad quad-add"' in html and 'quad-body split' in html
    assert "Upload the grid square image" in html and 'value="add_hole"' not in html and 'value="bulk_holes"' in html
    assert up({"action": "delete_image", "s": 0, "h": 0, "e": 1}).status_code == 302
    assert [x["exposure_id"] for x in tree()["squares"][0]["holes"][0]["exposures"]] == ["Exp 1", "Exp 3"]
    html = alice.get(f"/screening/?grid={g}").get_data(as_text=True)
    assert "Grid Square 1 - Hole H1 Exp 2" not in html and "Grid Square 1 - Hole H1 Exp 3" in html


def test_planned_status(app, alice):
    """Planned is a status like the others, comes first, and screening a planned grid marks it Screened."""
    from gridkeeper import core
    assert core.STATUSES[0] == "Planned" and "Planned" in core.STATUS_COLORS
    alice.post("/inventory/bulk", data={"ids": ["AL-1-3"], "action": "status", "status": "Planned"})
    st = lambda: db(app).execute("SELECT status FROM grids WHERE grid_id='AL-1-3'").fetchone()[0]
    assert st() == "Planned"
    html = alice.get("/inventory/").get_data(as_text=True)
    assert "<option>Planned</option>" in html
    # the bulk status menu starts on a placeholder, so "Apply Status" can't silently set the first status
    assert '<select name="status" required aria-label="New status for the selected grids">\n        <option value="" selected disabled>' in html
    alice.post("/screening/AL-1-3/tree", data={"action": "add_square"})
    assert st() == "Screened"


# ------------------------------------------------------------------ microscope formats and grid folders
def _movie_tiff(frames, path=None):
    """A multi-frame 8-bit TIFF; saved as .eer it is an (uncompressed) EER movie."""
    import tifffile
    b = io.BytesIO()
    tifffile.imwrite(b, frames)
    b.seek(0)
    return b


def _stored_image(app, grid_id, name):
    import os
    from PIL import Image
    path = os.path.join(app.config["IMAGE_DIR"], grid_id, name)
    with Image.open(path) as im:
        im.load()
        return im


def test_eer_and_movie_uploads_are_summed_into_one_jpg(app, alice):
    """EER, multi-frame TIFF and MRC movies become one JPG: the frames are added up (one frame alone is mostly
    empty for counting-mode data), so a raw exposure works when it's all the user has."""
    import mrcfile, numpy as np, tempfile, os
    rng = np.random.default_rng(3)
    # 20 sparse frames; a bright square appears only once the frames are summed
    frames = (rng.random((20, 96, 96)) < 0.03).astype(np.uint8)
    frames[:, 30:60, 30:60] |= (rng.random((20, 30, 30)) < 0.4).astype(np.uint8)
    up = lambda d: alice.post("/screening/AL-1-1/tree", data=d)
    up({"action": "add_square"})
    assert up({"action": "bulk_holes", "s": 0, "file": [(png(), "h.png")]}).status_code == 302
    mrcp = os.path.join(tempfile.mkdtemp(), "m.mrc")
    with mrcfile.new(mrcp) as m:
        m.set_data(frames.astype(np.float32))
        m.set_image_stack()
    with open(mrcp, "rb") as f:
        mrc_movie = io.BytesIO(f.read())
    r = up({"action": "bulk_exposures", "s": 0, "h": 0,
            "file": [(_movie_tiff(frames), "movie.eer"), (_movie_tiff(frames), "movie.tif"), (mrc_movie, "movie.mrc")]})
    assert r.status_code == 302
    raw = db(app).execute("SELECT screening_images FROM grids WHERE grid_id='AL-1-1'").fetchone()[0]
    exps = json.loads(raw)["squares"][0]["holes"][0]["exposures"]
    assert len(exps) == 3 and all(e["exposure_path"].startswith("uploaded_images/AL-1-1/") for e in exps)
    for e in exps:
        im = np.asarray(_stored_image(app, "AL-1-1", os.path.basename(e["exposure_path"])).convert("L"), dtype=float)
        k = im.shape[0] / 96  # EER sums are binned 2 x 2
        inside, outside = im[int(35 * k):int(55 * k), int(35 * k):int(55 * k)], im[int(70 * k):int(90 * k), int(5 * k):int(25 * k)]
        assert inside.mean() > outside.mean() + 60, e  # the summed square stands out
    assert [_stored_image(app, "AL-1-1", os.path.basename(e["exposure_path"])).size for e in exps] == [(48, 48), (96, 96), (96, 96)]
    html = alice.get("/screening/?grid=AL-1-1").get_data(as_text=True)
    assert "/thumbs/AL-1-1/AL-1-1_Grid_Square_1_H1_exposure_1.jpg" in html
    assert alice.get(re.search(r'src="(/thumbs/AL-1-1/[^"]+exposure_1\.jpg[^"]*)"', html).group(1).replace("&amp;", "&")).status_code == 200
    assert 'accept="' in html and ".eer" in html


def test_images_are_kept_in_a_folder_per_grid(app, alice):
    import os
    alice.post("/screening/AL-1-1/atlas", data={"file": (png(), "a.png")})
    alice.post("/acquisition/AL-1-1/1001/map", data={"file": (png(), "m.png")})
    alice.post("/screening/AL-1-2/atlas", data={"file": (png(), "b.png")})
    base = app.config["IMAGE_DIR"]
    assert sorted(f for f in os.listdir(base) if not f.startswith(".")) == ["AL-1-1", "AL-1-2"]
    assert sorted(os.listdir(os.path.join(base, "AL-1-1"))) == ["AL-1-1_screening_atlas.jpg", "AL-1-1_session_1001_map.jpg"]
    assert db(app).execute("SELECT atlas_path FROM grids WHERE grid_id='AL-1-1'").fetchone()[0] == \
        "uploaded_images/AL-1-1/AL-1-1_screening_atlas.jpg"
    # paths outside the image folder are refused
    for bad in ("/images/../test.db", "/images/AL-1-1/../../test.db", "/thumbs/.thumbs/x.jpg", "/view/AL-1-1/nope.jpg"):
        assert alice.get(bad).status_code == 404, bad
    assert alice.get("/images/AL-1-1/AL-1-1_screening_atlas.jpg").status_code == 200
    # deleting the grid's last image removes its folder
    alice.post("/screening/AL-1-2/atlas", data={"action": "delete"})
    assert not os.path.exists(os.path.join(base, "AL-1-2"))


def test_flat_images_from_older_versions_move_into_grid_folders(app):
    """Before grid folders every image sat directly in the image folder. At startup they move into their grid's
    folder and the DB follows; a second start changes nothing."""
    import os, shutil
    from PIL import Image
    from gridkeeper.app import create_app
    base = app.config["IMAGE_DIR"]
    for n in ("AL-1-1_screening_atlas.jpg", "AL-1-1_Grid_Square_1.jpg", "AL-1-1_session_1001_map.png", "stray.jpg"):
        Image.new("RGB", (40, 30), (10, 20, 30)).save(os.path.join(base, n))
    tree_json = {"squares": [{"square_id": "Grid Square 1", "square_path": "uploaded_images\\AL-1-1_Grid_Square_1.jpg",
                              "holes": [{"hole_id": "H1", "hole_path": None,
                                         "exposures": [{"exposure_id": "Exp 1", "exposure_path": "uploaded_images/gone.jpg"}]}]}]}
    c = db(app)
    c.execute("UPDATE grids SET atlas_path='uploaded_images/AL-1-1_screening_atlas.jpg', screening_images=? "
              "WHERE grid_id='AL-1-1'", (json.dumps(tree_json),))
    c.commit()
    create_app()  # the next start of the new version
    folder = os.path.join(base, "AL-1-1")
    assert sorted(os.listdir(folder)) == ["AL-1-1_Grid_Square_1.jpg", "AL-1-1_screening_atlas.jpg", "AL-1-1_session_1001_map.png"]
    assert os.path.exists(os.path.join(base, "stray.jpg"))  # not a grid's image: left alone
    atlas, raw = db(app).execute("SELECT atlas_path, screening_images FROM grids WHERE grid_id='AL-1-1'").fetchone()
    t = json.loads(raw)
    assert atlas == "uploaded_images/AL-1-1/AL-1-1_screening_atlas.jpg"
    assert t["squares"][0]["square_path"] == "uploaded_images/AL-1-1/AL-1-1_Grid_Square_1.jpg"
    assert t["squares"][0]["holes"][0]["exposures"][0]["exposure_path"] == "uploaded_images/gone.jpg"  # missing: unchanged
    snapshot = sorted(os.listdir(folder))
    create_app()
    assert sorted(os.listdir(folder)) == snapshot
    # an interrupted earlier run (file moved, DB not yet updated) is repaired
    c = db(app)
    c.execute("UPDATE grids SET atlas_path='uploaded_images/AL-1-1_screening_atlas.jpg' WHERE grid_id='AL-1-1'")
    c.commit()
    create_app()
    assert db(app).execute("SELECT atlas_path FROM grids WHERE grid_id='AL-1-1'").fetchone()[0] == \
        "uploaded_images/AL-1-1/AL-1-1_screening_atlas.jpg"


def test_move_into_taken_slot_can_send_the_other_grid_to_the_trash(app, alice, bob):
    def move(client, gid, falcon, box, slot, occupant):
        return client.post(f"/inventory/move/{gid}", headers={"X-Requested-With": "fetch"},
                           data={"falcon": falcon, "box": box, "slot": slot, "occupant": occupant})
    # bob can't send alice's grid to the Trash
    r = move(bob, "BO-1-1", "AL", 1, 1, "trash")
    assert r.status_code == 409 and "can't move to the Trash" in r.get_json()["message"]
    # alice moves AL-1-1 onto AL-1-2's slot and sends AL-1-2 to the Trash
    r = move(alice, "AL-1-1", "AL", 1, 2, "trash")
    assert r.get_json()["ok"] and "AL-1-2" in r.get_json()["message"]
    c = sqlite3.connect(app.config["DB_PATH"])
    assert c.execute("SELECT deleted_at IS NOT NULL FROM grids WHERE grid_id='AL-1-2'").fetchone()[0] == 1
    assert c.execute("SELECT grid_box_id, slot_number FROM grids WHERE grid_id='AL-1-1'").fetchone() == (1, 2)
    assert "to free AL-1 slot 2 for AL-1-1" in alice.get("/inventory/history/AL-1-2").get_data(as_text=True)
    # restoring it doesn't double-book the slot: it comes back without a box
    alice.post("/inventory/trash/AL-1-2/restore")
    assert c.execute("SELECT grid_box_id FROM grids WHERE grid_id='AL-1-2'").fetchone()[0] is None
    c.close()
    # the default is still a swap
    r = move(alice, "AL-1-1", "AL", 1, 3, "")
    assert r.get_json()["ok"] and "Swapped" in r.get_json()["message"]


# ------------------------------------------------------------------ vitrification methods
def test_vitrification_methods_keep_only_their_own_conditions(app, alice):
    base = {"sample": "S", "buffer": "B", "deterg": "none", **GRID, "time": "4", "force": "2", "hum": "95"}
    # blotless: its own conditions, and none of the blotting ones
    assert alice.post("/freeze/", data={**base, "box": 5, "slot": 1, "vitrification": "blotless", "bl_volume": "5",
                                        "bl_wick": "120", "bl_glow": "30", "bl_hum": "88"}).status_code == 302
    p = json.loads(db(app).execute("SELECT parameters FROM grids WHERE grid_id='AL-5-1'").fetchone()[0])
    assert p["vitrification"] == "blotless" and p["dispense_nl"] == 5 and p["wick_ms"] == 120 and p["humidity"] == 88
    assert "blot_time" not in p and "blot_force" not in p and "standoff_um" not in p
    # plunge freezing stays as before: no method key, the blotting conditions
    assert alice.post("/freeze/", data={**base, "box": 5, "slot": 2}).status_code == 302
    p = json.loads(db(app).execute("SELECT parameters FROM grids WHERE grid_id='AL-5-2'").fetchone()[0])
    assert "vitrification" not in p and p["blot_time"] == 4 and "dispense_nl" not in p
    # the form opens on the grid's method, and switching method drops the old conditions and says so
    html = alice.get("/freeze/edit?grid=AL-5-1").get_data(as_text=True)
    assert 'value="blotless"\n        checked' in html or 'value="blotless" checked' in html.replace("\n        ", " ")
    alice.post("/freeze/edit/AL-5-1", data={**base, "vitrification": "jet", "jet_standoff": "12", "jet_speed": "2",
                                            "jet_passes": "3", "jet_glow": "20"})
    p = json.loads(db(app).execute("SELECT parameters FROM grids WHERE grid_id='AL-5-1'").fetchone()[0])
    assert p["vitrification"] == "jet" and p["standoff_um"] == 12 and p["print_passes"] == 3
    assert "dispense_nl" not in p and "humidity" not in p and "blot_time" not in p
    row = db(app).execute("SELECT details FROM audit_log WHERE grid_id='AL-5-1' ORDER BY id DESC").fetchone()
    assert "Method: Blotless → Jet Vitrification" in row["details"]
    # Conditions Analysis shows the method with its conditions (the inspector no longer lists them)
    insp = alice.get("/inventory/inspect/AL-5-1").get_data(as_text=True)
    assert "<dt>Vitrified</dt>" not in insp and "Pin Standoff (µm)</span> 12" not in insp
    page = alice.get("/analysis/?protein=s").get_data(as_text=True)
    assert "Vitrification Method" in page and "Printing Passes <b>3</b>" in page


def test_vitrification_method_in_excel(app, alice):
    alice.post("/freeze/", data={"sample": "S", "buffer": "B", "deterg": "none", **GRID, "box": 5, "slot": 1,
                                 "vitrification": "jet", "jet_standoff": "12", "jet_speed": "2", "jet_passes": "3"})
    r = alice.post("/inventory/export", data={"ids": ["AL-5-1", "AL-1-1"], "format": "xlsx"})
    rows = list(load_workbook(io.BytesIO(r.data)).active.iter_rows(values_only=True))
    h = rows[0]
    got = {x[h.index("Grid ID")]: (x[h.index("Vitrification Method")], x[h.index("Pin Standoff (µm)")],
                                   x[h.index("Blot Time (s)")]) for x in rows[1:]}
    assert got["AL-5-1"][:2] == ("Jet Vitrification", 12) and got["AL-5-1"][2] in (None, "")
    assert got["AL-1-1"][0] == "Plunge Freezing" and got["AL-1-1"][2] == 4
    head = "Grid ID,Sample Name,Storage Box No.,Slot Position,Grid Film,Hole Pattern,Buffer Composition,Blotting Detergent,Vitrification Method,Dispense Volume (nL),Blot Time (s)\n"
    csv = head + "AL-6-1,S,6,1,Quantifoil,R 2/1,B,none,blotless,4,3\n" + "AL-6-2,S,6,2,Quantifoil,R 2/1,B,none,,,3\n"
    alice.post("/inventory/import", data={"file": (io.BytesIO(csv.encode("utf-8-sig")), "x.csv"), "mode": "skip"})
    ps = {gid: json.loads(pj) for gid, pj in db(app).execute("SELECT grid_id, parameters FROM grids WHERE grid_id LIKE 'AL-6-%'")}
    assert ps["AL-6-1"]["vitrification"] == "blotless" and "blot_time" not in ps["AL-6-1"]
    assert float(ps["AL-6-1"]["dispense_nl"]) == 4
    assert "vitrification" not in ps["AL-6-2"] and float(ps["AL-6-2"]["blot_time"]) == 3
    bad = head + "AL-6-3,S,6,3,Quantifoil,R 2/1,B,none,Freeze drying,,\n"
    alice.post("/inventory/import", data={"file": (io.BytesIO(bad.encode("utf-8-sig")), "x.csv"), "mode": "skip"})
    assert "Nothing was imported" in alice.get("/inventory/").get_data(as_text=True)


def test_keep_parameters_and_previous_grid(app, alice):
    data = {"sample": "Kept", "buffer": "B", "conc": "2", **GRID, "freezing_notes": "n1"}
    # without "keep", the sample starts empty again (the vitrification set-up still carries over)
    alice.post("/freeze/", data={**data, "box": 7, "slot": 1})
    html = alice.get("/freeze/").get_data(as_text=True)
    assert 'name="sample" value=""' in html and 'name="keep" value="1" >' in html
    assert '"previous"' not in html and "AL-7-1" in html.split("id=\"prev-btn\"")[1][:200]   # Previous grid = AL-7-1
    # with "keep", everything is filled in for the next grid, and the box stays ticked
    alice.post("/freeze/", data={**data, "box": 7, "slot": 2, "keep": "1"})
    html = alice.get("/freeze/").get_data(as_text=True)
    assert 'name="sample" value="Kept"' in html and ">n1</textarea>" in html and 'name="keep" value="1" checked' in html
    # flash messages float: they're in the overlay stack, not in the page flow
    r = alice.post("/freeze/", data={**data, "box": 7, "slot": 3}, follow_redirects=True).get_data(as_text=True)
    assert '<div class="flash-stack" role="status"' in r and "saved successfully" in r.split('class="flash-stack"')[1]


def test_form_suggests_the_users_own_earlier_values(app, alice, bob):
    base = {"sample": "Sugg", "deterg": "", **GRID}
    for slot, buf, t in ((1, "HEPES  50 mM", "5"), (2, "hepes 50 mM", "5"), (3, "Tris 20 mM", "2.5")):
        alice.post("/freeze/", data={**base, "box": 11, "slot": slot, "buffer": buf, "time": t})
    bob.post("/freeze/", data={**base, "box": 11, "slot": 1, "buffer": "Bob's buffer"})
    html = alice.get("/freeze/").get_data(as_text=True)
    buf = html.split('<datalist id="sug-buffer">')[1].split("</datalist>")[0]
    # same text typed differently counts once, most used first; nobody else's values
    assert buf.index("HEPES  50 mM".replace("  ", " ")) < buf.index("Tris 20 mM") and "hepes 50 mM" not in buf
    assert "Bob" not in buf
    assert 'list="sug-buffer"' in html and 'list="sug-time"' in html
    times = html.split('<datalist id="sug-time">')[1].split("</datalist>")[0]
    assert times.index('"5"') < times.index('"2.5"')
    assert "None" not in html.split('<datalist id="sug-deterg">')[1].split("</datalist>")[0] if 'id="sug-deterg"' in html else True
    # a protein used before is offered from its last grid
    assert '"sugg": "AL-11-3"' in html
    # the edit page suggests too
    assert 'list="sug-buffer"' in alice.get("/freeze/edit?grid=AL-11-1").get_data(as_text=True)



def test_cryo_et_mode_keeps_only_its_own_details(app, alice):
    params = lambda gid: json.loads(db(app).execute("SELECT parameters FROM grids WHERE grid_id=?", (gid,)).fetchone()[0])
    tomo = {"sample": "Mito", "buffer": "DMEM", **GRID, "em_mode": "tomo", "tomo_sample": "cells",
            "tomo_fid": "10 nm  BSA-gold", "tomo_side": "Back", "tomo_fib": "1", "tomo_cells": "HeLa",
            "tomo_coat": "fibronectin", "tomo_growth": "24", "tomo_cryo": "", "tomo_label": ""}
    assert alice.post("/freeze/", data={**tomo, "box": 12, "slot": 1}).status_code == 302
    p = params("AL-12-1")
    assert p["mode"] == "tomo" and p["tomo_sample"] == "cells" and p["fiducials"] == "10 nm BSA-gold"
    assert p["blot_side"] == "Back" and p["fib_planned"] is True and p["cell_line"] == "HeLa" and p["time_on_grid"] == 24
    assert "cryoprotectant" not in p and "fluor_label" not in p           # blank: not stored
    # purified sample: no cell details; and cryo-ET grids are always plunge frozen
    alice.post("/freeze/", data={**tomo, "tomo_sample": "purified", "vitrification": "blotless", "bl_volume": "5",
                                 "box": 12, "slot": 2})
    p = params("AL-12-2")
    assert p["tomo_sample"] == "purified" and "cell_line" not in p and p["fiducials"]
    assert "vitrification" not in p and "dispense_nl" not in p and p["blot_side"] == "Back"
    # SPA grids store none of it
    alice.post("/freeze/", data={**tomo, "em_mode": "spa", "box": 12, "slot": 3})
    assert not set(params("AL-12-3")) & {"mode", "tomo_sample", "fiducials", "cell_line", "fib_planned"}
    # the edit page opens in the grid's mode; editing it back to SPA removes the details and says so
    html = alice.get("/freeze/edit?grid=AL-12-1").get_data(as_text=True)
    assert 'value="tomo" form="edit-form"\n    checked' in html and 'name="tomo_cells" value="HeLa"' in html
    alice.post("/freeze/edit/AL-12-1", data={**tomo, "em_mode": "spa"})
    assert not set(params("AL-12-1")) & {"mode", "cell_line", "fib_planned"}
    row = db(app).execute("SELECT details FROM audit_log WHERE grid_id='AL-12-1' ORDER BY id DESC").fetchone()
    assert "Mode: Cryo-ET → SPA" in row["details"]
    # the inspector, analysis and search show cryo-ET grids
    insp = alice.get("/inventory/inspect/AL-12-2").get_data(as_text=True)
    assert "<dt>Cryo-ET</dt>" in insp and "Purified / in vitro" in insp and "10 nm BSA-gold" in insp
    assert "🌀 Cryo-ET</span>" in alice.get("/analysis/").get_data(as_text=True)
    assert "cryo-et" in alice.get("/inventory/").get_data(as_text=True).split("AL-12-2", 1)[1].lower()


def test_cryo_et_in_excel(app, alice):
    alice.post("/freeze/", data={"sample": "Mito", "buffer": "DMEM", **GRID, "em_mode": "tomo", "tomo_sample": "cells",
                                 "tomo_cells": "HeLa", "tomo_fib": "1", "box": 13, "slot": 1})
    r = alice.post("/inventory/export", data={"ids": ["AL-13-1", "AL-1-1"], "format": "xlsx"})
    rows = list(load_workbook(io.BytesIO(r.data)).active.iter_rows(values_only=True))
    h = rows[0]
    got = {x[h.index("Grid ID")]: {k: x[h.index(k)] for k in ("Mode", "Cryo-ET Sample", "Cell Line / Organism",
                                                              "For FIB Milling", "Blotting Side")} for x in rows[1:]}
    assert got["AL-13-1"] == {"Mode": "Cryo-ET", "Cryo-ET Sample": "Cells on grid", "Cell Line / Organism": "HeLa",
                              "For FIB Milling": "Yes", "Blotting Side": "Both"}
    assert got["AL-1-1"]["Mode"] == "SPA" and got["AL-1-1"]["Cell Line / Organism"] in (None, "")
    head = "Grid ID,Sample Name,Storage Box No.,Slot Position,Grid Film,Hole Pattern,Buffer Composition,Mode,Cryo-ET Sample,Fiducials,Cell Line / Organism,Blotting Side,For FIB Milling\n"
    csv = head + "AL-14-1,S,14,1,Quantifoil,R 2/1,B,cryo-et,purified,10 nm gold,HeLa,back,yes\n" \
               + "AL-14-2,S,14,2,Quantifoil,R 2/1,B,,,,,,\n"
    alice.post("/inventory/import", data={"file": (io.BytesIO(csv.encode("utf-8-sig")), "x.csv"), "mode": "skip"})
    ps = {gid: json.loads(pj) for gid, pj in db(app).execute("SELECT grid_id, parameters FROM grids WHERE grid_id LIKE 'AL-14-%'")}
    assert ps["AL-14-1"]["mode"] == "tomo" and ps["AL-14-1"]["tomo_sample"] == "purified"
    assert ps["AL-14-1"]["fiducials"] == "10 nm gold" and ps["AL-14-1"]["blot_side"] == "Back"
    assert ps["AL-14-1"]["fib_planned"] is True and "cell_line" not in ps["AL-14-1"]   # cells only
    assert "mode" not in ps["AL-14-2"]
    bad = head + "AL-14-3,S,14,3,Quantifoil,R 2/1,B,tomogram,,,,,\n"
    alice.post("/inventory/import", data={"file": (io.BytesIO(bad.encode("utf-8-sig")), "x.csv"), "mode": "skip"})
    assert "Nothing was imported" in alice.get("/inventory/").get_data(as_text=True)


def test_cryo_et_screening_and_acquisition(app, alice):
    params = lambda gid: json.loads(db(app).execute("SELECT parameters FROM grids WHERE grid_id=?", (gid,)).fetchone()[0])
    alice.post("/freeze/", data={"sample": "Mito", "buffer": "DMEM", **GRID, "em_mode": "tomo", "tomo_sample": "cells",
                                 "tomo_fid": "10 nm gold", "tomo_fib": "1", "box": 15, "slot": 1})
    # screening: the cryo-ET questions that apply to this grid (cells, fiducials, FIB; no label, so no CLEM)
    html = alice.get("/screening/?grid=AL-15-1").get_data(as_text=True)
    assert 'name="cell_coverage"' in html and 'name="fid_spread"' in html and 'name="lamellae"' in html
    assert 'name="fluorescence"' not in html and "🌀 Cryo-ET</a>" in html
    alice.post("/screening/AL-15-1/meta", data={"ice_quality": "Good", "notes": "", "cell_coverage": "Sparse",
                                                "fid_spread": "Good", "lamellae": "4", "lamella_nm": "180",
                                                "fib_instrument": "Aquilos 2", "fluorescence": "Weak"})
    ts = params("AL-15-1")["tomo_screen"]
    assert ts == {"cell_coverage": "Sparse", "fid_spread": "Good", "lamellae": 4, "lamella_nm": 180, "fib_instrument": "Aquilos 2"}
    row = db(app).execute("SELECT details FROM audit_log WHERE grid_id='AL-15-1' ORDER BY id DESC").fetchone()
    assert "Lamellae Milled" in row["details"]
    # SPA grids get none of it
    spa = alice.get("/screening/?grid=AL-1-1").get_data(as_text=True)
    assert 'name="cell_coverage"' not in spa and "🔬 SPA</a>" in spa
    # acquisition: a new cryo-ET session starts with tilt-series settings and no per-hole exposures
    loc = alice.post("/acquisition/AL-15-1/new").headers["Location"]
    sid = re.search(r"session=(\d+)", loc).group(1)
    sp = json.loads(db(app).execute("SELECT params_json FROM daq_sessions WHERE session_id=?", (sid,)).fetchone()[0])
    assert sp["tilt_step"] == 3 and sp["tilt_scheme"] == "Dose-symmetric" and "aq_per_hole" not in sp
    html = alice.get(f"/acquisition/?grid=AL-15-1&session={sid}").get_data(as_text=True)
    assert 'name="tilt_range"' in html and 'name="aq_per_hole"' not in html and "Subtomogram Average" in html
    alice.post(f"/acquisition/AL-15-1/{sid}/save", data={"n_tilt_series": "35", "tilt_scheme": "Bogus",
                                                         "outcome": "Tomograms Reconstructed", "n_tomograms": "30"})
    sp = json.loads(db(app).execute("SELECT params_json FROM daq_sessions WHERE session_id=?", (sid,)).fetchone()[0])
    assert sp["n_tilt_series"] == 35 and sp["tilt_scheme"] == "Dose-symmetric" and sp["n_tomograms"] == 30
    # SPA sessions stay as they were
    spa = alice.get("/acquisition/?grid=AL-1-1").get_data(as_text=True)
    assert 'name="tilt_range"' not in spa and 'name="aq_per_hole"' in spa and "Subtomogram Average" not in spa
    # the sidebar filter shows only cryo-ET grids
    side = alice.get("/screening/?em=tomo").get_data(as_text=True)
    assert "AL-15-1" in side and 'value="tomo" selected' in side
    # Excel carries the screening and tilt-series columns
    r = alice.post("/inventory/export", data={"ids": ["AL-15-1"], "format": "xlsx"})
    rows = list(load_workbook(io.BytesIO(r.data)).active.iter_rows(values_only=True))
    h = rows[0]
    assert rows[1][h.index("Lamellae Milled")] == 4 and rows[1][h.index("Tilt Series Collected")] == 35
    assert rows[1][h.index("Cell Coverage")] == "Sparse" and rows[1][h.index("Outcome")] == "Tomograms Reconstructed"


def test_unscreened_grid_has_no_ice_grade_preselected(app, alice):
    alice.post("/freeze/", data={"sample": "Fresh", "buffer": "B", **GRID, "box": 16, "slot": 1})
    html = alice.get("/screening/?grid=AL-16-1").get_data(as_text=True)
    assert 'name="ice_quality" value="Excellent (Monolayer)" checked' not in html and "not screened yet" in html
    # saving only a note keeps the grid unscreened (no grade sneaks in)
    alice.post("/screening/AL-16-1/meta", data={"notes": "looked at it"})
    ice = db(app).execute("SELECT ice_quality FROM grids WHERE grid_id='AL-16-1'").fetchone()[0]
    assert ice not in ("Excellent (Monolayer)",)
