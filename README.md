# GridKeeper

GridKeeper is a web app for keeping track of cryo-EM grids, from vitrification through screening and data
acquisition to where each grid is stored. It can be hosted locally or on a remote server, where everyone can use it from their
browser.

Features:

- **SPA and cryo-ET:** single-particle and tomography grids and datasets side by side, each with the fields its
  pipeline needs.
- **Multiple vitrification methods:** plunge freezing, blotless and jet vitrification, each with its own parameters.
- **User-friendly puck layout:** illustrations for various puck layouts, chosen per rack and drawn with their real
  layout and numbering. If your lab does not use a puck system, the system also accepts loose grids assigned to individual falcon tubes.
- **One lab or a whole facility:** GridKeeper can be set up for several groups in one installation, each only seeing details for its own grids. Alternatively, set it up for your own lab or locally on the microscope computer.

Made by Gianluca Debiasi-Anders with Claude Code.

## Features

### Screen on the grid atlas

Hover a square on the atlas to preview its image and first exposure; click it to open all its holes and exposures.
Record the ice quality and notes (saved automatically), and jump to any of your boxes from the side. Boxes are color-coded per user.

![Hovering grid squares, opening one and its exposures, grading the grid and jumping to another box](docs/media/screening.gif)

### Know where every grid is, and move it in a drag

Racks, pucks, boxes and slots, as they sit in the dewar. Easily move boxes and grids to different locations; every change is kept in the grid's history.

![Dragging boxes between puck positions, pucks and racks, undoing, and moving a grid to another box](docs/media/moving.gif)

Built-in support for various puck system layouts, which can be altered on a per-rack basis:

| SubAngstrom | MiTeGen | Jena Bioscience |
|:---:|:---:|:---:|
| ![A SubAngstrom puck](docs/media/puck-subangstrom.png) | ![A MiTeGen puck](docs/media/puck-mitegen.png) | ![A Jena Bioscience puck](docs/media/puck-jena.png) |

## What it covers

- **Planning:** plan a freezing session in a form or a table, print it (or save it as PDF) for the bench, and turn it into
  grids once they're frozen.
- **Freezing:** every grid gets a permanent ID (`UserInitials-BoxNumber-Slot`) and its full recipe: sample, buffer, grid type,
  vitrification conditions. Presets and "copy from grid" make a series quick to enter.
- **Screening:** ice quality, notes and the grid atlas, with the screened squares marked on it and their images one
  hover away.
- **Acquisition:** dataset sessions with microscope parameters and the processing outcome.
- **Storage and Inventory:** in addition to the puck viewer, there is also a fully searchable grid inventory tab with support for Excel/CSV import and export.
- **Groups:** each lab sees only its own grids, and the facility admin allocates pucks to labs and people.
- **Analysis:** compare freezing conditions of visible grids and check basic inventory statistics.

It runs on Windows, macOS and Linux, needs only Python, stores everything in one folder (an SQLite database and the
images), and has basic customization features such as altering the name, highlight color and logo.

## A tour

### The start screen

Logging in takes you to a start screen that displays basic but relevant information such as grids to screen,
screened grids with no dataset yet, grids to be discarded, etc.

![The start screen, the settings pop-up and switching to dark mode](docs/media/start.gif)

### Editing the atlas

Add squares with a click on the atlas. In edit mode you can zoom and pan, drag squares into place, and match the
outlines to your grid: the corner handles resize and rotate all outlines at once (the size and angle are shown while
you drag). A square's ✕ handle deletes it.

![Adding three grid squares, then resizing and rotating the outlines to match the grid](docs/media/atlas-edit.gif)

### Handing a grid off for collection

Handing a grid to someone else to collect on? **📤 Hand Off for Collection** makes a PDF with the grid ID, who to
ask, the collection settings (start blank, or copy them from another dataset), which ice to go for, and the grid
squares to collect on: zoom into the atlas to mark new ones or pick screened ones. The PDF has the atlas with every
square outlined, a close-up of them, and the screening images you pick (all, each square's image, its first hole,
or any one by hand).

![Setting up a collection request: settings, ice, new grid squares on the zoomed atlas, images, and the PDF it makes](docs/media/handoff.gif)

### Plunge freezing

Apply protein and grid presets, pick the box and slot on the box drawing, and the tracking ID (`Initials-Box-Slot`)
is created for you.

![Creating a grid from presets](docs/media/freezing.gif)

### Inventory, storage and analysis

