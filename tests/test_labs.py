"""Several labs in one facility: other labs' grids are never readable, only their IDs show in shared storage (none
for a hidden lab), pucks follow lab and person, and every grid has a permanent unique ID."""
import json
import os
import re
import sqlite3

import pytest

from conftest import png

SECRETS = ("SECRETSAMPLE", "SECRETBUFFER", "SECRETNOTE", "SECRETSESSION", "SECRETPRESET", "secretimage")


def sql(app, stmt, args=()):
    c = sqlite3.connect(app.config["DB_PATH"])
    try:
        rows = c.execute(stmt, args).fetchall()
        c.commit()
        return rows
    finally:
        c.close()


@pytest.fixture()
def two_labs(app):
    """Lab A (the default lab: admin, alice) and lab B (bob only). Bob's grid BO-1-1 is full of secrets, has an
    image and a dataset, and its box sits in lab B's puck BB001 next to alice's box in general puck GG001."""
    sql(app, "INSERT INTO labs (name, code, color) VALUES ('Bob Lab', 'BOB', '#aa3344')")
    b = sql(app, "SELECT id FROM labs WHERE code='BOB'")[0][0]
    bob = sql(app, "SELECT id FROM users WHERE email='bob@lab.test'")[0][0]
    sql(app, "DELETE FROM lab_members WHERE user_id=?", (bob,))
    sql(app, "INSERT INTO lab_members (user_id, lab_id) VALUES (?, ?)", (bob, b))
    params = {"buffer_conditions": "SECRETBUFFER", "freezing_notes": "SECRETNOTE", "grid_mesh": "Quantifoil R 2/1 Cu 200"}
    folder = os.path.join(app.config["IMAGE_DIR"], "BO-1-1")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "BO-1-1_secretimage.png"), "wb") as f:
        f.write(png().read())
    sql(app, "UPDATE grids SET lab_id=?, sample_name='SECRETSAMPLE', notes='SECRETNOTE', parameters=?, "
             "atlas_path='uploaded_images/BO-1-1/BO-1-1_secretimage.png' WHERE grid_id='BO-1-1'", (b, json.dumps(params)))
    sql(app, "INSERT INTO daq_sessions (session_id, grid_id, params_json) VALUES (4242, 'BO-1-1', ?)",
        (json.dumps({"notes": "SECRETSESSION"}),))
    sql(app, "INSERT INTO presets (kind, owner_id, name, config_json, shared) VALUES ('protein', ?, 'SECRETPRESET', '{}', 1)",
        (bob,))
    sql(app, "INSERT INTO pucks (puck_id, lab_id) VALUES ('BB001', ?)", (b,))
    sql(app, "INSERT INTO pucks (puck_id) VALUES ('GG001')")
    sql(app, "INSERT INTO puck_slots (puck_id, position, falcon_id, box) VALUES ('BB001', 1, 'BO', 1)")
    sql(app, "INSERT INTO puck_slots (puck_id, position, falcon_id, box) VALUES ('GG001', 1, 'AL', 1)")
    return b


def _urls(app):
    """Every GET page and endpoint, with arguments filled in to point at bob's grid where they name one."""
    fill = {"grid_id": "BO-1-1", "falcon": "BO", "box": "1", "name": "BO-1-1/BO-1-1_secretimage.png", "session_id": "4242",
            "sid": "4242", "puck": "BB001"}
    out = []
    for rule in app.url_map.iter_rules():
        if "GET" not in rule.methods or rule.endpoint in ("static", "site_logo") or rule.endpoint.startswith("admin."):
            continue
        if any(a not in fill for a in rule.arguments):
            continue
        out.append(re.sub(r"<(?:[^:<>]+:)?([^<>]+)>", lambda m: fill[m.group(1)], rule.rule))
    out += ["/screening/?grid=BO-1-1", "/acquisition/?grid=BO-1-1", "/freeze/edit?grid=BO-1-1", "/freeze/?from=BO-1-1",
            "/inventory/?inspect=BO-1-1", "/inventory/export?ids=BO-1-1", "/analysis/", "/inventory/boxes"]
    return out


