"""Constrain filesystem reads to the selected folder and maintain its local index."""

import errno
import hashlib
import heapq
import logging
import math
import os
import sqlite3
import stat
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from threading import Lock, Thread
from time import monotonic, sleep

import numpy as np

from .imaging import ImageRenderError, SUFFIXES, features, png_bytes, thumbnail


LOG = logging.getLogger(__name__)
BATCH = 128

SCHEMA = '''
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS assets (
    path TEXT PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    format TEXT NOT NULL,
    mtime INTEGER NOT NULL,
    ctime INTEGER NOT NULL,
    size INTEGER NOT NULL,
    phash BLOB,
    dhash BLOB,
    colors BLOB,
    error TEXT
);
CREATE TABLE IF NOT EXISTS thumbnails (
    id TEXT PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    image BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS assets_gallery ON assets(path COLLATE NOCASE) WHERE error IS NULL;
'''

UPSERT = '''
INSERT OR REPLACE INTO assets(path, id, format, mtime, ctime, size, phash, dhash, colors, error)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
'''


class ScanSuperseded(Exception):
    """The active folder changed before the scan completed."""


def _linked(metadata):
    return (stat.S_ISLNK(metadata.st_mode)
            or bool(getattr(metadata, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _stamp(metadata):
    # On Windows, stat(path) and fstat(fd) can report different creation times.
    change_time = metadata.st_ctime_ns if os.name == 'posix' else 0
    return metadata.st_mtime_ns, change_time, metadata.st_size


def render_error_message(error):
    if isinstance(error, ImageRenderError):
        return str(error)
    if isinstance(error, MemoryError):
        return '文件超出当前内存可处理范围'
    return '无法读取或生成缩略图，请检查文件格式及文件完整性'


def _asset(row):
    return {'path': row['path'], 'name': row['path'].rsplit('/', 1)[-1],
            'format': row['format'], 'thumbnail': f'/api/thumb/{row["id"]}'}


class Library:
    def __init__(self, source, data, default_folder='.', interval=300, source_id=''):
        self.source = Path(source).resolve()
        data = Path(data).resolve()
        if data.is_relative_to(self.source) or self.source.is_relative_to(data):
            raise ValueError('图库与索引数据目录必须分开')
        data.mkdir(parents=True, exist_ok=True)
        self.db_path = data / 'gallery.sqlite3'
        self.interval = interval
        self.lock = Lock()
        self.generation = 0
        self.progress = dict(running=False, status='idle', checked=0, updated=0,
                             removed=0, finished_at=None, message='')
        scope_id = hashlib.sha256(os.fsencode(str(self.source) + '\n' + source_id)).hexdigest()
        with closing(self.connect()) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript(SCHEMA)
            row = db.execute("SELECT value FROM settings WHERE name='source'").fetchone()
            if not row or row[0] != scope_id:
                with db:
                    db.execute('DELETE FROM assets')
                    db.execute('DELETE FROM settings')
                    db.executemany('INSERT INTO settings VALUES (?, ?)',
                                   [('source', scope_id), ('folder', self._normalize(default_folder))])

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        return db

    @staticmethod
    def _normalize(value):
        if len(value) > 4096 or '\0' in value or PureWindowsPath(value).drive:
            raise ValueError('请输入共享目录下的相对路径')
        value = value.replace('\\', '/')
        parts = [part for part in value.split('/') if part not in ('', '.')]
        windows_alias = os.name == 'nt' and any(':' in part or part.endswith(('.', ' ')) for part in parts)
        if value.startswith('/') or '..' in parts or windows_alias:
            raise ValueError('请输入共享目录下的相对路径')
        return '/'.join(parts) or '.'

    def _folder(self, db):
        return db.execute("SELECT value FROM settings WHERE name='folder'").fetchone()[0]

    def _folder_path(self, folder):
        target = self.source
        for part in Path(folder).parts:
            target /= part
            metadata = target.lstat()
            if _linked(metadata) or not stat.S_ISDIR(metadata.st_mode):
                raise ValueError('请使用共享目录下的普通文件夹')
        if not target.is_dir():
            raise ValueError('共享目录不可用')
        return target

    @contextmanager
    def _open_file(self, relative):
        parts = Path(relative).parts
        if os.name == 'posix':
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
            directory = os.open(self.source, flags)
            try:
                for part in parts[:-1]:
                    child = os.open(part, flags, dir_fd=directory)
                    os.close(directory)
                    directory = child
                fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=directory)
                with os.fdopen(fd, 'rb') as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        raise OSError('Expected a regular file')
                    yield stream
            finally:
                os.close(directory)
        else:
            path = self._folder_path(str(Path(relative).parent)) / parts[-1]
            metadata = path.lstat()
            if _linked(metadata) or not stat.S_ISREG(metadata.st_mode):
                raise OSError('Expected a regular file')
            with path.open('rb') as stream:
                yield stream

    def start(self):
        self.scan()
        if self.interval > 0:
            Thread(target=self._periodic, daemon=True, name='library-schedule').start()

    def _periodic(self):
        while True:
            sleep(self.interval)
            self.scan()

    def scan(self, *, manual=False, folder=None):
        with self.lock, closing(self.connect()) as db:
            current = self._folder(db)
            changed = False
            if folder is not None:
                folder = self._normalize(folder)
                try:
                    self._folder_path(folder)
                except OSError as error:
                    raise ValueError('找不到该文件夹，或容器没有读取权限') from error
                if folder != current:
                    with db:
                        db.execute('DELETE FROM assets')
                        db.execute("UPDATE settings SET value=? WHERE name='folder'", (folder,))
                    current = folder
                    changed = True
            if self.progress['running'] and not changed:
                return False
            self.generation += 1
            self.progress.update(running=True, status='scanning', checked=0, updated=0,
                                 removed=0, finished_at=None, message='')
            Thread(target=self._run_scan, args=(current, manual, self.generation), daemon=True,
                   name='library-scan').start()
        return True

    def _run_scan(self, folder, manual, generation):
        try:
            issue, removed = self._index(folder, manual, generation)
            state = dict(status='partial' if issue else 'complete', message=issue, removed=removed)
        except ScanSuperseded:
            return
        except Exception:
            LOG.exception('Library scan failed for %r', folder)
            state = dict(status='failed', message='扫描失败，请检查共享目录的挂载和读取权限')
        with self.lock:
            if generation == self.generation:
                self.progress.update(state, running=False, finished_at=datetime.now(timezone.utc).isoformat())

    def _index(self, folder, manual, generation):
        root = self._folder_path(folder)
        incomplete = False

        def check_active():
            if generation != self.generation:
                raise ScanSuperseded

        def on_walk_error(error):
            nonlocal incomplete
            incomplete = True
            LOG.warning('Cannot scan folder: %s', error)

        with closing(self.connect()) as db:
            db.execute('CREATE TEMP TABLE seen (path TEXT PRIMARY KEY) WITHOUT ROWID')
            previous = {row['path']: (row['mtime'], row['ctime'], row['size'], row['error'])
                        for row in db.execute('SELECT path, mtime, ctime, size, error FROM assets')}
            seen = []
            changes = []
            previews = []
            checked = updated = 0
            last_write = monotonic()

            def flush():
                nonlocal last_write
                with self.lock:
                    check_active()
                    with db:
                        db.executemany('INSERT INTO seen VALUES (?)', seen)
                        db.executemany(UPSERT, changes)
                        db.executemany('INSERT INTO thumbnails VALUES (?, ?)', previews)
                    self.progress.update(checked=checked, updated=updated)
                seen.clear()
                changes.clear()
                previews.clear()
                last_write = monotonic()

            for directory, children, names in os.walk(root, onerror=on_walk_error):
                check_active()
                base = Path(directory)
                for child in children[:]:
                    try:
                        metadata = (base / child).lstat()
                        if not stat.S_ISDIR(metadata.st_mode) or _linked(metadata):
                            children.remove(child)
                    except OSError as error:
                        on_walk_error(error)
                        children.remove(child)
                for name in names:
                    check_active()
                    suffix = Path(name).suffix.lower()
                    if suffix not in SUFFIXES:
                        continue
                    file = base / name
                    path = file.relative_to(root).as_posix()
                    try:
                        path.encode('utf-8')
                        metadata = file.lstat()
                    except FileNotFoundError:
                        continue
                    except (OSError, UnicodeError) as error:
                        on_walk_error(error)
                        continue
                    if _linked(metadata) or not stat.S_ISREG(metadata.st_mode):
                        continue
                    stamp = _stamp(metadata)
                    old = previous.get(path)
                    if not old or old[:3] != stamp or (manual and old[3]):
                        try:
                            record = self._convert(folder, path, suffix[1:].upper(), stamp)
                        except OSError as error:
                            if error.errno in (errno.ENOENT, errno.ELOOP, errno.ENOTDIR):
                                continue
                            on_walk_error(error)
                            seen.append((path,))
                            continue
                        if record is None:
                            seen.append((path,))
                            continue
                        metadata_row, preview = record
                        changes.append(metadata_row)
                        if preview is not None:
                            previews.append((metadata_row[1], preview))
                        updated += 1
                    seen.append((path,))
                    checked += 1
                    if len(seen) >= BATCH or len(changes) >= 16 or monotonic() - last_write >= 1:
                        flush()
            flush()
            if incomplete:
                return '部分目录或文件读取失败，暂时保留此前的索引记录', 0
            with self.lock, db:
                check_active()
                removed = db.execute('DELETE FROM assets WHERE path NOT IN (SELECT path FROM seen)').rowcount
        return '', removed

    def _convert(self, folder, path, file_format, stamp):
        identity = repr((folder, path, stamp)).encode()
        row = (path, hashlib.sha256(identity).hexdigest(), file_format, *stamp)
        with self._open_file(str(Path(folder) / path)) as stream:
            if _stamp(os.fstat(stream.fileno())) != stamp:
                return None
            try:
                image = thumbnail(stream, path)
                rendered = (*features(image), png_bytes(image), None)
            except Exception as error:
                LOG.debug('Cannot render %r: %s', path, error)
                rendered = (None, None, None, None, render_error_message(error))
            if _stamp(os.fstat(stream.fileno())) != stamp:
                return None
        phash, dhash, colors, preview, error = rendered
        return (*row, phash, dhash, colors, error), preview

    def status(self):
        with self.lock, closing(self.connect()) as db:
            db.execute('BEGIN')
            total, failed = db.execute('SELECT COUNT(*), COUNT(error) FROM assets').fetchone()
            return dict(self.progress, folder=self._folder(db), indexed=total-failed, failed=failed,
                        interval=self.interval)

    def errors(self):
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(
                'SELECT path, error FROM assets WHERE error IS NOT NULL ORDER BY path LIMIT 100')]

    def gallery(self, page, size=24):
        with closing(self.connect()) as db:
            db.execute('BEGIN')
            total = db.execute('SELECT COUNT(*) FROM assets WHERE error IS NULL').fetchone()[0]
            rows = db.execute('''SELECT path, id, format FROM assets WHERE error IS NULL
                                 ORDER BY path COLLATE NOCASE, path LIMIT ? OFFSET ?''',
                              (size, (page - 1) * size))
            return dict(items=[_asset(row) for row in rows], total=total, page=page,
                        pages=max(1, math.ceil(total / size)), folder=self._folder(db))

    def thumb(self, identity):
        with closing(self.connect()) as db:
            row = db.execute('SELECT image FROM thumbnails WHERE id=?', (identity,)).fetchone()
            return row[0] if row else None

    def search(self, query, limit=60):
        phash, dhash, colors = features(query)
        phash = int.from_bytes(phash)
        dhash = int.from_bytes(dhash)
        colors = np.frombuffer(colors, dtype=np.uint8).astype(np.int16)

        def ranked(cursor):
            # Read feature records in batches. No thumbnail or NAS original is opened here.
            while rows := cursor.fetchmany(1024):
                canvas = np.frombuffer(b''.join(row['colors'] for row in rows), dtype=np.uint8)
                color_distance = np.abs(canvas.reshape(-1, 48) - colors).mean(axis=1) / 255
                for row, color in zip(rows, color_distance):
                    shape = (phash ^ int.from_bytes(row['phash'])).bit_count() / 63
                    edges = (dhash ^ int.from_bytes(row['dhash'])).bit_count() / 64
                    distance = 0.47 * shape + 0.23 * edges + 0.30 * color
                    yield distance, row['path'], row

        with closing(self.connect()) as db:
            db.execute('BEGIN')
            cursor = db.execute('SELECT path, id, format, phash, dhash, colors FROM assets WHERE error IS NULL')
            matches = heapq.nsmallest(limit, ranked(cursor))
            items = [dict(_asset(row), score=round(100 * (1 - distance), 1))
                     for distance, _, row in matches]
            return dict(items=items, folder=self._folder(db))
