"""Constrain filesystem reads to the selected folder and maintain its local index."""

import errno
import hashlib
import io
import logging
import math
import os
import sqlite3
import stat
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from threading import Event, Lock, Thread
from time import monotonic, sleep, time_ns
from tempfile import NamedTemporaryFile

from PIL import Image

from .geometry import RegionIndex, Verifier, describe
from .imaging import ImageRenderError, SUFFIXES, image_dimensions, png_bytes, search_images
from .matching import SearchIndex, signatures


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
CREATE TABLE IF NOT EXISTS embeddings (
    id TEXT PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    vector BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS assets_gallery ON assets(path COLLATE NOCASE) WHERE error IS NULL;
'''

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
        self.search_lock = Lock()
        self.search_revision = 0
        self.cached_revision = -1
        self.search_cached_at = 0.0
        self.search_refresh = Event()
        self.search_index = None
        self.region_index = None
        self.region_cached_revision = -1
        self.scan_pending = False
        self.scan_issues = []
        self.progress = dict(running=False, status='idle', checked=0, updated=0,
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
            db.execute('CREATE INDEX IF NOT EXISTS assets_dimensions ON assets(width, height) WHERE error IS NULL')
            db.execute('CREATE INDEX IF NOT EXISTS assets_added ON assets(added_at DESC) WHERE error IS NULL')
            settings = dict(db.execute('SELECT name, value FROM settings'))
            if settings.get('source') != scope_id or settings.get('folder') != self.folder:
                with db:
                    db.execute('DELETE FROM assets')
                    db.execute('DELETE FROM settings')
                    db.executemany('INSERT INTO settings VALUES (?, ?)',
                                   [('source', scope_id), ('folder', self.folder)])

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

    def _folder_path(self, folder):
        return scoped_folder(self.source, folder)

    def open_directory(self, relative):
        return open_scoped_directory(self.source, relative)

    def _open_file(self, relative):
        return open_scoped_file(self.source, relative)

    def start(self):
        Thread(target=self._search_worker, daemon=True, name='search-cache').start()
        self.search_refresh.set()
        self.scan()
        if self.interval > 0:
            Thread(target=self._periodic, daemon=True, name='library-schedule').start()

    def _search_worker(self):
        while True:
            self.search_refresh.wait()
            self.search_refresh.clear()
            try:
                self._current_search_index()
            except Exception:
                LOG.exception('Failed to refresh the image search cache')
            sleep(8)

    def _periodic(self):
        while True:
            sleep(self.interval)
            self.scan()

    def scan(self, *, manual=False, queue=False):
        with self.lock:
            if self.progress['running']:
                if queue:
                    self.scan_pending = True
                return False
            self._launch_scan(manual)
        return True

    def _launch_scan(self, manual):
        self.scan_issues.clear()
        self.progress.update(running=True, status='scanning', checked=0, updated=0,
                             removed=0, finished_at=None, message='', scan_failures=0)
        Thread(target=self._run_scan, args=(manual,), daemon=True, name='library-scan').start()

    def _run_scan(self, manual):
        try:
            issue, removed = self._index(self.folder, manual)
            if self.sync_thumbnails:
                self._sync_thumbnail_files()
                self.sync_thumbnails = False
            self._upgrade_search_features()
            self._current_search_index()
            state = dict(status='partial' if issue else 'complete', message=issue, removed=removed)
        except (PermissionError, FileNotFoundError, NotADirectoryError) as error:
            self._scan_issue(error, '.')
            state = dict(status='failed', message=self.scan_issues[0]['error'])
        except Exception:
            LOG.exception('Library scan failed for %r', self.folder)
            state = dict(status='failed', message='扫描失败，请检查共享目录的挂载和读取权限')
        with self.lock:
            self.progress.update(state, running=False, finished_at=datetime.now(timezone.utc).isoformat())
            if self.scan_pending:
                self.scan_pending = False
                self._launch_scan(False)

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

    def _index(self, folder, manual):
        root = self._folder_path(folder)
        incomplete = False
        scanned_at = time_ns()

        def on_walk_error(error, path=None):
            nonlocal incomplete
            incomplete = True
            if path is None:
                candidate = Path(error.filename) if error.filename else root
                path = candidate.relative_to(root).as_posix() if candidate.is_relative_to(root) else '.'
            self._scan_issue(error, path)

        with closing(self.connect()) as db:
            previous = {row['path']: tuple(row)[1:] for row in db.execute('''
                SELECT path, mtime, ctime, size, error, regions.id IS NOT NULL, added_at, assets.id FROM assets
                LEFT JOIN regions USING (id)
            ''')}
            missing = set(previous)
            visited_since_flush = 0
            changes = []
            details = []
            previews = []
            regions = []
            checked = updated = 0
            last_write = monotonic()

            def flush():
                nonlocal last_write, visited_since_flush
                if self.thumbnails:
                    for identity, image in previews:
                        self._save_thumbnail(identity, image)
                if changes or details:
                    with db:
                        db.executemany(UPSERT, changes)
                        db.executemany('UPDATE assets SET width=?, height=?, added_at=? WHERE id=?', details)
                        db.executemany('INSERT INTO thumbnails VALUES (?, ?)', previews)
                        db.executemany('INSERT INTO regions VALUES (?, ?, ?)', regions)
                if changes:
                    with self.lock:
                        self.search_revision += 1
                    self.search_refresh.set()
                if self.thumbnails:
                    for path, identity, *_ in changes:
                        old = previous.get(path)
                        if old and old[-1] != identity:
                            (self.thumbnails / (old[-1] + '.png')).unlink(missing_ok=True)
                with self.lock:
                    self.progress.update(checked=checked, updated=updated)
                visited_since_flush = 0
                changes.clear()
                details.clear()
                previews.clear()
                regions.clear()
                last_write = monotonic()

            for directory, children, names in os.walk(root, onerror=on_walk_error):
                base = Path(directory)
                # Synology stores generated previews and deleted originals here.
                children[:] = [child for child in children if child not in ('@eaDir', '#recycle')]
                for child in children[:]:
                    try:
                        metadata = (base / child).lstat()
                        if not stat.S_ISDIR(metadata.st_mode) or _linked(metadata):
                            children.remove(child)
                    except OSError as error:
                        on_walk_error(error, (base / child).relative_to(root).as_posix())
                        children.remove(child)
                for name in names:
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
                        on_walk_error(error, path)
                        continue
                    if _linked(metadata) or not stat.S_ISREG(metadata.st_mode):
                        continue
                    stamp = _stamp(metadata)
                    old = previous.get(path)
                    if (not old or old[:3] != stamp or (manual and old[3])
                            or (old[3] is None and not old[4])):
                        try:
                            added_at = (old[5] or old[0]) if old else scanned_at
                            record = self._convert(folder, path, suffix[1:].upper(), stamp, added_at)
                        except OSError as error:
                            if error.errno in (errno.ENOENT, errno.ELOOP, errno.ENOTDIR):
                                continue
                            on_walk_error(error, path)
                            missing.discard(path)
                            continue
                        if record is None:
                            missing.discard(path)
                            continue
                        metadata_row, preview, region = record
                        changes.append(metadata_row)
                        if preview is not None:
                            previews.append((metadata_row[1], preview))
                            regions.append((metadata_row[1], *region))
                        updated += 1
                    elif old[5] is None:
                        dimensions = None, None
                        try:
                            if old[3] is None:
                                with self._open_file(str(Path(folder) / path)) as stream:
                                    dimensions = self._read_dimensions(stream, path)
                        except OSError as error:
                            on_walk_error(error, path)
                        else:
                            details.append((*dimensions, old[0], old[-1]))
                    missing.discard(path)
                    visited_since_flush += 1
                    checked += 1
                    if visited_since_flush >= BATCH or len(changes) >= 16 or monotonic() - last_write >= 1:
                        flush()
            flush()
            if incomplete:
                first = self.scan_issues[0]
                if first['path'] == '.' and not checked:
                    return first['error'], 0
                return '部分目录或文件读取失败，暂时保留此前的索引记录', 0
            removed = 0
            if missing:
                with db:
                    removed = db.executemany('DELETE FROM assets WHERE path=?', ((path,) for path in missing)).rowcount
                with self.lock:
                    self.search_revision += 1
                self.search_refresh.set()
                if self.thumbnails:
                    for path in missing:
                        (self.thumbnails / (previous[path][-1] + '.png')).unlink(missing_ok=True)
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
            missing = {row[0] for row in db.execute('SELECT id FROM thumbnails')}
            for path in self.thumbnails.glob('*.png'):
                if path.stem in missing and path.is_file():
                    missing.remove(path.stem)
                elif len(path.stem) == 64 and all(c in '0123456789abcdef' for c in path.stem) and path.is_file():
                    path.unlink(missing_ok=True)
            for identity in missing:
                row = db.execute('SELECT image FROM thumbnails WHERE id=?', (identity,)).fetchone()
                if row:
                    self._save_thumbnail(identity, row[0])

    def _upgrade_search_features(self):
        # Reuse the 100px previews when upgrading a volume from the original index.
        with closing(self.connect()) as db:
            last_id = ''
            while batch := db.execute('''SELECT assets.id, thumbnails.image FROM assets
                                          LEFT JOIN thumbnails USING (id)
                                          WHERE assets.id > ? AND assets.error IS NULL
                                            AND search_features IS NULL
                                          ORDER BY assets.id LIMIT ?''', (last_id, BATCH)).fetchall():
                last_id = batch[-1]['id']
                updates = []
                for identity, preview in batch:
                    try:
                        with Image.open(io.BytesIO(preview), formats=('PNG',)) as image:
                            updates.append((signatures(image.convert('RGB')).tobytes(), None, identity))
                    except (OSError, ValueError):
                        updates.append((None, '缩略图缓存损坏，请扫描更新', identity))
                with self.lock:
                    with db:
                        db.executemany('UPDATE assets SET search_features=?, error=? WHERE id=?', updates)
                    self.search_revision += 1

    @staticmethod
    def _read_dimensions(stream, path):
        try:
            return image_dimensions(stream, path)
        except Exception as error:
            LOG.debug('Cannot read dimensions for %r: %s', path, error)
            return None, None

    def _convert(self, folder, path, file_format, stamp, added_at):
        identity = repr((folder, path, stamp)).encode()
        row = (path, hashlib.sha256(identity).hexdigest(), file_format, *stamp)
        with self._open_file(str(Path(folder) / path)) as stream:
            if _stamp(os.fstat(stream.fileno())) != stamp:
                return None
            dimensions = self._read_dimensions(stream, path)
            try:
                image, analysis = search_images(stream, path)
                rendered = (signatures(image).tobytes(), png_bytes(image), describe(analysis), None)
            except Exception as error:
                LOG.debug('Cannot render %r: %s', path, error)
                rendered = (None, None, (b'', b''), render_error_message(error))
            if _stamp(os.fstat(stream.fileno())) != stamp:
                return None
        descriptor, preview, region, error = rendered
        return (*row, descriptor, error, *dimensions, added_at), preview, region

    def status(self):
        with self.lock, closing(self.connect()) as db:
            db.execute('BEGIN')
            total, failed = db.execute('SELECT COUNT(*), COUNT(error) FROM assets').fetchone()
            return dict(self.progress, folder=self.folder, folder_label=self.folder_label,
                        indexed=total-failed, failed=failed,
                        interval=self.interval)

    def errors(self):
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(
                'SELECT path, error FROM assets WHERE error IS NOT NULL ORDER BY path LIMIT 100')]

    def gallery(self, page, size=24, *, formats=(), category=None, order='newest', folder='.',
                added_from=None, added_until=None):
        sort = {
            'newest': 'added_at DESC, mtime DESC',
            'oldest': 'added_at ASC, mtime ASC',
            'name': 'path COLLATE NOCASE'
        }[order]
        conditions = ['error IS NULL']
        parameters = []
        if folder != '.':
            conditions.append('substr(path, 1, ?) = ?')
            parameters.extend((len(folder) + 1, folder + '/'))
        if formats:
            conditions.append('format IN (' + ','.join('?' for _ in formats) + ')')
            parameters.extend(formats)
        if category is not None:
            conditions.append('''(width,height) IN
                                 (SELECT width,height FROM size_options WHERE category=?)''')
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
            total = db.execute(f'SELECT COUNT(*) FROM assets WHERE {where}', parameters).fetchone()[0]
            rows = db.execute(f'''SELECT path, id, format, width, height, COALESCE(added_at,mtime) FROM assets WHERE {where}
                                  ORDER BY {sort}, path LIMIT ? OFFSET ?''',
                              (*parameters, size, (page - 1) * size))
            return dict(items=[dict(_asset(path, identity, file_format), width=width, height=height,
                                    added_ms=added_at // 1_000_000)
                               for path, identity, file_format, width, height, added_at in rows], total=total, page=page,
                        pages=max(1, math.ceil(total / size)), folder=self.folder)

    def thumb(self, identity):
        with closing(self.connect()) as db:
            if self.thumbnails:
                if not db.execute('SELECT 1 FROM thumbnails WHERE id=?', (identity,)).fetchone():
                    return None
                try:
                    return (self.thumbnails / (identity + '.png')).read_bytes()
                except FileNotFoundError:
                    pass
            row = db.execute('SELECT image FROM thumbnails WHERE id=?', (identity,)).fetchone()
            return row[0] if row else None

    def _current_search_index(self, *, need_regions=False):
        with self.search_lock:
            revision = self.search_revision
            scan_cache_fresh = (self.cached_revision >= 0 and self.progress['running']
                                and monotonic() - self.search_cached_at < 5)
            if self.cached_revision != revision and not scan_cache_fresh:
                with closing(self.connect()) as db:
                    rows = db.execute('''SELECT path, id, format, search_features FROM assets
                                         WHERE error IS NULL AND search_features IS NOT NULL
                                         ORDER BY path''')
                    self.search_index = SearchIndex(rows)
                self.cached_revision = revision
                self.search_cached_at = monotonic()
            if need_regions and self.region_cached_revision != self.cached_revision:
                with closing(self.connect()) as db:
                    regions = db.execute('SELECT id, sketch FROM regions WHERE length(sketch) > 0')
                    self.region_index = RegionIndex(regions)
                self.region_cached_revision = self.cached_revision
            return self.search_index, self.region_index

    def search(self, query, limit=60, *, analysis=None, include=None, interactive=False):
        if interactive and analysis is None:
            index = self.search_index
            regions = None
            if index is None:
                raise LookupError('图库检索索引正在装载，请稍后再试')
        else:
            index, regions = self._current_search_index(need_regions=analysis is not None)
        ranked = index.search(query, limit, include)
        if analysis is not None:
            allowed = {asset[1] for asset in index.assets if include(asset)} if include else None
            ranked = self._verify_regions(analysis, ranked, regions, limit, allowed)
        return dict(items=[dict(_asset(*asset), score=score) for asset, score in ranked],
                    folder=self.folder)

    def _verify_regions(self, query, ranked, regions, limit, allowed=None):
        if not ranked or not regions.ids:
            return ranked
        if ranked[0][1] == 100 and (len(ranked) < 2 or ranked[1][1] < 100):
            return ranked
        packed, sketch = describe(query)
        if not packed:
            return ranked
        candidates = {*regions.candidates(sketch, allowed=allowed), *(asset[1] for asset, _ in ranked[:20])}
        placeholders = ','.join('?' for _ in candidates)
        results = {asset[1]: (asset, score) for asset, score in ranked}
        verified = {}
        verifier = Verifier(packed)
        with closing(self.connect()) as db:
            rows = db.execute(f'''SELECT path, assets.id, format, regions.data FROM assets
                                  JOIN regions USING (id) WHERE assets.id IN ({placeholders})
                                  AND length(regions.data) > 0''', tuple(candidates))
            for path, identity, file_format, features in rows:
                score = verifier.score(features)
                if score:
                    verified[identity] = score
                if score and (identity not in results or score > results[identity][1]):
                    results[identity] = ((path, identity, file_format), score)
        return sorted(results.values(), key=lambda value: (
            -value[1], -verified.get(value[0][1], 0), value[0][0]))[:limit]
