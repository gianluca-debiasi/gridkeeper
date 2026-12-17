"""Test fixtures: every test gets a fresh database built in the *old* (Streamlit, v1) format,
so the migration runs each time, and a test client that sends the CSRF token automatically."""
import io
import json
import os
import sqlite3
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from gridkeeper.db import V1_SCHEMA  # noqa: E402

PASSWORD = "correct-horse-1"


def build_v1_db(path):
    c = sqlite3.connect(path)
    for s in V1_SCHEMA:
        c.execute(s)
    users = [("admin@lab.test", "ADM", PASSWORD, "admin"), ("alice@lab.test", "AL", PASSWORD, "user"),
             ("bob@lab.test", "BO", PASSWORD, "user")]
    c.executemany("INSERT INTO users VALUES (?,?,?,?)", users)  # plaintext, like the old app
    params = {"buffer_conditions": "25 mM HEPES", "concentration": 0.33, "dilution_factor": 1.0,
              "detergent": "0.5% b-OG", "humidity": 95.0, "grid_mesh": "Quantifoil R 2/1 Cu 200",
              "blot_time": 4.0, "blot_force": 4.0, "freezing_notes": "8uM protein"}
    sess = {"pixel_size": 0.95, "magnification": 150000, "dose": 55.0, "notes": "good run"}
    grids = [
        ("AL-1-1", "Protein A", "alice@lab.test", {"1001": sess}, 1, 1, "Collected"),
        ("AL-1-2", "Protein A", "alice@lab.test", {"1001": sess, "1002": sess}, 1, 2, "Collected"),  # dup 1001
        ("AL-1-3", "Protein B", "alice@lab.test", {"session_id": "1005", "pixel_size": "0.8"}, 1, 3, "New"),  # legacy
        ("BO-1-1", "Protein C", "bob@lab.test", None, 1, 1, "New"),
        ("XX-1-1", "Orphan", "gone@lab.test", None, 1, 1, "New"),
    ]
    for gid, sample, owner, daq, box, slot, status in grids:
        c.execute("INSERT INTO grids (grid_id, sample_name, ice_quality, created_by, parameters, screening_images, "
                  "status, grid_box_id, slot_number, daq_parameters) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (gid, sample, "Not Screened Yet", owner, json.dumps(params), json.dumps({"squares": []}),
                   status, box, slot, json.dumps(daq) if daq else None))
    c.execute("INSERT INTO protein_presets VALUES ('Std', 'alice@lab.test', ?)", (json.dumps({"sample_name": "A"}),))
    c.execute("INSERT INTO protein_presets VALUES ('junk', 'gone@lab.test', '{}')")
    c.execute("INSERT INTO settings VALUES ('next_dataset_id', '1061')")
    c.commit()
    c.close()


class Client:
    """Wraps Flask's test client: logs in and adds the CSRF header to every POST."""

    def __init__(self, app):
        self.app, self.c = app, app.test_client()

    def token(self):
        with self.c.session_transaction() as s:
            s.setdefault("_csrf", "test-token")
            return s["_csrf"]

    def get(self, *a, **kw):
        return self.c.get(*a, **kw)

    def post(self, url, data=None, **kw):
        headers = kw.pop("headers", {})
        headers.setdefault("X-CSRF-Token", self.token())
        files = any(isinstance(v, tuple) or isinstance(v, list) and v and isinstance(v[0], tuple)
                    for v in (data or {}).values())
        if files:
            kw.setdefault("content_type", "multipart/form-data")
        return self.c.post(url, data=data, headers=headers, **kw)

    def login(self, email, password=PASSWORD):
        self.token()
        return self.post("/login", data={"email": email, "password": password})


@pytest.fixture()
def app(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    build_v1_db(db)
    monkeypatch.setenv("CRYO_DB", str(db))
    monkeypatch.setenv("CRYO_IMAGES", str(tmp_path / "img"))
    monkeypatch.setenv("CRYO_SECRET_KEY", "test")
    from gridkeeper.app import create_app
    a = create_app()
    a.config["TESTING"] = True
    return a


@pytest.fixture()
def client(app):
    return Client(app)


@pytest.fixture()
def admin(app):
    c = Client(app)
    assert c.login("admin@lab.test").status_code == 302
    return c


@pytest.fixture()
def alice(app):
    c = Client(app)
    assert c.login("alice@lab.test").status_code == 302
    return c


@pytest.fixture()
def bob(app):
    c = Client(app)
    assert c.login("bob@lab.test").status_code == 302
    return c


def png(w=1200, h=900):
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (w, h), (200, 40, 40)).save(b, "PNG")
    b.seek(0)
    return b


def tiff16():
    import numpy as np
    from PIL import Image
    b = io.BytesIO()
    Image.fromarray((np.arange(256 * 256).reshape(256, 256) % 4096).astype(np.uint16)).save(b, "TIFF")
    b.seek(0)
    return b


def mrc():
    import mrcfile
    import numpy as np
    import tempfile
    p = os.path.join(tempfile.mkdtemp(), "x.mrc")
    with mrcfile.new(p) as m:
        m.set_data(np.random.default_rng(0).normal(size=(128, 128)).astype(np.float32))
    with open(p, "rb") as f:
        return io.BytesIO(f.read())
