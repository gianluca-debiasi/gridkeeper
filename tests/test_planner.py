"""Planning grids: saving, privacy, the bench sheet, shorthand grid types, and turning a plan into grids."""
import copy
import json
import re
import sqlite3

import pytest

from gridkeeper import gridtypes


def q(app, sql, args=()):
    c = sqlite3.connect(app.config["DB_PATH"])
    try:
        out = c.execute(sql, args).fetchall()
        c.commit()
        return out
    finally:
        c.close()


def stored(app, pid):
    return json.loads(q(app, "SELECT data_json FROM plans WHERE id=?", (pid,))[0][0])


def new_plan(app, client):
    r = client.post("/freeze/plan/new")
    assert r.status_code == 302
    return int(r.headers["Location"].split("plan=")[1])


def save(client, pid, plan, rev=0, page="p1", seq=1):
    return client.post(f"/freeze/plan/{pid}/save", json={"plan": plan, "rev": rev, "page": page, "seq": seq})


def sheet(app, client, n=3):
    """A plan like a real bench sheet: one sample, falling concentrations, shared settings."""
    pid = new_plan(app, client)
    plan = stored(app, pid)
    row = plan["rows"][0]
    row.update(sample="Protein X", buffer="20 mM Tris pH 7.0, 1 M NaCl", time=5, force=-5, hum=100, pl_temp=4, pl_wait=0, pl_drain=0,
               grid=gridtypes.parse_short("1.2/1.3 300 Cu", gridtypes.DEFAULT_CATALOG))
    rows = []
    for i in range(n):
        r = copy.deepcopy(row)
        r.update(key=f"row{i}a", box=20, slot=i + 1, conc=[0.4, 0.2, 0.1, 0.05][i])
        rows.append(r)
    plan.update(title="Salt series", project="P-1", puck="AB046", puck_pos="12", notes="clip the same day", rows=rows)
    assert save(client, pid, plan).get_json()["ok"]
    return pid, stored(app, pid)


def test_empty_page_then_new_plan(app, alice):
    assert "Plan your grids before you freeze them" in alice.get("/freeze/plan").get_data(as_text=True)
    pid = new_plan(app, alice)
    plan = stored(app, pid)
    assert len(plan["rows"]) == 1 and (plan["rows"][0]["box"], plan["rows"][0]["slot"]) == (1, 4)   # AL-1-1 to 1-3 exist
    html = alice.get("/freeze/plan").get_data(as_text=True)
    assert 'id="plan-form"' in html and "Plan Grids" in alice.get("/freeze/").get_data(as_text=True)
    assert q(app, "SELECT COUNT(*) FROM grids WHERE grid_id='AL-1-4'")[0][0] == 0   # planning takes no grid ID


def test_save_keeps_known_fields_only(app, alice):
    pid = new_plan(app, alice)
    plan = stored(app, pid)
    plan["rows"] = [{"key": "abcd1", "sample": " A ", "conc": "nan", "force": -5, "slot": 9, "box": -3, "evil": 1, "grid": "x", "grid_id": "AL-1-1",
                     "tomo_side": "Nope", "pl_temp": True}, "junk"] + [{}] * 100
    plan["method"], plan["extra"] = "teleport", 1
    assert save(alice, pid, plan).status_code == 200
    got = stored(app, pid)
    r = got["rows"][0]
    assert len(got["rows"]) == 48 and got["method"] == "plunge" and "extra" not in got
    assert r["sample"] == "A" and r["conc"] is None and r["force"] == -5 and (r["box"], r["slot"]) == (1, 4)
    assert "evil" not in r and "grid_id" not in r and r["tomo_side"] == "Both" and r["pl_temp"] is None
    assert len({x["key"] for x in got["rows"]}) == 48
    assert alice.get("/freeze/plan").status_code == 200 and alice.get(f"/freeze/plan/{pid}/print").status_code == 200
    assert alice.post(f"/freeze/plan/{pid}/save", data={}).status_code in (302, 400)


def test_saves_in_order_and_two_windows(app, alice):
    pid = new_plan(app, alice)
    plan = stored(app, pid)
    title = lambda: stored(app, pid)["title"]
    plan["title"] = "two"
    assert save(alice, pid, plan, seq=2).status_code == 200
    plan["title"] = "one"
    assert save(alice, pid, plan, seq=1).status_code == 200 and title() == "two"      # late arrival of an older save
    plan["title"] = "other"
    assert save(alice, pid, plan, rev=0, page="p2").status_code == 409 and title() == "two"
    assert save(alice, pid, plan, rev=1, page="p2").status_code == 200 and title() == "other"
    assert save(alice, pid, plan, rev=1, page="p1", seq=3).status_code == 409


