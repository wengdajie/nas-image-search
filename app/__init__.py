"""HTTP entry points for the local NAS gallery."""

import io
import os
from base64 import b64encode
from pathlib import Path

from flask import Flask, jsonify, request, send_file

from .imaging import png_bytes, thumbnail
from .library import Library, render_error_message


def create_app(config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        LIBRARY_ROOT=os.environ.get('LIBRARY_ROOT', './shared'),
        DATA_DIR=os.environ.get('DATA_DIR', './data'),
        LIBRARY_SUBDIR=os.environ.get('LIBRARY_SUBDIR', '.'),
        LIBRARY_SOURCE_ID=os.environ.get('LIBRARY_SOURCE_ID', ''),
        SCAN_INTERVAL_SECONDS=int(os.environ.get('SCAN_INTERVAL_SECONDS', '300')),
        START_SCANNER=True,
        MAX_CONTENT_LENGTH=32 * 1024**2,
    )
    if config:
        app.config.update(config)
    library = Library(app.config['LIBRARY_ROOT'], app.config['DATA_DIR'],
                      app.config['LIBRARY_SUBDIR'], app.config['SCAN_INTERVAL_SECONDS'],
                      app.config['LIBRARY_SOURCE_ID'])
    app.extensions['library'] = library
    if app.config['START_SCANNER']:
        library.start()

    def error(message, status):
        return jsonify(error=message), status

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
        return jsonify(library.status())

    @app.get('/api/errors')
    def errors():
        return jsonify(items=library.errors())

    @app.get('/api/gallery')
    def gallery():
        page = request.args.get('page', 1, type=int)
        if not 1 <= page <= 10_000_000:
            return error('页码超出范围', 400)
        return jsonify(library.gallery(page))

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
        folder = payload.get('folder')
        if 'folder' in payload and not isinstance(folder, str):
            return error('请输入有效的文件夹路径', 400)
        try:
            if not library.scan(manual=True, folder=folder):
                return error('当前扫描正在进行，请稍后重试', 409)
        except ValueError as exception:
            return error(str(exception), 400)
        return jsonify(library.status()), 202

    @app.post('/api/search')
    def search():
        image_file = request.files.get('image')
        if image_file is None or not image_file.filename:
            return error('请选择一张参考图片', 400)
        try:
            image = thumbnail(image_file.stream, Path(image_file.filename).name)
        except Exception as exception:
            app.logger.debug('Reference image failed to render: %s', exception)
            return error(render_error_message(exception), 422)
        response = library.search(image)
        response['preview'] = 'data:image/png;base64,' + b64encode(png_bytes(image)).decode('ascii')
        return jsonify(response)

    @app.errorhandler(413)
    def too_large(_exception):
        return error('参考图上传上限为 32 MB', 413)

    return app