def test_no_page_shows_another_labs_grid_content(app, two_labs, alice):
    urls = _urls(app)
    assert len(urls) > 15
    for url in urls:
        r = alice.get(url)
        assert r.status_code < 500, url
        body = r.get_data()
        for s in SECRETS:
            assert s.encode() not in body, f"{s} leaks on {url}"


def test_direct_links_to_another_labs_grid_are_404(two_labs, alice):
    for url in ("/inventory/inspect/BO-1-1", "/inventory/history/BO-1-1",
                "/images/BO-1-1/BO-1-1_secretimage.png", "/view/BO-1-1/BO-1-1_secretimage.png",
                "/thumbs/BO-1-1/BO-1-1_secretimage.png"):
        assert alice.get(url).status_code == 404, url


def test_own_lab_and_admin_still_see_it(two_labs, bob, admin):
    assert b"SECRETSAMPLE" in bob.get("/inventory/inspect/BO-1-1").get_data()
    assert bob.get("/images/BO-1-1/BO-1-1_secretimage.png").status_code == 200
    assert b"SECRETSAMPLE" in admin.get("/inventory/inspect/BO-1-1").get_data()   # facility admins see everything
    assert b"SECRETPRESET" in bob.get("/freeze/").get_data()


def test_storage_shows_only_the_id_and_nothing_when_hidden(app, two_labs, alice):
    html = alice.get("/inventory/boxes").get_data(as_text=True)
    assert "BO-1-1" in html and "another lab" in html
    card = alice.get("/inventory/box-card/BO/1").get_data(as_text=True)
    assert "BO-1-1" in card and "Another lab" in card and "?inspect=BO-1-1" not in card
    sql(app, "UPDATE labs SET hidden=1 WHERE id=?", (two_labs,))
    html = alice.get("/inventory/boxes").get_data(as_text=True)
    card = alice.get("/inventory/box-card/BO/1").get_data(as_text=True)
    assert "BO-1-1" not in html and "BO-1-1" not in card and "occupied" in card


def test_pucks_follow_lab_and_person(app, two_labs, alice, bob, admin):
    move = lambda c, falcon, puck, pos: c.post("/inventory/store-box", data={"falcon": falcon, "box": 1, "puck": puck,
                                                                            "position": pos, "quiet": 1},
                                               headers={"X-Requested-With": "fetch"})
    r = move(alice, "AL", "BB001", 2)
    assert r.status_code == 409 and "belongs to Bob Lab" in r.get_json()["message"]
    r = move(admin, "AL", "BB001", 2)      # even a facility admin can't mix labs in a lab's puck
    assert r.status_code == 409 and "another lab's grids" in r.get_json()["message"]
    assert move(bob, "BO", "BB001", 3).status_code == 200
    assert move(bob, "BO", "GG001", 5).status_code == 200    # general pucks are open to every lab
    # a lab-A puck assigned to the admin: alice (a plain member) can't fill it, until she is a group admin
    lab_a = sql(app, "SELECT id FROM labs WHERE code='MAIN'")[0][0]
    adm = sql(app, "SELECT id FROM users WHERE email='admin@lab.test'")[0][0]
    sql(app, "INSERT INTO pucks (puck_id, lab_id, user_id) VALUES ('AA001', ?, ?)", (lab_a, adm))
    r = move(alice, "AL", "AA001", 1)
    assert r.status_code == 409 and "assigned to another member" in r.get_json()["message"]
    sql(app, "UPDATE lab_members SET role='group_admin' WHERE lab_id=? AND user_id=(SELECT id FROM users "
             "WHERE email='alice@lab.test')", (lab_a,))
    assert move(alice, "AL", "AA001", 1).status_code == 200


