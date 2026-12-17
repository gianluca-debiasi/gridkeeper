"""Where the data lives and how the server is set up.

Everything a running installation owns (database, uploaded images, secret key, backups, config.toml) lives in one
*data folder*, kept apart from the program so the program can be upgraded or reinstalled without touching it.

The data folder is, in order of preference:
  1. the --data-dir option of the `gridkeeper` command,
  2. the GRIDKEEPER_HOME environment variable,
  3. the folder of CRYO_DB, if only that is set (older installations configured that way),
  4. a per-user default: ~/.local/share/gridkeeper (Linux), ~/Library/Application Support/gridkeeper (macOS),
     %APPDATA%\\gridkeeper (Windows).

Settings come from <data folder>/config.toml; environment variables override it (handy for Docker and systemd).
"""
import os
import sys
import tomllib

APP_NAME = "gridkeeper"
DB_NAME = "gridkeeper.db"
LEGACY_DB_NAME = "local_cryo_inventory.db"  # the name used before the app became a package
CONFIG_NAME = "config.toml"

# setting -> (environment variable, default, type)
SERVER_SETTINGS = {
    "host": ("GRIDKEEPER_HOST", "127.0.0.1", str),
    "port": ("GRIDKEEPER_PORT", 8080, int),
    "threads": ("GRIDKEEPER_THREADS", 8, int),
    "idle_minutes": ("CRYO_IDLE_MINUTES", 120, int),
    "behind_proxy": ("CRYO_BEHIND_PROXY", False, bool),
    "secure_cookies": ("CRYO_SECURE_COOKIES", False, bool),
}

CONFIG_TEMPLATE = """\
# GridKeeper settings. Environment variables of the same meaning override these (see README).
# Restart the server after changing this file. The site's name, colour and logo are set in the web app
# (Admin -> Site Appearance), not here.

[server]
host = "127.0.0.1"        # "0.0.0.0" makes it reachable from other computers on the network
port = 8080
threads = 8
idle_minutes = 120        # log out after this much inactivity
behind_proxy = false      # true when nginx/Caddy sits in front (trusts X-Forwarded-* headers)
secure_cookies = false    # true when served over HTTPS
"""


def default_data_dir():
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support", APP_NAME)
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA") or home, APP_NAME)
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share"), APP_NAME)


def data_dir(explicit=None):
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    if os.environ.get("GRIDKEEPER_HOME"):
        return os.path.abspath(os.path.expanduser(os.environ["GRIDKEEPER_HOME"]))
    if os.environ.get("CRYO_DB"):
        return os.path.dirname(os.path.abspath(os.environ["CRYO_DB"]))
    return default_data_dir()


def db_path(home):
    if os.environ.get("CRYO_DB"):
        return os.path.abspath(os.environ["CRYO_DB"])
    legacy = os.path.join(home, LEGACY_DB_NAME)
    return legacy if os.path.isfile(legacy) else os.path.join(home, DB_NAME)


def image_dir(home):
    return os.path.abspath(os.environ.get("CRYO_IMAGES") or os.path.join(home, "uploaded_images"))


def _as_bool(v):
    return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")


def load(home):
    """Server settings: built-in defaults < config.toml < environment."""
    file_vals = {}
    path = os.path.join(home, CONFIG_NAME)
    if os.path.isfile(path):
        with open(path, "rb") as f:
            file_vals = tomllib.load(f).get("server", {})
    out = {}
    for key, (env, default, typ) in SERVER_SETTINGS.items():
        v = os.environ.get(env, file_vals.get(key, default))
        out[key] = _as_bool(v) if typ is bool else typ(v)
    return out


def write_default_config(home):
    path = os.path.join(home, CONFIG_NAME)
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(CONFIG_TEMPLATE)
    return path
