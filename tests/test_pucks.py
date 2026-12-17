"""Grid-box pucks: puck IDs, storing boxes in puck positions, the drawing, admin, Excel and the v9 migration."""
import io
import sqlite3

import pytest
from openpyxl import load_workbook

FETCH = {"X-Requested-With": "fetch"}


def db(app):
    c = sqlite3.connect(app.config["DB_PATH"])
    c.row_factory = sqlite3.Row
    return c


def placements(app):
    return {(r["falcon_id"], r["box"]): (r["puck_id"], r["position"])
            for r in db(app).execute("SELECT * FROM puck_slots")}


def pucks(app):
    return {r[0] for r in db(app).execute("SELECT puck_id FROM pucks")}


def store(client, falcon, box, puck="", position=""):
    return client.post("/inventory/store-box", data={"falcon": falcon, "box": box, "puck": puck, "position": position},
                       headers=dict(FETCH))


@pytest.fixture()
def puck(admin):
    assert admin.post("/admin/puck", data={"puck": "sa006"}).status_code == 302
    admin.post("/admin/puck", data={"puck": "LB123"})
    return "SA006"


# ---------------------------------------------------------------- IDs
def test_puck_id_validation(app):
    from gridkeeper import core
    assert core.puck_id(" sa006 ") == "SA006"
    for bad in ("S006", "SA06", "SA0066", "S1006", "SA 06", "ÄB123", "AB12C", "", None, "SA-006"):
        assert core.puck_id(bad) is None, bad
    c = db(app)  # the database refuses badly formed IDs too
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO pucks (puck_id) VALUES ('sa006')")


def test_admin_adds_renames_and_deletes_pucks(app, admin, alice, puck):
    assert pucks(app) == {"SA006", "LB123"}
    admin.post("/admin/puck", data={"puck": "S06"})           # wrong format
    admin.post("/admin/puck", data={"puck": "SA006"})         # duplicate
    assert pucks(app) == {"SA006", "LB123"}

    assert store(admin, "AL", 1, "SA006", 5).get_json()["ok"]
    # renaming keeps the box in its position; never onto another puck (that would merge them)
    admin.post("/admin/puck/rename", data={"puck": "SA006", "new_name": "LB123"})
    assert pucks(app) == {"SA006", "LB123"}
    admin.post("/admin/puck/rename", data={"puck": "SA006", "new_name": "x1"})
    assert pucks(app) == {"SA006", "LB123"}
    admin.post("/admin/puck/rename", data={"puck": "SA006", "new_name": "sa007"})
    assert pucks(app) == {"SA007", "LB123"} and placements(app) == {("AL", 1): ("SA007", 5)}
    assert "Puck SA006 renamed to SA007" in admin.get("/inventory/history/AL-1-1").get_data(as_text=True)
    # a puck holding boxes can't be deleted; an empty one can
    admin.post("/admin/puck/delete", data={"puck": "SA007"})
    assert "SA007" in pucks(app)
    admin.post("/admin/puck/delete", data={"puck": "LB123"})
    assert pucks(app) == {"SA007"}
    # admins only
    assert alice.post("/admin/puck", data={"puck": "ZZ999"}).status_code in (302, 403)
    assert alice.post("/admin/puck/delete", data={"puck": "SA007"}).status_code in (302, 403)
    assert pucks(app) == {"SA007"}
    assert admin.post("/admin/puck/delete", data={"puck": "NO999"}).status_code == 404
    html = admin.get("/admin/").get_data(as_text=True)
    assert "Racks &amp; Pucks" in html and "SA007" in html and "1 / 12" in html


# ---------------------------------------------------------------- storing boxes
def test_store_box_in_puck_and_back(app, alice, puck):
    r = store(alice, "AL", 1, "SA006", 7)
    assert r.status_code == 200 and r.get_json()["ok"], r.get_json()
    assert placements(app) == {("AL", 1): ("SA006", 7)}
    # every grid in the box gets a history entry; grid IDs and slots don't change
    for gid in ("AL-1-1", "AL-1-2", "AL-1-3"):
        assert "Box AL-1: falcon AL → puck SA006 pos 7" in alice.get(f"/inventory/history/{gid}").get_data(as_text=True)
    assert db(app).execute("SELECT grid_box_id, slot_number FROM grids WHERE grid_id='AL-1-2'").fetchone()[:] == (1, 2)
    # moving it to another position of the same puck, then back into the falcon
    assert store(alice, "AL", 1, "SA006", 12).get_json()["ok"]
    assert placements(app) == {("AL", 1): ("SA006", 12)}
    assert store(alice, "AL", 1, "SA006", 12).status_code == 409   # already there
    assert store(alice, "AL", 1).get_json()["ok"]
    assert placements(app) == {}
    assert store(alice, "AL", 1).status_code == 409                # already loose
    assert "puck SA006 pos 12 → falcon AL" in alice.get("/inventory/history/AL-1-1").get_data(as_text=True)


def test_store_box_refuses_bad_targets_and_strangers(app, alice, bob, puck):
    for falcon, box, p, pos in (("AL", 1, "SA006", 0), ("AL", 1, "SA006", 13), ("AL", 1, "XX999", 1),
                                ("AL", 1, "bad", 1), ("AL", 9, "SA006", 1)):       # box 9 holds no grids
        assert store(alice, falcon, box, p, pos).status_code == 409, (falcon, box, p, pos)
    assert store(bob, "AL", 1, "SA006", 1).status_code == 409                       # not bob's box
    assert "can't move box AL-1" in store(bob, "AL", 1, "SA006", 1).get_json()["message"]
    assert placements(app) == {}


