"""Every combination, end to end.

Fills boxes, falcon tubes and pucks to the last slot and pushes each feature through all of its variants: every
grid mode, vitrification method and cryo-ET sample type; every status; moves and swaps between slots, boxes, falcon
tubes and pucks; the Trash; screening and sessions; export and import. After each step the storage must still be
consistent (one grid per slot, one box per puck position) and every page must still open for every account."""
import io
import json
import sqlite3

import pytest

from gridkeeper import core

FETCH = {"X-Requested-With": "fetch"}
GRID = {"grid_film": "Quantifoil", "grid_hole": "R 2/1", "grid_metal": "Cu", "grid_mesh": "300"}
VITRIFICATION = ("plunge", "blotless", "jet")
STATUSES = ["Planned", "New", "Screened", "Collected", "Marked for Disposal", "Discarded"]


def db(app):
    c = sqlite3.connect(app.config["DB_PATH"])
    c.row_factory = sqlite3.Row
    return c


def live(app):
    """{grid_id: row} for every grid not in the Trash."""
    return {r["grid_id"]: dict(r) for r in db(app).execute("SELECT * FROM grids WHERE deleted_at IS NULL")}


def where(app, gid):
    with app.test_request_context():
        r = db(app).execute("SELECT * FROM grids WHERE grid_id=?", (gid,)).fetchone()
        return core.location_of(dict(r)) if r else None


def check_storage(app):
    """One live, not-discarded grid per box slot; one box per puck position; positions and slots in range."""
    seen = {}
    with app.test_request_context():
        for gid, r in live(app).items():
            loc = core.location_of(r)
            if loc is None or r["status"] == "Discarded":
                continue
            assert loc[2] in (1, 2, 3, 4), (gid, loc)
            assert loc not in seen, f"{gid} and {seen[loc]} share {loc}"
            seen[loc] = gid
    c = db(app)
    used = [(r["puck_id"], r["position"]) for r in c.execute("SELECT puck_id, position FROM puck_slots")]
    assert len(used) == len(set(used)), "two boxes in one puck position"
    assert all(1 <= p <= 12 for _, p in used), used
    boxes = [(r["falcon_id"], r["box"]) for r in c.execute("SELECT falcon_id, box FROM puck_slots")]
    assert len(boxes) == len(set(boxes)), "one box in two puck positions"


def create(client, box, slot, **extra):
    data = {"box": box, "slot": slot, "sample": f"S{box}-{slot}", "buffer": "HEPES", "deterg": "none", "conc": "1",
            **GRID, **extra}
    return client.post("/freeze/", data=data)


def store(client, falcon, box, puck="", position="", swap=False):
    data = {"falcon": falcon, "box": box, "puck": puck, "position": position}
    if swap:
        data["swap"] = "1"
    return client.post("/inventory/store-box", data=data, headers=FETCH)


def move(client, gid, falcon, box, slot, occupant=None):
    data = {"falcon": falcon, "box": box, "slot": slot}
    if occupant:
        data["occupant"] = occupant
    return client.post(f"/inventory/move/{gid}", data=data, headers=FETCH)


PAGES = ["/", "/freeze/", "/freeze/edit", "/screening/", "/acquisition/", "/inventory/", "/inventory/boxes",
         "/inventory/trash", "/analysis/", "/inventory/template"]


def every_page_opens(app, *clients):
    """No page breaks, for anyone, whatever the storage looks like now."""
    ids = list(live(app))
    for c in clients:
        for url in PAGES:
            assert c.get(url).status_code == 200, url
        for gid in ids:
            for url in (f"/inventory/inspect/{gid}", f"/freeze/edit?grid={gid}", f"/screening/?grid={gid}",
                        f"/acquisition/?grid={gid}", f"/inventory/history/{gid}"):
                assert c.get(url).status_code in (200, 404), url  # 404: another lab's grid