| | |
|---|---|
| ![Searching and filtering the inventory](docs/media/inventory.gif) | ![Racks, pucks and the boxes in them](docs/media/boxes.gif) |
| Search and filter every grid; the inspector shows where it is stored. | Each rack lists its pucks and how full they are; click a box to see its grids. |

![Drilling into freezing conditions](docs/media/analysis.gif)

Conditions Analysis compares freezing conditions and shows basic inventory statistics.

<details>
<summary>More screenshots</summary>

| | |
|---|---|
| ![Plunge freezing form](docs/media/03-plunge-freezing.png) | ![Screening atlas](docs/media/04-screening-atlas.png) |
| ![Hover preview of a grid square](docs/media/04b-screening-hover.png) | ![Grid square pop-up](docs/media/05-screening-square.png) |
| ![Data acquisition session](docs/media/06-acquisition.png) | ![Storage boxes](docs/media/07-storage-boxes.png) |
| ![Conditions analysis](docs/media/08-analysis.png) | ![Inventory, dark mode](docs/media/01-inventory-dark.png) |
| ![Inventory with the grid inspector open](docs/media/02-inventory-inspector.png) | ![Inspector, dark mode](docs/media/02-inventory-inspector-dark.png) |
| ![Start screen](docs/media/12-start.png) | ![Site appearance settings](docs/media/11-site-appearance.png) |

</details>

## Install

You need **Python 3.11 or newer** ([python.org](https://www.python.org/downloads/); on macOS also
`brew install python`, on Ubuntu `sudo apt install python3 python3-venv`).

### Option 1: the installer (recommended)

Download or clone this repository, then in its folder:

```bash
./install.sh                                         # macOS / Linux
```

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1   # Windows
```

It installs the program into its own environment, adds the `gridkeeper` command, and asks for the first admin
account and your site's name. Then:

```bash
gridkeeper serve          # open http://localhost:8080
```

Without cloning first:

```bash
curl -fsSL https://raw.githubusercontent.com/gianluca-debiasi/gridkeeper/main/install.sh | bash
```

### Option 2: pip, like any Python package

```bash
python3 -m venv ~/gridkeeper-env
~/gridkeeper-env/bin/pip install git+https://github.com/gianluca-debiasi/gridkeeper
~/gridkeeper-env/bin/gridkeeper init      # data folder, first admin, site name
~/gridkeeper-env/bin/gridkeeper serve
```

(`pipx install git+https://github.com/gianluca-debiasi/gridkeeper` works too.) From a clone,
`pip install .` installs that copy; add `-c requirements.txt` to get exactly the tested dependency versions.

### Option 3: Docker

```bash
git clone https://github.com/gianluca-debiasi/gridkeeper && cd gridkeeper
cat > .env <<'END'
GRIDKEEPER_ADMIN_EMAIL=you@example.org
GRIDKEEPER_ADMIN_INITIALS=AB
GRIDKEEPER_ADMIN_PASSWORD=choose-a-long-password
END
docker compose up -d        # http://localhost:8080
```

The data lives in the `gridkeeper-data` volume. The admin variables are only used on the first start, while there
are no accounts yet; you can remove them from `.env` afterward.

## First steps

1. Log in with the admin account you created.
2. **Admin → Appearance:** your group's name, a tagline, the accent color, a logo, and a note for the login page.
3. **Admin → Members:** add everyone who will use it. Their initials start their grid IDs (`AB-1-1` is AB's
   box 1, slot 1).
4. **Admin → Storage:** add your racks, pick the puck system each holds,
   and add the pucks in them, with their colors. Without pucks, skip this and boxes stay in falcon tubes.
5. **Admin → Grids & IDs:** if you already number datasets, set the next number (default 1001), and adjust the grid
   films, hole patterns, metals and meshes if yours differ. Feel free to contact me if you use an alternative dataset tracking system so that I can build that in :)
6. Running a facility for several labs? Add them under **Admin → Labs** (see *Labs* below). With one lab you can
   skip this: lab tags and the lab picker only appear once there are two.

### Make it yours

Name, tagline, accent color, logo (also used as the browser tab icon) and a note on the login page are all set
under **Admin → Appearance**, which means that everything is done via the browser and there are no files to edit. If your grid boxes number their slots differently, click
the corners in order under **Admin → Grids & IDs → Grid Box Layout** and every box drawing follows.

| | |
|---|---|
| ![A customized login page](docs/media/09-custom-login.png) | ![The same site after logging in](docs/media/10-custom-site.png) |

## The `gridkeeper` command

