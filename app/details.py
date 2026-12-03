"""A manually curated catalog of folder-based detail templates."""
import hashlib
import io
import json
import logging
import os
import re
import stat
from contextlib import closing
from pathlib import Path, PurePosixPath
from threading import Lock, Thread

from flask import jsonify, request, send_file
from PIL import Image

from .imaging import ImageRenderError, SUFFIXES, detail_png
from .library import _linked, open_scoped_directory, open_scoped_file

WEB_IMAGES = {
    '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp',
    '.gif': 'image/gif', '.bmp': 'image/bmp', '.ico': 'image/x-icon',
}
PAGE_SIZE = 12
SCHEMA = """
CREATE TABLE IF NOT EXISTS detail_config (
    id INTEGER PRIMARY KEY, source TEXT NOT NULL, folder TEXT NOT NULL, groups TEXT NOT NULL);
INSERT OR IGNORE INTO detail_config VALUES (1,'library','','[]');
CREATE TABLE IF NOT EXISTS detail_templates (
    scope TEXT NOT NULL, path TEXT NOT NULL, files TEXT NOT NULL, PRIMARY KEY (scope,path));
CREATE TABLE IF NOT EXISTS detail_labels (
    scope TEXT NOT NULL, path TEXT NOT NULL, labels TEXT NOT NULL, tags TEXT NOT NULL,
    PRIMARY KEY (scope,path));
"""


def sort_path(path):
    return tuple(int(part) if i % 2 else part
                 for i, part in enumerate(re.split(r'([0-9]+)', path.casefold())))


def scan_folders(root, folder):
    def entries(relative):
        with open_scoped_directory(root, relative) as directory, os.scandir(directory) as listing:
            for entry in listing:
                metadata = entry.stat(follow_symlinks=False)
                if not _linked(metadata):
                    yield entry.name, metadata.st_mode

    def files(start):
        paths = []
        pending = [start]
        while pending:
            directory = pending.pop()
            for name, mode in entries(directory):
                path = directory / name
                if stat.S_ISDIR(mode):
                    pending.append(path)
                elif stat.S_ISREG(mode) and path.suffix.lower() in SUFFIXES:
                    paths.append(path.relative_to(start).as_posix())
        return sorted(paths, key=sort_path)

    base = Path(folder)
    templates = {}
    for name, mode in entries(base):
        if stat.S_ISDIR(mode):
            images = files(base / name)
            if images:
                templates[name] = images
        elif stat.S_ISREG(mode) and Path(name).suffix.lower() in SUFFIXES:
            templates.setdefault('.', []).append(name)
    if '.' in templates:
        templates['.'].sort(key=sort_path)
    return templates


def clean_values(values, *, maximum):
    if not isinstance(values, list) or len(values) > maximum:
        raise ValueError('分类或标签数量超出范围')
    if any(not isinstance(value, str) or not (1 <= len(value.strip()) <= 60) for value in values):
        raise ValueError('分类名称、选项和标签须为 1 至 60 个字符')
    return list(dict.fromkeys(value.strip() for value in values))


