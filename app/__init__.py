"""HTTP entry points for the local NAS gallery."""

import io
from datetime import datetime, timedelta
from .events import SHANGHAI
import os
import secrets
import json
from base64 import b64encode
from functools import lru_cache
from pathlib import Path
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor, TimeoutError as SearchTimeout
from threading import BoundedSemaphore, Lock
from time import perf_counter, sleep

from flask import Flask, jsonify, request, send_file, session

from .visual import VisualClient
from .accounts import bind_accounts
from .ai_workflows import bind_ai_workflows
from .markets import bind_markets
from .notifications import bind_notifications
from .events import bind_events
from .operations import bind_operations
from .catalog import bind_catalog
from .files import bind_files
from .details import bind_details
from .imaging import SUFFIXES, WIDTH, png_bytes, search_images
from .library import Library, render_error_message


def _enabled(value):
    return value.strip().lower() in ('1', 'true', 'yes', 'on')


def create_app(config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        LIBRARY_ROOT=os.environ.get('LIBRARY_ROOT', './shared'),
        GALLERY_VERSION=os.environ.get('GALLERY_VERSION', 'dev'),
        VISUAL_ENDPOINT=os.environ.get('VISUAL_ENDPOINT',''),
        VISUAL_TOKEN=os.environ.get('VISUAL_TOKEN',''),
        VISUAL_CA_FILE=os.environ.get('VISUAL_CA_FILE',''),
        VISUAL_TOKEN_FILE=os.environ.get('VISUAL_TOKEN_FILE',''),
        VISUAL_MIN_INDEXED=os.environ.get('VISUAL_MIN_INDEXED','0'),
        DATA_DIR=os.environ.get('DATA_DIR', './data'),
        THUMBNAIL_DIR=os.environ.get('THUMBNAIL_DIR') or None,
        LIBRARY_SUBDIR=os.environ.get('LIBRARY_SUBDIR', '.'),
        LIBRARY_SOURCE_ID=os.environ.get('LIBRARY_SOURCE_ID', ''),
        SCAN_INTERVAL_SECONDS=int(os.environ.get('SCAN_INTERVAL_SECONDS', '300')),
        START_SCANNER=True,
        PRINT_SEARCH=_enabled(os.environ.get('GALLERY_PRINT_SEARCH', 'true')),
        REUSE_SEARCH_PREVIEW=_enabled(os.environ.get('GALLERY_REUSE_PREVIEW', 'true')),
        MAX_CONTENT_LENGTH=32 * 1024**2,
        AI_ARCHIVE_ROOT=os.environ.get('AI_ARCHIVE_ROOT'),
        AI_ARCHIVE_SOURCE_ID=os.environ.get('AI_ARCHIVE_SOURCE_ID',''),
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
    visual = None
    if app.config['VISUAL_ENDPOINT']:
        try:
            token = app.config['VISUAL_TOKEN']
            if app.config['VISUAL_TOKEN_FILE']:
                token = Path(app.config['VISUAL_TOKEN_FILE']).read_text('ascii').strip()
            visual = VisualClient(app.config['VISUAL_ENDPOINT'],token,
                                  app.config['VISUAL_MIN_INDEXED'],app.config['VISUAL_CA_FILE'])
        except (OSError,ValueError):
            app.logger.warning('Invalid visual service configuration. Local search only.')
    search_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reference-search")
    search_slots = BoundedSemaphore(1)
    poll_slot = BoundedSemaphore(1)
    thumb_slots = BoundedSemaphore(2)
    jobs = {}
    jobs_lock = Lock()
    bind_accounts(app, library)
    bind_ai_workflows(app, library)
    bind_markets(app, library)
    bind_events(app, library)
    bind_operations(app, library)
    bind_notifications(app, library)
    bind_files(app, library)
    bind_catalog(app, library)
    bind_details(app, library)
    if app.config['START_SCANNER']:
        library.start()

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
                    """SELECT a.id FROM size_options s JOIN asset_catalog a ON a.width=s.width AND a.height=s.height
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
            "default-src 'self'; img-src 'self' data: blob: https://cdn.shopify.com https://i.pinimg.com https://th.wallhaven.cc https://*.tiktokcdn-eu.com https://*.tiktokcdn.com https://*.tiktokcdn-us.com; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self' https://lens.google.com https://www.google.com"
        )
        cacheable_thumb = request.endpoint in ('thumb', 'detail_preview', 'files.file_thumbnail') and response.status_code in (200,304)
        if request.path.startswith('/api/') and not cacheable_thumb:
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
        return jsonify(dict(library.status(),visual_worker=visual.state if visual else None,
                            version=app.config['GALLERY_VERSION'], print_search=app.config['PRINT_SEARCH'],
                            library_path=library.source_id))

    @app.get('/api/errors')
    def errors():
        return jsonify(items=library.errors(), scan=library.scan_errors())

    # Each committed scan batch invalidates all filename modes together.
    @lru_cache(maxsize=32)
    def recent_names(revision, filename, name_mode, size, order):
        return library.gallery(1, size, filename=filename, name_mode=name_mode, order=order, quick=True)

    @app.get('/api/gallery/arrivals')
    def arrivals():
        day = datetime.now(SHANGHAI).replace(hour=0,minute=0,second=0,microsecond=0)
        slides = []
        for offset in range(7):
            date = day - timedelta(days=offset)
            start = int(date.timestamp()) * 1000
            results = library.gallery(1, 12, added_from=start, added_until=start+86400000, quick=True)
            for i in range(0, len(results['items']), 6):
                slides.append(dict(date=date.date().isoformat(),folder=results['folder'],
                                   items=results['items'][i:i+6]))
        return jsonify(slides=slides)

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
            filename = request.args.get('filename', '').strip()
            name_mode = request.args.get('name_mode', 'auto')
            if name_mode not in ('auto', 'prefix', 'contains'):
                raise ValueError('请选择有效的文件名匹配方式')
            if len(filename) > 255 or '\0' in filename:
                raise ValueError('请输入不超过 255 个字符的文件名')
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
        quick = request.args.get('quick') == '1'
        if (quick and page == 1 and size <= 50 and folder == '.' and not formats and category_id is None
                and start is None and end is None and filename):
            key = filename.lower() if filename.isascii() else filename
            return jsonify(recent_names(library.search_revision, key, name_mode, size, order))
        return jsonify(library.gallery(page, size, formats=formats, category=category_id, order=order, folder=folder,
                                       added_from=start, added_until=end, filename=filename,
                                       quick=quick, name_mode=name_mode))

    @app.get('/api/thumb/<identity>')
    def thumb(identity):
        if len(identity) != 64 or any(c not in '0123456789abcdef' for c in identity):
            return error('找不到该缩略图', 404)
        if not thumb_slots.acquire(blocking=False):
            return jsonify(error='缩略图正在加载，请稍候'), 503, {'Retry-After': '1'}
        try:
            image = library.thumb(identity)
        finally:
            thumb_slots.release()
        if image is None:
            return error('找不到该缩略图', 404)
        response = send_file(io.BytesIO(image), mimetype='image/png', etag=identity, max_age=900)
        response.cache_control.public = False
        response.cache_control.private = True
        response.vary.add('Cookie')
        return response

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

    def milliseconds(start):
        return round((perf_counter() - start) * 1000)

    def search_error(start, message, status, reason):
        return jsonify(error=message, search_status=reason, timing_ms={'server': milliseconds(start)}), status

    def search_response(job, wait=0):
        try:
            result = job['task'].result(timeout=wait)
        except SearchTimeout:
            if not job.get('progressive'):
                return search_error(job['request_start'], '处理时间较长，请通过以图搜图页面查看进度', 503, 'timeout')
            return jsonify(ticket=job['ticket'], partial=job.get('partial')), 202
        except LookupError as exc:
            return search_error(job['request_start'], str(exc), 503, 'not_ready')
        except Exception:
            app.logger.exception('Image retrieval failed')
            return search_error(job['request_start'], '以图搜图暂时无法使用，请查看服务日志', 503, 'error')
        return jsonify(result) if isinstance(result, dict) else result

    @app.get('/api/search/jobs/<ticket>')
    def search_progress(ticket):
        with jobs_lock:
            job = jobs.get(ticket)
        if not job or job['owner'] != session.get('nas_csrf') or perf_counter()-job['start'] > 180:
            return error('搜索已过期，请重新搜索', 404)
        # Only one of the four HTTP threads may wait. Older clients keep polling.
        if request.args.get('wait') == '1' and not job['task'].done() and poll_slot.acquire(False):
            try:
                return search_response(job, .20)
            finally:
                poll_slot.release()
        return search_response(job)

    @app.post('/api/search')
    def search():
        request_start = perf_counter()
        image_file = request.files.get('image')
        asset_id = request.form.get('asset_id')
        if asset_id is not None:
            if image_file is not None or len(asset_id) != 64 or not request.form.get('asset_version'):
                return search_error(request_start, '无效的图库参考图', 400, 'invalid')
        elif image_file is None or not image_file.filename:
            return search_error(request_start, '请选择一张参考图片', 400, 'invalid')
        mode = request.form.get('mode', 'original')
        if mode == 'product' and not app.config['PRINT_SEARCH']:
            return search_error(request_start, '商品图找设计稿暂未启用', 400, 'disabled')
        if mode not in ('original', 'similar', 'product'):
            return search_error(request_start, '请选择有效的搜图模式', 400, 'invalid')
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
            return search_error(request_start, str(exception), 400, 'invalid')
        started = perf_counter()
        progressive = request.form.get('progressive') == '1'
        need_preview = request.form.get('preview') != '0'
        job = dict(ticket=secrets.token_urlsafe(20), owner=session.get('nas_csrf'), start=started,
                   request_start=request_start, progressive=progressive)
        task = None
        if not search_slots.acquire(blocking=False):
            return search_error(request_start, '图像搜索正在处理其他请求，请稍后再试', 503, 'busy')
        try:
            if asset_id is not None:
                try:
                    cached = app.extensions['search_preview'].resolve(
                        library, asset_id, request.form['asset_version'])
                except OSError:
                    return search_error(request_start, '素材已变化，请重新打开预览', 409, 'stale_asset')
                if cached is None:
                    return search_error(request_start, '预览已过期，请使用图片搜索', 409, 'preview_expired')
                original = io.BytesIO(cached)
                filename = 'preview.png'
            else:
                original = io.BytesIO(image_file.read())
                filename = Path(image_file.filename).name

            timings = {'prepare': milliseconds(request_start)}
            submitted = perf_counter()

            def match_reference():
                timings['queue'] = milliseconds(submitted)
                decoding = perf_counter()
                try:
                    image, analysis = search_images(original, filename, interactive=True)
                except Exception as exc:
                    return search_error(request_start, render_error_message(exc), 422, 'decode_error')
                preview = analysis
                focus = crop and crop != [0, 0, 1, 1]
                if focus:
                    width, height = analysis.size
                    analysis = analysis.crop(tuple(round(edge * size)
                                                   for edge, size in zip(crop, (width, height) * 2)))
                    if min(analysis.size) < 1:
                        return search_error(request_start, '所选区域太小', 400, 'invalid')
                    image = analysis.resize((WIDTH, max(1, round(WIDTH * analysis.height / analysis.width))))
                timings['decode'] = milliseconds(decoding)
                limit = 60 if mode == 'original' else 30
                def report(first):
                    job['partial'] = dict(first, mode=mode, elapsed_ms=round((perf_counter()-started)*1000))
                waiting = perf_counter()
                if progressive and library.search_background:
                    while library.search_index is None and perf_counter()-started < 90:
                        sleep(.25)
                timings['index_wait'] = milliseconds(waiting)
                submitting = perf_counter()
                eligible = mode == 'similar' and include is None
                ai = visual.submit(analysis) if visual and eligible else None
                timings['visual_submit'] = milliseconds(submitting)
                matching = perf_counter()
                result = library.search(image, limit, include=include,
                                         analysis=analysis, similar=mode == 'similar', crop=bool(focus),
                                         product=mode == 'product',
                                         interactive=True, on_candidates=report if progressive else None)
                timings['matching'] = milliseconds(matching)
                merging = perf_counter()
                visual_status = 'disabled' if visual is None else 'bypassed'
                if visual and eligible:
                    visual_status = VisualClient.merge(ai, result, library)
                timings['visual_wait'] = milliseconds(merging)
                result['visual_status'] = visual_status
                result['reference_source'] = 'gallery' if asset_id is not None else 'upload'
                encoding = perf_counter()
                result['elapsed_ms'] = max(1, round((perf_counter() - started)*1000))
                if need_preview:
                    result['preview'] = 'data:image/png;base64,'+b64encode(png_bytes(preview)).decode('ascii')
                timings['preview'] = milliseconds(encoding)
                timings['server'] = milliseconds(request_start)
                result.setdefault('timing_ms', {}).update(timings)
                result['search_status'] = 'ok' if result['items'] else 'empty'
                result['mode'] = mode
                result['region_indexing'] = mode != 'product' and library.search_background and not library.region_complete
                return result

            def with_context():
                library.search_active.set()
                try:
                    with app.app_context():
                        return match_reference()
                finally:
                    library.search_active.clear()

            task = search_pool.submit(with_context)
            task.add_done_callback(lambda _: search_slots.release())
        finally:
            if task is None:
                search_slots.release()
        job['task'] = task
        if progressive:
            with jobs_lock:
                for key in list(jobs):
                    if perf_counter()-jobs[key]['start'] > 180:
                        del jobs[key]
                while len(jobs) >= 8:
                    del jobs[next(iter(jobs))]
                jobs[job['ticket']] = job
            return search_response(job, .35)
        return search_response(job, 120)

    @app.errorhandler(413)
    def too_large(_exception):
        if request.path == '/api/ai/jobs':
            return error('AI 批量上传总大小上限为 32 MB', 413)
        if request.path == '/api/catalog/templates':
            return error('批量上传模板的总大小上限为 48 MiB', 413)
        if request.path == '/api/files/upload':
            return error('单文件上限为 256 MiB', 413)
        return error('参考图上传上限为 32 MB', 413)

    return app