| Command | What it does |
|---|---|
| `gridkeeper init` | First-time setup: data folder, `config.toml`, database, first admin, site name |
| `gridkeeper serve` | Run the web server (production-ready, via Waitress) |
| `gridkeeper create-admin --email … --initials …` | Add another admin account |
| `gridkeeper set-password --email …` | Reset a lost password |
| `gridkeeper backup [--keep N]` | Copy the database, images and settings into `<data folder>/backups/<date>` |
| `gridkeeper info` | Version, data folder and the settings in use |

All commands take `--data-dir DIR`. Passwords are asked for, or read from `GRIDKEEPER_ADMIN_PASSWORD`.

## Where the data lives

Everything an installation owns is in one **data folder**, kept apart from the program, so the program can be
upgraded or reinstalled without touching your data:

```
gridkeeper.db          the database (SQLite)
uploaded_images/       one folder per grid: atlas, grid squares, exposures
branding/logo.png      your logo, if set
config.toml            server settings
.secret_key            signs login cookies (keep it private)
backups/               made by gridkeeper backup
```

The data folder is `--data-dir`, else `GRIDKEEPER_HOME`, else a per-user folder:
`~/.local/share/gridkeeper` (Linux), `~/Library/Application Support/gridkeeper` (macOS),
`%APPDATA%\gridkeeper` (Windows). `gridkeeper info` shows which one is used.

**Back up the data folder.** `gridkeeper backup` makes a consistent copy even while the server runs; copy the
`backups` folder to another machine or network storage. Don't keep the live database in a synced folder (Dropbox,
OneDrive…): a sync tool can copy it mid-write and corrupt it. Sync the backups instead.

## Settings

`config.toml` in the data folder (restart the server after changing it):

```toml
[server]
host = "127.0.0.1"        # "0.0.0.0": reachable from other computers on the network
port = 8080
threads = 8
idle_minutes = 120        # log out after this much inactivity
behind_proxy = false      # true behind nginx/Caddy (trusts X-Forwarded-* headers)
secure_cookies = false    # true when served over HTTPS
```

Environment variables override the file, which suits Docker and systemd:

| Variable | Meaning |
|---|---|
| `GRIDKEEPER_HOME` | Data folder |
| `GRIDKEEPER_HOST`, `GRIDKEEPER_PORT`, `GRIDKEEPER_THREADS` | Where the server listens |
| `CRYO_IDLE_MINUTES`, `CRYO_BEHIND_PROXY`, `CRYO_SECURE_COOKIES` | As in `config.toml` (`1`/`0`) |
| `CRYO_SECRET_KEY` | Cookie signing key instead of `<data folder>/.secret_key` |
| `CRYO_DB`, `CRYO_IMAGES` | Put the database or the image folder somewhere else than the data folder |
| `GRIDKEEPER_ADMIN_EMAIL`, `…_INITIALS`, `…_PASSWORD` | First admin, created when the server starts with no accounts |

The site's name, tagline, color, logo and login note are set in the app (**Admin → Appearance**) and stored
in the database.

## Deploying for a group

Pick what fits:

