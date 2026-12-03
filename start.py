"""Prepare project storage, then start the service as the gallery user."""

import os
import shutil
import sqlite3
import stat
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

GALLERY_ID = 10001
DATA = Path('/data')
THUMBNAILS = Path('/thumbnails')
PREVIOUS = Path('/previous-data')


def initialize_storage(path):
    metadata = path.lstat()
    if not stat.S_ISDIR(metadata.st_mode):
        raise RuntimeError(f'{path} must be a directory')
    # Compose creates empty bind sources as root on the first launch.
    if not any(path.iterdir()):
        os.chown(path, GALLERY_ID, GALLERY_ID)
        path.chmod(stat.S_IMODE(metadata.st_mode) | 0o700)


def migrate_data():
    old_db = PREVIOUS / 'gallery.sqlite3'
    database = DATA / old_db.name
    if not database.exists() and old_db.is_file():
        # The old container is stopped. Replay its committed WAL from a private
        # writable copy because SQLite may need to create or update the SHM file.
        with TemporaryDirectory(prefix='.gallery-migration-', dir=DATA) as work:
            staged = Path(work) / old_db.name
            shutil.copyfile(old_db, staged)
            for suffix in ('-wal', '-journal'):
                sidecar = old_db.with_name(old_db.name + suffix)
                if sidecar.is_file():
                    shutil.copyfile(sidecar, staged.with_name(staged.name + suffix))
            with closing(sqlite3.connect(staged)) as connection:
                result = connection.execute('PRAGMA quick_check').fetchone()
                if result != ('ok',):
                    raise sqlite3.DatabaseError(f'Legacy gallery integrity check failed: {result}')
                mode, = connection.execute('PRAGMA journal_mode=DELETE').fetchone()
                if mode != 'delete':
                    raise sqlite3.OperationalError('Could not consolidate the migrated gallery database')
            staged.replace(database)
        print('Migrated the legacy gallery database and committed WAL to /data', flush=True)
    old_models = PREVIOUS / 'models'
    if old_models.is_dir() and not (DATA / 'models').exists():
        staged = DATA / '.models-migrating'
        shutil.copytree(old_models, staged, dirs_exist_ok=True)
        staged.replace(DATA / 'models')


if __name__ == '__main__':
    if os.getuid() == 0:
        for directory in (DATA, THUMBNAILS):
            initialize_storage(directory)
        os.setgroups([gid for gid in os.getgroups() if gid != 0])
        os.setgid(GALLERY_ID)
        os.setuid(GALLERY_ID)
    for directory in (DATA, THUMBNAILS):
        if not os.access(directory, os.R_OK | os.W_OK | os.X_OK):
            raise PermissionError(f'UID {GALLERY_ID} needs read, write and traverse access to {directory}')
    if PREVIOUS.is_dir():
        migrate_data()
    print(f"Gallery {os.environ.get('GALLERY_VERSION', 'dev')} starting as UID {os.getuid()}, "
          f"groups {os.getgroups()}, data {DATA}, thumbnails {THUMBNAILS}", flush=True)
    os.execvp(sys.argv[1], sys.argv[1:])
