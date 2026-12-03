"""HTTP entry points for the local NAS gallery."""

import io
import os
import json
from base64 import b64encode
from pathlib import Path
from contextlib import closing
from time import perf_counter

from flask import Flask, jsonify, request, send_file

from .accounts import bind_accounts
from .markets import bind_markets
from .catalog import bind_catalog
from .files import bind_files
from .details import bind_details
from .imaging import SUFFIXES, WIDTH, png_bytes, search_images
from .library import Library, render_error_message
from .semantic import ORIGIN, SemanticSearch


def _enabled(value):
    return value.strip().lower() in ('1', 'true', 'yes', 'on')


def create_app(config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        LIBRARY_ROOT=os.environ.get('LIBRARY_ROOT', './shared'),
        GALLERY_VERSION=os.environ.get('GALLERY_VERSION', 'dev'),
        DATA_DIR=os.environ.get('DATA_DIR', './data'),
        THUMBNAIL_DIR=os.environ.get('THUMBNAIL_DIR') or None,
        LIBRARY_SUBDIR=os.environ.get('LIBRARY_SUBDIR', '.'),
        LIBRARY_SOURCE_ID=os.environ.get('LIBRARY_SOURCE_ID', ''),
        SCAN_INTERVAL_SECONDS=int(os.environ.get('SCAN_INTERVAL_SECONDS', '300')),
        START_SCANNER=True,
        MAX_CONTENT_LENGTH=32 * 1024**2,
        SEMANTIC_ENABLED=_enabled(os.environ.get('SEMANTIC_ENABLED', '0')),
        SEMANTIC_CACHE=os.environ.get('SEMANTIC_CACHE') or None,
        SEMANTIC_ORIGIN=os.environ.get('SEMANTIC_ORIGIN') or ORIGIN,
        ADMIN_USERNAME=os.environ.get('ADMIN_USERNAME') or 'admin',
        ADMIN_PASSWORD=os.environ.get('ADMIN_PASSWORD') or 'adminadmin',
        DETAIL_ROOT=os.environ.get('DETAIL_ROOT', '/detail-templates'),
        DETAIL_SOURCE_ID=os.environ.get('DETAIL_SOURCE_ID', ''),
        FILE_WRITES=not _enabled(os.environ.get('LIBRARY_READ_ONLY', 'true')),
    )
    if config:
        app.config.update(config)
    library = Library(app.config['LIBRARY_ROOT'], app.config['DATA_DIR'],
                      app.config['LIBRARY_SUBDIR'], app.config['SCAN_INTERVAL_SECONDS'],
                      app.config['LIBRARY_SOURCE_ID'], app.config['THUMBNAIL_DIR'])
    app.extensions['library'] = library
    semantic = SemanticSearch(library, enabled=app.config['SEMANTIC_ENABLED'],
                              cache=app.config['SEMANTIC_CACHE'], base_url=app.config['SEMANTIC_ORIGIN'])
    app.extensions['semantic'] = semantic
    bind_accounts(app, library)
    bind_markets(app, library)
    bind_files(app, library)
    bind_catalog(app, library)
    bind_details(app, library)
    if app.config['START_SCANNER']:
        library.start()
        semantic.start()

    def error(message, status):
        return jsonify(error=message), status

    def formats_for(file_format):
        if not isinstance(file_format, str):
            raise ValueError('请选择支持的文件格式')
        value = file_format.strip().lower()
        if value and '.' + value not in SUFFIXES:
            raise ValueError('请选择支持的文件格式')
        groups = {'jpg': ('JPG', 'JPEG'), 'tif': ('TIF', 'TIFF')}
        return groups.get(value, (value.upper(),) if value else ())

    def size_category(category):
        if category == '':
            return None
        if not isinstance(category, str) or not category.isascii() or not category.isdecimal() or len(category) > 10:
            raise ValueError('请选择有效的尺寸分类')
        with closing(library.connect()) as db:
            row = db.execute('SELECT id FROM size_categories WHERE id=?', (int(category),)).fetchone()
        if row is None:
            raise ValueError('该尺寸分类已移除，请重新选择')
        return row[0]

    def search_filter(folder, file_format, category):
        if not isinstance(folder, str) or not isinstance(file_format, str):
            raise ValueError('搜索筛选条件无效')
        folder = library._normalize(folder.strip())
        formats = formats_for(file_format)
        category_id = size_category(category)
        allowed = None
        if category_id is not None:
            with closing(library.connect()) as db:
                allowed = {row[0] for row in db.execute(
                    """SELECT a.id FROM size_options s JOIN assets a ON a.width=s.width AND a.height=s.height
                       WHERE s.category=? AND a.error IS NULL""", (category_id,))}
        if folder == '.' and not formats and allowed is None:
            return None

        def include(asset):
            path, identity, suffix = asset
            return ((folder == '.' or path.startswith(folder + '/'))
                    and (not formats or suffix in formats)
                    and (allowed is None or identity in allowed))
        return include

    @app.after_request
    def headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; img-src 'self' data:; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        if request.path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.get('/')
    def home():
        return app.send_static_file('index.html')

    @app.get('/healthz')
    def health():
        return jsonify(ok=True)

    @app.get('/api/status')
    def status():
        return jsonify(dict(library.status(), semantic=semantic.info(),
                            version=app.config['GALLERY_VERSION'], library_path=library.source_id))

    @app.get('/api/errors')
    def errors():
        return jsonify(items=library.errors(), scan=library.scan_errors())

    @app.get('/api/gallery')
    def gallery():
        page = request.args.get('page', 1, type=int)
        if not 1 <= page <= 10_000_000:
            return error('页码超出范围', 400)
        order = request.args.get('order', 'newest')
        if order not in ('newest', 'oldest', 'name'):
            return error('请选择有效的排序方式', 400)
        try:
            formats = formats_for(request.args.get('format', ''))
            category_id = size_category(request.args.get('category', ''))
            folder = library._normalize(request.args.get('folder', '').strip())
            size = int(request.args.get('page_size', '24'))
            if not 1 <= size <= 200:
                raise ValueError('每页数量应为 1 至 200')
            start, end = [int(value) if value else None
                          for value in (request.args.get('added_from'), request.args.get('added_until'))]
            if (any(value is not None and not -9_000_000_000_000 <= value <= 9_000_000_000_000
                    for value in (start, end)) or (start is not None and end is not None and start >= end)):
                raise ValueError('请选择有效的入库时间范围')
        except ValueError as exception:
            return error(str(exception), 400)
        return jsonify(library.gallery(page, size, formats=formats, category=category_id, order=order, folder=folder,
                                       added_from=start, added_until=end))

    @app.get('/api/thumb/<identity>')
    def thumb(identity):
        if len(identity) != 64 or any(c not in '0123456789abcdef' for c in identity):
            return error('找不到该缩略图', 404)
        image = library.thumb(identity)
        if image is None:
            return error('找不到该缩略图', 404)
        return send_file(io.BytesIO(image), mimetype='image/png')

    @app.post('/api/scan')
    def scan():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return error('扫描请求必须使用 JSON', 400)
        if 'folder' in payload:
            return error('图库路径由 Docker 项目配置管理', 400)
        if not library.scan(manual=True):
            return error('当前扫描正在进行，请稍后重试', 409)
        return jsonify(library.status()), 202

    @app.post('/api/search')
    def search():
        image_file = request.files.get('image')
        if image_file is None or not image_file.filename:
            return error('请选择一张参考图片', 400)
        mode = request.form.get('mode', 'original')
        if mode not in ('original', 'similar'):
            return error('请选择找原稿或找相似素材', 400)
        if mode == 'similar' and (semantic.model is None or not semantic.indexed):
            return error('找相似素材需要可用的语义索引，请查看模型状态', 503)
        try:
            include = search_filter(request.form.get('folder', ''), request.form.get('format', ''),
                                    request.form.get('category', ''))
            crop = json.loads(request.form.get('crop', 'null'))
            if crop is not None:
                if (not isinstance(crop, list) or len(crop) != 4
                        or any(type(value) not in (int, float) or not 0 <= value <= 1 for value in crop)
                        or min(crop[2] - crop[0], crop[3] - crop[1]) < .019999):
                    raise ValueError('请框选有效的截图区域')
        except ValueError as exception:
            return error(str(exception), 400)
        started = perf_counter()
        try:
            image, analysis = search_images(image_file.stream, Path(image_file.filename).name)
        except Exception as exception:
            app.logger.debug('Reference image failed to render: %s', exception)
            return error(render_error_message(exception), 422)
        try:
            preview = analysis
            if crop:
                width, height = analysis.size
                analysis = analysis.crop(tuple(round(edge * size)
                                               for edge, size in zip(crop, (width, height) * 2)))
                if min(analysis.size) < 1:
                    return error('所选区域太小', 400)
                image = analysis.resize((WIDTH, max(1, round(WIDTH * analysis.height / analysis.width))))
            if mode == 'similar':
                visual = library.search(image, 100, include=include)['items']
                items = semantic.search(analysis, limit=30, include=include, visual=visual)[:30]
                response = dict(items=items, folder=library.folder)
            else:
                response = library.search(image, analysis=analysis, include=include)
        except Exception:
            app.logger.exception('Image retrieval failed')
            return error('以图搜图暂时无法使用，请查看服务日志', 503)
        response['elapsed_ms'] = max(1, round((perf_counter() - started) * 1000))
        response['preview'] = 'data:image/png;base64,' + b64encode(png_bytes(preview)).decode('ascii')
        response['mode'] = mode
        return jsonify(response)

    @app.post('/api/search/text')
    def search_text():
        payload = request.get_json(silent=True)
        query = payload.get('query') if isinstance(payload, dict) else None
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 120:
            return error('请输入 1 到 120 个字符描述画面', 400)
        if not semantic.enabled:
            return error('请在 Docker 项目中开启自然语言搜索', 503)
        if semantic.model is None or semantic.indexed == 0:
            return error('语义索引正在准备，请查看页面上的模型状态', 503)
        try:
            include = search_filter(payload.get('folder', ''), payload.get('format', ''),
                                    payload.get('category', ''))
        except ValueError as exception:
            return error(str(exception), 400)
        started = perf_counter()
        try:
            items = semantic.search(query.strip(), include=include)
        except Exception:
            app.logger.exception('Semantic retrieval failed')
            return error('本地语义搜索暂时无法使用', 503)
        return jsonify(items=items, folder=library.folder,
                       elapsed_ms=max(1, round((perf_counter() - started) * 1000)))

    @app.errorhandler(413)
    def too_large(_exception):
        if request.path == '/api/catalog/templates':
            return error('批量上传模板的总大小上限为 48 MiB', 413)
        if request.path == '/api/files/upload':
            return error('单文件上限为 256 MiB', 413)
        return error('参考图上传上限为 32 MB', 413)

    return app
