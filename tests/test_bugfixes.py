"""Regression tests for the bugs found in the December 2026 review."""
import io
from gridkeeper import core
import json
import os
import sqlite3
import threading

from openpyxl import load_workbook

from conftest import Client, png


def q(app, sql, args=()):
    c = sqlite3.connect(app.config["DB_PATH"])
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def run(app, sql, args=()):
    c = sqlite3.connect(app.config["DB_PATH"])
    c.execute(sql, args)
    c.commit()
    c.close()


def tree(app, gid):
    return json.loads(q(app, "SELECT screening_images FROM grids WHERE grid_id=?", (gid,))[0][0])


def img(app, name):
    """Where an uploaded image is stored: in the folder of its grid (the file name starts with the grid ID)."""
    return os.path.join(app.config["IMAGE_DIR"], name.split("_", 1)[0], name)


def stored(app, grid_id):
    folder = os.path.join(app.config["IMAGE_DIR"], grid_id)
    return os.listdir(folder) if os.path.isdir(folder) else []


def csv_file(text, name="f.csv"):
    return {"file": (io.BytesIO(text.encode("utf-8-sig")), name)}


FETCH = {"X-Requested-With": "fetch"}


# ------------------------------------------------------------------ acquisition
def test_session_edit_never_revives_a_discarded_grid(app, alice):
    run(app, "UPDATE grids SET status='Discarded' WHERE grid_id='AL-1-1'")
    sid = q(app, "SELECT session_id FROM daq_sessions WHERE grid_id='AL-1-1'")[0][0]
    assert alice.post(f"/acquisition/AL-1-1/{sid}/save", data={"notes": "typo"}, headers=FETCH).status_code == 200
    status, discarded = q(app, "SELECT status, discarded_at FROM grids WHERE grid_id='AL-1-1'")[0]
    assert status == "Discarded" and discarded
    # a screened grid still becomes Collected, with a history entry
    run(app, "UPDATE grids SET status='Screened' WHERE grid_id='AL-1-1'")
    alice.post(f"/acquisition/AL-1-1/{sid}/save", data={"notes": "x"}, headers=FETCH)
    assert q(app, "SELECT status FROM grids WHERE grid_id='AL-1-1'")[0][0] == "Collected"
    assert q(app, "SELECT details FROM audit_log WHERE grid_id='AL-1-1' AND action='status changed'")[-1][0] == \
        "Screened → Collected"


def test_odd_numbers_and_ids_are_refused_cleanly(app, alice, bob, admin):
    sid = q(app, "SELECT session_id FROM daq_sessions WHERE grid_id='AL-1-1'")[0][0]
    r = alice.post(f"/acquisition/AL-1-1/{sid}/save", data={"magnification": "1e999", "pixel_size": "nan",
                                                             "resolution": "inf"}, headers=FETCH)
    assert r.status_code == 200
    assert q(app, "SELECT json_valid(params_json) FROM daq_sessions WHERE session_id=?", (sid,))[0][0] == 1
    assert admin.get("/admin/activity?before=inf").status_code == 200
    assert admin.get("/admin/activity?before=1e30").status_code == 200
    for bad in ("99999999999999999999", str(2**63 - 1), "1000000000", "²", "-5"):
        alice.post(f"/acquisition/AL-1-1/{sid}/renumber", data={"new_id": bad})
        assert q(app, "SELECT 1 FROM daq_sessions WHERE session_id=?", (sid,)), bad  # unchanged
    assert alice.post(f"/acquisition/AL-1-1/{sid}/renumber", data={"new_id": "999999999"}).status_code == 302
    assert q(app, "SELECT grid_id FROM daq_sessions WHERE session_id=999999999")[0][0] == "AL-1-1"
    assert alice.post("/acquisition/AL-1-1/²/save", data={}).status_code == 404
    for bad in ("inf", "99999999999999999999"):
        assert admin.post("/admin/floor", data={"floor": bad}).status_code == 302
    assert bob.post("/acquisition/BO-1-1/new").status_code == 302  # new sessions still work for everyone