# ---------------------------------------------------------------- creating
def test_every_mode_method_and_sample_type(app, alice, bob, admin):
    """SPA with each vitrification method; cryo-ET with each sample type (always plunge frozen); then every edit
    from each combination to each other one keeps exactly that combination's conditions."""
    combos = [("spa", m, None) for m in VITRIFICATION] + [("tomo", "plunge", s) for s in core.TOMO_SAMPLES]
    combos += [("tomo", "jet", "cells")]   # cryo-ET asked for jet: stays plunge
    for i, (mode, method, sample) in enumerate(combos):
        extra = {"em_mode": mode, "vitrification": method}
        if sample:
            extra.update(tomo_sample=sample, tomo_fid="10 nm gold", tomo_side="Back", tomo_fib="1")
        assert create(alice, 20, 1 + i % 4 if i < 4 else 1, **extra).status_code in (302, 409)
    # one box per combination, so none collide
    rows = {}
    for i, (mode, method, sample) in enumerate(combos):
        box = 30 + i
        extra = {"em_mode": mode, "vitrification": method}
        if sample:
            extra.update(tomo_sample=sample, tomo_fid="10 nm gold", tomo_side="Back", tomo_fib="1")
        assert create(alice, box, 1, **extra).status_code == 302
        p = json.loads(live(app)[f"AL-{box}-1"]["parameters"])
        assert core.mode_of(p) == mode
        assert core.method_of(p) == ("plunge" if mode == "tomo" else method)
        if mode == "tomo":
            assert core.tomo_sample_of(p) == sample and p.get("fiducials") == "10 nm gold"
        else:
            assert not (core.TOMO_KEYS - {"mode"}) & set(p), p       # no cryo-ET leftovers on SPA grids
        rows[f"AL-{box}-1"] = (mode, method, sample)
    # edit every grid into every other combination: only that combination's fields remain
    for gid in rows:
        for mode, method, sample in combos:
            extra = {"em_mode": mode, "vitrification": method, "sample": "Edited", "buffer": "B", **GRID}
            if sample:
                extra.update(tomo_sample=sample)
            assert alice.post(f"/freeze/edit/{gid}", data=extra).status_code == 302
            p = json.loads(live(app)[gid]["parameters"])
            want = "plunge" if mode == "tomo" else method
            assert core.method_of(p) == want and core.mode_of(p) == mode
            other_methods = {k for m, d in core.VITRIFICATION.items() if m != want for k, *_ in d["fields"]}
            own = {k for k, *_ in core.VITRIFICATION[want]["fields"]}
            assert not (other_methods - own) & set(p), (gid, mode, method, p)
    # someone else can't edit it, an admin can
    bob.post(f"/freeze/edit/{gid}", data={"sample": "x", "buffer": "y", **GRID})     # refused (sent back)
    assert live(app)[gid]["sample_name"] == "Edited"
    assert admin.post(f"/freeze/edit/{gid}", data={"sample": "By admin", "buffer": "y", **GRID}).status_code == 302
    check_storage(app)
    every_page_opens(app, alice, bob, admin)


def test_fill_whole_boxes_and_refuse_a_fifth_grid(app, alice):
    for box in range(10, 16):
        for slot in range(1, 5):
            assert create(alice, box, slot).status_code == 302, (box, slot)
    for slot in range(1, 5):                       # every slot of a full box is taken
        assert create(alice, 10, slot).status_code == 409
    for slot in (0, 5, -1, 99):                    # out of range slots are clamped, never a fifth grid
        r = create(alice, 11, slot)
        assert r.status_code in (409, 400)
    assert create(alice, 10, 1, sample="").status_code == 400     # missing fields
    page = alice.get("/freeze/").get_data(as_text=True)
    assert page.count("AL-10") >= 1
    check_storage(app)