- **One shared computer, local network only.** Install as above, set `host = "0.0.0.0"` in `config.toml`, and
  people open `http://<that computer's name or IP>:8080`. Fine on a trusted lab network; use HTTPS (below) for
  anything wider. To start it automatically: a systemd service (Linux, below), Task Scheduler or
  [NSSM](https://nssm.cc/) (Windows), or a launchd agent (macOS).
- **A Linux server (recommended for a group).** One command sets up a system user, a systemd service and nightly
  backups:

  ```bash
  sudo ./install.sh --service                 # from a clone; or: curl -fsSL …/install.sh | sudo bash -s -- --service
  ```

  This installs the program in `/opt/gridkeeper`, keeps data in `/var/lib/gridkeeper`, runs the server on
  `127.0.0.1:8080` as `gridkeeper.service`, and backs up nightly (14 kept). Put a web server with HTTPS in front:
  [deploy/Caddyfile](deploy/Caddyfile) (automatic certificates) or [deploy/nginx.conf](deploy/nginx.conf). Then set
  `behind_proxy = true` and `secure_cookies = true` in `/var/lib/gridkeeper/config.toml` and
  `sudo systemctl restart gridkeeper`. Only enable `secure_cookies` once HTTPS works, or logins fail.
  On SELinux systems (Rocky, RHEL) let nginx reach the app with `sudo setsebool -P httpd_can_network_connect 1`, and
  open the firewall: `sudo firewall-cmd --permanent --add-service=https && sudo firewall-cmd --reload`.
- **Docker / a container platform.** See Option 3; mount `/data` on persistent storage and put your usual HTTPS
  proxy in front with `CRYO_BEHIND_PROXY=1` and `CRYO_SECURE_COOKIES=1`.
- **Private access without opening ports:** a VPN such as Tailscale or WireGuard in front of a LAN-only install.

### Upgrading

Run the installer again (`./install.sh`, or `sudo ./install.sh --service`; for Docker `git pull && docker compose up
-d --build`; with pip, `pip install --upgrade …`), then restart the server. Databases are upgraded automatically on
the first start, with a `.pre-v<N>-<timestamp>.bak` copy saved first. The data folder is never touched otherwise.

### Moving from an older checkout (`run.py` / `manage.py`)

Earlier versions ran from the source folder with `python run.py`. Your data stays where it is:

```bash
cd /path/to/the/old/checkout && git pull
venv/bin/pip install -e .
venv/bin/gridkeeper serve --data-dir .        # the folder with local_cryo_inventory.db
```

Installations configured with `CRYO_DB`/`CRYO_IMAGES`/`CRYO_SECRET_KEY` keep working unchanged; replace
`python run.py --host … --port …` with `gridkeeper serve --host … --port …` in the service file, and
`python manage.py …` with `gridkeeper …`.

## Security features

- Passwords are hashed (scrypt). Old plaintext passwords are upgraded at first login.
- CSRF tokens on every form and every background save.
- Login throttling: 5 failed attempts per account and IP, or 30 per IP, lock logins for 15 minutes.
- Automatic logout after inactivity, and security headers (CSP, no framing, nosniff).
- Users change their own password from **⚙️ Settings** at the bottom of the sidebar. The minimum length is 8
  characters.
- With several labs, every page, search, export, image and analysis only uses the grids the person may see.

## How it works

- Users have a stable numeric ID, and grids link to it (`owner_id`). Changing someone's email doesn't change who owns which grids.
- Dataset sessions live in their own table (`daq_sessions`) with a unique numeric ID. New IDs are handed out
  under a database write lock, so two people clicking at the same time can never get the same ID. The admin
  "Dataset ID floor" (and the older `next_dataset_id` setting) set the minimum next ID.
- **History:** every change to a grid is recorded in `audit_log`. It shows in the inventory inspector and on each
  grid's history page. The admin panel shows recent activity across all grids.
- **Trash:** "Move to Trash" hides grids instead of deleting them. From the Trash page you can restore them, or
  delete them permanently, which also removes their images and sessions.
- **Images** are stored as JPG, in one folder per grid (`uploaded_images/<grid ID>/`). JPG uploads are kept
  byte-for-byte; PNG, TIFF (8/16/32-bit), MRC and EER uploads are converted to JPG. Movies (multi-frame TIFF or
  MRC stacks and EER files) are summed into one image first, so a raw exposure works if that's all you have.
  Thumbnails are generated automatically. Images from versions that kept them all in one folder are moved into
  grid folders the first time the new version starts. You can drag and drop files onto any upload area, and
  "From images…" adds one square, hole or exposure per image.
- **Grid types** are stored as structured fields (film, hole pattern, metal, mesh) plus a readable label such as
  "Quantifoil R 2/1 Cu 300 + 2 nm C". Admins edit the option lists under *Admin → Grids & IDs*. "Other"
  lets you type anything else.
- **Plans:** *Vitrification → Plan Grids*. A plan is private to its owner and takes no grid IDs until *Create Grids*, which adds the
  ticked rows to the inventory. In the table, grid types can be typed in short (`2/1 300 Cu`), `"` repeats the cell above, and
  cells can be pasted from a spreadsheet. Temperature, wait time and drain time go into the grid's freezing notes.
- **Presets:** choose between saving protein-only, grid-only, or "recipe" (everything) presets. Choosing a preset fills the form immediately.
  Presets can be shared with everyone, and renamed, unshared or deleted by their owner (or an admin).
- **Moving grids:** a grid ID (`AB-3-2`) never changes: it is on image files, exports and dataset paths. It
  records where the grid was first stored. The *current* location (box owner, box, slot) is separate. Change it with
  *Grid Inventory → inspector → Storage → Move Grid*. Click an empty slot to move the grid there, or a filled one
  to swap the two grids (you need edit rights on both). Moves are recorded in each grid's history. Drawings and the inventory mark
  moved grids with ↪ ("originally AB-3 slot 2"). A discarded grid left in a slot is taken out of the box when that
  slot is reused. New grid IDs skip slots that a moved grid occupies. Re-importing a spreadsheet never moves a grid.
- **Freezing date:** the day a grid was plunge-frozen. It defaults to today on the create form, can be edited, and is
  exported/imported as "Freezing Date". It's separate from when the record was created. Grids from before v5 start
  with their record's creation date where known, otherwise blank.
- **Processing outcome** per dataset session (Acquisition page): outcome, resolution, final particle count,
  symmetry, final map path or EMDB/PDB ID. These are exported and imported with the session.
- **6. Conditions Analysis:** per protein, how each condition that varies (grid type, blot time/force, humidity,
  concentration, detergent / additive, buffer) relates to the good-ice rate, number of datasets and best
  resolution. Click a value to drill down; filters stack and are compared with the rest. Combinations of conditions are only
  ranked within one protein, because the protein changes what works. "All proteins" shows a warning that the
  numbers mix samples. Text conditions that differ only in capitalization, spacing or a decimal comma are
  counted together.
- **Detergent / additive:** what was added to the sample just before vitrification, not the purification detergent
  (that goes in the buffer). Optional: left blank, it's recorded as None. It's part of "Vitrification only" presets.
  Spreadsheets use the column "Detergent / Additive"; older files with "Blotting Detergent" or "Detergent" still import.
- **4. Puck Inventory:** one rack at a time, listing its pucks top level first, with how many of each puck's 12
  positions hold a box. Click a puck (or scroll, or use the up and down arrow keys) to see it from above; scrolling
  past the last puck of a rack moves on to the next rack. Click a box to see its grids, or drag it to another
  position. Boxes not in a puck wait in falcon tubes. Admins add racks and pucks, with their colors, under
  *Admin → Storage*; a new puck takes its rack's color. Each rack holds one puck system: SubAngstrom (holes in rows
  of 2, 3, 4 and 3), MiTeGen (8 around the edge, 4 in the middle) or Jena Bioscience (9 around the edge, 3 in the
  middle). All take 12 boxes; switching a rack's system keeps every box at its position number. The inspector's Storage tab shows where a grid is: puck,
  position, box and slot.