def test_no_double_booking(app, alice, bob, admin, puck):
    assert store(alice, "AL", 1, "SA006", 3).get_json()["ok"]
    r = store(bob, "BO", 1, "SA006", 3)
    assert r.status_code == 409 and "already holds box AL-1" in r.get_json()["message"]
    assert placements(app) == {("AL", 1): ("SA006", 3)}
    # the database itself refuses a second box in a position and a box in two positions
    c = db(app)
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO puck_slots (puck_id, position, falcon_id, box) VALUES ('SA006', 3, 'BO', 1)")
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO puck_slots (puck_id, position, falcon_id, box) VALUES ('LB123', 1, 'AL', 1)")
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO puck_slots (puck_id, position, falcon_id, box) VALUES ('SA006', 13, 'BO', 1)")
    c.rollback()
    c.close()
    # one box per position across pucks; the same position in another puck is fine
    assert store(bob, "BO", 1, "LB123", 3).get_json()["ok"]


def test_emptied_box_frees_its_position(app, alice, puck):
    from test_workflows import _move
    from test_workflows import GRID
    alice.post("/freeze/", data={"box": 4, "slot": 1, "sample": "S", "buffer": "B", "deterg": "d", **GRID})
    assert store(alice, "AL", 4, "SA006", 1).get_json()["ok"]
    assert _move(alice, "AL-4-1", "AL", 1, 4).get_json()["ok"]  # its only grid leaves: the box no longer exists
    assert placements(app) == {}
    assert store(alice, "AL", 1, "SA006", 1).get_json()["ok"]


def test_falcon_rename_keeps_box_in_puck(app, admin, puck):
    admin.post("/admin/falcon", data={"falcon": "XX"})
    assert store(admin, "XX", 1, "SA006", 2).get_json()["ok"]
    admin.post("/admin/falcon/rename", data={"falcon": "XX", "new_name": "YY"})
    assert placements(app) == {("YY", 1): ("SA006", 2)}


# ---------------------------------------------------------------- drawing
def test_puck_drawing_and_move_panel(app, alice, puck):
    from gridkeeper import core
    # 12 positions in rows of 2, 3, 4, 3, numbered left to right, top to bottom
    rows = {}
    for pos, (x, y) in core.PUCK_XY.items():
        rows.setdefault(y, []).append((x, pos))
    assert [len(v) for _, v in sorted(rows.items())] == [2, 3, 4, 3]
    order = [pos for _, v in sorted(rows.items()) for _, pos in sorted(v)]
    assert order == list(range(1, 13))

    insp = alice.get("/inventory/inspect/AL-1-2").get_data(as_text=True)
    assert "Move Box" not in insp and "📦 Move Grid</summary>" in insp and "(loose in falcon tube <code>AL</code>)" in insp
    assert store(alice, "AL", 1, "SA006", 5).get_json()["ok"]
    insp = alice.get("/inventory/inspect/AL-1-2").get_data(as_text=True)
    assert "SA006·5</a> Box <b>AL-1</b>, slot <b>2</b>" in insp and "has-current" in insp
    assert 'class="pk-pos occupied current' in insp and "Position 5: box AL-1 — AL-1-1 Protein A (Collected)" in insp

    # other boxes in the puck show up on the Puck Inventory page
    store(alice, "AL", 1)
    db_ = db(app)
    db_.execute("INSERT INTO puck_slots (puck_id, position, falcon_id, box) VALUES ('SA006', 1, 'BO', 1)")
    db_.commit()

    # Puck Inventory: every puck, with its boxes as links the page opens in its box panel
    page = alice.get("/inventory/boxes").get_data(as_text=True)
    assert 'id="puck-SA006"' in page and 'id="puck-LB123"' in page and 'data-box="BO/1"' in page
    # Screening / Acquisition sidebar
    html = alice.get("/screening/?user=BO&grid=BO-1-1").get_data(as_text=True)
    assert "(1 grid) · SA006·1</option>" in html and "Box BO-1 in" in html