# ---------------------------------------------------------------- pucks
def test_fill_every_position_of_a_puck_and_more(app, alice, bob, admin):
    admin.post("/admin/puck", data={"puck": "SA001"})
    admin.post("/admin/puck", data={"puck": "SA002"})
    for box in range(1, 15):                       # 14 boxes: one more than a puck takes
        if box > 1:
            assert create(alice, box, 1).status_code == 302
    for pos in range(1, 13):
        r = store(alice, "AL", pos, "SA001", pos)
        assert r.status_code == 200, (pos, r.get_json())
    full = store(alice, "AL", 13, "SA001", 1)       # position taken
    assert full.status_code == 409
    for pos in (0, 13, -1):                        # no such position
        assert store(alice, "AL", 13, "SA001", pos).status_code == 409
    assert store(alice, "AL", 13, "NO999", 1).status_code == 409    # no such puck
    assert store(alice, "AL", 99, "SA002", 1).status_code == 409    # no such box
    assert store(bob, "AL", 13, "SA002", 1).status_code == 409      # not their box
    check_storage(app)
    # swap two boxes, move one to another puck, take one back out, put another in its place
    assert store(alice, "AL", 1, "SA001", 2, swap=True).status_code == 200
    c = db(app)
    assert c.execute("SELECT position FROM puck_slots WHERE falcon_id='AL' AND box=1").fetchone()[0] == 2
    assert c.execute("SELECT position FROM puck_slots WHERE falcon_id='AL' AND box=2").fetchone()[0] == 1
    assert store(alice, "AL", 3, "SA002", 12).status_code == 200
    assert store(alice, "AL", 4).status_code == 200                     # back into the falcon tube
    assert store(alice, "AL", 13, "SA001", 4).status_code == 200       # its position is free again
    assert store(alice, "AL", 14, "SA001", 3).status_code == 200       # and the one the move freed
    check_storage(app)
    # the puck drawing and every box card open with a full puck
    assert alice.get("/inventory/boxes").status_code == 200
    for box in range(1, 15):
        assert alice.get(f"/inventory/box-card/AL/{box}").status_code == 200
    # admin can't delete or move a puck that holds boxes
    admin.post("/admin/puck/delete", data={"puck": "SA001"})
    assert c.execute("SELECT 1 FROM pucks WHERE puck_id='SA001'").fetchone()
    every_page_opens(app, alice, bob, admin)


# ---------------------------------------------------------------- moving grids
def test_every_kind_of_grid_move(app, alice, bob):
    for slot in range(1, 5):
        create(alice, 40, slot)
    create(alice, 41, 1)
    create(bob, 40, 1)
    # into an empty slot of the same box, of another box, of a box that doesn't exist yet
    assert move(alice, "AL-41-1", "AL", 41, 2).status_code == 200 and where(app, "AL-41-1") == ("AL", 41, 2)
    assert move(alice, "AL-41-1", "AL", 42, 3).status_code == 200 and where(app, "AL-41-1") == ("AL", 42, 3)
    # onto an occupied slot: the two swap
    assert move(alice, "AL-41-1", "AL", 40, 1).status_code == 200
    assert where(app, "AL-41-1") == ("AL", 40, 1) and where(app, "AL-40-1") == ("AL", 42, 3)
    check_storage(app)
    # onto an occupied slot, sending the other grid to the Trash instead
    assert move(alice, "AL-40-1", "AL", 40, 2, occupant="trash").status_code == 200
    assert "AL-40-2" not in live(app) and where(app, "AL-40-1") == ("AL", 40, 2)
    # nonsense slots and unknown tubes are refused, nothing moves; nobody moves someone else's grid
    for target in (("AL", 40, 0), ("AL", 40, 5), ("AL", 0, 1), ("ZZ", 1, 1)):
        assert move(alice, "AL-40-1", *target).status_code == 409, target
    assert move(bob, "AL-40-1", "BO", 40, 2).status_code in (302, 403)
    assert where(app, "AL-40-1") == ("AL", 40, 2)
    # a free slot in a colleague's box (same lab) is fine; their own grid in it can't be pushed out
    assert move(alice, "AL-40-1", "BO", 40, 2).status_code == 200 and where(app, "AL-40-1") == ("BO", 40, 2)
    assert move(alice, "AL-40-1", "BO", 40, 1).status_code == 409           # BO-40-1 is bob's: no swap
    assert move(alice, "AL-40-1", "AL", 40, 2).status_code == 200            # and back home
    # into a slot whose grid is discarded: allowed, the discarded grid leaves the slot
    alice.post("/inventory/bulk", data={"ids": ["AL-40-3"], "action": "status", "status": "Discarded"})
    assert move(alice, "AL-40-1", "AL", 40, 3).status_code == 200
    check_storage(app)
    every_page_opens(app, alice, bob)