# ------------------------------------------------------------------ trash
def test_restore_never_puts_two_grids_in_one_slot(app, alice):
    alice.post("/inventory/bulk", data={"ids": ["AL-1-3"], "action": "wipe"})
    run(app, "UPDATE grids SET grid_box_id=1, slot_number=3 WHERE grid_id='AL-1-2'")  # AL-1-2 now sits in slot 3
    alice.post("/inventory/trash/AL-1-3/restore")
    rows = q(app, "SELECT grid_id, grid_box_id, slot_number FROM grids WHERE grid_id IN ('AL-1-2', 'AL-1-3') "
                  "ORDER BY grid_id")
    assert rows == [("AL-1-2", 1, 3), ("AL-1-3", None, None)]
    assert "now holds" in alice.get("/inventory/trash").get_data(as_text=True)


# ------------------------------------------------------------------ Excel import / export
def test_partial_import_update_keeps_everything_else(app, alice):
    sel = "SELECT sample_name, status, parameters, ice_quality, notes FROM grids WHERE grid_id='AL-1-1'"
    before = q(app, sel)[0]
    alice.post("/inventory/import", data={**csv_file("Grid ID,Sample Name\nAL-1-1,Protein A renamed\n"),
                                          "mode": "overwrite"})
    after = q(app, sel)[0]
    assert after[0] == "Protein A renamed"
    p_after = {k: v for k, v in json.loads(after[2]).items() if k != "falcon_id"}  # made explicit; same value
    assert (after[1], p_after, *after[3:]) == (before[1], json.loads(before[2]), *before[3:])


def test_import_never_double_books_or_uses_other_peoples_boxes(app, alice):
    head = "Grid ID,Sample Name,Storage Box No.,Slot Position,Grid Mesh Type,Buffer Composition,Blotting Detergent\n"
    tail = ",Other,HEPES,None"
    body = "".join(r + tail + "\n" for r in ("AL-9-9,X,1,1", "AL-9-8,Y,7,2", "AL-9-7,Z,7,2", "BO-1-2,Theirs,1,1",
                                             "al-1-1,Twin,8,1"))
    alice.post("/inventory/import", data={**csv_file(head + body), "mode": "skip"})
    got = dict((r[0], r[1:]) for r in q(app, "SELECT grid_id, grid_box_id, slot_number FROM grids WHERE grid_id IN "
                                             "('AL-9-9', 'AL-9-8', 'AL-9-7', 'BO-1-2', 'al-1-1')"))
    assert got["AL-9-9"] == (None, None)       # AL-1 slot 1 holds AL-1-1: created without a box
    assert got["AL-9-8"] == (7, 2)             # first claim on AL-7 slot 2 wins …
    assert got["AL-9-7"] == (None, None)       # … the second row in the file gets no box
    assert "BO-1-2" not in got and "al-1-1" not in got  # not her initials / same ID apart from case
    html = alice.get("/inventory/").get_data(as_text=True)
    assert "Created without a box" in html and "Not created" in html


def test_export_never_writes_formulas(app, alice):
    run(app, "UPDATE grids SET sample_name='=HYPERLINK(\"http://x\",\"a\")', notes='-1 to -2' WHERE grid_id='AL-1-1'")
    r = alice.post("/inventory/export", data={"ids": ["AL-1-1"], "kind": "selected", "format": "xlsx"})
    ws = load_workbook(io.BytesIO(r.data)).active
    cells = [c for row in ws.iter_rows(min_row=2) for c in row if isinstance(c.value, str) and c.value.startswith("=")]
    assert cells and all(c.data_type == "s" for c in cells)
    r = alice.post("/inventory/export", data={"ids": ["AL-1-1"], "kind": "selected", "format": "csv"})
    text = r.data.decode("utf-8-sig")
    assert "'=HYPERLINK" in text and ",=HYPERLINK" not in text
    # and the ' is dropped again when the file comes back in
    alice.post("/inventory/import", data={**csv_file(text), "mode": "overwrite"})
    assert q(app, "SELECT sample_name FROM grids WHERE grid_id='AL-1-1'")[0][0] == '=HYPERLINK("http://x","a")'