def test_plans_are_private(app, alice, bob, admin):
    pid = new_plan(app, alice)
    for other in (bob, admin):
        assert other.get(f"/freeze/plan/{pid}/print").status_code == 404
        assert save(other, pid, stored(app, pid)).status_code == 404
        for action in ("copy", "delete", "create"):
            assert other.post(f"/freeze/plan/{pid}/{action}", data={"frozen_on": "2024-06-18", "row": "x"}).status_code == 404
        assert "Plan your grids before" in other.get(f"/freeze/plan?plan={pid}").get_data(as_text=True)


def test_print_sheet(app, alice):
    pid, _ = sheet(app, alice)
    html = alice.get(f"/freeze/plan/{pid}/print").get_data(as_text=True)
    assert "Salt series" in html and "Puck/Falcon:</b> AB046" in html and "Settings" not in html and "clip the same day" in html
    assert "Buffer (all grids):</b> 20 mM Tris pH 7.0, 1 M NaCl" in html        # the same for all: written once
    assert html.count('data-v="Quantifoil R 1.2/1.3 Cu 300"') == 3
    assert html.count('data-v="-5"') == 3 and 'data-v="0.05"' not in html and 'data-v="0.4"' in html
    heads = re.findall(r"<th class=\"[^\"]*\">([^<]+)</th>", html)
    assert heads[:3] == ["Grid box", "Slot", "Frozen"] and "Temp (°C)" in heads and "Drain time (s)" in heads and "Additive" not in heads


def test_create_grids_from_plan(app, alice):
    pid, plan = sheet(app, alice)
    r = alice.post(f"/freeze/plan/{pid}/create", data={"row": ["row0a", "row1a"], "frozen_on": "2024-06-18"}, follow_redirects=True)
    assert "2 grids created: AL-20-1, AL-20-2" in r.get_data(as_text=True)
    sample, raw, day, status = q(app, "SELECT sample_name, parameters, frozen_on, status FROM grids WHERE grid_id='AL-20-1'")[0]
    p = json.loads(raw)
    assert (sample, day, status) == ("Protein X", "2024-06-18", "New")
    assert (p["concentration"], p["blot_time"], p["blot_force"], p["humidity"], p["detergent"]) == (0.4, 5, -5, 100, "None")
    assert p["grid_mesh"] == "Quantifoil R 1.2/1.3 Cu 300" and p["freezing_notes"] == "Temperature 4 °C, wait time 0 s, drain time 0 s."
    got = stored(app, pid)
    assert [x.get("grid_id") for x in got["rows"]] == ["AL-20-1", "AL-20-2", None]
    # created rows are fixed, and can't be created twice
    got["rows"][0]["sample"] = "changed"
    rev = q(app, "SELECT rev FROM plans")[0][0]
    assert save(alice, pid, got, rev=rev).status_code == 200
    assert stored(app, pid)["rows"][0]["sample"] == "Protein X"
    alice.post(f"/freeze/plan/{pid}/create", data={"row": ["row0a", "row2a"], "frozen_on": "2024-06-18"})
    assert q(app, "SELECT COUNT(*) FROM grids WHERE grid_id LIKE 'AL-20-%'")[0][0] == 3
    # duplicated: nothing created yet, in the next free slots
    alice.post(f"/freeze/plan/{pid}/copy")
    dup = stored(app, pid + 1)
    assert dup["title"] == "Salt series (copy)" and not any("grid_id" in x for x in dup["rows"])
    assert [(x["box"], x["slot"]) for x in dup["rows"]] == [(20, 4), (21, 1), (21, 2)]
    alice.post(f"/freeze/plan/{pid}/delete")
    assert q(app, "SELECT COUNT(*) FROM grids WHERE grid_id LIKE 'AL-20-%'")[0][0] == 3


@pytest.mark.parametrize("change, why", [
    ({"sample": ""}, "sample name missing"), ({"buffer": ""}, "buffer missing"), ({"time": None}, "blot time missing"),
    ({"grid": {}}, "grid type missing"), ({"slot": 1}, "is in the plan twice"), ({"box": 1, "slot": 1}, "box 1 slot 1 is already used")])
