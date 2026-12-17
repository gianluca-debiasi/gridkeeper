#!/usr/bin/env bash
# GridKeeper installer for macOS and Linux.
#
#   ./install.sh                  from a clone or a downloaded copy: installs that copy for you (no sudo)
#   sudo ./install.sh --service   Linux server: system user, systemd service and nightly backups
#
# Without a local copy, it downloads the program from GitHub:
#   curl -fsSL https://raw.githubusercontent.com/gianluca-debiasi/gridkeeper/main/install.sh | bash
#   curl -fsSL .../install.sh | sudo bash -s -- --service
#
# Options:
#   --service          install as a system service (Linux with systemd; run as root)
#   --prefix DIR       where the program is installed       (default ~/.local/share/gridkeeper-app,
#                                                             with --service /opt/gridkeeper)
#   --data-dir DIR     where the database and images live   (default: per-user folder,
#                                                             with --service /var/lib/gridkeeper)
#   --port N           port for the service; written to config.toml (default 8080)
#   --ref REF          Git branch or tag to download        (default main; ignored for a local copy)
#   --no-init          install or upgrade the program only; don't run the first-time setup
#
# Running it again upgrades the program; the data folder is never touched.
set -euo pipefail

REPO="${GRIDKEEPER_REPO:-https://github.com/gianluca-debiasi/gridkeeper}"
REF=main
SERVICE=0
PREFIX=""
DATA=""
PORT=""
INIT=1

while [ $# -gt 0 ]; do
  case "$1" in
    --service) SERVICE=1 ;;
    --prefix) PREFIX="$2"; shift ;;
    --data-dir) DATA="$2"; shift ;;
    --port) PORT="$2"; shift ;;
    --ref) REF="$2"; shift ;;
    --no-init) INIT=0 ;;
    -h|--help) sed -n '2,23p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done

# Questions need a terminal; with none (e.g. `curl ... | bash` in a script), setup is left for later.
has_tty() { (exec </dev/tty) 2>/dev/null; }
say() { printf '\033[1m==> %s\033[0m\n' "$*"; }
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- Python 3.11 or newer
PY=""
for c in python3.14 python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    PY="$(command -v "$c")"; break
  fi
done
[ -n "$PY" ] || die "Python 3.11 or newer is needed. Install it first:
  macOS:          brew install python@3.13   (or the installer from python.org)
  Ubuntu/Debian:  sudo apt install python3 python3-venv
  Rocky/RHEL:     sudo dnf install python3.12"
"$PY" -c 'import venv, ensurepip' 2>/dev/null || die "$PY can't create virtual environments.
  Ubuntu/Debian:  sudo apt install python3-venv"
say "Using $("$PY" --version) ($PY)"

# ---------------------------------------------------------------- what to install
HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ -n "$HERE" ] && [ -f "$HERE/pyproject.toml" ] && grep -q 'name = "gridkeeper"' "$HERE/pyproject.toml"; then
  SRC="$HERE"
  CONSTRAINTS="$HERE/requirements.txt"
  say "Installing from $SRC"
else
  case "$REPO" in
    https://github.com/*) RAW="https://raw.githubusercontent.com/${REPO#https://github.com/}/$REF" ;;
    *) RAW="" ;;
  esac
  SRC="$REPO/archive/$REF.tar.gz"
  CONSTRAINTS="${RAW:+$RAW/requirements.txt}"
  say "Installing $REPO ($REF)"
fi

# ---------------------------------------------------------------- where
if [ "$SERVICE" = 1 ]; then
  [ "$(uname -s)" = Linux ] && command -v systemctl >/dev/null || die "--service needs Linux with systemd."
  [ "$(id -u)" = 0 ] || die "--service must run as root (sudo)."
  PREFIX="${PREFIX:-/opt/gridkeeper}"
  DATA="${DATA:-/var/lib/gridkeeper}"
else
  [ "$(id -u)" != 0 ] || echo "Note: installing for root. For a server use --service; for yourself run without sudo."
  PREFIX="${PREFIX:-$HOME/.local/share/gridkeeper-app}"
fi

# ---------------------------------------------------------------- the program (a private virtual environment)
if [ ! -x "$PREFIX/venv/bin/python" ]; then
  say "Creating a virtual environment in $PREFIX/venv"
  mkdir -p "$PREFIX"
  "$PY" -m venv "$PREFIX/venv"
fi
PIP=("$PREFIX/venv/bin/python" -m pip --isolated --disable-pip-version-check -q)
"${PIP[@]}" install --upgrade pip setuptools
say "Installing GridKeeper and its dependencies"
if [ -n "$CONSTRAINTS" ]; then
  "${PIP[@]}" install --upgrade -c "$CONSTRAINTS" "$SRC"
