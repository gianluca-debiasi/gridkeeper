"""Upgrading a database from the Streamlit (v1) format."""
import glob
import os
import sqlite3


def q(app, sql, args=()):
    c = sqlite3.connect(app.config["DB_PATH"])
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def test_schema_version_and_backup(app):
    from gridkeeper import db as dbm
    assert q(app, "PRAGMA user_version")[0][0] == dbm.SCHEMA_VERSION == 17
    assert glob.glob(app.config["DB_PATH"] + ".pre-v17-*.bak"), "a backup is written before migrating"


def test_grid_types_become_structured(app):
    import json
    p = json.loads(q(app, "SELECT parameters FROM grids WHERE grid_id='AL-1-1'")[0][0])
    assert p["grid"] == {"film": "Quantifoil", "hole": "R 2/1", "metal": "Cu", "mesh": "200", "custom": ""}
    assert p["grid_mesh"] == "Quantifoil R 2/1 Cu 200"
    cols = {r[1] for r in q(app, "PRAGMA table_info(presets)")}
    assert {"shared", "kind"} <= cols


def test_v2_database_upgrades(tmp_path, monkeypatch):
    """A database already at v2 (an earlier web version) gets only the later steps."""
    import json
    from conftest import build_v1_db
    from gridkeeper import db as dbm
    from gridkeeper.core import hash_password
    path = tmp_path / "v2.db"
    build_v1_db(path)
    c = dbm.connect(str(path))
    dbm._migrate_v2(c)
    c.execute("INSERT INTO presets (kind, owner_id, name, config_json) VALUES ('grid', 1, 'G', ?)",
              (json.dumps({"grid_mesh": "UltrAuFoil R 1.2/1.3", "blot_time": 4}),))
    c.commit()
    c.close()
    dbm.init_db(str(path), hash_password)
    c = sqlite3.connect(path)
    assert c.execute("PRAGMA user_version").fetchone()[0] == dbm.SCHEMA_VERSION
    cfg = json.loads(c.execute("SELECT config_json FROM presets WHERE name='G'").fetchone()[0])
    assert cfg["grid_mesh"] == "UltrAuFoil R 1.2/1.3 Au" and cfg["grid"]["metal"] == "Au"
    assert c.execute("SELECT COUNT(*) FROM daq_sessions").fetchone()[0] == 4  # untouched


def test_v3_dates_backfilled_from_audit_log(tmp_path):
    from conftest import build_v1_db
    from gridkeeper import db as dbm
    from gridkeeper.core import hash_password
    path = str(tmp_path / "v3.db")
    build_v1_db(path)
    c = dbm.connect(path)
    dbm._migrate_v2(c)
    dbm._migrate_v3(c)
    c.execute("UPDATE grids SET status='Discarded' WHERE grid_id='AL-1-2'")
    c.execute("DELETE FROM audit_log WHERE grid_id IN ('AL-1-1', 'AL-1-2')")  # v2 renumbering notes
    c.executemany("INSERT INTO audit_log (ts, user_email, grid_id, action, details) VALUES (?, 'x', ?, 'edited', ?)",
                  [("2026-01-02T10:00:00Z", "AL-1-2", "Status: New → Discarded"),
                   ("2026-01-05T09:00:00Z", "AL-1-2", "Sample: a → b")])
    c.commit()
    c.close()
    dbm.init_db(path, hash_password)
    c = sqlite3.connect(path)
    row = c.execute("SELECT updated_at, discarded_at FROM grids WHERE grid_id='AL-1-2'").fetchone()
    assert row == ("2026-01-05T09:00:00Z", "2026-01-02T10:00:00Z")
    assert c.execute("SELECT updated_at, discarded_at FROM grids WHERE grid_id='AL-1-1'").fetchone() == (None, None)


def test_users_get_ids_and_grids_owner_ids(app):
    ids = dict(q(app, "SELECT email, id FROM users"))
    assert set(ids) == {"admin@lab.test", "alice@lab.test", "bob@lab.test"}
    owners = dict(q(app, "SELECT grid_id, owner_id FROM grids"))
    assert owners["AL-1-1"] == ids["alice@lab.test"]
    assert owners["BO-1-1"] == ids["bob@lab.test"]
    assert owners["XX-1-1"] is None  # creator no longer exists -> admin-only