# ------------------------------------------------------------------ screening
def test_tree_edits_from_many_requests_are_all_kept(app):
    clients = []
    for _ in range(6):
        c = Client(app)
        c.login("alice@lab.test")
        clients.append(c)
    errors = []

    def add(c):
        for _ in range(4):
            if c.post("/screening/AL-1-1/tree", data={"action": "add_square_at", "x": "0.5", "y": "0.5"},
                      headers=FETCH).status_code != 200:
                errors.append(1)
    threads = [threading.Thread(target=add, args=(c,)) for c in clients]
    [t.start() for t in threads]
    [t.join() for t in threads]
    ids = [s["square_id"] for s in tree(app, "AL-1-1")["squares"]]
    assert not errors and len(ids) == 24 and len(set(ids)) == 24


def test_an_out_of_date_page_changes_nothing(app, alice):
    up = lambda d, **kw: alice.post("/screening/AL-1-1/tree", data=d, **kw)
    for _ in range(3):
        up({"action": "add_square"})
    up({"action": "remove_square", "s": 0, "sq": "Grid Square 1"})        # another tab
    up({"action": "remove_square", "s": 1, "sq": "Grid Square 2"})        # this tab still shows 3 squares
    assert [s["square_id"] for s in tree(app, "AL-1-1")["squares"]] == ["Grid Square 3"]
    r = up({"action": "remove_square", "s": 0, "sq": "Grid Square 2"}, headers=FETCH)  # already gone
    assert r.status_code == 409 and [s["square_id"] for s in tree(app, "AL-1-1")["squares"]] == ["Grid Square 3"]


def test_removing_a_hole_or_square_removes_its_images(app, alice):
    up = lambda d: alice.post("/screening/AL-1-1/tree", data=d)
    up({"action": "add_square"})
    up({"action": "upload", "s": 0, "file": (png(), "sq.png")})
    up({"action": "bulk_holes", "s": 0, "file": [(png(), "h1.png"), (png(), "h2.png")]})
    h2 = img(app, "AL-1-1_Grid_Square_1_H2_eucentric.jpg")
    assert os.path.exists(h2)
    up({"action": "remove_hole", "s": 0, "h": 1, "sq": "Grid Square 1", "hole": "H2"})
    assert not os.path.exists(h2) and os.path.exists(img(app, "AL-1-1_Grid_Square_1_H1_eucentric.jpg"))
    up({"action": "remove_square", "s": 0, "sq": "Grid Square 1"})
    assert not [n for n in stored(app, "AL-1-1") if "Grid_Square_1" in n]


def test_a_failed_batch_upload_leaves_no_files(app, alice):
    alice.post("/screening/AL-1-1/tree", data={"action": "add_square"})
    alice.post("/screening/AL-1-1/tree", data={"action": "bulk_holes", "s": 0,
                                               "file": [(png(), "ok.png"), (io.BytesIO(b"junk"), "bad.png")]})
    assert tree(app, "AL-1-1")["squares"][0]["holes"] == []
    assert not [n for n in stored(app, "AL-1-1") if "eucentric" in n or n.startswith(".upload")]


def test_a_broken_file_never_replaces_a_good_image(app, alice):
    up = lambda d: alice.post("/screening/AL-1-1/tree", data=d)
    up({"action": "add_square"})
    up({"action": "upload", "s": 0, "file": (png(), "sq.png")})
    path = img(app, "AL-1-1_Grid_Square_1.jpg")
    size = os.path.getsize(path)
    up({"action": "upload", "s": 0, "file": (io.BytesIO(b"garbage"), "x.jpg")})
    up({"action": "upload", "s": 0, "file": (png(), "really-a-png.jpg")})  # wrong extension: refused as well
    assert os.path.getsize(path) == size