else
  "${PIP[@]}" install --upgrade "$SRC"
fi
GT="$PREFIX/venv/bin/gridkeeper"
say "Installed $("$GT" --version)"

# ---------------------------------------------------------------- personal install
if [ "$SERVICE" = 0 ]; then
  BIN="$HOME/.local/bin"
  mkdir -p "$BIN"
  ln -sf "$GT" "$BIN/gridkeeper"
  case ":$PATH:" in
    *":$BIN:"*) ;;
    *) echo "Add $BIN to your PATH to type 'gridkeeper' anywhere, e.g.:
     echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.$(basename "${SHELL:-bash}")rc" ;;
  esac
  DD=(); [ -n "$DATA" ] && DD=(--data-dir "$DATA")
  if [ "$INIT" = 1 ]; then
    if has_tty; then
      say "First-time setup"
      "$GT" init ${DD[@]+"${DD[@]}"} </dev/tty
    else
      echo "No terminal to ask questions in: finish the setup with  gridkeeper init ${DD[*]+${DD[*]}}"
    fi
  fi
  cat <<EOF

GridKeeper is installed.
  Start it:     gridkeeper serve ${DD[*]+${DD[*]}}
  Then open:    http://localhost:8080
  Other users on your network: set host = "0.0.0.0" in the config.toml shown by 'gridkeeper info'.
  Upgrade:      run this installer again.
EOF
  exit 0
fi

# ---------------------------------------------------------------- server install (systemd)
if ! id gridkeeper >/dev/null 2>&1; then
  say "Creating the system user 'gridkeeper'"
  useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin gridkeeper 2>/dev/null \
    || useradd --system --home-dir "$DATA" --shell /sbin/nologin gridkeeper
fi
mkdir -p "$DATA"
chown -R gridkeeper:gridkeeper "$DATA"
chmod 750 "$DATA"
ln -sf "$GT" /usr/local/bin/gridkeeper

AS_GT=(runuser -u gridkeeper --)
if [ "$INIT" = 1 ] && has_tty; then
  say "First-time setup (as user gridkeeper)"
  "${AS_GT[@]}" "$GT" init --data-dir "$DATA" </dev/tty
elif [ "$INIT" = 1 ]; then
  echo "No terminal to ask questions in: finish the setup with"
  echo "  sudo -u gridkeeper $GT init --data-dir $DATA"
fi
# settings live in config.toml (environment variables would silently override edits to it)
"${AS_GT[@]}" "$PREFIX/venv/bin/python" -c 'import sys; from gridkeeper import config; config.write_default_config(sys.argv[1])' "$DATA"
if [ -n "$PORT" ]; then
  sed -i "s/^port = [0-9]*/port = $PORT/" "$DATA/config.toml"
fi
PORT_NOW="$(sed -n 's/^port = \([0-9]*\).*/\1/p' "$DATA/config.toml" | head -1)"

say "Writing systemd units"
cat > /etc/systemd/system/gridkeeper.service <<EOF
[Unit]
Description=GridKeeper (cryo-EM grid tracking web app)
After=network.target

[Service]
User=gridkeeper
Group=gridkeeper
Environment=GRIDKEEPER_HOME=$DATA
ExecStart=$GT serve
Restart=on-failure
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$DATA

[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/gridkeeper-backup.service <<EOF
[Unit]
Description=GridKeeper backup

[Service]
Type=oneshot
User=gridkeeper
Environment=GRIDKEEPER_HOME=$DATA
ExecStart=$GT backup --keep 14
EOF
cat > /etc/systemd/system/gridkeeper-backup.timer <<EOF
[Unit]
Description=Nightly GridKeeper backup

[Timer]
OnCalendar=*-*-* 02:30
Persistent=true

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable gridkeeper.service gridkeeper-backup.timer
systemctl start gridkeeper-backup.timer
systemctl restart gridkeeper.service || echo "The service didn't start; see: journalctl -u gridkeeper"

cat <<EOF

GridKeeper is running as a service on 127.0.0.1:${PORT_NOW:-8080} (this machine only).
  Status / logs:  systemctl status gridkeeper    journalctl -u gridkeeper -f
  Data:           $DATA   (backups nightly into $DATA/backups, 14 kept)
  Settings:       $DATA/config.toml, then: systemctl restart gridkeeper
Next: put a web server with HTTPS in front of it (see deploy/Caddyfile or deploy/nginx.conf in the
repository, and set behind_proxy = true and secure_cookies = true in config.toml).
Upgrade: run this installer again with --service.
EOF