# ---------------------------------------------------------------- Excel
def test_export_and_import_carry_puck_location(app, alice, admin, puck):
    assert store(alice, "AL", 1, "SA006", 4).get_json()["ok"]
    r = alice.post("/inventory/export", data={"ids": ["AL-1-1", "BO-1-1"], "format": "xlsx"})
    rows = list(load_workbook(io.BytesIO(r.data)).active.iter_rows(values_only=True))
    h = rows[0]
    got = {x[h.index("Grid ID")]: (x[h.index("Puck ID")], x[h.index("Puck Position")]) for x in rows[1:]}
    assert got == {"AL-1-1": ("SA006", 4), "BO-1-1": (None, None)}

    def imp(client, text):
        client.post("/inventory/import", data={"file": (io.BytesIO(text.encode("utf-8-sig")), "x.csv"), "mode": "skip"})
        return client.get("/inventory/").get_data(as_text=True)

    head = "Grid ID,Sample Name,Storage Box No.,Slot Position,Puck ID,Puck Position,Grid Film,Hole Pattern,Buffer Composition,Blotting Detergent\n"
    row = lambda gid, box, slot, p, pos: f"{gid},S,{box},{slot},{p},{pos},Quantifoil,R 2/1,B,none\n"
    # new boxes go into their puck positions
    msg = imp(alice, head + row("AL-5-1", 5, 1, "sa006", 9) + row("AL-5-2", 5, 2, "SA006", 9))
    assert "Loaded: <b>2</b>" in msg
    assert placements(app)[("AL", 5)] == ("SA006", 9)
    # a taken position is never double-booked; the grids are still created
    msg = imp(alice, head + row("AL-6-1", 6, 1, "SA006", 9))
    assert "Boxes not put into a puck: <b>1</b>" in msg and "already holds box AL-5" in msg
    assert ("AL", 6) not in placements(app)
    # two boxes for one position in the same file: neither is placed
    msg = imp(alice, head + row("AL-7-1", 7, 1, "SA006", 10) + row("AL-8-1", 8, 1, "SA006", 10))
    assert ("AL", 7) not in placements(app) and ("AL", 8) not in placements(app)
    # one box given two different positions: the first is used and the import says so
    msg = imp(alice, head + row("AL-11-1", 11, 1, "SA006", 11) + row("AL-11-2", 11, 2, "SA006", 12))
    assert placements(app)[("AL", 11)] == ("SA006", 11) and "AL-11-2 puts it in SA006 position 12" in msg
    # re-importing an old export never moves an existing grid's box (as with Storage Box No.), even when the
    # puck it names is gone
    assert store(alice, "AL", 5).get_json()["ok"]
    alice.post("/inventory/import", data={"file": (io.BytesIO((head + row("AL-5-1", 5, 1, "SA006", 9)
               + row("AL-5-2", 5, 2, "ZZ999", 1)).encode("utf-8-sig")), "x.csv"), "mode": "update"})
    msg = alice.get("/inventory/").get_data(as_text=True)
    assert "Nothing was imported" not in msg and ("AL", 5) not in placements(app)
    # an unknown puck, a badly formed ID, or a position without a puck rejects the whole file
    for p, pos in (("ZZ999", 1), ("S06", 1), ("", 3), ("SA006", 13)):
        msg = imp(alice, head + row("AL-9-1", 9, 1, p, pos))
        assert "Nothing was imported" in msg, (p, pos)
    # the template lists the pucks and explains the numbering
    wb = load_workbook(io.BytesIO(alice.get("/inventory/template").data))
    info = [r for r in wb["Instructions"].iter_rows(values_only=True) if r and r[0] == "Puck Position"][0]
    assert "left to right, top to bottom" in info[3]
    assert "SA006" in [c for col in wb["Lists"].iter_cols(values_only=True) if col[0] == "Puck ID" for c in col]