# ------------------------------------------------------------------ admin
def test_initials_rules(app, admin, alice):
    reg = lambda ini, email: admin.post("/admin/register", data={"email": email, "initials": ini,
                                                                 "password": "longenough1", "role": "user"})
    for bad in ("A-B", "A B", "ABCDE", "Ä"):
        reg(bad, f"x{len(bad)}@lab.test")
    assert not q(app, "SELECT 1 FROM users WHERE email LIKE 'x%@lab.test'")
    run(app, "INSERT OR IGNORE INTO falcons VALUES ('TK', 'admin')")
    run(app, "INSERT OR IGNORE INTO falcons VALUES ('GD', 'admin')")
    assert alice.post("/inventory/move/AL-1-1", data={"falcon": "TK", "box": 9, "slot": 1},
                      headers=FETCH).status_code < 400
    reg("TK", "tk@lab.test")  # that falcon holds Alice's grid: it would be merged into the new person's boxes
    assert not q(app, "SELECT 1 FROM users WHERE email='tk@lab.test'")
    reg("GD", "gd@lab.test")  # an empty (e.g. seeded) falcon is fine
    assert q(app, "SELECT 1 FROM users WHERE email='gd@lab.test'")
    reg("CD", "cd@lab.test")
    assert q(app, "SELECT 1 FROM users WHERE email='cd@lab.test'")
    admin.post("/admin/falcon", data={"falcon": "X-Y"})
    assert not q(app, "SELECT 1 FROM falcons WHERE falcon_id='X-Y'")


def test_changing_initials_keeps_the_old_boxes_usable(app, admin, alice):
    uid = q(app, "SELECT id FROM users WHERE email='alice@lab.test'")[0][0]
    admin.post("/admin/user", data={"user_id": uid, "email": "alice@lab.test", "initials": "AN", "role": "user"})
    assert q(app, "SELECT 1 FROM falcons WHERE falcon_id='AL'")
    assert alice.post("/inventory/move/AL-1-1", data={"falcon": "AN", "box": 5, "slot": 1},
                      headers=FETCH).status_code < 400
    r = alice.post("/inventory/move/AL-1-1", data={"falcon": "AL", "box": 1, "slot": 1}, headers=FETCH)
    assert r.status_code < 400, r.get_data(as_text=True)
    # and back again: the AL falcon only holds Alice's own grids
    admin.post("/admin/user", data={"user_id": uid, "email": "alice@lab.test", "initials": "AL", "role": "user"})
    assert q(app, "SELECT initials FROM users WHERE id=?", (uid,))[0][0] == "AL"


def test_legacy_initials_stay_editable(app, admin, alice):
    uid = q(app, "SELECT id FROM users WHERE email='alice@lab.test'")[0][0]
    run(app, "UPDATE users SET initials='A.L' WHERE id=?", (uid,))
    admin.post("/admin/user", data={"user_id": uid, "email": "alice2@lab.test", "initials": "A.L", "role": "user"})
    assert q(app, "SELECT email FROM users WHERE id=?", (uid,))[0][0] == "alice2@lab.test"


# ------------------------------------------------------------------ analysis
def test_analysis_survives_numbers_where_text_is_expected(app, alice):
    run(app, "UPDATE grids SET parameters=json_set(parameters, '$.detergent', 5, '$.buffer_conditions', 7) "
             "WHERE grid_id='AL-1-1'")
    assert alice.get("/analysis/").status_code == 200


def test_blank_numbers_fall_back_to_default():
    assert core.to_float("", None) is None and core.to_float("  ", 1.5) == 1.5
    assert core.to_int("", 0) == 0 and core.to_int(None, 7) == 7 and core.to_int("3", 0) == 3


# ------------------------------------------------------------------ second review
def _jpeg(fmt="JPEG", size=(64, 48)):
    from PIL import Image
    b = io.BytesIO()
    im = Image.new("RGB", size, (10, 90, 160))
    if fmt == "MPO":
        im.save(b, "MPO", save_all=True, append_images=[Image.new("RGB", size, (0, 0, 0))])
    else:
        im.save(b, "JPEG")
    b.seek(0)
    return b


