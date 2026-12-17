"""Login, CSRF, throttling, idle logout, password changes, permissions."""
import time

from conftest import PASSWORD, Client


def test_pages_require_login(client):
    assert client.get("/inventory/").status_code == 302
    assert client.post("/screening/AL-1-1/meta", data={}).status_code == 401


def test_post_without_csrf_token_rejected(app, alice):
    r = alice.c.post("/screening/AL-1-1/meta", data={"ice_quality": "Good"}, headers={"X-Requested-With": "fetch"})
    assert r.status_code == 400
    r = alice.post("/screening/AL-1-1/meta", data={"ice_quality": "Good"})
    assert r.status_code == 200


def test_login_throttled_after_repeated_failures(app):
    c = Client(app)
    for _ in range(5):
        assert c.login("alice@lab.test", "wrong").status_code == 200
    assert c.login("alice@lab.test").status_code == 429  # locked even with the right password


def test_idle_logout(app, alice):
    with alice.c.session_transaction() as s:
        s["seen"] = time.time() - 3 * 3600
    assert alice.get("/inventory/").status_code == 302


def test_security_headers(alice):
    r = alice.get("/inventory/")
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]


def test_change_own_password(app, alice):
    bad = alice.post("/account", data={"current_password": "nope", "new_password": "newpass-123",
                                       "confirm_password": "newpass-123"}, headers={"X-Requested-With": "fetch"})
    assert bad.status_code == 400 and bad.get_json() == {"ok": False, "msg": "Current password is incorrect."}
    short = alice.post("/account", data={"current_password": PASSWORD, "new_password": "short",
                                         "confirm_password": "short"}, headers={"X-Requested-With": "fetch"})
    assert short.status_code == 400 and "at least" in short.get_json()["msg"]
    r = alice.post("/account", data={"current_password": PASSWORD, "new_password": "newpass-123",
                                     "confirm_password": "newpass-123"})
    assert r.status_code == 302
    c = Client(app)
    assert c.login("alice@lab.test", "newpass-123").status_code == 302


def test_email_change_keeps_grid_ownership(app, admin):
    import sqlite3
    uid = sqlite3.connect(app.config["DB_PATH"]).execute("SELECT id FROM users WHERE email='alice@lab.test'").fetchone()[0]
    admin.post("/admin/user", data={"user_id": uid, "email": "alice.new@lab.test", "initials": "AL", "role": "user"})
    c = Client(app)
    assert c.login("alice.new@lab.test").status_code == 302
    r = c.get("/screening/?grid=AL-1-1")
    assert "Read-Only" not in r.get_data(as_text=True)
    assert c.post("/screening/AL-1-1/meta", data={"ice_quality": "Good"}).status_code == 200


def test_initials_must_stay_unique(app, admin):
    import sqlite3
    uid = sqlite3.connect(app.config["DB_PATH"]).execute("SELECT id FROM users WHERE email='bob@lab.test'").fetchone()[0]
    admin.post("/admin/user", data={"user_id": uid, "email": "bob@lab.test", "initials": "AL", "role": "user"})
    row = sqlite3.connect(app.config["DB_PATH"]).execute("SELECT initials FROM users WHERE id=?", (uid,)).fetchone()
    assert row[0] == "BO"


def test_non_owner_is_read_only(bob):
    assert "🔒 Read-only: this grid belongs to" in bob.get("/screening/?grid=AL-1-1").get_data(as_text=True)
    assert bob.post("/screening/AL-1-1/meta", data={"ice_quality": "Good"}, headers={"X-Requested-With": "x"}).status_code == 403
    assert bob.post("/acquisition/AL-1-1/new").status_code == 302  # redirected with an error flash
    assert bob.get("/admin/").status_code == 302


def test_orphan_grid_only_admin_can_edit(alice, admin):
    assert "🔒 Read-only: this grid belongs to" in alice.get("/screening/?grid=XX-1-1").get_data(as_text=True)
    assert "🔒 Read-only: this grid belongs to" not in admin.get("/screening/?grid=XX-1-1").get_data(as_text=True)