# ---------------------------------------------------------------- statuses and the Trash
def test_every_status_and_the_trash(app, alice, bob):
    for slot in range(1, 5):
        create(alice, 50, slot)
    ids = [f"AL-50-{s}" for s in range(1, 5)]
    for st in STATUSES + ["Bogus"]:
        alice.post("/inventory/bulk", data={"ids": ids, "action": "status", "status": st})
        want = st if st in STATUSES else "Discarded"
        assert {live(app)[i]["status"] for i in ids} == {want}, st
        assert alice.get("/inventory/").status_code == 200
    assert bob.post("/inventory/bulk", data={"ids": ids, "action": "status", "status": "New"}).status_code == 302
    assert {live(app)[i]["status"] for i in ids} == {"Discarded"}       # not bob's
    alice.post("/inventory/bulk", data={"ids": ids, "action": "status", "status": "New"})
    # to the Trash: the ID stays taken, the slot is free for a moved grid
    alice.post("/inventory/bulk", data={"ids": ids[:2], "action": "wipe"})
    assert create(alice, 50, 1).status_code == 409                      # its ID is in the Trash
    create(alice, 51, 1)
    assert move(alice, "AL-51-1", "AL", 50, 1).status_code == 200      # the slot itself is free
    # restoring into a taken slot: restored, but without a box
    alice.post("/inventory/trash/AL-50-1/restore")
    assert "AL-50-1" in live(app) and where(app, "AL-50-1") is None
    alice.post("/inventory/trash/AL-50-2/restore")
    assert where(app, "AL-50-2") == ("AL", 50, 2)
    # purge from the Trash, then the ID can be used again
    alice.post("/inventory/bulk", data={"ids": ["AL-50-2"], "action": "wipe"})
    bob.post("/inventory/trash/AL-50-2/purge")
    assert db(app).execute("SELECT 1 FROM grids WHERE grid_id='AL-50-2'").fetchone()        # not bob's to purge
    alice.post("/inventory/trash/AL-50-2/purge")
    assert not db(app).execute("SELECT 1 FROM grids WHERE grid_id='AL-50-2'").fetchone()
    assert create(alice, 50, 2).status_code == 302
    assert alice.post("/inventory/trash/AL-50-3/bogus").status_code in (400, 404)
    check_storage(app)
    every_page_opens(app, alice, bob)


# ---------------------------------------------------------------- screening and sessions
def test_screening_and_sessions_for_every_grid_type(app, alice):
    create(alice, 60, 1)
    create(alice, 60, 2, em_mode="tomo", tomo_sample="cells")
    create(alice, 60, 3, vitrification="blotless")
    for gid in ("AL-60-1", "AL-60-2", "AL-60-3"):
        for ice in core.ICE_OPTS + ["nonsense"]:
            r = alice.post(f"/screening/{gid}/meta", data={"ice_quality": ice, "notes": f"ice {ice}"}, headers=FETCH)
            assert r.status_code == 200 and r.get_json() == {"ok": True}
        assert live(app)[gid]["ice_quality"] == core.ICE_OPTS[-1]      # "nonsense" kept the last real one
        assert live(app)[gid]["status"] == "Screened"
        assert alice.post(f"/acquisition/{gid}/new").status_code == 302
        sid = db(app).execute("SELECT session_id FROM daq_sessions WHERE grid_id=?", (gid,)).fetchone()[0]
        for field, val in (("dose", "50"), ("pixel_size", "0.83"), ("magnification", "abc"), ("dose", "-1")):
            assert alice.post(f"/acquisition/{gid}/{sid}/save", data={field: val}, headers=FETCH).status_code == 200
        assert live(app)[gid]["status"] == "Collected"
        assert alice.get(f"/acquisition/?grid={gid}&session={sid}").status_code == 200
        # renumber: to a free ID, to a taken one, to nonsense
        alice.post(f"/acquisition/{gid}/{sid}/renumber", data={"new_id": str(sid + 500)})
        new = db(app).execute("SELECT session_id FROM daq_sessions WHERE grid_id=?", (gid,)).fetchone()[0]
        assert new == sid + 500
        for bad in ("1001", "0", "-5", "x", ""):
            alice.post(f"/acquisition/{gid}/{new}/renumber", data={"new_id": bad})
            assert db(app).execute("SELECT session_id FROM daq_sessions WHERE grid_id=?", (gid,)).fetchone()[0] == new
        assert alice.post(f"/acquisition/{gid}/{new}/delete").status_code == 302
        assert alice.post(f"/acquisition/{gid}/{new}/delete").status_code == 404
        assert alice.get(f"/inventory/inspect/{gid}").status_code == 200
    assert alice.get("/analysis/").status_code == 200


