"""Named size filters and reusable pattern mockup templates."""

import hmac
import io
from contextlib import closing
from pathlib import Path

from flask import Blueprint, jsonify, request, send_file, session
from PIL import Image, ImageOps

from .imaging import export_image, png_bytes


SCHEMA = """
CREATE TABLE IF NOT EXISTS size_categories (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, width INTEGER NOT NULL, height INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS mockup_templates (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, image BLOB NOT NULL,
    x INTEGER NOT NULL, y INTEGER NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL,
    radius INTEGER NOT NULL, layer TEXT NOT NULL, fit TEXT NOT NULL
);
"""


def bind_catalog(app, library):
    routes = Blueprint('catalog', __name__, url_prefix='/api/catalog')
    with closing(library.connect()) as db:
        db.executescript(SCHEMA)

    @routes.before_request
    def guard():
        if request.method in ('GET', 'HEAD', 'OPTIONS'):
            return None
        csrf = session.get('nas_csrf')
        if not csrf:
            return jsonify(error='请先登录图库设置'), 401
        if not hmac.compare_digest(request.headers.get('X-NAS-CSRF', '').encode(), csrf.encode()):
            return jsonify(error='设置会话已失效，请重新登录'), 403
        return None

    @routes.get('')
    def settings():
        with closing(library.connect()) as db:
            categories = [dict(row) for row in db.execute(
                'SELECT id, name, width, height FROM size_categories ORDER BY id')]
            templates = [dict(row) for row in db.execute(
                'SELECT id, name, x, y, width, height, radius, layer, fit FROM mockup_templates ORDER BY id')]
        return jsonify(categories=categories, templates=templates)

    @routes.post('/sizes')
    def add_size():
        data = request.get_json(silent=True)
        name = data.get('name') if isinstance(data, dict) else None
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
            return jsonify(error='分类名称须为 1 至 60 个字符'), 400
        width, height = data.get('width'), data.get('height')
        if any(type(value) is not int or not 1 <= value <= 100_000 for value in (width, height)):
            return jsonify(error='请输入有效的像素宽度和高度'), 400
        with closing(library.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT COUNT(*) FROM size_categories').fetchone()[0] >= 80:
                return jsonify(error='最多可保存 80 个尺寸分类'), 409
            result = db.execute('INSERT OR IGNORE INTO size_categories(name,width,height) VALUES (?,?,?)',
                                (name.strip(), width, height))
            if not result.rowcount:
                return jsonify(error='已存在同名尺寸分类'), 409
        return jsonify(id=result.lastrowid), 201

    @routes.delete('/sizes/<int:identity>')
    def delete_size(identity):
        with closing(library.connect()) as db, db:
            db.execute('DELETE FROM size_categories WHERE id=?', (identity,))
        return jsonify(ok=True)

    def placement(data):
        try:
            x, y, width, height, radius = (int(data[key]) for key in ('x', 'y', 'width', 'height', 'radius'))
        except (ValueError, TypeError, KeyError, OverflowError):
            raise ValueError('请输入有效的印刷区域') from None
        if (min(x, y) < 0 or min(width, height) < 1 or x + width > 100 or y + height > 100
                or not 0 <= radius <= 50):
            raise ValueError('印刷区域和圆角应在模板范围内')
        layer, fit = data.get('layer'), data.get('fit')
        if layer not in ('front', 'back') or fit not in ('contain', 'cover'):
            raise ValueError('请选择有效的叠放方式和适配方式')
        return x, y, width, height, radius, layer, fit

    @routes.post('/templates')
    def add_templates():
        request.max_content_length = 48 * 1024**2
        uploads = request.files.getlist('templates')
        if not 1 <= len(uploads) <= 8:
            return jsonify(error='请选择 1 至 8 张模板图片'), 400
        with closing(library.connect()) as db:
            if db.execute('SELECT COUNT(*) FROM mockup_templates').fetchone()[0] + len(uploads) > 40:
                return jsonify(error='最多可保存 40 个模板'), 409
        try:
            position = placement(request.form)
            rows = []
            for upload in uploads:
                if upload.stream.seek(0, io.SEEK_END) > 8 * 1024**2:
                    raise ValueError('单个模板文件上限为 8 MiB')
                upload.stream.seek(0)
                with Image.open(upload.stream, formats=('PNG', 'JPEG', 'WEBP')) as source:
                    if source.width * source.height > 16_000_000:
                        raise ValueError('模板图片不能超过 1600 万像素')
                    image = ImageOps.exif_transpose(source).convert('RGBA')
                    image.thumbnail((1000, 1000))
                    rows.append((Path(upload.filename or '').stem[:60] or '样机模板', png_bytes(image), *position))
        except (OSError, Image.DecompressionBombError):
            return jsonify(error='请使用可读取的 PNG、JPG 或 WebP 模板'), 422
        except ValueError as error:
            return jsonify(error=str(error)), 400
        with closing(library.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT COUNT(*) FROM mockup_templates').fetchone()[0] + len(rows) > 40:
                return jsonify(error='最多可保存 40 个模板'), 409
            db.executemany("""INSERT INTO mockup_templates(name,image,x,y,width,height,radius,layer,fit)
                              VALUES (?,?,?,?,?,?,?,?,?)""", rows)
        return jsonify(count=len(rows)), 201

    @routes.post('/templates/<int:identity>')
    def update_template(identity):
        data = request.get_json(silent=True)
        name = data.get('name') if isinstance(data, dict) else None
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
            return jsonify(error='模板名称须为 1 至 60 个字符'), 400
        try:
            position = placement(data)
        except ValueError as error:
            return jsonify(error=str(error)), 400
        with closing(library.connect()) as db, db:
            result = db.execute("""UPDATE mockup_templates SET name=?,x=?,y=?,width=?,height=?,radius=?,layer=?,fit=?
                                   WHERE id=?""", (name.strip(), *position, identity))
            if not result.rowcount:
                return jsonify(error='找不到此模板'), 404
        return jsonify(ok=True)

    @routes.delete('/templates/<int:identity>')
    def delete_template(identity):
        with closing(library.connect()) as db, db:
            db.execute('DELETE FROM mockup_templates WHERE id=?', (identity,))
        return jsonify(ok=True)

    @routes.get('/templates/<int:identity>/image')
    def template_image(identity):
        with closing(library.connect()) as db:
            row = db.execute('SELECT image FROM mockup_templates WHERE id=?', (identity,)).fetchone()
        if not row:
            return jsonify(error='找不到此模板'), 404
        return send_file(io.BytesIO(row[0]), mimetype='image/png')

    @routes.get('/art/<identity>')
    def artwork(identity):
        if len(identity) != 64 or any(char not in '0123456789abcdef' for char in identity):
            return jsonify(error='找不到此素材'), 404
        with closing(library.connect()) as db:
            row = db.execute('SELECT path FROM assets WHERE id=? AND error IS NULL', (identity,)).fetchone()
        if not row:
            return jsonify(error='找不到此素材'), 404
        path = row[0]
        try:
            with library._open_file(str(Path(library.folder) / path)) as original:
                image, _ = export_image(original, path, 1000, alpha=True)
        except (OSError, ValueError, RuntimeError, Image.DecompressionBombError):
            return jsonify(error='素材暂时无法生成样机预览'), 422
        return send_file(io.BytesIO(png_bytes(image)), mimetype='image/png')

    app.register_blueprint(routes)
