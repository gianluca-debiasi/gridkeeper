"""Database connection, schema creation and versioned migrations (PRAGMA user_version)."""
import json
import os
import re
import shutil
import sqlite3
from datetime import datetime, timezone

from flask import current_app, g

SCHEMA_VERSION = 17

# The schema used by the original Streamlit app ("version 1"). Fresh databases start here and are
# migrated forward, so there is exactly one code path to the current schema.
V1_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS grids
         (grid_id TEXT PRIMARY KEY, sample_name TEXT, ice_quality TEXT, atlas_path TEXT,
          notes TEXT, created_by TEXT, parameters TEXT, screening_images TEXT,
          status TEXT DEFAULT 'New', grid_box_id INTEGER, slot_number INTEGER,
          daq_parameters TEXT)""",
    "CREATE TABLE IF NOT EXISTS users (email TEXT PRIMARY KEY, initials TEXT, password TEXT, role TEXT)",
    "CREATE TABLE IF NOT EXISTS protein_presets (preset_name TEXT, created_by TEXT, config_json TEXT, PRIMARY KEY (preset_name, created_by))",
    "CREATE TABLE IF NOT EXISTS grid_presets (preset_name TEXT, created_by TEXT, config_json TEXT, PRIMARY KEY (preset_name, created_by))",
    "CREATE TABLE IF NOT EXISTS falcons (falcon_id TEXT PRIMARY KEY, created_by TEXT)",
    "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)",
]


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path):
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["DB_PATH"])
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _load(raw):
    if isinstance(raw, dict):
        return raw
    try:
        v = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def init_db(path, hash_password, default_admin=True):
    """Create or upgrade the database. default_admin=True puts a placeholder admin (admin@admin.de / admin) into an
    empty database; the app and the `gridkeeper` command never do (they set up a real admin instead)."""
    existed = os.path.exists(path) and os.path.getsize(path) > 0
    conn = connect(path)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < SCHEMA_VERSION:
        if existed:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            conn.close()
            shutil.copy2(path, f"{path}.pre-v{SCHEMA_VERSION}-{stamp}.bak")
            conn = connect(path)
        for stmt in V1_SCHEMA:
            conn.execute(stmt)
        conn.commit()
        if version < 2:
            _migrate_v2(conn)
        if version < 3:
            _migrate_v3(conn)
        if version < 4:
            _migrate_v4(conn)
        if version < 5:
            _migrate_v5(conn)
        if version < 6:
            _migrate_v6(conn)
        if version < 7:
            _migrate_v7(conn)
        if version < 8:
            _migrate_v8(conn)
        if version < 9:
            _migrate_v9(conn)
        if version < 10:
            _migrate_v10(conn)
        if version < 11:
            _migrate_v11(conn)
        if version < 12:
            _migrate_v12(conn)
        if version < 13:
            _migrate_v13(conn)
        if version < 14:
            _migrate_v14(conn)
        if version < 15:
            _migrate_v15(conn)
        if version < 16:
            _migrate_v16(conn)
        if version < 17:
            _migrate_v17(conn)
    if default_admin and conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        conn.execute("INSERT INTO users (email, initials, password, role) VALUES (?, ?, ?, ?)",
                     ("admin@admin.de", "ADM", hash_password("admin"), "admin"))
        conn.execute("INSERT OR IGNORE INTO lab_members (user_id, lab_id) SELECT id, (SELECT MIN(id) FROM labs) "
                     "FROM users WHERE email='admin@admin.de' AND EXISTS (SELECT 1 FROM labs)")
    conn.commit()
    conn.close()


def _migrate_v2(conn):
    """v1 -> v2: stable user ids, owner_id on grids, unified presets table, a real daq_sessions
    table with unique ids, soft delete (trash) columns and an audit log."""
    conn.commit()
    conn.isolation_level = None  # manual transaction control (DDL included)
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("BEGIN")
    try:
        x = conn.execute
        # users: integer id, case-insensitive unique email
        x("""CREATE TABLE users_v2 (id INTEGER PRIMARY KEY AUTOINCREMENT,
               email TEXT NOT NULL UNIQUE COLLATE NOCASE, initials TEXT NOT NULL,
               password TEXT, role TEXT NOT NULL DEFAULT 'user')""")
        x("""INSERT OR IGNORE INTO users_v2 (email, initials, password, role)
             SELECT lower(trim(email)), COALESCE(initials, ''), password, COALESCE(role, 'user')
             FROM users ORDER BY rowid""")
        x("DROP TABLE users")
        x("ALTER TABLE users_v2 RENAME TO users")

        # grids: ownership by id, timestamps, trash
        cols = {r[1] for r in x("PRAGMA table_info(grids)")}
        for col, typ in (("owner_id", "INTEGER REFERENCES users(id)"), ("created_at", "TEXT"),
                         ("deleted_at", "TEXT"), ("deleted_by", "TEXT")):
            if col not in cols:
                x(f"ALTER TABLE grids ADD COLUMN {col} {typ}")
        x("UPDATE grids SET owner_id = (SELECT id FROM users u WHERE u.email = lower(trim(grids.created_by)))")

        # presets: one table keyed by owner id (presets of unknown users are unusable and dropped)
        x("""CREATE TABLE presets (id INTEGER PRIMARY KEY AUTOINCREMENT,
               kind TEXT NOT NULL CHECK (kind IN ('protein', 'grid')),
               owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
               name TEXT NOT NULL, config_json TEXT NOT NULL DEFAULT '{}',
               UNIQUE (kind, owner_id, name))""")
        for kind in ("protein", "grid"):
            x(f"""INSERT OR IGNORE INTO presets (kind, owner_id, name, config_json)
                  SELECT '{kind}', u.id, p.preset_name, COALESCE(p.config_json, '{{}}')
                  FROM {kind}_presets p JOIN users u ON u.email = lower(trim(p.created_by))
                  ORDER BY p.rowid""")
            x(f"DROP TABLE {kind}_presets")

        # audit log
        x("""CREATE TABLE audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
               user_email TEXT, grid_id TEXT, action TEXT NOT NULL, details TEXT)""")
        x("CREATE INDEX audit_grid ON audit_log (grid_id, id)")

        # daq sessions: unique integer ids enforced by the database
        x("""CREATE TABLE daq_sessions (session_id INTEGER PRIMARY KEY,
               grid_id TEXT NOT NULL REFERENCES grids(grid_id) ON DELETE CASCADE,
               params_json TEXT NOT NULL DEFAULT '{}', created_at TEXT, created_by TEXT)""")
        x("CREATE INDEX daq_sessions_grid ON daq_sessions (grid_id)")
        ts = now()
        used, pending = set(), []
        for gid, raw in x("SELECT grid_id, daq_parameters FROM grids ORDER BY rowid").fetchall():
            data = _load(raw)
            if "session_id" in data and not any(str(k).isdigit() for k in data):  # legacy flat record
                sid = str(data.get("session_id") or "").strip()
                params = {k: v for k, v in data.items() if k != "session_id"}
                has_data = any(str(v).strip() for v in params.values())
                entries = [(sid, params)] if (sid or has_data) else []
            else:
                entries = [(str(k), _load(v)) for k, v in data.items()]
            for sid, params in entries:
                if re.fullmatch(r"[0-9]{1,9}", sid) and int(sid) not in used:  # not isdigit(): "²" is a digit
                    x("INSERT INTO daq_sessions VALUES (?, ?, ?, ?, NULL)", (int(sid), gid, json.dumps(params), ts))
                    used.add(int(sid))
                else:
                    pending.append((gid, sid, params))
        for gid, old, params in pending:  # duplicates / non-numeric ids get fresh numbers
            new = max(used | {1000}) + 1
            used.add(new)
            x("INSERT INTO daq_sessions VALUES (?, ?, ?, ?, NULL)", (new, gid, json.dumps(params), ts))
            x("INSERT INTO audit_log (ts, user_email, grid_id, action, details) VALUES (?, 'system', ?, 'session renumbered', ?)",
              (ts, gid, f"Session '{old}' was a duplicate or invalid ID; renumbered to {new} during upgrade."))
        x("UPDATE grids SET daq_parameters = NULL")
        x("PRAGMA user_version = 2")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.isolation_level = ""


def _migrate_v3(conn):
    """v2 -> v3: presets gain a 'recipe' kind and lab sharing; grid types become structured
    (film / hole / metal / mesh) with a recomposed readable label."""
    from . import gridtypes

    conn.commit()
    conn.isolation_level = None
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("BEGIN")
    try:
        x = conn.execute
        x("""CREATE TABLE presets_v3 (id INTEGER PRIMARY KEY AUTOINCREMENT,
               kind TEXT NOT NULL CHECK (kind IN ('protein', 'grid', 'recipe')),
               owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
               name TEXT NOT NULL, config_json TEXT NOT NULL DEFAULT '{}',
               shared INTEGER NOT NULL DEFAULT 0, created_at TEXT,
               UNIQUE (kind, owner_id, name))""")
        x("INSERT INTO presets_v3 (id, kind, owner_id, name, config_json) "
          "SELECT id, kind, owner_id, name, config_json FROM presets ORDER BY id")
        x("DROP TABLE presets")
        x("ALTER TABLE presets_v3 RENAME TO presets")

        row = x("SELECT value FROM settings WHERE key='grid_catalog'").fetchone()
        cat = gridtypes.load_catalog(row[0] if row else None)
        for table, key, col in (("grids", "grid_id", "parameters"), ("presets", "id", "config_json")):
            for pk, raw in x(f"SELECT {key}, {col} FROM {table}").fetchall():
                p = _load(raw)
                if not p or (table == "presets" and "grid_mesh" not in p):
                    continue
                g_type = gridtypes.from_params(p, cat)
                p["grid"], p["grid_mesh"] = g_type, gridtypes.compose(g_type)
                x(f"UPDATE {table} SET {col}=? WHERE {key}=?", (json.dumps(p), pk))
        x("PRAGMA user_version = 3")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.isolation_level = ""


# Kept in the database itself so every code path (forms, autosave, bulk edits, imports) is covered.
DATE_TRIGGERS = [
    # Any audited change to a grid is its "last modified" time.
    """CREATE TRIGGER IF NOT EXISTS grid_touched AFTER INSERT ON audit_log
         WHEN NEW.grid_id IS NOT NULL
         BEGIN UPDATE grids SET updated_at = NEW.ts WHERE grid_id = NEW.grid_id; END""",
    # New grids start with modified = created.
    """CREATE TRIGGER IF NOT EXISTS grid_created AFTER INSERT ON grids
         BEGIN UPDATE grids SET
           updated_at = COALESCE(NEW.updated_at, NEW.created_at, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
           discarded_at = CASE WHEN NEW.status = 'Discarded'
                               THEN COALESCE(NEW.discarded_at, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')) END
         WHERE grid_id = NEW.grid_id; END""",
    # Discarded date: set when the status becomes Discarded, cleared if it is changed back.
    """CREATE TRIGGER IF NOT EXISTS grid_discarded AFTER UPDATE OF status ON grids
         WHEN NEW.status IS NOT OLD.status
         BEGIN UPDATE grids SET discarded_at = CASE WHEN NEW.status = 'Discarded'
                                                    THEN strftime('%Y-%m-%dT%H:%M:%SZ', 'now') END
         WHERE grid_id = NEW.grid_id; END""",
]


def _migrate_v4(conn):
    """v3 -> v4: last-modified and discarded dates on grids, maintained by triggers.
    Existing grids get them from the audit log where it has the information (else left empty)."""
    conn.commit()
    conn.isolation_level = None
    conn.execute("BEGIN")
    try:
        x = conn.execute
        cols = {r[1] for r in x("PRAGMA table_info(grids)")}
        for col in ("updated_at", "discarded_at"):
            if col not in cols:
                x(f"ALTER TABLE grids ADD COLUMN {col} TEXT")
        x("""UPDATE grids SET updated_at = COALESCE(
               (SELECT MAX(ts) FROM audit_log a WHERE a.grid_id = grids.grid_id), created_at)""")
        x("""UPDATE grids SET discarded_at = (SELECT MAX(ts) FROM audit_log a WHERE a.grid_id = grids.grid_id
                                              AND a.details LIKE '%→ Discarded%')
             WHERE status = 'Discarded'""")
        for stmt in DATE_TRIGGERS:
            x(stmt)
        x("PRAGMA user_version = 4")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.isolation_level = ""


def _migrate_v5(conn):
    """v4 -> v5: the day a grid was plunge-frozen (editable; distinct from when the record was created).
    Existing grids start with their record's creation date where known."""
    conn.commit()
    conn.isolation_level = None
    conn.execute("BEGIN")
    try:
        x = conn.execute
        if "frozen_on" not in {r[1] for r in x("PRAGMA table_info(grids)")}:
            x("ALTER TABLE grids ADD COLUMN frozen_on TEXT")
        # created_at is UTC; the day a person means is the local one (a grid made at 00:30 CET is that day,
        # not the previous one). The server's local time zone is the lab's.
        x("UPDATE grids SET frozen_on = COALESCE(date(created_at, 'localtime'), substr(created_at, 1, 10)) "
          "WHERE frozen_on IS NULL AND created_at IS NOT NULL")
        x("PRAGMA user_version = 5")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.isolation_level = ""


def _migrate_v6(conn):
    """v5 -> v6: the ice grade "Crystalline/Devitrified" becomes "Usable" (not great, not terrible).
    Each converted grid gets a history entry."""
    conn.commit()
    conn.isolation_level = None
    conn.execute("BEGIN")
    try:
        x = conn.execute
        ids = [r[0] for r in x("SELECT grid_id FROM grids WHERE ice_quality = 'Crystalline/Devitrified'")]
        ts = now()
        for gid in ids:
            x("INSERT INTO audit_log (ts, user_email, grid_id, action, details) VALUES (?, 'system', ?, ?, ?)",
              (ts, gid, "ice grade renamed", "Ice quality: Crystalline/Devitrified → Usable (upgrade)"))
        x("UPDATE grids SET ice_quality = 'Usable' WHERE ice_quality = 'Crystalline/Devitrified'")
        x("PRAGMA user_version = 6")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.isolation_level = ""


V7_OUTCOMES = {"Not processed yet": "Not Processed Yet", "Usable map": "Usable Map",
               "Map deposited / published": "Map Deposited / Published", "Low resolution only": "Low Resolution Only",
               "Not usable": "Not Usable"}


def _migrate_v7(conn):
    """v6 -> v7: dataset processing outcomes are written in Title Case ("Usable map" -> "Usable Map")."""
    conn.commit()
    conn.isolation_level = None
    conn.execute("BEGIN")
    try:
        x = conn.execute
        for old, new in V7_OUTCOMES.items():
            x("UPDATE daq_sessions SET params_json = json_set(params_json, '$.outcome', ?) "
              "WHERE json_valid(params_json) AND json_extract(params_json, '$.outcome') = ?", (new, old))
        x("PRAGMA user_version = 7")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.isolation_level = ""



THEMES = ("light", "dark")  # NULL in users.theme means "follow the system theme"


def _migrate_v8(conn):
    """v7 -> v8: each user can pick a light or dark theme (NULL = follow the system)."""
    conn.commit()
    conn.isolation_level = None
    conn.execute("BEGIN")
    try:
        x = conn.execute
        if "theme" not in {r[1] for r in x("PRAGMA table_info(users)")}:
            x("ALTER TABLE users ADD COLUMN theme TEXT")
        x("PRAGMA user_version = 8")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.isolation_level = ""


def _migrate_v9(conn):
    """v8 -> v9: grid-box pucks. A grid box (falcon/owner + box number, e.g. TK-3) is stored either loosely in its
    falcon tube (no row here, as before) or in one of a puck's 12 positions. Grid IDs don't change.
    The keys make double booking impossible: one box per puck position, one position per box."""
    conn.commit()
    conn.isolation_level = None
    conn.execute("BEGIN")
    try:
        x = conn.execute
        x("""CREATE TABLE IF NOT EXISTS pucks (
               puck_id TEXT PRIMARY KEY CHECK (puck_id GLOB '[A-Z][A-Z][0-9][0-9][0-9]'),
               created_by TEXT, created_at TEXT)""")
        x("""CREATE TABLE IF NOT EXISTS puck_slots (
               puck_id TEXT NOT NULL REFERENCES pucks(puck_id) ON UPDATE CASCADE ON DELETE RESTRICT,
               position INTEGER NOT NULL CHECK (position BETWEEN 1 AND 12),
               falcon_id TEXT NOT NULL, box INTEGER NOT NULL CHECK (box >= 1),
               placed_at TEXT, placed_by TEXT,
               PRIMARY KEY (puck_id, position), UNIQUE (falcon_id, box))""")
        x("PRAGMA user_version = 9")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.isolation_level = ""


def _migrate_v10(conn):
    """v9 -> v10: racks. A rack (any short name, e.g. "Rack A") has a colour and a number of levels; a puck sits at
    one level of a rack (level 1 = top) or in no rack. Pucks get their own colour (a new puck takes its rack's
    colour); existing pucks keep the colour they were drawn with (NULL = the colour picked from the ID).
    The unique index makes double booking a level impossible."""
    conn.commit()
    conn.isolation_level = None
    conn.execute("BEGIN")
    try:
        x = conn.execute
        x("""CREATE TABLE IF NOT EXISTS racks (
               rack_id TEXT PRIMARY KEY CHECK (length(rack_id) BETWEEN 1 AND 24),
               color TEXT NOT NULL,
               levels INTEGER NOT NULL CHECK (levels BETWEEN 1 AND 40),
               created_by TEXT, created_at TEXT)""")
        cols = {r[1] for r in x("PRAGMA table_info(pucks)")}
        if "color" not in cols:
            x("ALTER TABLE pucks ADD COLUMN color TEXT")
        if "rack_id" not in cols:
            x("ALTER TABLE pucks ADD COLUMN rack_id TEXT REFERENCES racks(rack_id) ON UPDATE CASCADE ON DELETE SET NULL")
        if "rack_level" not in cols:
            x("ALTER TABLE pucks ADD COLUMN rack_level INTEGER CHECK (rack_level >= 1)")
        x("CREATE UNIQUE INDEX IF NOT EXISTS pucks_rack_level ON pucks(rack_id, rack_level) WHERE rack_id IS NOT NULL")
        x("PRAGMA user_version = 10")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.isolation_level = ""


def _migrate_v17(conn):
    """v16 -> v17: plans: grids someone means to freeze (one plan = one sheet at the vitrification machine). A plan is
    its owner's own and takes no grid IDs: its rows become grids when they are created from it. rev counts the saves;
    saved_by / seq say which open page made the last one, and which of that page's saves it was (views/planner.py)."""
    conn.commit()
    conn.isolation_level = None
    conn.execute("BEGIN")
    try:
        x = conn.execute
        x("""CREATE TABLE IF NOT EXISTS plans (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
               data_json TEXT NOT NULL,
               rev INTEGER NOT NULL DEFAULT 0, saved_by TEXT NOT NULL DEFAULT '', seq INTEGER NOT NULL DEFAULT 0,
               created_at TEXT, updated_at TEXT)""")
        x("CREATE INDEX IF NOT EXISTS plans_owner ON plans (owner_id)")
        x("PRAGMA user_version = 17")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.isolation_level = ""


def _migrate_v16(conn):
    """v15 -> v16: box_layouts: the corner of slots 1-4 ('TR,BR,BL,TL') in one person's grid boxes, when they chose an
    order of their own. Kept by the boxes' name (their initials), not by account: boxes that outlive an account or a
    change of initials are still drawn the way they were filled. No row = the site's layout."""
    conn.commit()
    conn.isolation_level = None
    conn.execute("BEGIN")
    try:
        x = conn.execute
        x("CREATE TABLE IF NOT EXISTS box_layouts (falcon_id TEXT PRIMARY KEY, slots TEXT NOT NULL)")
        x("PRAGMA user_version = 16")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.isolation_level = ""


def _migrate_v15(conn):
    """v14 -> v15: puck_slots.kept_empty = 1 keeps a box in its puck position after its last grid left it (someone
    chose to keep the empty box there). Until then such a box is pointed out, to be binned or kept."""
    conn.commit()
    conn.isolation_level = None
    conn.execute("BEGIN")
    try:
        x = conn.execute
        if "kept_empty" not in {r[1] for r in x("PRAGMA table_info(puck_slots)")}:
            x("ALTER TABLE puck_slots ADD COLUMN kept_empty INTEGER NOT NULL DEFAULT 0")
        x("PRAGMA user_version = 15")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.isolation_level = ""


def _migrate_v14(conn):
    """v13 -> v14: labs.may_register = 1 lets the lab's group admins register new (non-admin) accounts in the lab.
    Off by default: a facility admin switches it on per lab."""
    conn.commit()
    conn.isolation_level = None
    conn.execute("BEGIN")
    try:
        x = conn.execute
        if "may_register" not in {r[1] for r in x("PRAGMA table_info(labs)")}:
            x("ALTER TABLE labs ADD COLUMN may_register INTEGER NOT NULL DEFAULT 0")
        x("PRAGMA user_version = 14")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.isolation_level = ""


def _migrate_v13(conn):
    """v12 -> v13: puck systems. racks.puck_type says which kind of puck a rack holds ('subangstrom', 'mitegen' or
    'jena', see core.PUCK_TYPES); every kind holds 12 grid boxes, only the layout and numbering differ. Existing racks
    keep the SubAngstrom pucks they were drawn with."""
    conn.commit()
    conn.isolation_level = None
    conn.execute("BEGIN")
    try:
        x = conn.execute
        if "puck_type" not in {r[1] for r in x("PRAGMA table_info(racks)")}:
            x("ALTER TABLE racks ADD COLUMN puck_type TEXT NOT NULL DEFAULT 'subangstrom'")
        x("PRAGMA user_version = 13")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.isolation_level = ""


def _migrate_v12(conn):
    """v11 -> v12: per-person settings.
    - users.motion: 'reduce' turns the app's animations off (NULL = follow the computer's setting).
    - users.name: the person's full name (optional), shown when their initials are clicked."""
    conn.commit()
    conn.isolation_level = None
    conn.execute("BEGIN")
    try:
        x = conn.execute
        cols = {r[1] for r in x("PRAGMA table_info(users)")}
        if "motion" not in cols:
            x("ALTER TABLE users ADD COLUMN motion TEXT")
        if "name" not in cols:
            x("ALTER TABLE users ADD COLUMN name TEXT")
        x("PRAGMA user_version = 12")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.isolation_level = ""


def _migrate_v11(conn):
    """v10 -> v11: labs, for a core facility shared by several groups.
    - labs: a group using the facility. hidden=1: other labs don't even see its grid IDs.
    - lab_members: who is in which lab (a person can be in several), as 'member' or 'group_admin'.
    - grids.lab_id: the lab a grid belongs to (set when it's made; stays with the lab).
    - grids.uid: a permanent unique ID per grid, which never changes and can't clash (set by a trigger).
    - pucks.lab_id / pucks.user_id: NULL lab = a general puck anyone may use; a lab's puck is shared by its members,
      or assigned to one of them (user_id).
    Everything that exists goes into one default lab, so a single-lab installation works exactly as before."""
    conn.commit()
    conn.isolation_level = None
    conn.execute("BEGIN")
    try:
        x = conn.execute
        x("""CREATE TABLE IF NOT EXISTS labs (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               name TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(name) BETWEEN 1 AND 60),
               code TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(code) BETWEEN 1 AND 8),
               color TEXT NOT NULL DEFAULT '#4b82b8',
               hidden INTEGER NOT NULL DEFAULT 0,
               created_at TEXT)""")
        x("""CREATE TABLE IF NOT EXISTS lab_members (
               user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
               lab_id INTEGER NOT NULL REFERENCES labs(id) ON DELETE CASCADE,
               role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('member', 'group_admin')),
               PRIMARY KEY (user_id, lab_id))""")
        x("CREATE INDEX IF NOT EXISTS lab_members_lab ON lab_members (lab_id)")
        gcols = {r[1] for r in x("PRAGMA table_info(grids)")}
        if "lab_id" not in gcols:
            x("ALTER TABLE grids ADD COLUMN lab_id INTEGER REFERENCES labs(id)")
        if "uid" not in gcols:
            x("ALTER TABLE grids ADD COLUMN uid TEXT")
        pcols = {r[1] for r in x("PRAGMA table_info(pucks)")}
        if "lab_id" not in pcols:
            x("ALTER TABLE pucks ADD COLUMN lab_id INTEGER REFERENCES labs(id)")
        if "user_id" not in pcols:
            x("ALTER TABLE pucks ADD COLUMN user_id INTEGER REFERENCES users(id) ON DELETE SET NULL")
        if not x("SELECT 1 FROM labs").fetchone():
            x("INSERT INTO labs (name, code, created_at) VALUES ('Main', 'MAIN', ?)", (now(),))  # shown as 'Main Lab'; renamed to the PI's surname
        lab = x("SELECT MIN(id) FROM labs").fetchone()[0]
        x("INSERT OR IGNORE INTO lab_members (user_id, lab_id) SELECT id, ? FROM users", (lab,))
        x("UPDATE grids SET lab_id = ? WHERE lab_id IS NULL", (lab,))
        for (rowid,) in x("SELECT rowid FROM grids WHERE uid IS NULL").fetchall():
            while True:
                uid = os.urandom(5).hex().upper()
                if not x("SELECT 1 FROM grids WHERE uid=?", (uid,)).fetchone():
                    break
            x("UPDATE grids SET uid=? WHERE rowid=?", (uid, rowid))
        x("CREATE UNIQUE INDEX IF NOT EXISTS grids_uid ON grids (uid)")
        x("CREATE INDEX IF NOT EXISTS grids_lab ON grids (lab_id)")
        # every new grid gets its unique ID, and (unless the app chose one) its owner's first lab
        x("""CREATE TRIGGER IF NOT EXISTS grids_new_uid AFTER INSERT ON grids WHEN NEW.uid IS NULL BEGIN
               UPDATE grids SET uid = upper(hex(randomblob(5))) WHERE rowid = NEW.rowid; END""")
        x("""CREATE TRIGGER IF NOT EXISTS grids_new_lab AFTER INSERT ON grids WHEN NEW.lab_id IS NULL BEGIN
               UPDATE grids SET lab_id = (SELECT lab_id FROM lab_members WHERE user_id = NEW.owner_id
                                          ORDER BY lab_id LIMIT 1) WHERE rowid = NEW.rowid; END""")
        x("PRAGMA user_version = 11")
        x("COMMIT")
    except Exception:
        x("ROLLBACK")
        raise
    finally:
        conn.isolation_level = ""