def test_sessions_moved_to_table_with_unique_ids(app):
    rows = q(app, "SELECT session_id, grid_id FROM daq_sessions ORDER BY session_id")
    ids = [r[0] for r in rows]
    assert len(ids) == len(set(ids)) == 4
    assert (1001, "AL-1-1") in rows and (1002, "AL-1-2") in rows and (1005, "AL-1-3") in rows
    renumbered = [r for r in rows if r[0] not in (1001, 1002, 1005)]
    assert renumbered and renumbered[0][1] == "AL-1-2"  # the duplicate 1001 got a fresh number
    assert q(app, "SELECT COUNT(*) FROM audit_log WHERE action='session renumbered'")[0][0] == 1
    assert q(app, "SELECT COUNT(*) FROM grids WHERE daq_parameters IS NOT NULL")[0][0] == 0


def test_presets_of_unknown_users_dropped(app):
    assert q(app, "SELECT name FROM presets") == [("Std",)]


def test_migration_is_idempotent(app):
    from gridkeeper.app import create_app
    create_app()  # second start must not migrate again or fail
    assert q(app, "SELECT COUNT(*) FROM daq_sessions")[0][0] == 4


def test_plaintext_password_upgraded_on_login(client, app):
    assert client.login("bob@lab.test").status_code == 302
    pw = q(app, "SELECT password FROM users WHERE email='bob@lab.test'")[0][0]
    assert pw.startswith(("scrypt:", "pbkdf2:"))


def test_fresh_database(tmp_path, monkeypatch):
    monkeypatch.setenv("CRYO_DB", str(tmp_path / "new.db"))
    monkeypatch.setenv("CRYO_IMAGES", str(tmp_path / "img"))
    from gridkeeper.app import create_app
    a = create_app()
    assert q(a, "SELECT email, role FROM users") == []  # no guessable placeholder admin
    assert not os.listdir(tmp_path / "img")


def test_v6_crystalline_becomes_usable(tmp_path):
    from conftest import build_v1_db
    from gridkeeper import db as dbm
    from gridkeeper.core import hash_password
    path = str(tmp_path / "v5.db")
    build_v1_db(path)
    c = dbm.connect(path)
    for step in (dbm._migrate_v2, dbm._migrate_v3, dbm._migrate_v4, dbm._migrate_v5):
        step(c)
    c.execute("UPDATE grids SET ice_quality='Crystalline/Devitrified' WHERE grid_id='AL-1-2'")
    c.commit()
    c.close()
    dbm.init_db(path, hash_password)
    c = sqlite3.connect(path)
    assert c.execute("SELECT ice_quality FROM grids WHERE grid_id='AL-1-2'").fetchone()[0] == "Usable"
    assert c.execute("SELECT COUNT(*) FROM grids WHERE ice_quality='Crystalline/Devitrified'").fetchone()[0] == 0
    assert c.execute("SELECT details FROM audit_log WHERE grid_id='AL-1-2' AND action='ice grade renamed'").fetchone()[0] \
        == "Ice quality: Crystalline/Devitrified → Usable (upgrade)"


def test_v7_outcomes_title_case(tmp_path):
    from conftest import build_v1_db
    from gridkeeper import db as dbm
    from gridkeeper.core import hash_password
    path = str(tmp_path / "v6.db")
    build_v1_db(path)
    c = dbm.connect(path)
    for step in (dbm._migrate_v2, dbm._migrate_v3, dbm._migrate_v4, dbm._migrate_v5, dbm._migrate_v6):
        step(c)
    c.execute("UPDATE daq_sessions SET params_json = json_set(params_json, '$.outcome', 'Usable map') "
              "WHERE session_id = (SELECT MIN(session_id) FROM daq_sessions)")
    c.commit()
    c.close()
    dbm.init_db(path, hash_password)
    c = sqlite3.connect(path)
    outs = [r[0] for r in c.execute("SELECT json_extract(params_json, '$.outcome') FROM daq_sessions")]
    assert "Usable Map" in outs and "Usable map" not in outs
