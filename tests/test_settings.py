"""The start screen after login, and each person's settings (theme, reduce motion, password)."""
from conftest import Client


def test_login_lands_on_the_start_screen(app):
    c = Client(app)
    r = c.login("alice@lab.test")
    assert r.status_code == 302 and r.headers["Location"].endswith("/")
    html = c.get("/").get_data(as_text=True)
    assert "Welcome back" in html
    for path in ("/freeze/", "/screening/", "/acquisition/", "/inventory/boxes", "/inventory/", "/analysis/"):
        assert f'class="home-step" href="{path}"' in html
    assert "/admin/" not in html.split("<main", 1)[1]  # no admin button for a member


def test_settings_menu_on_every_page(alice):
    html = alice.get("/").get_data(as_text=True)
    side = html.split("<main", 1)[0]
    assert 'popovertarget="settings-pop"' in side and 'id="settings-pop"' in side
    assert 'name="theme" value="dark"' in side and 'name="motion" value="reduce"' in side
    assert 'class="pw-form"' in side and 'name="current_password"' in side  # password change, in the menu
    assert alice.get("/account").status_code == 302  # no page of its own


def test_reduce_motion_is_remembered(alice):
    assert 'data-motion="reduce"' not in alice.get("/").get_data(as_text=True)
    assert alice.post("/account/motion", data={"motion": "reduce"}, headers={"X-Requested-With": "fetch"}).status_code == 204
    html = alice.get("/").get_data(as_text=True)
    assert 'data-motion="reduce"' in html and "@view-transition { navigation: none; }" in html
    assert alice.post("/account/motion", data={"motion": ""}).status_code == 302
    assert 'data-motion="reduce"' not in alice.get("/").get_data(as_text=True)


def test_initials_reveal_name_and_email(alice, admin):
    side = alice.get("/").get_data(as_text=True).split("<main", 1)[0]
    assert 'popovertarget="me-pop"' in side and "alice@lab.test" in side and "No name yet" in side
    assert alice.post("/account/name", data={"name": "  Alice   Example "}, headers={"X-Requested-With": "fetch"}).get_json() \
        == {"ok": True, "name": "Alice Example"}
    assert '<b class="me-name">Alice Example</b>' in alice.get("/").get_data(as_text=True)
    assert "Alice Example" in admin.get("/admin/").get_data(as_text=True)  # admins see it in Members


def _box(c, falcon, box=1):
    return c.get(f"/inventory/box-card/{falcon}/{box}").get_data(as_text=True)


def test_own_box_layout(app, alice, bob, admin):
    up = {"X-Requested-With": "fetch"}
    r = alice.post("/account/box-layout", data={"layout": "TL,TR,BR,BL"}, headers=up).get_json()
    assert r["ok"] and r["own"] and r["slots"] == ["TL", "TR", "BR", "BL"]
    # alice's boxes follow her order for whoever looks at them; everyone else's stay as they were
    for c in (alice, bob, admin):
        assert 'data-slot="1" data-corner="TL"' in _box(c, "AL")
        assert 'data-slot="1" data-corner="TR"' in _box(c, "BO")
    # the site's layout reaches only the people without an order of their own
    admin.post("/admin/box-layout", data={"layout": "BL,BR,TR,TL"})
    assert 'data-slot="1" data-corner="TL"' in _box(alice, "AL") and 'data-slot="1" data-corner="BL"' in _box(bob, "BO")
    for bad in ("TL,TL,BR,BL", "TL,TR", ""):
        assert alice.post("/account/box-layout", data={"layout": bad}, headers=up).status_code == 400
    assert 'data-slot="1" data-corner="TL"' in _box(alice, "AL")
    # back to the site's
    assert alice.post("/account/box-layout", data={"reset": "1"}, headers=up).get_json()["own"] is False
    assert 'data-slot="1" data-corner="BL"' in _box(alice, "AL")


def test_admin_layout_editor_shows_the_sites_order(admin):
    admin.post("/account/box-layout", data={"layout": "TL,TR,BR,BL"})
    editor = admin.get("/admin/").get_data(as_text=True).split('id="layout-box"', 1)[1].split("</figure>", 1)[0]
    assert 'data-slot="1" data-corner="TR"' in editor


def test_own_box_layout_follows_changed_initials(app, alice, admin):
    alice.post("/account/box-layout", data={"layout": "TL,TR,BR,BL"})
    from gridkeeper.db import connect
    uid = connect(app.config["DB_PATH"]).execute("SELECT id FROM users WHERE initials='AL'").fetchone()[0]
    admin.post("/admin/user", data={"user_id": uid, "email": "alice@lab.test", "initials": "AX", "role": "user"})
    # the boxes filled under the old initials and the new ones are both drawn in alice's order
    assert 'data-slot="1" data-corner="TL"' in _box(admin, "AL")
    alice = Client(app)
    alice.login("alice@lab.test")
    assert 'data-falcon="AX"' in alice.get("/freeze/").get_data(as_text=True)
    assert 'data-slot="1" data-corner="TL"' in alice.get("/freeze/").get_data(as_text=True)