- **Labs:** a lab is named after its PI or whatever name it chooses ("Smith Lab"); the admin enters the name. Members see their own lab's
  grids (and edit their own); other labs' grids are absent from lists, searches, exports and analysis, and in shared
  pucks only their grid IDs show. A lab's group admin edits all of the lab's grids, assigns the lab's pucks to
  members, and can hide the lab from other labs entirely. A puck is general, shared by a lab, or assigned to one
  person. Someone in several labs picks the lab they're working for in the sidebar. Facility admins see everything.
- **5. Grid Inventory:** every grid in a searchable, filterable table, with the inspector, history, export,
  import and Trash. Long lists draw the first rows at once and the rest right after, so the page opens quickly.
- **Box colors:** each person's boxes get their own color, in the order people were registered.
- **Copy from grid:** start a new grid from any existing one, either in the form or with ⧉ in the inventory.
  They go into the next free slots, and the grid-box drawing shows where.
- **Export:** Excel or CSV, with one row per dataset session. Exports can be re-imported. Rows that repeat a Grid
  ID become several sessions; a blank Dataset Collection ID gets a new ID.

## Development

```bash
git clone https://github.com/gianluca-debiasi/gridkeeper && cd gridkeeper
python3 -m venv venv
venv/bin/pip install -r requirements-dev.txt -e .
venv/bin/python -m pytest                          # ~170 tests, a few seconds; never touches real data
venv/bin/gridkeeper serve --data-dir ./dev-data  # after: venv/bin/gridkeeper init --data-dir ./dev-data
```

The code is a Flask package (`gridkeeper/`): server-rendered Jinja templates with a little vanilla JavaScript, no
build step and no CDN. The tests build a throwaway database in the oldest (v1) format, so every schema upgrade is
exercised each run. GitHub Actions runs them on Linux, macOS and Windows.

## Citing

If GridKeeper helps your research, please cite it. GitHub's **"Cite this repository"** button (from
[CITATION.cff](CITATION.cff)) gives the reference in APA and BibTeX.

## License

GridKeeper is licensed under the GNU Affero General Public License v3.0 or later.
Copyright © 2026 Gianluca Debiasi-Anders. See [LICENSE](LICENSE) for the full license text. In short:

- Anyone may use it, including running it for their group or institution, free of charge.
- If you distribute it, changed or not, you must do so under the same license, with the source code, keeping the
  copyright and license notices.
- If you run a **changed** version as a service others use over a network, you must offer them its source code
  (the "GitHub" link in the footer is there for this; point it at your version).