def test_group_admin_edits_the_labs_grids(app, two_labs, alice):
    from flask import g
    from gridkeeper import core
    with app.test_request_context():
        g.user = {"id": sql(app, "SELECT id FROM users WHERE email='alice@lab.test'")[0][0], "role": "user",
                  "email": "alice@lab.test", "initials": "AL"}
        orphan = core.fetch_grid("XX-1-1")
        assert orphan and not core.can_edit(orphan)
        assert core.fetch_grid("BO-1-1") is None
        sql(app, "UPDATE lab_members SET role='group_admin' WHERE user_id=?", (g.user["id"],))
        g.pop("_my_labs", None)
        assert core.can_edit(orphan)


def test_every_grid_has_a_permanent_unique_id(app, two_labs, alice):
    """Kept in the background only: never shown on a page or written into an export."""
    uids = [r[0] for r in sql(app, "SELECT uid FROM grids")]
    assert all(re.fullmatch(r"[0-9A-F]{10}", u) for u in uids) and len(set(uids)) == len(uids)
    uid = sql(app, "SELECT uid FROM grids WHERE grid_id='AL-1-2'")[0][0]
    insp = alice.get("/inventory/inspect/AL-1-2").get_data(as_text=True)
    assert uid[:5] not in insp and "Unique ID" not in insp
    csv = alice.post("/inventory/export", data={"ids": ["AL-1-2"], "format": "csv"}).get_data(as_text=True)
    assert uid[:5] not in csv and "Unique ID" not in csv
    sql(app, "INSERT INTO grids (grid_id, sample_name, parameters, screening_images) VALUES ('AL-9-1', 'x', '{}', '{}')")
    assert re.fullmatch(r"[0-9A-F]{10}", sql(app, "SELECT uid FROM grids WHERE grid_id='AL-9-1'")[0][0])


def test_admin_manages_labs(app, admin):
    assert admin.post("/admin/lab", data={"name": "smith lab", "code": "", "color": "#123456"}).status_code == 302
    lab = sql(app, "SELECT id, code FROM labs WHERE name='Smith'")[0]
    assert lab[1] == "SMITH"  # the code defaults to the surname
    alice = sql(app, "SELECT id FROM users WHERE email='alice@lab.test'")[0][0]
    admin.post("/admin/lab/member", data={"lab": lab[0], "user_id": alice, "role": "group_admin"})
    assert sql(app, "SELECT role FROM lab_members WHERE user_id=? AND lab_id=?", (alice, lab[0])) == [("group_admin",)]
    admin.post("/admin/lab/member", data={"lab": lab[0], "user_id": alice, "role": ""})
    assert not sql(app, "SELECT 1 FROM lab_members WHERE user_id=? AND lab_id=?", (alice, lab[0]))
    html = admin.get("/admin/").get_data(as_text=True)
    assert "Smith Lab" in html and 'data-tab="labs"' in html
    admin.post("/admin/lab/delete", data={"lab": lab[0]})
    assert not sql(app, "SELECT 1 FROM labs WHERE id=?", (lab[0],))


def test_exporting_another_labs_grid_gives_nothing(two_labs, alice):
    for fmt in ("xlsx", "csv"):
        r = alice.post("/inventory/export", data={"ids": ["BO-1-1", "AL-1-1"], "fmt": fmt, "format": fmt})
        assert r.status_code < 500
        body = r.get_data()
        assert not any(s.encode() in body for s in SECRETS)


