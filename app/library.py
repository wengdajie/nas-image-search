"""Constrain filesystem reads to the selected folder and maintain its local index."""

import errno
import hashlib
import io
import logging
import math
import os
import re
import sqlite3
import stat
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from bisect import bisect_right
from collections import Counter, OrderedDict
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from itertools import chain, islice
from pathlib import Path, PureWindowsPath
from threading import Event, Lock, Thread
from time import monotonic, sleep, time_ns, thread_time
from weakref import ref
from tempfile import NamedTemporaryFile

from PIL import Image

from .geometry import RegionIndex, Verifier, describe
from .imaging import ImageRenderError, SUFFIXES, image_dimensions
from .matching import BLOCK_SIZE, SearchIndex, signatures


try:
    from resource import getrusage, RUSAGE_THREAD
except ImportError:  # Windows and older non-Linux hosts
    getrusage = None


LOG = logging.getLogger(__name__)
BATCH = 64
ORIGINAL_MIN_SCORE = 94.5
LOCAL_MIN_SCORE = 85.0
SCAN_WORKERS = max(1, min(2, int(os.environ.get('GALLERY_SCAN_WORKERS', '1'))))
SEARCH_REFRESH_SECONDS = 120  # Searches also include unmerged records from recent_search.

SCHEMA = '''
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS assets (
    path TEXT PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    format TEXT NOT NULL,
    mtime INTEGER NOT NULL,
    ctime INTEGER NOT NULL,
    size INTEGER NOT NULL,
    search_features BLOB,
    error TEXT,
    width INTEGER,
    height INTEGER,
    added_at INTEGER
);
CREATE TABLE IF NOT EXISTS thumbnails (
    id TEXT PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    image BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS regions (
    id TEXT PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    data BLOB NOT NULL,
    sketch BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS region_sketches (
    row_number INTEGER PRIMARY KEY, identity TEXT NOT NULL, sketch BLOB NOT NULL
);
CREATE TRIGGER IF NOT EXISTS regions_lookup_insert AFTER INSERT ON regions WHEN length(NEW.sketch)=512 BEGIN
    INSERT OR REPLACE INTO region_sketches VALUES (NEW.rowid,NEW.id,NEW.sketch);
END;
CREATE TRIGGER IF NOT EXISTS regions_lookup_delete AFTER DELETE ON regions BEGIN
    DELETE FROM region_sketches WHERE row_number=OLD.rowid;
END;
CREATE TRIGGER IF NOT EXISTS regions_lookup_update AFTER UPDATE ON regions BEGIN
    DELETE FROM region_sketches WHERE row_number=OLD.rowid;
    INSERT OR REPLACE INTO region_sketches SELECT NEW.rowid,NEW.id,NEW.sketch WHERE length(NEW.sketch)=512;
END;
CREATE TABLE IF NOT EXISTS embeddings (
    id TEXT PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    vector BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS assets_gallery ON assets(path COLLATE NOCASE) WHERE error IS NULL;
'''

# Strip the trailing run of non-slash characters to locate the basename.
# Built-in SQL functions also work for existing databases opened by older clients.
FILENAME_SQL = "lower(substr(path,length(rtrim(path,replace(path,'/','')))+1))"
FORMAT_FAMILY = "CASE format WHEN 'JPEG' THEN 'JPG' WHEN 'TIFF' THEN 'TIF' ELSE format END"
FORMAT_INDEX = f"""CREATE INDEX IF NOT EXISTS gallery_format_time ON asset_catalog(
    {FORMAT_FAMILY},COALESCE(added_at,mtime) DESC,mtime DESC,path) WHERE error IS NULL"""