# ---------------------------------------------------------------- migration
def test_v8_database_gains_puck_tables(tmp_path):
    from conftest import build_v1_db
    from gridkeeper import db as dbm
    from gridkeeper.core import hash_password
    path = str(tmp_path / "v8.db")
    build_v1_db(path)
    c = dbm.connect(path)
    for step in (dbm._migrate_v2, dbm._migrate_v3, dbm._migrate_v4, dbm._migrate_v5, dbm._migrate_v6,
                 dbm._migrate_v7, dbm._migrate_v8):
        step(c)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 8
    assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='pucks'").fetchone()
    before = [tuple(r) for r in c.execute("SELECT grid_id, grid_box_id, slot_number FROM grids ORDER BY grid_id")]
    c.close()
    dbm.init_db(path, hash_password)
    c = sqlite3.connect(path)
    assert c.execute("PRAGMA user_version").fetchone()[0] == dbm.SCHEMA_VERSION == 17
    assert {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")} >= {"pucks", "puck_slots", "racks"}
    assert c.execute("SELECT COUNT(*) FROM puck_slots").fetchone()[0] == 0   # every box stays in its falcon
    assert c.execute("SELECT grid_id, grid_box_id, slot_number FROM grids ORDER BY grid_id").fetchall() == before
    dbm.init_db(path, hash_password)  # running again is harmless


def test_puck_inventory_page(app, alice, admin):
    page = lambda q="": alice.get("/inventory/boxes" + q).get_data(as_text=True)
    assert "No racks or pucks yet" in page()
    admin.post("/admin/puck", data={"puck": "SA006"})
    html = page()
    assert 'id="rack-"' in html and 'id="puck-SA006"' in html and "levels used" not in html
    assert "Moved away (empty)" in html and "Boxes by Owner" not in html
    # a box's details for the side panel: where it is stored and its grids
    r = store(alice, "AL", 1, "SA006", 3)
    assert r.get_json() and r.get_json()["ok"], (r.status_code, r.get_data(as_text=True)[:300])
    card = alice.get("/inventory/box-card/AL/1").get_data(as_text=True)
    assert "In puck <b>SA006</b>, position <b>3</b>" in card and "not in a rack" in card and "AL-1-1" in card
    assert alice.get("/inventory/box-card/AL/99").status_code == 404


# ---------------------------------------------------------------- racks
def rack_of(app, puck):
    r = db(app).execute("SELECT rack_id, rack_level, color FROM pucks WHERE puck_id=?", (puck,)).fetchone()
    return tuple(r) if r else None


def test_racks_colour_their_new_pucks_and_can_be_edited(app, admin, alice):
    admin.post("/admin/rack", data={"rack": "  Rack   A ", "color": "#AA0000", "levels": "3"})
    admin.post("/admin/rack", data={"rack": "rack a", "color": "#00aa00"})               # same name, any case
    admin.post("/admin/rack", data={"rack": "Rack B", "color": "red"})                    # not a colour
    admin.post("/admin/rack", data={"rack": "Rack C", "color": "#0000aa", "levels": "99"})  # too many levels
    assert [tuple(r) for r in db(app).execute("SELECT rack_id, color, levels FROM racks")] == [("Rack A", "#aa0000", 3)]

    # a new puck in a rack takes the rack's colour and the top free level, unless told otherwise
    admin.post("/admin/puck", data={"puck": "SA001", "rack": "Rack A", "color": "#123456"})
    admin.post("/admin/puck", data={"puck": "SA002", "rack": "Rack A", "level": "3"})
    admin.post("/admin/puck", data={"puck": "SA003", "rack": "Rack A", "color": "#123456", "own_color": "on"})
    admin.post("/admin/puck", data={"puck": "SA004", "rack": "Rack A"})                    # full now
    admin.post("/admin/puck", data={"puck": "SA005", "color": "#654321"})                  # no rack
    assert rack_of(app, "SA001") == ("Rack A", 1, "#aa0000")
    assert rack_of(app, "SA002") == ("Rack A", 3, "#aa0000")
    assert rack_of(app, "SA003") == ("Rack A", 2, "#123456")
    assert rack_of(app, "SA004") is None
    assert rack_of(app, "SA005") == (None, None, "#654321")

    # pucks: new ID, colour, and moving between racks and levels; a level is never double-booked
    admin.post("/admin/rack", data={"rack": "Rack B", "color": "#00aa00", "levels": "2"})
    admin.post("/admin/puck/edit", data={"puck": "SA001", "new_name": "SB001", "color": "#ffffff", "rack": "Rack B", "level": "2"})
    assert rack_of(app, "SB001") == ("Rack B", 2, "#ffffff") and rack_of(app, "SA001") is None
    admin.post("/admin/puck/edit", data={"puck": "SA005", "rack": "Rack B", "level": "2"})
    assert rack_of(app, "SA005") == (None, None, "#654321")
    admin.post("/admin/puck/edit", data={"puck": "SA005", "rack": "Rack B"})                # top free level
    assert rack_of(app, "SA005") == ("Rack B", 1, "#654321")
    admin.post("/admin/puck/edit", data={"puck": "SA005", "rack": ""})                     # out of the rack
    assert rack_of(app, "SA005") == (None, None, "#654321")

    # racks: rename (its pucks follow), recolour (and, if asked, its pucks), never fewer levels than are used
    admin.post("/admin/rack/edit", data={"rack": "Rack A", "new_name": "Rack Z", "color": "#0000ff", "levels": "2"})
    assert db(app).execute("SELECT levels FROM racks WHERE rack_id='Rack A'").fetchone()[0] == 3  # level 3 is in use
    admin.post("/admin/rack/edit", data={"rack": "Rack A", "new_name": "Rack Z", "color": "#0000ff", "levels": "5"})
    assert rack_of(app, "SA002") == ("Rack Z", 3, "#aa0000") and rack_of(app, "SA003") == ("Rack Z", 2, "#123456")
    admin.post("/admin/rack/edit", data={"rack": "Rack Z", "color": "#0000ff", "recolor": "on"})
    assert rack_of(app, "SA002")[2] == rack_of(app, "SA003")[2] == "#0000ff"
    admin.post("/admin/rack/edit", data={"rack": "Rack Z", "new_name": "Rack B"})          # name taken
    assert rack_of(app, "SA002")[0] == "Rack Z"

    # pucks taken out of a rack stay when it is deleted (a rack's empty pucks go with it: see below); admins only
    for pk in ("SA002", "SA003"):
        admin.post("/admin/puck/edit", data={"puck": pk, "rack": ""})
    admin.post("/admin/rack/delete", data={"rack": "Rack Z"})
    assert [r[0] for r in db(app).execute("SELECT rack_id FROM racks")] == ["Rack B"]
    assert alice.post("/admin/rack", data={"rack": "Mine", "color": "#000000"}).status_code in (302, 403)
    assert alice.post("/admin/puck/edit", data={"puck": "SA002", "color": "#000000"}).status_code in (302, 403)
    assert rack_of(app, "SA002")[2] == "#0000ff"
    with pytest.raises(sqlite3.IntegrityError):  # the database refuses a double-booked level too
        c = db(app)
        c.execute("UPDATE pucks SET rack_id='Rack B', rack_level=2 WHERE puck_id='SA002'")


def test_storage_boxes_shows_each_rack_as_a_stack(app, admin, alice):
    admin.post("/admin/rack", data={"rack": "Rack A", "color": "#aa0000", "levels": "4"})
    admin.post("/admin/puck", data={"puck": "SA001", "rack": "Rack A", "level": "2"})
    admin.post("/admin/puck", data={"puck": "SA002"})
    assert store(alice, "AL", 1, "SA001", 5).get_json()["ok"]
    page = alice.get("/inventory/boxes?view=pucks").get_data(as_text=True)
    assert 'id="rack-Rack%20A"' in page and "--rack: #aa0000" in page
    assert page.count('class="pk-disc empty"') == 3 and 'data-puck="SA001"' in page   # 4 levels, one puck
    assert "Level 2: puck SA001, 1 of 12 boxes" in page
    assert "Pucks Not in a Rack" in page and 'id="puck-SA002"' in page and "(Pucks SA001)" in page


def test_sidebar_filters_by_puck(app, alice, admin):
    admin.post("/admin/puck", data={"puck": "SA006"})
    assert store(alice, "AL", 1, "SA006", 3).get_json()["ok"]
    for page in ("/screening/", "/acquisition/"):
        html = alice.get(page + "?user=All&puck=SA006").get_data(as_text=True)
        assert '<option value="SA006" selected>Puck SA006</option>' in html and ">All users</option>" in html
        assert 'data-key="AL-1"' in html and 'data-key="BO-1"' not in html        # only boxes in that puck
        html = alice.get(page + "?user=All&puck=All").get_data(as_text=True)
        assert 'data-key="BO-1"' in html
    # a deep link to a grid outside the puck still opens it (the filters are reset)
    html = alice.get("/screening/?puck=SA006&grid=BO-1-1").get_data(as_text=True)
    assert '<option value="All" selected>All pucks</option>' in html



def test_boxes_swap_places_in_a_puck(app, alice, bob, admin, puck):
    def swap(client, falcon, box, p, pos):
        return client.post("/inventory/store-box", headers=dict(FETCH), data={
            "falcon": falcon, "box": box, "puck": p, "position": pos, "swap": "1", "quiet": "1"})
    assert store(alice, "AL", 1, "SA006", 1).get_json()["ok"] and store(bob, "BO", 1, "SA006", 2).get_json()["ok"]
    # bob can't swap his box with alice's; an admin can, and a second swap undoes it
    r = swap(bob, "BO", 1, "SA006", 1)
    assert r.status_code == 409 and "can't move box AL-1" in r.get_json()["message"]
    r = swap(admin, "BO", 1, "SA006", 1)
    assert r.get_json()["ok"] and "Swapped box BO-1" in r.get_json()["message"]
    assert placements(app) == {("BO", 1): ("SA006", 1), ("AL", 1): ("SA006", 2)}
    assert "(swapped with BO-1)" in alice.get("/inventory/history/AL-1-1").get_data(as_text=True)
    assert swap(admin, "BO", 1, "SA006", 2).get_json()["ok"]
    assert placements(app) == {("AL", 1): ("SA006", 1), ("BO", 1): ("SA006", 2)}
    # quiet moves (the Puck Inventory page) leave no flash message for the next page
    assert swap(admin, "BO", 1, "SA006", 3).get_json()["ok"]
    assert "Moved box" not in admin.get("/inventory/boxes").get_data(as_text=True)


def test_falcon_tubes_tab_and_inspector_details(app, alice, admin, puck):
    page = alice.get("/inventory/boxes").get_data(as_text=True)
    falcons = page.split('id="falcons"')[1].split("</section>")[0]
    assert 'id="falcon-tab"' in page
    assert 'class="falcon-group" data-falcon="AL"' in falcons and 'data-box="AL/1"' in falcons   # AL-1 isn't in a puck yet
    assert '<option value="">All users</option>' in falcons and '<option value="BO">User BO</option>' in falcons
    assert store(alice, "AL", 1, "SA006", 2).get_json()["ok"]
    page = alice.get("/inventory/boxes").get_data(as_text=True)
    assert 'data-box="AL/1"' not in page.split('id="falcons"')[1].split("</section>")[0]
    # the inspector's puck: the box stands out, the puck is named with its rack
    admin.post("/admin/rack", data={"rack": "Rack A", "color": "#c9922b", "levels": 10})
    admin.post("/admin/puck/edit", data={"puck": "SA006", "rack": "Rack A", "level": 1})
    insp = alice.get("/inventory/inspect/AL-1-1").get_data(as_text=True)
    assert "has-current" in insp and ">Rack A, SA006</text>" in insp
    # a discarded grid: the date goes in the status badge, not in a line of its own
    db_ = db(app)
    db_.execute("UPDATE grids SET status='Discarded', discarded_at='2026-11-18T10:00:00' WHERE grid_id='AL-1-2'")
    db_.commit()
    insp = alice.get("/inventory/inspect/AL-1-2").get_data(as_text=True)
    assert "Discarded · " in insp and 'class="discarded"' not in insp


def test_box_with_only_discarded_grids_asks_what_to_do(app, alice, puck):
    assert store(alice, "AL", 1, "SA006", 4).get_json()["ok"]
    box_grids = [r[0] for r in db(app).execute("SELECT grid_id FROM grids WHERE grid_box_id=1 AND grid_id LIKE 'AL-1-%'")]
    # discarding all but one grid asks nothing; discarding the last one asks about box AL-1 on the next page
    alice.post("/inventory/bulk", data={"ids": box_grids[:-1], "action": "status", "status": "Discarded"})
    assert 'id="box-questions"' not in alice.get("/inventory/").get_data(as_text=True)
    alice.post("/inventory/bulk", data={"ids": box_grids[-1:], "action": "status", "status": "Discarded"})
    page = alice.get("/inventory/").get_data(as_text=True)
    assert '["AL/1"]' in page and '"AL/1": "SA006 position 4"' in page
    assert 'id="box-questions"' not in alice.get("/inventory/").get_data(as_text=True)      # asked once
    # take it out of its puck, then empty it
    r = alice.post("/inventory/retired-box", data={"falcon": "AL", "box": 1, "action": "unpuck"}, headers=dict(FETCH))
    assert r.get_json()["ok"] and placements(app) == {}
    r = alice.post("/inventory/retired-box", data={"falcon": "AL", "box": 1, "action": "empty"}, headers=dict(FETCH))
    assert r.get_json()["ok"]
    assert db(app).execute("SELECT COUNT(*) FROM grids WHERE grid_box_id=1 AND grid_id LIKE 'AL-1-%'").fetchone()[0] == 0
    assert "box AL-1 emptied" in alice.get(f"/inventory/history/{box_grids[0]}").get_data(as_text=True)



def test_box_kept_only_by_trashed_grids_can_still_be_moved(app, alice, bob, puck):
    assert store(alice, "AL", 1, "SA006", 7).get_json()["ok"]
    ids = [r[0] for r in db(app).execute("SELECT grid_id FROM grids WHERE grid_box_id=1 AND grid_id LIKE 'AL-1-%'")]
    alice.post("/inventory/bulk", data={"ids": ids, "action": "wipe"})
    assert placements(app) == {("AL", 1): ("SA006", 7)}        # the Trash keeps the box: a restore comes back to it
    assert not store(bob, "AL", 1).get_json()["ok"]            # still not bob's to move
    r = store(alice, "AL", 1)
    assert r.get_json()["ok"] and placements(app) == {}


def test_puck_moved_to_another_rack_takes_its_top_free_level(app, admin):
    for name in ("Rack A", "Rack B"):
        admin.post("/admin/rack", data={"rack": name, "color": "#aa0000", "levels": 3})
    admin.post("/admin/puck", data={"puck": "SA006", "rack": "Rack A", "level": 3})
    admin.post("/admin/puck", data={"puck": "LB123", "rack": "Rack B", "level": 3})
    # the form still shows level 3, which Rack B already uses: the puck goes to Rack B's top free level instead
    admin.post("/admin/puck/edit", data={"puck": "SA006", "rack": "Rack B", "level": 3})
    row = db(app).execute("SELECT rack_id, rack_level FROM pucks WHERE puck_id='SA006'").fetchone()
    assert tuple(row) == ("Rack B", 1)
    # a level picked on purpose is kept
    admin.post("/admin/puck/edit", data={"puck": "SA006", "rack": "Rack A", "level": 2})
    assert tuple(db(app).execute("SELECT rack_id, rack_level FROM pucks WHERE puck_id='SA006'").fetchone()) == ("Rack A", 2)


def test_refresh_fetch_keeps_flash_and_box_questions(app, alice, puck):
    ids = [r[0] for r in db(app).execute("SELECT grid_id FROM grids WHERE grid_box_id=1 AND grid_id LIKE 'AL-1-%'")]
    alice.post("/inventory/bulk", data={"ids": ids, "action": "status", "status": "Discarded"})
    # the Puck Inventory page fetches itself to redraw after a move: that must not use them up
    page = alice.get("/inventory/boxes", headers=dict(FETCH)).get_data(as_text=True)
    assert "Modified batch successfully" not in page and "box-questions" not in page
    page = alice.get("/inventory/boxes").get_data(as_text=True)
    assert "Modified batch successfully" in page and 'id="box-questions"' in page


def test_each_rack_holds_one_puck_system(app, admin, alice):
    from gridkeeper import core
    # every system has 12 separate holes on the drawing, numbered 1 to 12
    for t in core.PUCK_TYPES.values():
        xy = t["xy"]
        assert sorted(xy) == list(range(1, 13))
        pts = list(xy.values())
        assert min(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** .5 for i, a in enumerate(pts) for b in pts[i + 1:]) >= 58

    admin.post("/admin/rack", data={"rack": "Rack M", "color": "#2255cc", "puck_type": "mitegen"})
    admin.post("/admin/rack", data={"rack": "Rack S", "color": "#c9922b"})                         # default
    admin.post("/admin/rack", data={"rack": "Rack X", "color": "#c9922b", "puck_type": "other"})   # unknown
    assert dict(db(app).execute("SELECT rack_id, puck_type FROM racks")) == {"Rack M": "mitegen", "Rack S": "subangstrom"}
    admin.post("/admin/puck", data={"puck": "MT001", "rack": "Rack M"})
    admin.post("/admin/puck", data={"puck": "SA001", "rack": "Rack S"})
    admin.post("/admin/puck", data={"puck": "NR001"})                                              # in no rack
    assert store(alice, "AL", 1, "MT001", 9).get_json()["ok"]

    page = alice.get("/inventory/boxes").get_data(as_text=True)
    assert "Rack M" in page and "MiTeGen pucks" in page and "SubAngstrom pucks" in page
    assert 'class="puck pk-mitegen' in page and 'class="puck pk-subangstrom' in page
    assert "MiTeGen puck MT001 seen from above. Positions 1 to 8 run clockwise" in page
    assert "Position 9: box AL-1" in page

    # changing the rack's system keeps the box at its position number
    admin.post("/admin/rack/edit", data={"rack": "Rack M", "puck_type": "jena"})
    assert db(app).execute("SELECT puck_type FROM racks WHERE rack_id='Rack M'").fetchone()[0] == "jena"
    assert placements(app) == {("AL", 1): ("MT001", 9)}
    page = alice.get("/inventory/boxes").get_data(as_text=True)
    assert 'class="puck pk-jena' in page and "Jena Bioscience puck MT001" in page
    admin.post("/admin/rack/edit", data={"rack": "Rack M", "puck_type": "nonsense"})
    assert db(app).execute("SELECT puck_type FROM racks WHERE rack_id='Rack M'").fetchone()[0] == "jena"
    assert "Jena Bioscience" in admin.get("/admin/").get_data(as_text=True)


def _empty_al1(app, alice):
    """Alice's box AL-1 in SA006 position 7, all of its grids deleted (to the Trash)."""
    assert store(alice, "AL", 1, "SA006", 7).get_json()["ok"]
    ids = [r[0] for r in db(app).execute("SELECT grid_id FROM grids WHERE grid_box_id=1 AND grid_id LIKE 'AL-1-%'")]
    alice.post("/inventory/bulk", data={"ids": ids, "action": "wipe"})
    return ids


def test_empty_boxes_are_pointed_out_and_binned_in_bulk(app, alice, bob, puck):
    from test_workflows import GRID
    alice.post("/freeze/", data={"box": 2, "slot": 1, "sample": "S", "buffer": "B", "deterg": "d", **GRID})
    assert store(alice, "AL", 2, "SA006", 8).get_json()["ok"]
    alice.post("/inventory/bulk", data={"ids": ["AL-2-1"], "action": "wipe"})
    ids = _empty_al1(app, alice)
    for page in ("/", "/inventory/boxes"):
        html = alice.get(page).get_data(as_text=True)
        assert "2 empty boxes in pucks" in html and 'value="AL/1"' in html and 'value="AL/2"' in html
    assert "undecided" in alice.get("/inventory/boxes").get_data(as_text=True)
    assert "empty-boxes\"" not in bob.get("/").get_data(as_text=True)          # not bob's boxes
    # bob can't bin them
    bob.post("/inventory/empty-boxes", data={"box": ["AL/1"], "action": "bin"})
    assert ("AL", 1) in placements(app)
    # alice bins both at once: positions free, the Trash's grids lose the box (a restore comes back without one)
    r = alice.post("/inventory/empty-boxes", data={"box": ["AL/1", "AL/2"], "action": "bin", "back": "home"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/")
    assert placements(app) == {}
    assert all(r[0] is None for r in db(app).execute(
        f"SELECT grid_box_id FROM grids WHERE grid_id IN ({','.join('?' * len(ids))})", ids))
    assert "empty-boxes\"" not in alice.get("/").get_data(as_text=True)
    assert any("Empty box AL-1 from puck SA006 pos 7" in (r[0] or "")
               for r in db(app).execute("SELECT details FROM audit_log WHERE action='box binned'"))


def test_empty_box_kept_stays_until_it_is_filled_and_emptied_again(app, alice, puck):
    from test_workflows import GRID
    _empty_al1(app, alice)
    alice.post("/inventory/empty-boxes", data={"box": ["AL/1"], "action": "keep"})
    assert "empty-boxes\"" not in alice.get("/").get_data(as_text=True)        # decided: not pointed out again
    db(app).execute("DELETE FROM grids WHERE grid_id LIKE 'AL-1-%'").connection.commit()   # Trash emptied
    alice.post("/inventory/trash/AL-1-1/purge")                              # (any purge prunes pucks)
    assert placements(app) == {("AL", 1): ("SA006", 7)}                     # the kept box stays in its position
    page = alice.get("/inventory/boxes").get_data(as_text=True)
    assert "box AL-1" in page and "box-empty" in page
    card = alice.get("/inventory/box-card/AL/1", headers=FETCH)
    assert card.status_code == 200 and "Bin Box" in card.get_data(as_text=True)
    # a new grid in it, then deleted again: the app asks again
    alice.post("/freeze/", data={"box": 1, "slot": 2, "sample": "S", "buffer": "B", "deterg": "d", **GRID})
    assert db(app).execute("SELECT kept_empty FROM puck_slots").fetchone()[0] == 0
    alice.post("/inventory/bulk", data={"ids": ["AL-1-2"], "action": "wipe"})
    assert "1 empty box in pucks" in alice.get("/").get_data(as_text=True)
    # an empty kept box can be moved like any other
    alice.post("/inventory/empty-boxes", data={"box": ["AL/1"], "action": "keep"})
    assert store(alice, "AL", 1, "SA006", 9).get_json()["ok"]
    assert placements(app) == {("AL", 1): ("SA006", 9)}


def test_new_racks_come_full_of_pucks(app, admin):
    def rack(name):
        return [tuple(r) for r in db(app).execute(
            "SELECT rack_level, puck_id, color FROM pucks WHERE rack_id=? ORDER BY rack_level", (name,))]
    admin.post("/admin/puck", data={"puck": "SA002"})                              # an ID already in use is skipped
    admin.post("/admin/rack", data={"rack": "Rack A", "color": "#aa0000", "levels": 3, "fill": "1"})
    assert rack("Rack A") == [(1, "SA003", "#aa0000"), (2, "SA004", "#aa0000"), (3, "SA005", "#aa0000")]
    # the puck system gives the prefix; a first ID numbers on from there
    admin.post("/admin/rack", data={"rack": "Rack B", "color": "#00aa00", "levels": 2, "fill": "1", "puck_type": "jena"})
    assert [p for _, p, _ in rack("Rack B")] == ["JB001", "JB002"]
    admin.post("/admin/rack", data={"rack": "Rack C", "color": "#0000aa", "levels": 3, "fill": "1", "first_puck": "sa004"})
    assert [p for _, p, _ in rack("Rack C")] == ["SA006", "SA007", "SA008"]
    # unticked: an empty rack; a bad first ID or too few free IDs: nothing is made
    admin.post("/admin/rack", data={"rack": "Rack D", "color": "#0000aa", "levels": 3})
    assert rack("Rack D") == [] and db(app).execute("SELECT 1 FROM racks WHERE rack_id='Rack D'").fetchone()
    admin.post("/admin/rack", data={"rack": "Rack E", "color": "#0000aa", "levels": 3, "fill": "1", "first_puck": "S1"})
    admin.post("/admin/rack", data={"rack": "Rack F", "color": "#0000aa", "levels": 3, "fill": "1", "first_puck": "ZZ998"})
    assert not db(app).execute("SELECT 1 FROM racks WHERE rack_id IN ('Rack E', 'Rack F')").fetchone()
    assert not db(app).execute("SELECT 1 FROM pucks WHERE puck_id LIKE 'ZZ%'").fetchone()
    assert "Rack A (3 levels, SubAngstrom pucks, full: SA003–SA005)" in [
        r[0] for r in db(app).execute("SELECT details FROM audit_log WHERE action='rack added'")]


def test_rack_with_only_empty_pucks_is_deleted_with_them_and_racks_rename(app, admin, alice):
    admin.post("/admin/rack", data={"rack": "Rack A", "color": "#aa0000", "levels": 3, "fill": "1"})
    admin.post("/admin/rack", data={"rack": "Rack B", "color": "#00aa00", "levels": 2, "fill": "1"})
    pk_b = [r[0] for r in db(app).execute("SELECT puck_id FROM pucks WHERE rack_id='Rack B' ORDER BY rack_level")]
    assert store(alice, "AL", 1, pk_b[1], 4).get_json()["ok"]
    # renaming and deleting live in the admin panel only, not in the Puck Inventory
    assert "/admin/rack/edit" in admin.get("/admin/").get_data(as_text=True)
    assert "/admin/rack/" not in admin.get("/inventory/boxes").get_data(as_text=True)
    # a rack whose pucks are all empty goes, with its pucks
    r = admin.post("/admin/rack/delete", data={"rack": "Rack A"})
    assert r.headers["Location"].endswith("/admin/")
    assert not db(app).execute("SELECT 1 FROM racks WHERE rack_id='Rack A'").fetchone()
    assert not db(app).execute("SELECT 1 FROM pucks WHERE puck_id IN ('SA001', 'SA002', 'SA003')").fetchone()
    # one holding a box stays, pucks and all
    admin.post("/admin/rack/delete", data={"rack": "Rack B"})
    assert len(db(app).execute("SELECT puck_id FROM pucks WHERE rack_id='Rack B'").fetchall()) == 2
    assert alice.post("/admin/rack/delete", data={"rack": "Rack B"}).status_code in (302, 403)
    # rename (admin panel): pucks and boxes follow
    r = admin.post("/admin/rack/edit", data={"rack": "Rack B", "new_name": "Cane 7"})
    assert r.headers["Location"].endswith("/admin/")
    assert [r[0] for r in db(app).execute("SELECT puck_id FROM pucks WHERE rack_id='Cane 7' ORDER BY rack_level")] == pk_b
    assert placements(app) == {("AL", 1): (pk_b[1], 4)}


def test_rack_that_looks_empty_says_why_it_cant_be_deleted(app, admin, alice):
    admin.post("/admin/rack", data={"rack": "Rack A", "color": "#aa0000", "levels": 2, "fill": "1"})
    assert store(alice, "AL", 1, "SA001", 3).get_json()["ok"]
    ids = [r[0] for r in db(app).execute("SELECT grid_id FROM grids WHERE grid_box_id=1 AND grid_id LIKE 'AL-1-%'")]
    alice.post("/inventory/bulk", data={"ids": ids, "action": "wipe"})          # the puck looks empty now
    html = admin.post("/admin/rack/delete", data={"rack": "Rack A"}, follow_redirects=True).get_data(as_text=True)
    assert "Rack &#39;Rack A&#39; can&#39;t be deleted" in html and "only grids in the 🗑️ Trash (AL-1)" in html
    assert db(app).execute("SELECT 1 FROM racks WHERE rack_id='Rack A'").fetchone()
    assert "only grids in the 🗑️ Trash (AL-1)" in admin.get("/admin/").get_data(as_text=True)
    # kept as an empty box: said so too; binned: the rack goes
    admin.post("/inventory/empty-boxes", data={"box": ["AL/1"], "action": "keep"})
    db(app).execute("DELETE FROM grids WHERE grid_id LIKE 'AL-1-%'").connection.commit()
    html = admin.post("/admin/rack/delete", data={"rack": "Rack A"}, follow_redirects=True).get_data(as_text=True)
    assert "1 empty box kept in place (AL-1)" in html
    admin.post("/inventory/empty-boxes", data={"box": ["AL/1"], "action": "bin"})
    admin.post("/admin/rack/delete", data={"rack": "Rack A"})
    assert not db(app).execute("SELECT 1 FROM racks").fetchone()