def test_group_admins_register_members_and_make_group_admins(app, two_labs, admin, alice, bob):
    from conftest import Client
    lab_a = sql(app, "SELECT lab_id FROM lab_members WHERE user_id=(SELECT id FROM users WHERE email='alice@lab.test')")[0][0]
    alice_id = sql(app, "SELECT id FROM users WHERE email='alice@lab.test'")[0][0]
    bob_id = sql(app, "SELECT id FROM users WHERE email='bob@lab.test'")[0][0]
    new = {"email": "Carol@Lab.test", "initials": "cr", "name": "Carol Smith", "password": "longenough1"}

    # a plain member has no My Lab page and can't register anyone
    assert alice.get("/lab/").status_code in (302, 403)                     # refused (a page request is sent home)
    assert "Make Group Admin" not in alice.get("/lab/", follow_redirects=True).get_data(as_text=True)
    assert alice.post(f"/lab/{lab_a}/register", data=new).status_code in (302, 403)

    # a group admin of a lab that isn't allowed to register: the page works, registering doesn't
    sql(app, "UPDATE lab_members SET role='group_admin' WHERE user_id=?", (alice_id,))
    page = alice.get("/lab/").get_data(as_text=True)
    assert "🧪 My Lab" in alice.get("/").get_data(as_text=True)            # in the sidebar
    assert "Make Group Admin" in page and "Register a New Member" not in page
    assert alice.post(f"/lab/{lab_a}/register", data=new).status_code in (302, 403)
    assert not sql(app, "SELECT 1 FROM users WHERE email='carol@lab.test'")

    # the facility admin allows it for lab A
    name, code, color = sql(app, "SELECT name, code, color FROM labs WHERE id=?", (lab_a,))[0]
    admin.post("/admin/lab/edit", data={"lab": lab_a, "name": name, "code": code, "color": color, "may_register": "1"})
    assert sql(app, "SELECT may_register FROM labs WHERE id=?", (lab_a,))[0][0] == 1
    assert "Register a New Member" in alice.get("/lab/").get_data(as_text=True)
    # ... but never for another lab, and never an admin account (a role field is ignored)
    assert alice.post(f"/lab/{two_labs}/register", data=new).status_code == 404
    assert alice.post(f"/lab/{lab_a}/register", data=dict(new, role="admin")).status_code == 302
    assert sql(app, "SELECT initials, role, name FROM users WHERE email='carol@lab.test'") == [("CR", "user", "Carol Smith")]
    carol = sql(app, "SELECT id FROM users WHERE email='carol@lab.test'")[0][0]
    assert sql(app, "SELECT lab_id, role FROM lab_members WHERE user_id=?", (carol,)) == [(lab_a, "member")]
    assert Client(app).login("carol@lab.test", "longenough1").status_code == 302
    # taken email or initials, short password: refused, nothing created
    alice.post(f"/lab/{lab_a}/register", data=dict(new, initials="ZZ"))                       # email taken
    alice.post(f"/lab/{lab_a}/register", data=dict(new, email="dan@lab.test", initials="AL"))  # initials taken
    alice.post(f"/lab/{lab_a}/register", data=dict(new, email="dan@lab.test", initials="DN", password="short"))
    assert sql(app, "SELECT COUNT(*) FROM users WHERE initials IN ('ZZ', 'DN') OR email='dan@lab.test'")[0][0] == 0

    # group admins make members of their own lab group admins; not people in other labs
    alice.post(f"/lab/{lab_a}/promote", data={"user_id": carol})
    assert sql(app, "SELECT role FROM lab_members WHERE user_id=?", (carol,)) == [("group_admin",)]
    assert alice.post(f"/lab/{lab_a}/promote", data={"user_id": bob_id}).status_code == 404
    assert alice.post(f"/lab/{two_labs}/promote", data={"user_id": bob_id}).status_code == 404
    assert sql(app, "SELECT role FROM lab_members WHERE user_id=?", (bob_id,)) == [("member",)]
    assert bob.post(f"/lab/{lab_a}/promote", data={"user_id": alice_id}).status_code in (302, 403)
    assert any("carol@lab.test is now a group admin" in r[0] for r in sql(app, "SELECT details FROM audit_log"))


def test_start_screen_has_no_admin_buttons(admin):
    home = admin.get("/").get_data(as_text=True)
    main = home.split("<main", 1)[1]
    assert "Admin Control Panel" not in main and "My Lab" not in main
    assert "Admin Control Panel" in home.split("<main", 1)[0]          # still in the sidebar