def bind_details(app, library):
    with closing(library.connect()) as db, db:
        db.executescript(SCHEMA)
    # The source ID changes if the NAS bind mount is redirected to a different share.
    sources = {
        'library': (library.source, library.source_id),
        'templates': (Path(app.config['DETAIL_ROOT']), app.config['DETAIL_SOURCE_ID']),
    }
    scan_lock = Lock()
    scan_state = dict(running=False, error='')

    def config(db):
        return db.execute('SELECT * FROM detail_config WHERE id=1').fetchone()

    def scope(source, folder):
        root, source_id = sources[source]
        key = hashlib.sha256(os.fsencode(f'{source}\n{root}\n{source_id}\n{folder}')).hexdigest()
        return root, key

    def current_scope(cfg):
        return scope(cfg['source'], cfg['folder'])

    def item_name(path, folder):
        return (Path(folder).name or '根目录文件') if path == '.' else path

    def scan(source, folder):
        error = ''
        try:
            root, key = scope(source, folder)
            items = scan_folders(root, folder)
            with closing(library.connect()) as db, db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('DELETE FROM detail_templates WHERE scope=?', (key,))
                db.executemany('INSERT INTO detail_templates VALUES (?,?,?)',
                               ((key, path, json.dumps(files, ensure_ascii=False)) for path, files in items.items()))
                db.execute('UPDATE detail_config SET source=?,folder=? WHERE id=1', (source, folder))
        except (OSError, ValueError) as exc:
            error = '抓取失败，请检查模板路径和 NAS 目录读取权限。原有列表已保留。'
            logging.getLogger(__name__).warning('Cannot scan detail template folder: %s', exc)
        except Exception:
            error = '抓取失败，请查看容器日志。'
            logging.getLogger(__name__).exception('Detail template catalog failed')
        finally:
            with scan_lock:
                scan_state.update(running=False, error=error)

    @app.get('/api/detail')
    def detail_list():
        query = request.args.get('q', '').casefold().strip()
        page = max(1, request.args.get('page', 1, type=int))
        with closing(library.connect()) as db, db:
            db.execute('BEGIN')
            cfg = config(db)
            _, key = current_scope(cfg)
            groups = json.loads(cfg['groups'])
            rows = db.execute("""SELECT t.path, l.labels, l.tags FROM detail_templates t
                LEFT JOIN detail_labels l USING(scope,path) WHERE t.scope=?""", (key,))
            items = []
            for row in rows:
                name = item_name(row['path'], cfg['folder'])
                tags = json.loads(row['tags'] or '[]')
                if query and not any(query in value.casefold() for value in [name, *tags]):
                    continue
                labels = json.loads(row['labels'] or '{}')
                labels = {group['name']: labels[group['name']] for group in groups
                          if labels.get(group['name']) in group['options']}
                if any(labels.get(group['name']) != chosen for group in groups
                       if (chosen := request.args.get('group:' + group['name'])) in group['options']):
                    continue
                items.append(dict(id=row['path'], name=name, tags=tags, labels=labels))
            items.sort(key=lambda item: (sort_path(item['name']), item['id']))
            total = len(items)
            page = min(page, max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE))
            items = items[(page - 1)*PAGE_SIZE:page*PAGE_SIZE]
            for item in items:
                item['files'] = json.loads(db.execute('SELECT files FROM detail_templates WHERE scope=? AND path=?',
                                                       (key, item['id'])).fetchone()[0])
        return jsonify(items=items, page=page, total=total, page_size=PAGE_SIZE, groups=groups,
                       configured=bool(cfg['folder']), scope=key)

    @app.get('/api/detail/preview')
    def detail_preview():
        folder_id = request.args.get('template')
        filename = request.args.get('file')
        with closing(library.connect()) as db:
            cfg = config(db)
            root, key = current_scope(cfg)
            row = db.execute('SELECT files FROM detail_templates WHERE scope=? AND path=?', (key, folder_id)).fetchone()
        if (request.args.get('scope') != key or row is None or not filename
                or filename not in json.loads(row[0])):
            return jsonify(error='预览文件不存在'), 404
        path = Path(cfg['folder']) / folder_id / filename
        try:
            mimetype = WEB_IMAGES.get(path.suffix.lower())
            if mimetype:
                stream = open_scoped_file(root, path)
                try:
                    return send_file(stream, mimetype=mimetype)
                except Exception:
                    stream.close()
                    raise
            with open_scoped_file(root, path) as stream:
                rendered = detail_png(stream, path.name)
            return send_file(io.BytesIO(rendered), mimetype='image/png')
        except (FileNotFoundError, NotADirectoryError):
            return jsonify(error='文件已移动，请重新抓取'), 404
        except (OSError, ImageRenderError, Image.DecompressionBombError):
            return jsonify(error='暂时无法生成原尺寸预览'), 422

    @app.get('/api/admin/detail')
    def detail_settings():
        with closing(library.connect()) as db:
            cfg = config(db)
        with scan_lock:
            return jsonify(source=cfg['source'], folder=cfg['folder'], **scan_state)

    @app.post('/api/admin/detail/scan')
    def detail_scan():
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or data.get('source') not in ('library', 'templates'):
            return jsonify(error='请选择模板目录来源'), 400
        raw = data.get('folder', '')
        if not isinstance(raw, str):
            return jsonify(error='模板路径无效'), 400
        source = data['source']
        try:
            value = raw.strip()
            absolute = PurePosixPath(value)
            if absolute.is_absolute():
                if '..' in absolute.parts:
                    raise ValueError('模板路径不能包含上级目录')
                matches = []
                for name, (_, source_id) in sources.items():
                    mounted = PurePosixPath(source_id)
                    if mounted.is_absolute() and mounted != PurePosixPath('/') and absolute.is_relative_to(mounted):
                        matches.append((len(mounted.parts), name == source, name, absolute.relative_to(mounted)))
                if not matches:
                    raise ValueError('此 NAS 绝对路径不在已挂载的图库或模板共享目录内')
                _, _, source, relative = max(matches)
                value = relative.as_posix()
            folder = library._normalize(value)
        except ValueError as error:
            return jsonify(error=str(error)), 400
        with scan_lock:
            if scan_state['running']:
                return jsonify(error='正在抓取模板'), 409
            scan_state.update(running=True, error='')
            Thread(target=scan, args=(source, folder), daemon=True, name='detail-scan').start()
        return jsonify(ok=True), 202

    @app.post('/api/admin/detail/groups')
    def detail_groups():
        data = request.get_json(silent=True)
        groups = data.get('groups') if isinstance(data, dict) else None
        try:
            if not isinstance(groups, list) or any(not isinstance(group, dict) for group in groups):
                raise ValueError('请输入分类名称和选项')
            names = clean_values([group.get('name') for group in groups], maximum=16)
            if len(names) != len(groups):
                raise ValueError('分类名称不可重复')
            normalized = [dict(name=name, options=clean_values(group.get('options'), maximum=40))
                          for name, group in zip(names, groups)]
            if any(not group['options'] for group in normalized):
                raise ValueError('每个分类至少需要一个选项')
        except ValueError as error:
            return jsonify(error=str(error)), 400
        with closing(library.connect()) as db, db:
            db.execute('UPDATE detail_config SET groups=? WHERE id=1', (json.dumps(normalized),))
        return jsonify(groups=normalized)

    @app.post('/api/admin/detail/labels')
    def detail_labels():
        data = request.get_json(silent=True)
        if (not isinstance(data, dict) or not isinstance(data.get('id'), str)
                or not isinstance(data.get('labels'), dict)):
            return jsonify(error='模板分类格式无效'), 400
        try:
            tags = clean_values(data.get('tags'), maximum=30)
        except ValueError as error:
            return jsonify(error=str(error)), 400
        with closing(library.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            cfg = config(db)
            _, key = current_scope(cfg)
            if key != data.get('scope'):
                return jsonify(error='模板目录已切换，请重新打开模板'), 409
            groups = {group['name']: group['options'] for group in json.loads(cfg['groups'])}
            labels = data['labels']
            if any(value not in groups.get(name, []) for name, value in labels.items()):
                return jsonify(error='分类选项已修改，请重新打开模板'), 400
            if db.execute('SELECT 1 FROM detail_templates WHERE scope=? AND path=?', (key, data['id'])).fetchone() is None:
                return jsonify(error='模板不存在，请刷新列表'), 404
            db.execute("""INSERT INTO detail_labels VALUES (?,?,?,?) ON CONFLICT(scope,path)
                          DO UPDATE SET labels=excluded.labels, tags=excluded.tags""",
                       (key, data['id'], json.dumps(labels), json.dumps(tags)))
        return jsonify(ok=True)
