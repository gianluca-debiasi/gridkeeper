# SPDX-License-Identifier: AGPL-3.0-or-later
"""GridKeeper: a web app for tracking cryo-EM grids through plunge freezing, screening, data acquisition
and storage.
Copyright (C) 2026 Gianluca Debiasi-Anders. Licensed under the GNU AGPL v3 or later (see LICENSE).
Run it with the `gridkeeper` command (see cli.py), or build the app with create_app()."""
__version__ = "1.0.0"
__author__ = "Gianluca Debiasi-Anders"
__license__ = "AGPL-3.0-or-later"
SOURCE_URL = "https://github.com/gianluca-debiasi/gridkeeper"


def create_app(data_dir=None):
    from .app import create_app as _create
    return _create(data_dir)