CATALOG_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS asset_catalog (
    path TEXT PRIMARY KEY, id TEXT NOT NULL, format TEXT NOT NULL, mtime INTEGER NOT NULL,
    ctime INTEGER NOT NULL, size INTEGER NOT NULL, error TEXT, width INTEGER, height INTEGER,
    added_at INTEGER, missing_features INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS gallery_chronology ON asset_catalog(COALESCE(added_at,mtime) DESC,mtime DESC,path)
    WHERE error IS NULL;
CREATE INDEX IF NOT EXISTS gallery_filename ON asset_catalog({FILENAME_SQL}) WHERE error IS NULL;
CREATE INDEX IF NOT EXISTS gallery_name ON asset_catalog(path COLLATE NOCASE) WHERE error IS NULL;
CREATE INDEX IF NOT EXISTS gallery_dimensions ON asset_catalog(width,height) WHERE error IS NULL;
CREATE INDEX IF NOT EXISTS gallery_format ON asset_catalog(format) WHERE error IS NULL;
CREATE INDEX IF NOT EXISTS gallery_missing_features ON asset_catalog(id) WHERE error IS NULL AND missing_features=1;
CREATE TABLE IF NOT EXISTS asset_counts (
    id INTEGER PRIMARY KEY CHECK(id=1), indexed INTEGER NOT NULL, failed INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS gallery_format_counts (
    format TEXT PRIMARY KEY, total INTEGER NOT NULL
);
CREATE TRIGGER IF NOT EXISTS format_count_insert AFTER INSERT ON asset_catalog WHEN NEW.error IS NULL BEGIN
    INSERT INTO gallery_format_counts VALUES (NEW.format,1)
    ON CONFLICT(format) DO UPDATE SET total=total+1;
END;
CREATE TRIGGER IF NOT EXISTS format_count_delete AFTER DELETE ON asset_catalog WHEN OLD.error IS NULL BEGIN
    UPDATE gallery_format_counts SET total=total-1 WHERE format=OLD.format;
END;
CREATE TRIGGER IF NOT EXISTS format_count_update AFTER UPDATE OF format,error ON asset_catalog
WHEN NEW.format!=OLD.format OR (NEW.error IS NULL)!=(OLD.error IS NULL) BEGIN
    UPDATE gallery_format_counts SET total=total-1 WHERE format=OLD.format AND OLD.error IS NULL;
    INSERT INTO gallery_format_counts SELECT NEW.format,1 WHERE NEW.error IS NULL
    ON CONFLICT(format) DO UPDATE SET total=total+1;
END;
CREATE TRIGGER IF NOT EXISTS assets_catalog_insert AFTER INSERT ON assets BEGIN
    -- A previous application build may use REPLACE without recursive triggers.
    UPDATE asset_counts SET
        indexed=indexed-COALESCE((SELECT error IS NULL FROM asset_catalog WHERE path=NEW.path),0),
        failed=failed-COALESCE((SELECT error IS NOT NULL FROM asset_catalog WHERE path=NEW.path),0)
    WHERE id=1 AND EXISTS(SELECT 1 FROM asset_catalog WHERE path=NEW.path);
    INSERT OR REPLACE INTO asset_catalog VALUES (NEW.path,NEW.id,NEW.format,NEW.mtime,NEW.ctime,NEW.size,
        NEW.error,NEW.width,NEW.height,NEW.added_at,NEW.search_features IS NULL);
    UPDATE asset_counts SET indexed=indexed+(NEW.error IS NULL), failed=failed+(NEW.error IS NOT NULL) WHERE id=1;
END;
CREATE TRIGGER IF NOT EXISTS assets_catalog_delete AFTER DELETE ON assets BEGIN
    DELETE FROM asset_catalog WHERE path=OLD.path;
    UPDATE asset_counts SET indexed=indexed-(OLD.error IS NULL), failed=failed-(OLD.error IS NOT NULL) WHERE id=1;
END;
CREATE TRIGGER IF NOT EXISTS assets_catalog_update AFTER UPDATE ON assets BEGIN
    UPDATE asset_catalog SET path=NEW.path,id=NEW.id,format=NEW.format,mtime=NEW.mtime,ctime=NEW.ctime,
        size=NEW.size,error=NEW.error,width=NEW.width,height=NEW.height,added_at=NEW.added_at,
        missing_features=(NEW.search_features IS NULL) WHERE path=OLD.path;
    UPDATE asset_counts SET indexed=indexed+(NEW.error IS NULL)-(OLD.error IS NULL),
                            failed=failed+(NEW.error IS NOT NULL)-(OLD.error IS NOT NULL)
        WHERE id=1 AND (OLD.error IS NULL)!=(NEW.error IS NULL);
END;
"""


UPSERT = '''
INSERT OR REPLACE INTO assets(path, id, format, mtime, ctime, size, search_features, error, width, height, added_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
'''


def _linked(metadata):
    return (stat.S_ISLNK(metadata.st_mode)
            or bool(getattr(metadata, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _stamp(metadata):
    # On Windows, stat(path) and fstat(fd) can report different creation times.
    change_time = metadata.st_ctime_ns if os.name == 'posix' else 0
    return metadata.st_mtime_ns, change_time, metadata.st_size


def _linux_birth():
    # Linux statx exposes birth time even where Python's stat_result does not.
    import sys
    if sys.platform != 'linux':
        return None
    import ctypes
    import struct
    statx = getattr(ctypes.CDLL(None), 'statx', None)
    if statx is None:
        return None
    def read(directory, name):
        buffer = ctypes.create_string_buffer(256)
        if statx(directory, os.fsencode(name), 0x100, 0x800, buffer) == 0:
            if struct.unpack_from('=I',buffer)[0] & 0x800:
                seconds, nanos = struct.unpack_from('=qI',buffer,80)
                return seconds * 10**9 + nanos
        return None
    return read


_birth_time = _linux_birth()


def _arrival(directory, name, metadata):
    birth = getattr(metadata, 'st_birthtime_ns', None)
    if not birth and _birth_time:
        birth = _birth_time(directory, name)
    # On older Linux kernels ctime is metadata change time, never scan time.
    return birth or metadata.st_ctime_ns or metadata.st_mtime_ns


def render_error_message(error):
    if isinstance(error, ImageRenderError):
        return str(error)
    if isinstance(error, MemoryError):
        return '文件超出当前内存可处理范围'
    return '无法读取或生成缩略图，请检查文件格式及文件完整性'


def _asset(path, identity, file_format):
    return {'path': path, 'name': path.rsplit('/', 1)[-1],
            'format': file_format, 'thumbnail': f'/api/thumb/{identity}'}


def scoped_folder(root, folder):
    target = root
    for part in Path(folder).parts:
        target /= part
        metadata = target.lstat()
        if _linked(metadata) or not stat.S_ISDIR(metadata.st_mode):
            raise ValueError('请使用共享目录下的普通文件夹')
    if not target.is_dir():
        raise ValueError('共享目录不可用')
    return target

@contextmanager
def open_scoped_directory(root, relative):
    if os.name == 'posix':
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
        directory = os.open(root, flags)
        try:
            for part in Path(relative).parts:
                child = os.open(part, flags, dir_fd=directory)
                os.close(directory)
                directory = child
            yield directory
        finally:
            os.close(directory)
    else:
        yield scoped_folder(root, relative)

def open_scoped_file(root, relative):
    path = Path(relative)
    with open_scoped_directory(root, str(path.parent)) as directory:
        if os.name == 'posix':
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            stream = os.fdopen(fd, 'rb')
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                stream.close()
                raise OSError('Expected a regular file')
            return stream
        file = directory / path.name
        metadata = file.lstat()
        if _linked(metadata) or not stat.S_ISREG(metadata.st_mode):
            raise OSError('Expected a regular file')
        return file.open('rb')


def _region_budget():
    # Cap the optional resident index independently from the mapped fallback.
    # Keep headroom for decoding, search signatures, and snapshot refresh.
    mib = 1024 * 1024
    limits = [int(os.getenv('GALLERY_REGION_CACHE_MB', '144'))]
    for file in ('/sys/fs/cgroup/memory.max','/sys/fs/cgroup/memory/memory.limit_in_bytes'):
        try:
            limits.append(int(Path(file).read_text()) // mib - 600)
        except (OSError, ValueError):
            pass
    return max(0,min(144,*limits)) * mib


class Library:
    def __init__(self, source, data, default_folder='.', interval=300, source_id='', thumbnails=None):
        self.source = Path(source).resolve()
        self.source_id = source_id
        data = Path(data).resolve()
        if data.is_relative_to(self.source) or self.source.is_relative_to(data):
            raise ValueError('图库与索引数据目录必须分开')
        data.mkdir(parents=True, exist_ok=True)
        self.db_path = data / 'gallery.sqlite3'
        self.thumbnails = Path(thumbnails).resolve() if thumbnails else None
        self.sync_thumbnails = self.thumbnails is not None
        if self.thumbnails:
            if any(self.thumbnails.is_relative_to(root) or root.is_relative_to(self.thumbnails)
                   for root in (self.source, data)):
                raise ValueError('缩略图目录必须与图库和索引目录分开')
            self.thumbnails.mkdir(parents=True, exist_ok=True)
        self.folder = self._normalize(default_folder)
        mount_name = source_id.replace('\\', '/').rstrip('/').rsplit('/', 1)[-1]
        self.folder_label = (mount_name or '共享根目录') if self.folder == '.' else self.folder
        self.interval = interval
        self.lock = Lock()
        self.uploads = OrderedDict()
        from .scan_worker import ScanDecoder
        self.decoder = ScanDecoder() if Path('/proc/self/statm').is_file() else None
        self.search_lock = Lock()
        self.delta_lock = Lock()
        self.recent_search = {}
        self.search_revision = 0
        self.last_invalidation = 0
        self.cached_revision = -1
        self.search_cached_at = 0.0
        self.search_refresh = Event()
        self.search_active = Event()
        self.search_background = False
        self.search_index = None
        self.gallery_warmed = False
        self.region_features = OrderedDict()
        self.region_misses = ()
        self.region_confirmation = None
        self.region_features_lock = Lock()
        self.region_index = None
        self.region_cached_revision = -1
        self.region_loaded = 0
        self.region_complete = False
        self.region_backfill_done = False
        self.scan_pending = False
        self.upload_only = False
        self.scan_completed_at = 0.0
        self.scan_issues = []
        self.progress = dict(running=False, status='idle', checked=0, updated=0,
                             indexed=0, failed=0, phase='idle', pending=0, rate=None, started_at=None,
                             removed=0, finished_at=None, message='', scan_failures=0)
        scope_id = hashlib.sha256(os.fsencode(str(self.source) + '\n' + source_id)).hexdigest()
        with closing(self.connect()) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript(SCHEMA)
            columns = {row['name'] for row in db.execute('PRAGMA table_info(assets)')}
            if 'search_features' not in columns:
                db.execute('ALTER TABLE assets ADD COLUMN search_features BLOB')
            for column in ('width', 'height', 'added_at'):
                if column not in columns:
                    db.execute(f'ALTER TABLE assets ADD COLUMN {column} INTEGER')
            db.executescript(CATALOG_SCHEMA)
            db.execute('CREATE TABLE IF NOT EXISTS region_versions(block INTEGER PRIMARY KEY,version INTEGER NOT NULL)')
            for action,row in [('INSERT','NEW'),('UPDATE','NEW'),('DELETE','OLD')]:
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS region_revision_{action} AFTER {action} ON region_sketches BEGIN
                           INSERT INTO region_versions VALUES ({row}.row_number / {RegionIndex.block_size},1)
                           ON CONFLICT(block) DO UPDATE SET version=version+1;
                           END""")
            db.execute('CREATE TABLE IF NOT EXISTS search_blocks(block INTEGER PRIMARY KEY,version INTEGER NOT NULL)')
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS search_blocks_details
                        AFTER UPDATE OF added_at,mtime,width,height ON assets
                        WHEN OLD.added_at IS NOT NEW.added_at OR OLD.mtime IS NOT NEW.mtime
                          OR OLD.width IS NOT NEW.width OR OLD.height IS NOT NEW.height BEGIN
                        INSERT INTO search_blocks VALUES (NEW.rowid / {BLOCK_SIZE},1)
                        ON CONFLICT(block) DO UPDATE SET version=version+1; END""")
            for event, row in [('INSERT', 'NEW'), ('DELETE', 'OLD'), ('UPDATE OF search_features,error,path,format,id', 'NEW')]:
                name = event.split()[0].lower()
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS search_blocks_{name} AFTER {event} ON assets BEGIN
                           INSERT INTO search_blocks VALUES ({row}.rowid / {BLOCK_SIZE},1)
                           ON CONFLICT(block) DO UPDATE SET version=version+1; END""")
            with db:
                db.execute('BEGIN IMMEDIATE')
                counts = db.execute('SELECT indexed, failed FROM asset_counts WHERE id=1').fetchone()
                if counts is None:
                    # Read the legacy wide table once. Subsequent listings and scans read only metadata.
                    db.execute("""INSERT INTO asset_catalog
                                  SELECT path,id,format,mtime,ctime,size,error,width,height,added_at,search_features IS NULL
                                  FROM assets NOT INDEXED""")
                    db.execute("""INSERT INTO asset_counts
                                  SELECT 1,COUNT(*)-COUNT(error),COUNT(error) FROM asset_catalog""")
            settings = dict(db.execute('SELECT name, value FROM settings'))
            if settings.get('source') != scope_id or settings.get('folder') != self.folder:
                with db:
                    db.execute('DELETE FROM assets')
                    db.execute('DELETE FROM settings')
                    db.executemany('INSERT INTO settings VALUES (?, ?)',
                                   [('source', scope_id), ('folder', self.folder)])
            with db:
                db.execute("INSERT OR IGNORE INTO settings VALUES ('search_namespace',lower(hex(randomblob(16))))")
                self.search_namespace = db.execute("SELECT value FROM settings WHERE name='search_namespace'").fetchone()[0]
            self.search_loaded_count = 0
            self._publish_counts(db)
            self.format_index_ready = bool(db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name='gallery_format_time'").fetchone())
            if not self.progress['indexed'] and not self.format_index_ready:
                db.execute(FORMAT_INDEX)
                self.format_index_ready = True

    def _publish_counts(self, db, **progress):
        counts = db.execute('SELECT indexed, failed FROM asset_counts WHERE id=1').fetchone()
        with self.lock:
            self.progress.update(indexed=counts['indexed'], failed=counts['failed'], **progress)

    @staticmethod
    def _format_counts(db):
        counts = dict(db.execute('SELECT format,total FROM gallery_format_counts'))
        indexed = db.execute('SELECT indexed FROM asset_counts WHERE id=1').fetchone()[0]
        return counts if sum(counts.values()) == indexed else None

    def _seed_format_counts(self, index):
        # Upgrade existing volumes from the already loaded search metadata.
        # Never publish counts from an incomplete or stale snapshot.
        with closing(self.connect()) as db, db:
            if self._format_counts(db) is not None:
                return
            counts = Counter(fmt for block in index.blocks.values() for fmt in block.assets.formats)
            db.execute('BEGIN IMMEDIATE')
            if (index.versions != dict(db.execute('SELECT block,version FROM search_blocks'))
                    or sum(counts.values()) != db.execute('SELECT indexed FROM asset_counts WHERE id=1').fetchone()[0]):
                return
            db.execute('DELETE FROM gallery_format_counts')
            db.executemany('INSERT INTO gallery_format_counts VALUES (?,?)', counts.items())

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        # REPLACE deletes the old row before inserting its new version.
        db.execute('PRAGMA recursive_triggers=ON')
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

    def _folder_path(self, folder):
        return scoped_folder(self.source, folder)

    def open_directory(self, relative):
        return open_scoped_directory(self.source, relative)

    def _open_file(self, relative):
        return open_scoped_file(self.source, relative)

    def start(self):
        self.search_background = True
        Thread(target=self._search_worker, daemon=True, name='search-cache').start()
        self.search_refresh.set()
        Thread(target=self._region_worker, daemon=True, name='local-pattern-cache').start()
        Thread(target=self._initial_scan, daemon=True, name='library-initial-scan').start()
        if self.interval > 0:
            Thread(target=self._periodic, daemon=True, name='library-schedule').start()

    def _search_worker(self):
        while True:
            self.search_refresh.wait()
            self.search_refresh.clear()
            try:
                # An initial load may itself be awaited by the search request.
                if self.search_index is not None:
                    self._wait_for_search()
                index, _ = self._current_search_index(throttle=True)
                if index is not None and not self.gallery_warmed:
                    with closing(self.connect()) as db:
                        index.warm_gallery(db)
                    self.gallery_warmed = all(b.assets.details is not None for b in index.blocks.values())
            except Exception:
                LOG.exception('Failed to refresh the image search cache')

    def _initial_scan(self):
        # Stagger cache warmup and image decoding on memory-limited NAS hosts.
        # On rotational disks an existing large index can take several minutes
        # to read. Don't start a competing full directory walk partway through.
        deadline = monotonic() + min(1200, 120 + self.progress['indexed'] / 650)
        while self.region_index is None and monotonic() < deadline:
            sleep(.5)
        if not self.format_index_ready:
            # Upgrade existing volumes after the HTTP service is available.
            try:
                with closing(self.connect()) as db:
                    db.execute('PRAGMA temp_store=FILE')
                    db.execute(FORMAT_INDEX)
                    self.format_index_ready = True
            except sqlite3.Error:
                LOG.exception('Could not build gallery format index')
        self.scan()

    def _warm_matcher(self):
        # Fault in the PNG decoder, ORB and RANSAC before the first interactive
        # request. Use a small generated texture, never customer material.
        from .imaging import png_bytes, search_images
        sample = Image.effect_noise((360,240), 55).convert('RGB')
        thumbnail, analysis = search_images(io.BytesIO(png_bytes(sample)), 'warmup.png', interactive=True)
        packed, _ = describe(analysis)
        if packed:
            Verifier(packed).score(packed)
        self.search_index.search(thumbnail, 1, original=True, minimum=ORIGINAL_MIN_SCORE)

    def _region_worker(self):
        last_update = 0
        published_revision = -1
        while True:
            if self.search_index is None or self.search_active.is_set():
                sleep(.2)
                continue
            try:
                self._backfill_region_sketches()
                now = monotonic()
                refresh_after = 180 if self.region_complete else 90
                finished = self.region_backfill_done and not self.region_complete
                if (finished or self.region_index is None or now - last_update >= refresh_after) and (
                        finished or published_revision != self.search_revision or not self.region_complete):
                    revision = self.search_revision
                    with closing(self.connect()) as db, self._yield_during_reads(db):
                        db.execute('BEGIN')
                        updated = RegionIndex.cached(db, self.db_path.parent / 'region-cache',
                                                     self.search_namespace, self.region_index,
                                                     budget=_region_budget())
                    if self.region_index is None and len(updated.rows) >= 4096:
                        try:
                            self._warm_matcher()
                        except Exception:
                            LOG.warning('Search warmup skipped', exc_info=True)
                    self.region_index = updated
                    self.region_loaded = len(self.region_index.rows)
                    self.region_complete = self.region_backfill_done
                    published_revision = revision
                    last_update = monotonic()
            except Exception:
                LOG.exception('Failed to update local image regions')
                sleep(20)
            sleep(20 if self.region_complete else .15)

    def _backfill_region_sketches(self):
        if self.region_backfill_done:
            return
        with closing(self.connect()) as db:
            row = db.execute("SELECT value FROM settings WHERE name='region_backfill_v1'").fetchone()
            marker = row[0] if row else '0'
            if marker == 'complete':
                self.region_backfill_done = True
                return
            # Read outside a write transaction, then commit only compact sketches.
            # New writes and deletes are kept in sync by the regions triggers.
            rows = db.execute('SELECT rowid,id,sketch FROM regions WHERE rowid>? ORDER BY rowid LIMIT 512',
                              (int(marker),)).fetchall()
            value = str(rows[-1][0]) if rows else 'complete'
            with db:
                db.executemany('INSERT OR IGNORE INTO region_sketches VALUES (?,?,?)',
                               (tuple(row) for row in rows if len(row[2]) == 512))
                db.execute("INSERT OR REPLACE INTO settings VALUES ('region_backfill_v1',?)", (value,))
            self.region_backfill_done = not rows

    def _periodic(self):
        while True:
            sleep(self.interval)
            remaining = self.interval - (monotonic() - self.scan_completed_at)
            if remaining > 0:
                sleep(remaining)
            self.scan()

    def _wait_for_search(self):
        # Release the disk to interactive searches between scan batches.
        deadline = monotonic() + 5
        while self.search_active.is_set() and monotonic() < deadline:
            sleep(.05)

    @contextmanager
    def _yield_during_reads(self, db):
        # Long SELECTs and TEMP-only writes can run for minutes without
        # returning to Python. Never pause a writer of the main database.
        def checkpoint():
            self._wait_for_search()
            return 0

        db.set_progress_handler(checkpoint, 8192)
        try:
            yield
        finally:
            db.set_progress_handler(None, 0)

    def note_upload(self, folder, name):
        path = (Path(folder) / name).as_posix()
        with self.lock:
            self.uploads[path] = time_ns()
            if len(self.uploads) > 2048:
                self.uploads.popitem(last=False)
                self.scan_pending = True
            if not self.progress['running']:
                self._launch_scan(False, upload_only=True)

    def scan(self, *, manual=False, queue=False):
        with self.lock:
            if self.progress['running']:
                if queue or self.upload_only:
                    self.scan_pending = True
                return False
            self._launch_scan(manual)
        return True

    def _launch_scan(self, manual, *, upload_only=False):
        self.upload_only = upload_only
        self.scan_issues.clear()
        self.progress.update(running=True, status='scanning', phase='prepare', checked=0, updated=0,
                             discovered=0, to_process=None, processed=0,
                             pending=0, rate=None, started_at=datetime.now(timezone.utc).isoformat(),
                             removed=0, finished_at=None, message='', scan_failures=0)
        Thread(target=self._run_scan, args=(manual, upload_only), daemon=True, name='library-scan').start()

    def _run_scan(self, manual, upload_only=False):
        if self.search_background and hasattr(os, 'nice'):
            try:
                os.nice(3)
            except OSError:
                pass
        try:
            issue, removed = self._index(self.folder, manual, upload_only=upload_only)
            with self.lock:
                self.progress['phase'] = 'finalize'
            if self.sync_thumbnails and not upload_only:
                self._sync_thumbnail_files()
                self.sync_thumbnails = False
            if not upload_only:
                self._upgrade_search_features()
            if not self.search_background:
                self._current_search_index()
            state = dict(status='partial' if issue else 'complete', message=issue, removed=removed)
        except (PermissionError, FileNotFoundError, NotADirectoryError) as error:
            self._scan_issue(error, '.')
            state = dict(status='failed', message=self.scan_issues[0]['error'])
        except sqlite3.Error:
            LOG.exception('Database error during scan for %r', self.folder)
            state = dict(status='failed', message='索引数据库读写失败，已保留已提交的进度，请检查容器日志和磁盘空间')
        except Exception:
            LOG.exception('Library scan failed for %r', self.folder)
            state = dict(status='failed', message='扫描失败，请检查共享目录的挂载和读取权限')
        with self.lock:
            if not upload_only:
                self.scan_completed_at = monotonic()
            self.upload_only = False
            self.progress.update(state, phase='idle', pending=0, running=False,
                                 finished_at=datetime.now(timezone.utc).isoformat())
            self.search_refresh.set()
            if self.scan_pending:
                self.scan_pending = False
                self._launch_scan(False)
            elif self.uploads and state['status'] != 'failed':
                self._launch_scan(False, upload_only=True)

    def _scan_issue(self, error, path):
        if isinstance(error, PermissionError):
            message = '读取权限不足，请检查图库目录的读取和遍历权限'
        elif isinstance(error, (FileNotFoundError, NotADirectoryError)):
            message = '图库路径不可用，请检查项目挂载路径'
        elif isinstance(error, UnicodeError):
            message = '文件名无法编码为 UTF-8'
        else:
            message = '读取失败，请查看容器日志'
        with self.lock:
            self.progress['scan_failures'] += 1
            if len(self.scan_issues) < 20:
                self.scan_issues.append(dict(path=path, error=message))
        LOG.warning('Cannot read %r: %s', path, error)

    def scan_errors(self):
        with self.lock:
            return list(self.scan_issues)

    def _scan_files(self, root, on_error):
        pending = ['.']
        while pending:
            folder = pending.pop()
            prefix = '' if folder == '.' else folder + '/'
            try:
                with open_scoped_directory(root, folder) as directory, os.scandir(directory) as entries:
                    for item in entries:
                        path = prefix + item.name
                        try:
                            if item.is_dir(follow_symlinks=False):
                                if item.name not in ('@eaDir', '#recycle'):
                                    pending.append(path)
                                continue
                            suffix = Path(item.name).suffix.lower()
                            if suffix not in SUFFIXES:
                                continue
                            path.encode('utf-8')
                            metadata = item.stat(follow_symlinks=False)
                            if not _linked(metadata) and stat.S_ISREG(metadata.st_mode):
                                yield path, suffix, (*_stamp(metadata), _arrival(directory, item.name, metadata))
                        except FileNotFoundError:
                            continue
                        except (OSError, UnicodeError) as error:
                            on_error(error, path)
            except (OSError, ValueError) as error:
                on_error(error, folder)

    def _repair_arrivals(self, db):
        # One-time correction limited to the legacy daily view, no image decoding.
        if db.execute("SELECT 1 FROM settings WHERE name='nas_arrivals_v1'").fetchone():
            return
        cutoff = time_ns() - 8 * 86400 * 10**9
        with self._yield_during_reads(db):
            db.execute("""CREATE TEMP TABLE repair_dates AS
                SELECT min(s.arrived,a.added_at) AS stamp,a.path,a.id FROM asset_catalog a
                CROSS JOIN scan_seen s ON s.path=a.path
                WHERE a.error IS NULL AND COALESCE(a.added_at,a.mtime)>=?
                AND s.arrived>0 AND s.arrived<a.added_at AND s.ctime=a.ctime
                AND (a.added_at+28800000000000)/86400000000000 != (s.arrived+28800000000000)/86400000000000""",
                       (cutoff,))
        last = 0
        while rows := db.execute('SELECT rowid,* FROM repair_dates WHERE rowid>? ORDER BY rowid LIMIT 64',
                                 (last,)).fetchall():
            self._wait_for_search()
            with db:
                db.executemany('UPDATE assets SET added_at=? WHERE path=? AND id=?',(r[1:] for r in rows))
            self.search_revision += 1
            last = rows[-1][0]
        with db:
            db.execute("INSERT OR REPLACE INTO settings VALUES ('nas_arrivals_v1','done')")
            db.execute('DROP TABLE repair_dates')

    @staticmethod
    def _compare_scan(db, manual, upload_only):
        # A scheduled pass normally needs only a handful of the 64-byte IDs.
        # Keep rowids until a change is found. Both SELECTs run in one snapshot.
        # Manual repairs need every ID to check region coverage, so copy them
        # inline in that case. Reference has no affinity to preserve both types.
        db.execute("""CREATE TEMP TABLE scan_previous(
            path TEXT PRIMARY KEY,mtime INTEGER,ctime INTEGER,size INTEGER,
            failed INTEGER,added_at INTEGER,reference) WITHOUT ROWID""")
        if not upload_only:
            db.execute("""INSERT INTO scan_previous
                SELECT path,mtime,ctime,size,error IS NOT NULL,added_at,
                       CASE WHEN ? THEN id ELSE rowid END
                FROM asset_catalog NOT INDEXED""", (manual,))
        db.execute("""CREATE TEMP TABLE scan_work AS
            SELECT s.path,s.suffix,s.mtime,s.ctime,s.size,p.added_at,p.mtime AS old_mtime,
                   CASE WHEN :manual THEN p.reference
                        WHEN p.reference IS NOT NULL THEN
                            (SELECT id FROM asset_catalog WHERE rowid=p.reference AND path=s.path)
                   END AS id,
                   p.reference IS NOT NULL AND p.added_at IS NULL AND p.mtime=s.mtime
                   AND p.ctime=s.ctime AND p.size=s.size AND NOT p.failed AS metadata_only,s.arrived
            FROM scan_seen s LEFT JOIN scan_previous p USING(path)
            WHERE p.reference IS NULL OR p.mtime IS NOT s.mtime OR p.ctime IS NOT s.ctime
               OR p.size IS NOT s.size OR p.added_at IS NULL
               OR (:manual AND (p.failed OR NOT EXISTS(
                   SELECT 1 FROM regions WHERE id=p.reference)))""", dict(manual=manual))
        db.execute('DROP TABLE scan_previous')

    @staticmethod
    def _scan_work(db):
        # Finish each SELECT before decoding or writing. A cursor open across
        # batches can pin an obsolete WAL snapshot when other services commit.
        last = 0
        while rows := db.execute(
                'SELECT rowid,* FROM scan_work WHERE rowid>? ORDER BY rowid LIMIT 256', (last,)).fetchall():
            last = rows[-1][0]
            for row in rows:
                yield row[1:]

    @staticmethod
    def _commit_scan_batch(db, changes, details, previews, regions):
        # Acquire the writer before performing any updates. All four tables
        # advance together even when another task briefly holds the writer.
        for attempt in range(4):
            try:
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    db.executemany(UPSERT, changes)
                    db.executemany('UPDATE assets SET width=?, height=?, added_at=? WHERE id=?', details)
                    db.executemany('INSERT INTO thumbnails VALUES (?, ?)', previews)
                    db.executemany('INSERT INTO regions VALUES (?, ?, ?)', regions)
                return
            except sqlite3.OperationalError as error:
                code = getattr(error, 'sqlite_errorcode', 0) & 255
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or attempt == 3:
                    raise
                sleep(.25 * 2**attempt)

    def _index(self, folder, manual, *, upload_only=False):
        root = self._folder_path(folder)
        incomplete = False

        def on_walk_error(error, path):
            nonlocal incomplete
            incomplete = True
            self._scan_issue(error, path)

        with ExitStack() as stack:
            db = stack.enter_context(closing(self.connect()))
            decoder = self.decoder
            pool = stack.enter_context(ThreadPoolExecutor(max_workers=SCAN_WORKERS, thread_name_prefix='scan-image'))
            db.execute('PRAGMA temp_store=FILE')
            db.execute('PRAGMA temp.cache_size=-12288')
            db.execute("""CREATE TEMP TABLE scan_seen(
                          path TEXT PRIMARY KEY,suffix TEXT,mtime INTEGER,ctime INTEGER,size INTEGER,arrived INTEGER) WITHOUT ROWID""")
            with self.lock:
                self.progress.update(phase='discover', discovered=0, to_process=None, processed=0)
            entries = iter(()) if upload_only else self._scan_files(root, on_walk_error)
            discovered = 0
            while True:
                self._wait_for_search()
                batch = list(islice(entries, 2048))
                if not batch:
                    break
                with db:
                    db.executemany('INSERT OR IGNORE INTO scan_seen VALUES (?,?,?,?,?,?)',
                                   ((path, suffix, *stamp) for path, suffix, stamp in batch))
                discovered += len(batch)
                with self.lock:
                    self.progress.update(discovered=discovered, checked=discovered)
            with self.lock:
                self.progress['phase'] = 'compare'
            # Keep comparison I/O in a path-ordered temporary table. Reading
            # the compact catalog once avoids random lookups for every source entry.
            self._wait_for_search()
            with db, self._yield_during_reads(db):
                self._compare_scan(db, manual, upload_only)
            if not upload_only and not incomplete:
                self._repair_arrivals(db)
            work_total = db.execute('SELECT count(*) FROM scan_work').fetchone()[0]
            writer = stack.enter_context(closing(self.connect()))
            # Retain frequently modified B-tree pages across batches without
            # enlarging the per-request caches used by the web server.
            writer.execute('PRAGMA cache_size=-12288')
            writer.execute('PRAGMA wal_autocheckpoint=4096')

            replaced = {}
            jobs = {}
            changes = []
            details = []
            previews = []
            regions = []
            checked, updated, flushed_at = discovered, 0, 0
            processed = 0
            started = monotonic()
            last_write = monotonic()

            def flush():
                nonlocal last_write, flushed_at
                if self.thumbnails:
                    for identity, image in previews:
                        self._save_thumbnail(identity, image)
                if changes or details:
                    self._commit_scan_batch(writer, changes, details, previews, regions)
                    with self.delta_lock:
                        self.search_revision += 1
                        for row in changes:
                            self.recent_search[row[0]] = dict(path=row[0], id=row[1], format=row[2],
                                                              search_features=row[6], revision=self.search_revision)
                        backlog = len(self.recent_search)
                    if backlog >= BLOCK_SIZE:
                        self._current_search_index()
                    elif not self.search_index or monotonic() - self.search_cached_at >= SEARCH_REFRESH_SECONDS:
                        self.search_refresh.set()
                if self.thumbnails:
                    for path, identity, *_ in changes:
                        old_id = replaced.pop(path, None)
                        if old_id and old_id != identity:
                            (self.thumbnails / (old_id + '.png')).unlink(missing_ok=True)
                rate = round(processed / max(monotonic() - started, 1), 1)
                self._publish_counts(writer, checked=checked, updated=updated, pending=len(jobs),
                                     processed=processed, rate=rate)
                flushed_at = processed
                changes.clear()
                details.clear()
                previews.clear()
                regions.clear()
                last_write = monotonic()

            def consume_completed():
                nonlocal updated
                ready, _ = wait(jobs, return_when=FIRST_COMPLETED)
                for future in ready:
                    path = jobs.pop(future)
                    try:
                        record = future.result()
                    except OSError as error:
                        replaced.pop(path, None)
                        if error.errno not in (errno.ENOENT, errno.ELOOP, errno.ENOTDIR):
                            on_walk_error(error, path)
                        continue
                    if record is None:
                        replaced.pop(path, None)
                        continue
                    metadata_row, preview, region = record
                    changes.append(metadata_row)
                    if preview is not None:
                        previews.append((metadata_row[1], preview))
                        regions.append((metadata_row[1], *region))
                    updated += 1

            with self.lock:
                if upload_only:
                    work_total = len(self.uploads)
                self.progress.update(phase='index', to_process=work_total)

            def work():
                # Newly uploaded files can arrive after discovery. Give them
                # priority and protect them from the final stale-file sweep.
                for row in chain(self._scan_work(db), (None,)):
                    while True:
                        with self.lock:
                            if not self.uploads:
                                break
                            path, uploaded = self.uploads.popitem(last=False)
                        try:
                            with self._open_file(str(Path(folder) / path)) as stream:
                                stamp = _stamp(os.fstat(stream.fileno()))
                        except OSError as exc:
                            on_walk_error(exc, path)
                            continue
                        with db:
                            db.execute('INSERT OR REPLACE INTO scan_seen VALUES (?,?,?,?,?,?)',
                                       (path, Path(path).suffix.lower(), *stamp, uploaded))
                        yield (path, Path(path).suffix.lower(), *stamp, None, None, None, False, uploaded), uploaded
                    if row is not None:
                        yield row, None

            priority = set()
            for row, uploaded in work():
                path, suffix, mtime, ctime, size, old_added, old_mtime, identity, metadata_only, arrived = row
                if path in priority:
                    continue
                if uploaded is not None:
                    priority.add(path)
                self._wait_for_search()
                stamp = (mtime, ctime, size)
                if not metadata_only:
                    # Edits to an existing NAS file do not turn it into a new arrival.
                    added_at = old_added or arrived
                    if identity and self.thumbnails:
                        replaced[path] = identity
                    job = pool.submit(self._convert, folder, path, suffix[1:].upper(), stamp, added_at, decoder)
                    jobs[job] = path
                    if len(jobs) >= SCAN_WORKERS * 6:
                        consume_completed()
                else:
                    dimensions = None, None
                    try:
                        with self._open_file(str(Path(folder) / path)) as stream:
                            dimensions = self._read_dimensions(stream, path)
                    except OSError as error:
                        on_walk_error(error, path)
                    else:
                        details.append((*dimensions, arrived, identity))
                processed += 1
                if len(changes) >= BATCH or len(details) >= BATCH or monotonic() - last_write >= 10:
                    flush()
                elif processed - flushed_at >= 1024:
                    with self.lock:
                        self.progress.update(processed=processed, pending=len(jobs))
                    flushed_at = processed
            while jobs:
                consume_completed()
                if len(changes) >= BATCH or monotonic() - last_write >= 10:
                    flush()
            flush()

            if incomplete:
                first = self.scan_issues[0]
                if first['path'] == '.' and not checked:
                    return first['error'], 0
                return '部分目录或文件读取失败，暂时保留此前的索引记录', 0
            # Only a complete directory walk can establish that a file was deleted.
            if upload_only:
                return '', 0
            removed = 0
            with db:
                db.execute("""CREATE TEMP TABLE removed_files AS SELECT path,id FROM asset_catalog a
                              WHERE NOT EXISTS(SELECT 1 FROM scan_seen s WHERE s.path=a.path)""")
                removed = db.execute('DELETE FROM assets WHERE path IN (SELECT path FROM removed_files)').rowcount
            if removed:
                with self.delta_lock:
                    self.search_revision += 1
                    self.last_invalidation = self.search_revision
                self._publish_counts(db)
                if self.thumbnails:
                    for identity, in db.execute('SELECT id FROM removed_files'):
                        (self.thumbnails / (identity + '.png')).unlink(missing_ok=True)
        return '', removed

    def _save_thumbnail(self, identity, image):
        target = self.thumbnails / (identity + '.png')
        with NamedTemporaryFile(dir=self.thumbnails, suffix='.tmp', delete=False) as output:
            temporary = Path(output.name)
            try:
                output.write(image)
                output.close()
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)

    def _sync_thumbnail_files(self):
        with closing(self.connect()) as db:
            missing = {bytes.fromhex(row[0]) for row in db.execute('SELECT id FROM thumbnails')}
            with os.scandir(self.thumbnails) as entries:
                for entry in entries:
                    identity, ext = os.path.splitext(entry.name)
                    if ext != '.png' or len(identity) != 64 or not entry.is_file(follow_symlinks=False):
                        continue
                    try:
                        missing.discard(bytes.fromhex(identity))
                    except ValueError:
                        continue
            while missing:
                identities = [missing.pop().hex() for _ in range(min(BATCH, len(missing)))]
                marks = ','.join('?' for _ in identities)
                for identity, image in db.execute(f'SELECT id,image FROM thumbnails WHERE id IN ({marks})', identities):
                    self._save_thumbnail(identity, image)

    def _upgrade_search_features(self):
        # Reuse the 100px previews when upgrading a volume from the original index.
        with closing(self.connect()) as db:
            last_id = ''
            while batch := db.execute("""SELECT asset_catalog.id, thumbnails.image
                                          FROM asset_catalog INDEXED BY gallery_missing_features
                                          LEFT JOIN thumbnails USING (id)
                                          WHERE asset_catalog.id > ? AND asset_catalog.error IS NULL
                                            AND missing_features=1
                                          ORDER BY asset_catalog.id LIMIT ?""", (last_id, BATCH)).fetchall():
                last_id = batch[-1]['id']
                updates = []
                for identity, preview in batch:
                    try:
                        with Image.open(io.BytesIO(preview), formats=('PNG',)) as image:
                            updates.append((signatures(image.convert('RGB')).tobytes(), None, identity))
                    except (OSError, ValueError):
                        updates.append((None, '缩略图缓存损坏，请扫描更新', identity))
                with db:
                    db.executemany('UPDATE assets SET search_features=?, error=? WHERE id=?', updates)
                with self.delta_lock:
                    self.search_revision += 1
                    self.last_invalidation = self.search_revision
                self._publish_counts(db)

    @staticmethod
    def _read_dimensions(stream, path):
        try:
            return image_dimensions(stream, path)
        except Exception as error:
            LOG.debug('Cannot read dimensions for %r: %s', path, error)
            return None, None

    def _convert(self, folder, path, file_format, stamp, added_at, decoder=None):
        identity = repr((folder, path, stamp)).encode()
        row = (path, hashlib.sha256(identity).hexdigest(), file_format, *stamp)
        dimensions = None, None
        try:
            if decoder:
                # Even metadata probes can allocate large buffers. Keep all
                # scan decoding inside the capped process with one file open.
                dimensions, blobs = decoder.convert(self.source, Path(folder) / path, stamp)
            else:
                from .scan_worker import render
                with self._open_file(str(Path(folder) / path)) as stream:
                    if _stamp(os.fstat(stream.fileno())) != stamp:
                        return None
                    dimensions = self._read_dimensions(stream, path)
                    blobs = render(stream, path, dimensions)
                    if _stamp(os.fstat(stream.fileno())) != stamp:
                        return None
            descriptor, preview, packed, sketch = blobs
            region, error = (packed, sketch), None
        except Exception as exc:
            if isinstance(exc, OSError) and exc.errno:
                raise
            LOG.debug('Cannot render %r: %s', path, exc)
            descriptor, preview, region, error = None, None, (b'', b''), render_error_message(exc)
        return (*row, descriptor, error, *dimensions, added_at), preview, region

    def status(self):
        index = self.region_index
        compact = getattr(index, 'compact', {})
        with self.lock:
            return dict(self.progress, region_distinct=getattr(index,'distinct',None),
                        region_cache_bytes=sum(v[3].nbytes for v in compact.values()), filename_ready=self.gallery_warmed,
                        search_ready=self.search_index is not None, search_loaded=self.search_loaded_count,
                        region_loaded=self.region_loaded, region_complete=self.region_complete,
                        folder=self.folder, folder_label=self.folder_label, interval=self.interval)

    def errors(self):
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(
                'SELECT path, error FROM asset_catalog WHERE error IS NOT NULL ORDER BY path LIMIT 100')]

    @staticmethod
    def _sku_term(term):
        return (re.fullmatch(r'[A-Za-z0-9_-]+',term) and re.search('[A-Za-z]',term)
                and re.search('[0-9]',term))

    @staticmethod
    def _candidate_query(query):
        # Remove the TEXT affinity so SQLite can seek the expression index.
        # Without unary + it scans every basename even for one candidate.
        return query + f' AND {FILENAME_SQL} IN (SELECT +name FROM matched_names)'

    def _filename_candidates(self, db, filename, mode, matches=None):
        """Probe the resident UTF-8 basenames, then verify exact terms in SQLite."""
        index = self.search_index
        if index is None or not self.search_background:
            return None
        # The block versions and the catalog must refer to the same read transaction.
        if (index.versions != dict(db.execute('SELECT block,version FROM search_blocks'))
                or sum(len(block.assets) for block in index.blocks.values()) !=
                db.execute('SELECT indexed FROM asset_counts WHERE id=1').fetchone()[0]):
            return None
        term = max(filename.split(),key=len) if mode == 'auto' else filename
        needle = term.encode('utf8').lower()
        pattern = None
        if mode == 'auto' and self._sku_term(term):
            needle = needle.translate(None,b'_-')
            pattern = re.compile(b'[-_ ]*'.join(bytes([c]) for c in needle))
        candidates = set()
        for block in index.blocks.values():
            assets = block.assets
            names = assets.names.lower()
            if pattern and needle not in names.translate(None,b'_- '):
                continue
            start = 0
            while start < len(names):
                if pattern:
                    match = pattern.search(names,start)
                    if not match:
                        break
                    found,stop = match.span()
                else:
                    found = names.find(needle,start)
                    if found < 0:
                        break
                    stop = found + len(needle)
                slot = bisect_right(assets.offsets,found)-1
                start = assets.offsets[slot+1]
                if stop <= start:  # Never join a suffix and the next file's prefix.
                    candidates.add(names[assets.offsets[slot]:start].decode('utf8'))
                    if matches is not None and len(matches)<=8192:
                        matches.append((assets,slot))
                    if len(candidates)>8192:
                        return None
        return candidates

    @staticmethod
    def _filename_filter(filename, mode):
        if mode == 'prefix':
            return (f'{FILENAME_SQL} >= lower(?) AND {FILENAME_SQL} < lower(?)',
                    [filename, filename + chr(0x10ffff)])
        # Use literal substrings on the basename index. Keep % and _ out of LIKE.
        terms = filename.split() if mode == 'auto' else [filename]
        conditions, values = [], []
        for term in sorted(set(terms),key=len,reverse=True):
            if mode == 'auto' and Library._sku_term(term):
                # Check one character before normalizing so most names skip replace().
                compact = term.replace('-', '').replace('_', '').lower()
                conditions.append(f'instr({FILENAME_SQL},?) > 0')
                values.append(compact[0])
                expr = f"replace(replace(replace({FILENAME_SQL},'-',''),'_',''),' ','')"
                conditions.append(f'instr({expr},?) > 0')
                values.append(compact)
            else:
                conditions.append(f'instr({FILENAME_SQL},lower(?)) > 0')
                values.append(term)
        return ' AND '.join(conditions), values

    def gallery(self, page, size=24, *, formats=(), category=None, order='newest', folder='.',
                added_from=None, added_until=None, filename='', quick=False, name_mode='auto'):
        sort = {
            'newest': 'COALESCE(added_at,mtime) DESC, mtime DESC',
            'oldest': 'COALESCE(added_at,mtime) ASC, mtime ASC',
            'name': 'path COLLATE NOCASE'
        }[order]
        source = 'asset_catalog a'
        conditions = ['a.error IS NULL']
        parameters = []
        filename = filename.strip()
        prefix = bool(filename) and name_mode == 'prefix'
        if filename:
            # Match SQLite's ASCII lower() and BINARY collation on the existing expression index.
            filename_query = 'SELECT rowid FROM asset_catalog INDEXED BY gallery_filename WHERE error IS NULL AND '
            expression, values = self._filename_filter(filename,name_mode)
            filename_query += expression
            parameters.extend(values)
            conditions.append(f'a.rowid IN ({filename_query})')
        if folder != '.':
            conditions.append('path >= ? AND path < ?')
            parameters.extend((folder + '/', folder + '0'))
        if formats:
            format_condition = 'format IN (' + ','.join('?' for _ in formats) + ')'
            conditions.append(format_condition)
            parameters.extend(formats)
        if category is not None:
            source = ('asset_catalog a NOT INDEXED CROSS JOIN size_options s' if prefix else
                      'size_options s CROSS JOIN asset_catalog a INDEXED BY gallery_dimensions')
            conditions.extend(('s.category=?', 'a.width=s.width', 'a.height=s.height'))
            parameters.append(category)
        if added_from is not None:
            conditions.append('COALESCE(added_at,mtime) >= ?')
            parameters.append(added_from * 1_000_000)
        if added_until is not None:
            conditions.append('COALESCE(added_at,mtime) < ?')
            parameters.append(added_until * 1_000_000)
        where = ' AND '.join(conditions)
        with closing(self.connect()) as db:
            db.execute('BEGIN')
            matches = []
            candidates = (self._filename_candidates(db,filename,name_mode,matches)
                          if filename and not prefix else None)
            if (candidates is not None and len(matches)<=8192
                    and all(assets.details is not None for assets,_ in matches)):
                # Reuse the same SQL semantics for folder, dates, formats, size groups,
                # ASCII case folding, ordering and pagination, with no catalog seeks.
                db.execute('''CREATE TEMP TABLE matched_files(
                    path TEXT,id TEXT,format TEXT,mtime INTEGER,added_at INTEGER,width INTEGER,height INTEGER)''')
                db.executemany('INSERT INTO matched_files VALUES (?,?,?,?,?,?,?)',
                               (assets.gallery_row(slot) for assets,slot in matches))
                source = 'matched_files a' + (' CROSS JOIN size_options s' if category is not None else '')
                where = ' AND '.join([expression,*conditions[2:]])
                total = db.execute(f'SELECT COUNT(*) FROM {source} WHERE {where}', parameters).fetchone()[0]
            elif filename:
                # Reuse the same compact hit list for counting and pagination.
                # Broad searches can page the ordering index without reading
                # thousands of catalog rows just to sort and discard them.
                if candidates is not None:
                    db.execute('CREATE TEMP TABLE matched_names(name TEXT PRIMARY KEY) WITHOUT ROWID')
                    db.executemany('INSERT INTO matched_names VALUES (?)', ((n,) for n in candidates))
                    filename_query = self._candidate_query(filename_query)
                    conditions[1] = f'a.rowid IN ({filename_query})'
                    where = ' AND '.join(conditions)
                    if category is not None:
                        source = 'asset_catalog a NOT INDEXED CROSS JOIN size_options s'
                db.execute('CREATE TEMP TABLE filename_hits(id INTEGER PRIMARY KEY)')
                hits = f'SELECT a.rowid FROM {source} WHERE {where}'
                if prefix or candidates is not None:
                    if len(conditions) == 2:
                        hits = filename_query
                    elif category is None:
                        # Resolve other filters only on matching rowids, without a full format-index scan.
                        hits = f'SELECT a.rowid FROM asset_catalog a NOT INDEXED WHERE {where}'
                elif folder == '.' and category is None and added_from is None and added_until is None:
                    hits = filename_query
                    if formats:
                        hits += f' INTERSECT SELECT rowid FROM asset_catalog WHERE error IS NULL AND {format_condition}'
                db.execute(f'INSERT INTO filename_hits {hits}', parameters)
                total = db.execute('SELECT count(*) FROM filename_hits').fetchone()[0]
                source = 'asset_catalog a'
                if total >= 512:
                    order_index = 'gallery_name' if order == 'name' else 'gallery_chronology'
                    source += f' INDEXED BY {order_index}'
                where = 'a.error IS NULL AND a.rowid IN (SELECT id FROM filename_hits)'
                parameters = []
            else:
                counts = self._format_counts(db) if formats and len(conditions) == 2 else None
                if quick and (added_from is not None or added_until is not None):
                    # One extra row tells the UI whether there is another page.
                    # Counting hundreds of thousands of dates first can pin the NAS disk.
                    total = None
                elif counts is not None:
                    total = sum(counts.get(fmt, 0) for fmt in set(formats))
                elif parameters:
                    total = db.execute(f'SELECT COUNT(*) FROM {source} WHERE {where}', parameters).fetchone()[0]
                else:
                    total = db.execute('SELECT indexed FROM asset_counts WHERE id=1').fetchone()[0]
                if formats and self.format_index_ready and category is None and folder == '.' and order != 'name':
                    # One contiguous range for JPG/JPEG or TIF/TIFF. Keep the
                    # narrow format index for counts and exact suffix filters.
                    aliases = {'JPG': 'JPEG', 'TIF': 'TIFF'}
                    family = formats[0]
                    group = (family, aliases[family]) if family in aliases else (family,)
                    if tuple(formats) == group and family not in aliases.values():
                        source += ' INDEXED BY gallery_format_time'
                        conditions[conditions.index(format_condition)] = f'({FORMAT_FAMILY}) = ?'
                        where = ' AND '.join(conditions)
                        parameters = [family, *parameters[len(formats):]]
            rows = db.execute(f'''SELECT a.path, a.id, a.format, a.width, a.height, COALESCE(added_at,mtime) FROM {source} WHERE {where}
                                  ORDER BY {sort}, path LIMIT ? OFFSET ?''',
                              (*parameters, size + int(total is None), (page - 1) * size)).fetchall()
            if total is None and len(rows) <= size:
                total = (page - 1) * size + len(rows) if rows else 0
            pages = max(1, math.ceil(total / size)) if total is not None else None
            return dict(items=[dict(_asset(path, identity, file_format), width=width, height=height,
                                    added_ms=added_at // 1_000_000)
                               for path, identity, file_format, width, height, added_at in rows[:size]], total=total, page=page,
                        prefix=prefix,
                        pages=pages, folder=self.folder)

    def thumb(self, identity):
        with closing(self.connect()) as db:
            if self.thumbnails:
                if not db.execute('SELECT 1 FROM thumbnails WHERE id=?', (identity,)).fetchone():
                    return None
                try:
                    return (self.thumbnails / (identity + '.png')).read_bytes()
                except (FileNotFoundError, PermissionError):
                    # The authenticated lookup above already validated membership.
                    # Keep serving the indexed PNG if the external cache is unreadable.
                    pass
            row = db.execute('SELECT image FROM thumbnails WHERE id=?', (identity,)).fetchone()
            return row[0] if row else None

    def _current_search_index(self, *, need_regions=False, throttle=False):
        with self.search_lock:
            revision = self.search_revision
            reuse_during_scan = (self.search_index is not None and self.search_index.blocks
                                 and self.progress['running']
                                 and monotonic() - self.search_cached_at < SEARCH_REFRESH_SECONDS)
            if self.cached_revision != revision and not (throttle and reuse_during_scan):
                with closing(self.connect()) as db:
                    db.execute('BEGIN')
                    updated = SearchIndex(db, self.search_index, cache_dir=self.db_path.parent / 'search-cache',
                                          namespace=self.search_namespace,
                                          progress=lambda n: setattr(self, 'search_loaded_count', n))
                with self.delta_lock:
                    self.search_index = updated
                    self.cached_revision = revision
                    self.recent_search = {p:r for p,r in self.recent_search.items() if r['revision'] > revision}
                self.search_cached_at = monotonic()
                try:
                    self._seed_format_counts(updated)
                except sqlite3.OperationalError:
                    # A busy writer must not interrupt a scan or prevent search.
                    LOG.warning('Using direct gallery counts until the next index refresh', exc_info=True)
            if need_regions and self.region_cached_revision != self.cached_revision:
                with closing(self.connect()) as db:
                    regions = db.execute('SELECT rowid,id,sketch FROM regions WHERE length(sketch)=512')
                    self.region_index = RegionIndex(regions, self.db_path.parent)
                self.region_cached_revision = self.cached_revision
            return self.search_index, self.region_index

    def visual_assets(self, ids):
        index = self.search_index
        if index is None:
            return {}
        found = [asset for _,_,_,asset in index.locate(ids)]
        with self.delta_lock:
            if index is not self.search_index or self.cached_revision < self.last_invalidation:
                return {}
            return {asset[1]: _asset(*asset) for asset in found if asset[0] not in self.recent_search}

    @staticmethod
    def _print_thumbnail(path):
        # Check the open file itself. On Linux the same open also rejects
        # symlinks and won't wait for a writer if a FIFO replaces a thumbnail.
        if not hasattr(os, 'O_NOFOLLOW') and path.is_symlink():
            return None

        def open_cached(name, flags):
            return os.open(name, flags | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))

        with open(path, 'rb', opener=open_cached) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 4 * 1024 * 1024:
                return None
            return stream.read(info.st_size)

    def search(self, query, limit=60, *, analysis=None, include=None, interactive=False, crop=False,
               on_candidates=None, similar=False, product=False):
        recent = None
        stable_revision = None
        if interactive:
            with self.delta_lock:
                index = self.search_index
                recent = self.recent_search.copy()
                if self.cached_revision >= self.last_invalidation:
                    stable_revision = self.search_revision
            regions = self.region_index if analysis is not None else None
            if self.search_revision != self.cached_revision:
                self.search_refresh.set()
            if index is None:
                raise LookupError('图库检索索引正在装载，请稍后再试')
        else:
            index, regions = self._current_search_index(need_regions=analysis is not None and not product, throttle=interactive)
        started = monotonic()
        region_ready = (regions is not None and len(regions.rows) > 0
                        and (self.region_complete or not self.search_background))
        local_timing = {}
        if product:
            from .print_search import search_prints
            with self._query_reader(None) as reader:
                def read(identity):
                    if self.thumbnails:
                        if not re.fullmatch('[0-9a-f]{64}', identity):
                            return None
                        path = self.thumbnails / (identity + '.png')
                        try:
                            return self._print_thumbnail(path)
                        except (FileNotFoundError, PermissionError):
                            # Same ID and live-catalog validation as the SQL-only path.
                            pass
                    row = reader().execute('SELECT image FROM thumbnails WHERE id=?', (identity,)).fetchone()
                    return row[0] if row else None

                ranked, method = search_prints(index, analysis or query, self.db_path.parent,
                                               crop, include, recent, read, local_timing)
            # Always validate print results against the live catalog, even
            # when a region snapshot or the external worker is unavailable.
            stable_revision = None
        else:
            ranked = index.search(query, limit, include, recent, timing=local_timing,
                                  original=analysis is not None and not crop and not similar,
                                  minimum=ORIGINAL_MIN_SCORE if region_ready and not include and not similar else None)
        shortlist_ms = round((monotonic() - started) * 1000)
        metrics = dict(ranked=len(ranked), region_candidates=0, verified=0,
                       read_batches=0, read_rows=0, read_bytes=0)
        local_timing['counts'] = metrics

        def payload(matches):
            # Normal scan batches have a complete path -> live identity delta.
            # Avoid a second random SQL lookup for every search result. Deletes,
            # concurrent changes and noninteractive calls still check SQLite.
            if stable_revision is not None and stable_revision == self.search_revision:
                if recent:
                    matches = [m for m in matches if m[0][0] not in recent or
                               (recent[m[0][0]]['id'] == m[0][1] and recent[m[0][0]]['search_features'])]
            elif matches:
                marks = ','.join('?' for _ in matches)
                with closing(self.connect()) as db:
                    live = dict(db.execute(f'SELECT path,id FROM asset_catalog WHERE path IN ({marks}) AND error IS NULL',
                                           tuple(asset[0] for asset, _, _ in matches)))
                matches = [item for item in matches if live.get(item[0][0]) == item[0][1]]
            return dict(items=[dict(_asset(*asset), score=score, evidence=evidence)
                               for asset, score, evidence in matches], folder=self.folder)

        def finish(matches):
            assembling = monotonic()
            result = payload(matches)
            end = monotonic()
            local_timing.pop('counts')
            local_timing['verification'] = round(local_timing.get('verification', 0))
            local_timing['live_check'] = round((end - assembling) * 1000)
            result['timing_ms'] = dict(shortlist=shortlist_ms,
                                       local=round((end - started) * 1000) - shortlist_ms, **local_timing)
            result['counts'] = metrics
            return result

        if product:
            result = finish([(asset, score, 'print') for asset, score in ranked[:limit]])
            result['print_location'] = method
            return result
        if analysis is None:
            return finish([(asset, score, None) for asset, score in ranked])
        whole = [(asset, score, 'whole') for asset, score in ranked if score >= ORIGINAL_MIN_SCORE]
        exact = [item for item in whole if item[1] >= 98.5]
        def publish(matches):
            first = payload(matches[:6])
            if first['items']:
                on_candidates(first)

        if similar and (whole or regions is None or include):
            return finish([(asset,score,'whole' if score>=ORIGINAL_MIN_SCORE else None) for asset,score in ranked])
        if similar and on_candidates and ranked:
            publish([(asset,score,None) for asset,score in ranked[:6]])
        elif on_candidates and whole:
            publish(whole)
        if exact:
            regions = None
        allowed = ({a[1] for block in index.blocks.values() for a in block.assets if include(a)}
                   if include and regions is not None else None)
        refined = self._verify_regions(analysis, ranked, regions, limit, allowed, local_timing,
                                       publish if on_candidates else None, index)
        if similar:
            # Keep the verified design ahead of globally similar backgrounds.
            matched = {a[1] for a,_,_ in refined}
            refined = (refined + [(a,score,None) for a,score in ranked if a[1] not in matched])[:limit]
        return finish(refined)

    def _verify_regions(self, query, ranked, regions, limit, allowed=None, timing=None, publish=None, index=None):
        results = {asset[1]: (asset, score, 'whole') for asset, score in ranked if score >= ORIGINAL_MIN_SCORE}
        if ranked and ranked[0][1] >= 98.5:
            return list(results.values())[:limit]
        extracting = monotonic()
        packed, sketch = describe(query)
        if timing is not None:
            timing['extraction'] = round((monotonic() - extracting) * 1000)
        if not packed:
            return list(results.values())[:limit]
        candidates = [asset[1] for asset, score in ranked[:12] if score >= 80]
        locations = {}
        metadata = {asset[1]: asset for asset, _ in ranked}
        counts = timing.get('counts') if timing is not None else None
        verifier = Verifier(packed)
        # A previously matched asset can hide a better result on a different
        # crop. Replay a sole verified winner only for an identical search.
        revision = self.search_revision
        reuse = (allowed is None and index is not None and regions is not None
                 and len(regions.rows) >= 4096 and index is self.search_index
                 and self.cached_revision == revision)
        replay_key = None
        if reuse and not results and query.mode == 'RGB':
            replay_key = (revision, query.size, tuple(candidates), hashlib.sha256(query.tobytes()).digest())
            with self.region_features_lock:
                hint = self.region_confirmation
                if hint and hint[0] == replay_key and hint[1]() is index and hint[2]() is regions:
                    asset = hint[3]
                    features = self.region_features.get(asset[1])
                else:
                    features = None
            if features:
                started = monotonic()
                score = verifier.score(features)
                if counts is not None:
                    counts['verified'] += 1
                if timing is not None:
                    timing['verification'] = (monotonic() - started) * 1000
                if score >= 90 and revision == self.search_revision:
                    return [(asset, score, 'region')][:limit]
        # Negative checks include all query scales and full descriptor bytes,
        # not folded sketches. The one positive hint above has no cached score.
        query_key = hashlib.sha256(len(packed).to_bytes(4, 'little') + packed) if reuse else None
        alternates = []
        if regions is not None:
            started = monotonic()
            local_budget = 36 if len(regions.rows) >= 4096 else 12
            secondary = []
            if min(query.size) >= 120:
                for scale in ((.8,.7,.75) if local_budget==36 else (.8,)):
                    smaller = query.resize(tuple(round(n * scale) for n in query.size), Image.Resampling.LANCZOS)
                    other, extra_sketch = describe(smaller)
                    if other:
                        if reuse:
                            query_key.update(len(other).to_bytes(4, 'little'))
                            query_key.update(other)
                        secondary.append(extra_sketch)
                        alternates.append(Verifier(other))
            depth = 192 if local_budget==36 else local_budget
            locations = regions.candidates(sketch, limit=depth, allowed=allowed, secondary=tuple(secondary))
            if timing is not None:
                timing['sketches'] = round((monotonic() - started) * 1000)
            if counts is not None:
                counts['region_candidates'] = len(locations)
            local = list(locations)
            if index is not None and len(local) > local_budget:
                local = index.local_order(query, local, metadata)[:local_budget]
            candidates = list(dict.fromkeys(local[:5] + candidates[:3] + local + candidates))
            if timing is not None:
                timing['regions'] = round((monotonic() - started) * 1000)
        misses = set()
        complete = True
        primary_hit = None
        if reuse:
            with self.region_features_lock:
                cached = self.region_misses
            previous = cached[1] if cached and cached[0] == revision else ()
        # Start with the best palette matches, then widen to independent
        # shape candidates if their feature positions do not agree.
        # Stream the first two while still checking all four front-runners.
        streaming = bool(publish and len(locations) >= 16 and len(candidates) >= 4)
        batches = [candidates[:2], candidates[2:4]] if streaming else [candidates[:4]]
        batches.extend(candidates[i:i+8] for i in range(4,len(candidates),8))
        def ordered():
            return sorted(results.values(), key=lambda value: (
                -(value[1] >= 98.5 and value[2] == 'whole'), -(value[2] == 'region'), -value[1], value[0][0]))[:limit]

        with self._query_reader(timing) as reader:
            for step, batch in enumerate(batches):
                verified = {}
                before = monotonic()
                cpu = thread_time()
                faults = getrusage(RUSAGE_THREAD).ru_majflt if getrusage else None
                rows = self._region_rows(batch, locations, timing, reader)
                complete = complete and len(rows) == len(batch)
                checking = monotonic()
                read_cpu = thread_time() - cpu
                for identity, features in rows:
                    if not features:
                        continue
                    if reuse:
                        key = query_key.copy()
                        key.update(len(features).to_bytes(4, 'little'))
                        key.update(features)
                        token = key.digest()
                        if token in previous or token in misses:
                            misses.add(token)
                            if counts is not None:
                                counts['verification_skips'] = counts.get('verification_skips', 0) + 1
                            continue
                    if counts is not None:
                        counts['verified'] += 1
                    score = verifier.score(features)
                    if score >= 90:
                        primary_hit = identity
                    for alternate in alternates:
                        if score >= LOCAL_MIN_SCORE:
                            break
                        score = alternate.score(features)
                    if score < LOCAL_MIN_SCORE:
                        if reuse:
                            misses.add(token)
                    elif identity not in results or results[identity][1] < 98.5:
                        verified[identity] = score
                if timing is not None:
                    verify_ms = (monotonic() - checking) * 1000
                    timing['verification'] = timing.get('verification', 0) + verify_ms
                    if counts is not None:
                        elapsed = checking - before
                        counts.setdefault('batches', []).append(dict(
                            candidates=len(batch), read_ms=round(elapsed * 1000, 2),
                            off_cpu_ms=round(max(0, elapsed - read_cpu) * 1000, 2),
                            verify_ms=round(verify_ms, 2),
                            major_faults=getrusage(RUSAGE_THREAD).ru_majflt - faults if getrusage else None))
                extra = verified.keys() - metadata.keys()
                if extra:
                    marks = ','.join('?' for _ in extra)
                    metadata.update((row[1], tuple(row)) for row in reader().execute(
                        f'SELECT path,id,format FROM assets WHERE id IN ({marks})', tuple(extra)))
                complete = complete and not (verified.keys() - metadata.keys())
                results.update((identity, (metadata[identity], score, 'region'))
                               for identity, score in verified.items() if identity in metadata)
                if (len(locations) >= 16 and (step or not streaming)
                        and any(score >= 90 and evidence == 'region' for _,score,evidence in results.values())):
                    break
                if verified and publish and step + 1 < len(batches):
                    publish(ordered())
        if reuse and revision == self.search_revision and index is self.search_index:
            with self.region_features_lock:
                self.region_misses = (revision, misses)
                # Hold no old snapshot, query image, or result list. Incomplete
                # reads, multiple winners and secondary-scale hits always rerun.
                self.region_confirmation = None
                if replay_key and complete and len(results) == 1 and primary_hit in results:
                    self.region_confirmation = (replay_key, ref(index), ref(regions), metadata[primary_hit])
        return ordered()

    @contextmanager
    def _query_reader(self, timing):
        # Each SELECT is exhausted before CPU work or callbacks. Do not hold
        # an explicit transaction across batches (the scanner writes to WAL).
        with ExitStack() as stack:
            db = None

            def reader():
                nonlocal db
                if db is None:
                    started = monotonic()
                    db = stack.enter_context(closing(self.connect()))
                    db.execute('PRAGMA query_only=ON')
                    if timing is not None:
                        timing['region_connect'] = round((monotonic() - started) * 1000, 3)
                return db

            yield reader

    def _region_rows(self, candidates, locations, timing, reader):
        with self.region_features_lock:
            rows = [(key, self.region_features[key]) for key in candidates if key in self.region_features]
            for key, _ in rows:
                self.region_features.move_to_end(key)
            missing = set(candidates).difference(self.region_features)
        counts = timing.get('counts') if timing is not None else None
        if counts is not None:
            counts['region_cache_hits'] = counts.get('region_cache_hits', 0) + len(rows)
        if missing:
            started = monotonic()
            fresh = self._load_region_features(reader(), missing, locations)
            with self.region_features_lock:
                for identity, features in fresh:
                    self.region_features[identity] = features
                while len(self.region_features) > 256:
                    self.region_features.popitem(last=False)
            rows.extend(fresh)
            if timing is not None:
                if 'counts' in timing:
                    counts = timing['counts']
                    counts['read_batches'] += 1
                    counts['read_rows'] += len(fresh)
                    counts['read_bytes'] += sum(len(data) for _, data in fresh)
                timing['region_reads'] = timing.get('region_reads', 0) + round((monotonic() - started) * 1000)
        by_id = dict(rows)
        return [(key, by_id[key]) for key in candidates if key in by_id]

    @staticmethod
    def _load_region_features(db, missing, locations):
        # Use physical row order for disk seeks. A scan can replace a row while
        # a snapshot is live, so verify its identity before using the bytes.
        numbers = sorted(locations[key] for key in missing if key in locations)
        fresh = []
        remaining = missing
        if numbers:
            marks = ','.join('?' for _ in numbers)
            # Whole-image candidates have IDs but often no sketch row number.
            # Resolve them via the covering ID index before reading the large
            # descriptors so mixed batches need just one pass in row order.
            params = numbers
            if len(numbers) != len(missing):
                unknown = missing.difference(locations)
                remaining = missing - unknown
                values = ','.join(['(?)'] * len(numbers))
                ids = ','.join('?' * len(unknown))
                marks = f'VALUES {values} UNION ALL SELECT rowid FROM regions WHERE id IN ({ids})'
                params = [*numbers, *unknown]
            sql = f'SELECT rowid,id,data FROM regions WHERE rowid IN ({marks}) ORDER BY rowid'
            fresh = [(identity, data) for number, identity, data in db.execute(sql, params)
                     if identity in missing and locations.get(identity, number) == number]
        # Only retry stale row numbers. Unknown IDs already got an indexed lookup.
        remaining = remaining.difference(identity for identity, _ in fresh)
        if remaining:
            marks = ','.join('?' for _ in remaining)
            fresh.extend(db.execute(f'SELECT id,data FROM regions WHERE id IN ({marks})', tuple(remaining)))
        return fresh