def test_create_is_all_or_nothing(app, alice, change, why):
    pid, plan = sheet(app, alice)
    plan["rows"][1].update(change)
    save(alice, pid, plan, seq=2)
    r = alice.post(f"/freeze/plan/{pid}/create", data={"row": ["row0a", "row1a", "row2a"], "frozen_on": "2024-06-18"}, follow_redirects=True)
    text = r.get_data(as_text=True)
    assert "No grids were created" in text and why in text
    assert q(app, "SELECT COUNT(*) FROM grids WHERE grid_id LIKE 'AL-20-%'")[0][0] == 0
    assert not any("grid_id" in x for x in stored(app, pid)["rows"])


def test_create_needs_a_real_date(app, alice):
    pid, _ = sheet(app, alice)
    for d in ("", "2999-01-01"):
        alice.post(f"/freeze/plan/{pid}/create", data={"row": ["row0a"], "frozen_on": d})
    assert q(app, "SELECT COUNT(*) FROM grids WHERE grid_id LIKE 'AL-20-%'")[0][0] == 0


def test_cryo_et_plan(app, alice):
    pid, plan = sheet(app, alice, 1)
    plan.update(mode="tomo", tomo_sample="cells", method="jet")
    plan["rows"][0].update(tomo_cells="HeLa", tomo_fib=True, tomo_growth=24)
    save(alice, pid, plan, seq=2)
    assert stored(app, pid)["method"] == "plunge"
    assert "HeLa" in alice.get(f"/freeze/plan/{pid}/print").get_data(as_text=True)
    alice.post(f"/freeze/plan/{pid}/create", data={"row": ["row0a"], "frozen_on": "2024-06-18"})
    p = json.loads(q(app, "SELECT parameters FROM grids WHERE grid_id='AL-20-1'")[0][0])
    assert p["mode"] == "tomo" and p["cell_line"] == "HeLa" and p["fib_planned"] is True and p["time_on_grid"] == 24


def test_plans_go_with_the_account(app, admin, bob):
    new_plan(app, bob)
    uid = q(app, "SELECT id FROM users WHERE initials='BO'")[0][0]
    aid = q(app, "SELECT id FROM users WHERE initials='ADM'")[0][0]
    admin.post("/admin/user/delete", data={"user_id": uid, "transfer_to": aid})
    assert q(app, "SELECT COUNT(*) FROM plans")[0][0] == 0


@pytest.mark.parametrize("typed, label", [
    ("2/1 300 Cu", "Quantifoil R 2/1 Cu 300"), ("1.2/1.3 300 cu", "Quantifoil R 1.2/1.3 Cu 300"),
    ("2/2 300 + 2nmC", "Quantifoil R 2/2 300 + 2 nm C"), ("UltrAuFoil 1.2/1.3 300", "UltrAuFoil R 1.2/1.3 Au 300"),
    ("ultraufoil 2/1 cu", "ultraufoil 2/1 cu"), ("C-flat 1.2/1.3 Au 300", "C-flat 1.2/1.3 Au 300"),
    ("Quantifoil R 2/1 Cu 200", "Quantifoil R 2/1 Cu 200"), ("2/1 300 graphene", "2/1 300 graphene")])
def test_shorthand_grid_types(alice, typed, label):
    got = alice.get("/freeze/plan/grid-types", query_string={"q": [typed, ""]}).get_json()
    assert got[0]["label"] == label and got[1]["label"] == ""


def test_negative_blot_force_is_accepted_by_the_form(alice):
    html = alice.get("/freeze/").get_data(as_text=True)
    assert "min" not in re.search(r'<input name="force"[^>]*>', html).group(0)
    assert "min=0" in re.search(r'<input name="time"[^>]*>', html).group(0)


def test_sheet_heading_and_site_name(app, alice):
    """The sheet carries the site's own name; without a plan name it's headed "Vitrification Plan", whatever the method."""
    from gridkeeper import branding
    with app.app_context():
        branding._store(name="Example Lab Grids")
        branding.get_db().commit()
    pid = new_plan(app, alice)
    plan = stored(app, pid)
    plan["method"] = "blotless"
    save(alice, pid, plan)
    html = alice.get(f"/freeze/plan/{pid}/print").get_data(as_text=True)
    assert "<b>Example Lab Grids</b>" in html and "<h1>Vitrification Plan</h1>" in html and "GridKeeper" not in html
    plan["title"] = "Salt series"
    save(alice, pid, plan, seq=2)
    assert "<h1>Salt series</h1>" in alice.get(f"/freeze/plan/{pid}/print").get_data(as_text=True)