def test_phone_and_huge_jpegs_are_stored(app, alice, monkeypatch):
    from PIL import Image
    up = lambda d: alice.post("/screening/AL-1-1/tree", data=d)
    up({"action": "add_square"})
    up({"action": "upload", "s": 0, "file": (_jpeg("MPO"), "phone.jpg")})
    path = img(app, "AL-1-1_Grid_Square_1.jpg")
    assert os.path.exists(path)
    os.remove(path)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)  # this JPEG now counts as a "decompression bomb"
    up({"action": "upload", "s": 0, "file": (_jpeg(size=(400, 300)), "atlas.jpg")})
    assert os.path.exists(path)


def test_blank_numbers_dont_crash_pages(app, alice):
    sid = q(app, "SELECT session_id FROM daq_sessions WHERE grid_id='AL-1-1'")[0][0]
    r = alice.post(f"/acquisition/AL-1-1/{sid}/save", data={"frames": "", "particles": ""}, headers=FETCH)
    assert r.status_code == 200
    run(app, "UPDATE grids SET parameters=json_set(parameters, '$.blot_time', '', '$.blot_force', '') "
             "WHERE grid_id='AL-1-1'")
    assert alice.get("/analysis/").status_code == 200


def test_out_of_date_plain_form_post_warns_instead_of_crashing(app, alice):
    up = lambda d: alice.post("/screening/AL-1-1/tree", data=d)
    up({"action": "add_square"})
    up({"action": "remove_square", "s": 0, "sq": "Grid Square 1"})
    assert up({"action": "remove_square", "s": 0, "sq": "Grid Square 1"}).status_code == 302


def test_import_update_only_changes_the_grid_type_cells_given(app, alice):
    def grid():
        return json.loads(q(app, "SELECT parameters FROM grids WHERE grid_id='AL-1-1'")[0][0])["grid"]
    before = grid()
    assert before["metal"] and before["mesh"]
    alice.post("/inventory/import", data={**csv_file("Grid ID,Sample Name,Mesh Number\nAL-1-1,Protein A,400\n"),
                                          "mode": "overwrite"})
    after = grid()
    assert after["mesh"] == "400" and after["metal"] == before["metal"] and after["film"] == before["film"]


def test_new_grids_need_the_required_columns(app, alice):
    alice.post("/inventory/import", data={**csv_file("Grid ID,Sample Name,Storage Box No.,Slot Position\n"
                                                     "AL-5-1,NoBuffer,5,1\n"), "mode": "skip"})
    assert not q(app, "SELECT 1 FROM grids WHERE grid_id='AL-5-1'")


def test_a_reused_grid_id_starts_a_fresh_history(app, alice):
    alice.post("/inventory/bulk", data={"ids": "AL-1-1", "action": "wipe"})
    alice.post("/inventory/trash/AL-1-1/purge")
    assert not q(app, "SELECT 1 FROM grids WHERE grid_id='AL-1-1'")
    head = "Grid ID,Sample Name,Grid Mesh Type,Buffer Composition,Blotting Detergent\n"
    alice.post("/inventory/import", data={**csv_file(head + "AL-1-1,Fresh,Other,HEPES,None\n"), "mode": "skip"})
    assert q(app, "SELECT sample_name FROM grids WHERE grid_id='AL-1-1'")[0][0] == "Fresh"
    page = alice.get("/inventory/history/AL-1-1").get_data(as_text=True)
    assert "<b>permanently deleted</b>" not in page and "<b>moved to trash</b>" not in page


def test_planned_grids_are_not_counted_as_frozen(app, alice):
    def frozen():
        html = alice.get("/analysis/?protein=").get_data(as_text=True)
        return html
    before = frozen()
    run(app, "UPDATE grids SET status='Planned' WHERE grid_id='AL-1-1'")
    assert "AL-1-1" in before and "AL-1-1" not in frozen()


def test_front_end_hooks_are_in_the_pages(app, alice, admin):
    inv = alice.get("/inventory/").get_data(as_text=True)
    assert 'aria-label="Select AL-1-1"' in inv
    assert inv.index("getElementById('imp-file')") < inv.index("if (!tbody) return;")
    assert 'data-confirm-btn="Replace the whole grid catalog' in admin.get("/admin/").get_data(as_text=True)
    freeze = alice.get("/freeze/").get_data(as_text=True)
    assert "Slot (1-4)" in freeze and "series" not in freeze.lower()