# ---------------------------------------------------------------- export and import
def test_export_and_reimport_everything(app, alice, admin):
    admin.post("/admin/puck", data={"puck": "SA001"})
    for slot in range(1, 5):
        create(alice, 70, slot, em_mode="tomo" if slot == 4 else "spa", vitrification="jet" if slot == 2 else "plunge")
    store(alice, "AL", 70, "SA001", 5)
    ids = [f"AL-70-{s}" for s in range(1, 5)]
    for fmt in ("xlsx", "csv"):
        r = alice.post("/inventory/export", data={"ids": ids, "format": fmt})
        assert r.status_code == 200 and len(r.data) > 100, fmt
    csv = alice.post("/inventory/export", data={"ids": ids, "format": "csv"}).data
    before = {i: (live(app)[i]["sample_name"], live(app)[i]["parameters"]) for i in ids}
    for mode in ("skip", "update", "bogus"):
        r = alice.post("/inventory/import", data={"file": (io.BytesIO(csv), "back.csv"), "mode": mode})
        assert r.status_code == 302, mode
        after = {i: (live(app)[i]["sample_name"], json.loads(live(app)[i]["parameters"])) for i in ids}
        for i in ids:   # the same file back again changes nothing that matters
            assert after[i][0] == before[i][0]
            assert core.mode_of(after[i][1]) == core.mode_of(json.loads(before[i][1]))
            assert core.method_of(after[i][1]) == core.method_of(json.loads(before[i][1]))
    assert db(app).execute("SELECT puck_id, position FROM puck_slots WHERE falcon_id='AL' AND box=70").fetchone()[:] \
        == ("SA001", 5)
    for junk in (b"", b"not,a,real\nfile", b"\x00\x01\x02"):
        r = alice.post("/inventory/import", data={"file": (io.BytesIO(junk), "junk.csv"), "mode": "skip"})
        assert r.status_code == 302
    check_storage(app)


# ---------------------------------------------------------------- everything at once
@pytest.mark.parametrize("role", ["alice", "admin"])
def test_a_full_facility_still_works_for_everyone(app, alice, bob, admin, role):
    """Fill two pucks completely with full boxes from two people, then open everything as each account."""
    admin.post("/admin/rack", data={"rack": "Rack A", "color": "#c9922b", "levels": "10"})
    for pk in ("SA001", "SA002"):
        admin.post("/admin/puck", data={"puck": pk, "rack": "Rack A"})
    for who, client, puck in (("AL", alice, "SA001"), ("BO", bob, "SA002")):
        for box in range(1, 13):
            for slot in range(1, 5):
                create(client, box, slot)
            assert store(client, who, box, puck, box).status_code == 200, (who, box)
    check_storage(app)
    n = db(app).execute("SELECT COUNT(*) FROM puck_slots").fetchone()[0]
    assert n == 24
    c = {"alice": alice, "admin": admin}[role]
    for url in ("/inventory/boxes", "/inventory/", "/", "/analysis/", "/admin/" if role == "admin" else "/"):
        assert c.get(url).status_code == 200, url
    for box in range(1, 13):
        assert c.get(f"/inventory/box-card/AL/{box}").status_code == 200
        assert c.get(f"/inventory/box-card/BO/{box}").status_code == 200


def test_copy_from_a_grid_fetches_its_parameters(app, alice, bob):
    create(alice, 80, 1, em_mode="spa", vitrification="jet")
    page = alice.get("/freeze/").get_data(as_text=True)
    line = next(x for x in page.splitlines() if "const sources" in x)
    assert '"fields"' not in line                                # the page lists grids, not their parameters
    r = alice.get("/freeze/source/AL-80-1")
    assert r.status_code == 200 and r.get_json()["fields"]["method"] == "jet"
    assert alice.get("/freeze/source/NOPE-1-1").status_code == 404
