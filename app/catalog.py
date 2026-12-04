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
CREATE TABLE IF NOT EXISTS size_options (
    category INTEGER NOT NULL REFERENCES size_categories(id) ON DELETE CASCADE,
    width INTEGER NOT NULL, height INTEGER NOT NULL, PRIMARY KEY(category,width,height)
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
        with db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("""INSERT INTO size_options SELECT id,width,height FROM size_categories c
                          WHERE NOT EXISTS (SELECT 1 FROM size_options WHERE category=c.id)""")
            columns = {row['name'] for row in db.execute('PRAGMA table_info(mockup_templates)')}
            if 'product_group' not in columns:
                db.execute("ALTER TABLE mockup_templates ADD COLUMN product_group TEXT NOT NULL DEFAULT ''")
            if 'mask' not in columns:
                db.execute('ALTER TABLE mockup_templates ADD COLUMN mask BLOB')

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
            db.execute('BEGIN')
            categories = {row['id']: dict(row, sizes=[]) for row in db.execute(
                'SELECT id, name, width, height FROM size_categories ORDER BY id')}
            for row in db.execute('SELECT category,width,height FROM size_options ORDER BY width,height'):
                categories[row['category']]['sizes'].append(dict(width=row['width'], height=row['height']))
            templates = [dict(row) for row in db.execute(
                'SELECT id, name, product_group, x, y, width, height, radius, layer, fit, mask IS NOT NULL AS layered '
                'FROM mockup_templates ORDER BY id')]
        return jsonify(categories=list(categories.values()), templates=templates)

    @routes.post('/sizes')
    @routes.post('/sizes/<int:identity>')
    def save_size(identity=None):
        data = request.get_json(silent=True)
        name = data.get('name') if isinstance(data, dict) else None
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
            return jsonify(error='分类名称须为 1 至 60 个字符'), 400
        choices = data.get('sizes', [data])
        if not isinstance(choices, list) or not 1 <= len(choices) <= 100:
            return jsonify(error='每个分类需要 1 至 100 组尺寸'), 400
        sizes = []
        for row in choices:
            if not isinstance(row, dict):
                return jsonify(error='请输入有效的像素宽度和高度'), 400
            values = row.get('width'), row.get('height')
            if any(type(value) is not int or not 1 <= value <= 100_000 for value in values):
                return jsonify(error='请输入有效的像素宽度和高度'), 400
            sizes.append(values)
        sizes = list(dict.fromkeys(sizes))
        with closing(library.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM size_categories WHERE name=? AND id IS NOT ?',
                          (name.strip(), identity)).fetchone():
                return jsonify(error='已存在同名尺寸分类'), 409
            if identity is None:
                if db.execute('SELECT COUNT(*) FROM size_categories').fetchone()[0] >= 80:
                    return jsonify(error='最多可保存 80 个尺寸分类'), 409
                result = db.execute('INSERT INTO size_categories(name,width,height) VALUES (?,?,?)',
                                    (name.strip(), *sizes[0]))
                category = result.lastrowid
            else:
                result = db.execute('UPDATE size_categories SET name=?,width=?,height=? WHERE id=?',
                                    (name.strip(), *sizes[0], identity))
                if not result.rowcount:
                    return jsonify(error='找不到该尺寸分类'), 404
                category = identity
                db.execute('DELETE FROM size_options WHERE category=?', (category,))
            db.executemany('INSERT INTO size_options VALUES (?,?,?)',
                           ((category, width, height) for width, height in sizes))
        return jsonify(id=category), 201 if identity is None else 200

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

    def layer_image(upload, formats):
        if upload.stream.seek(0, io.SEEK_END) > 8 * 1024**2:
            raise ValueError('单个模板文件上限为 8 MiB')
        upload.stream.seek(0)
        with Image.open(upload.stream, formats=formats) as source:
            if source.width * source.height > 16_000_000:
                raise ValueError('模板图片不能超过 1600 万像素')
            return ImageOps.exif_transpose(source).convert('RGBA')

    def upload_layers(background, mask):
        base = layer_image(background, ('PNG', 'JPEG', 'WEBP'))
        overlay = layer_image(mask, ('PNG', 'WEBP'))
        if base.size != overlay.size:
            raise ValueError('底图和蒙版的宽度与高度必须一致')
        if overlay.getchannel('A').getextrema()[0] == 255:
            raise ValueError('蒙版必须留出透明或半透明区域，才能显示中间层的图案')
        base.thumbnail((1000, 1000))
        overlay.thumbnail((1000, 1000))
        return png_bytes(base), png_bytes(overlay)

    @routes.post('/templates')
    def add_templates():
        request.max_content_length = 48 * 1024**2
        if 'backgrounds' in request.files or 'masks' in request.files:
            backgrounds = request.files.getlist('backgrounds')
            masks = request.files.getlist('masks')
            names = request.form.getlist('names')
            if not 1 <= len(backgrounds) == len(masks) == len(names) <= 8:
                return jsonify(error='请为每套模板分别上传一张底图和一张蒙版'), 400
            group = request.form.get('product_group', '').strip()
            if len(group) > 60:
                return jsonify(error='产品组名称最多 60 个字符'), 400
            try:
                rows = [(group, (name.strip() or Path(base.filename or '').stem or '样机模板')[:60],
                         *upload_layers(base, mask)) for name, base, mask in zip(names, backgrounds, masks)]
            except (OSError, Image.DecompressionBombError):
                return jsonify(error='底图或蒙版无法读取，请检查图片格式'), 422
            except ValueError as error:
                return jsonify(error=str(error)), 400
            with closing(library.connect()) as db, db:
                db.execute('BEGIN IMMEDIATE')
                if db.execute('SELECT COUNT(*) FROM mockup_templates').fetchone()[0] + len(rows) > 40:
                    return jsonify(error='最多可保存 40 个模板'), 409
                db.executemany('''INSERT INTO mockup_templates(product_group,name,image,mask,x,y,width,height,radius,layer,fit)
                                  VALUES (?,?,?,?,0,0,100,100,0,'back','cover')''', rows)
            return jsonify(count=len(rows)), 201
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
                image = layer_image(upload, ('PNG', 'JPEG', 'WEBP'))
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
        request.max_content_length = 17 * 1024**2
        data = request.get_json(silent=True) if request.is_json else request.form.to_dict()
        name = data.get('name') if isinstance(data, dict) else None
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
            return jsonify(error='模板名称须为 1 至 60 个字符'), 400
        if not request.is_json:
            group = data.get('product_group')
            if group is not None and len(group.strip()) > 60:
                return jsonify(error='产品组名称最多 60 个字符'), 400
            background, mask = request.files.get('backgrounds'), request.files.get('masks')
            if bool(background) != bool(mask):
                return jsonify(error='替换时请同时上传底图和蒙版'), 400
            try:
                layers = upload_layers(background, mask) if background else None
            except (OSError, Image.DecompressionBombError):
                return jsonify(error='底图或蒙版无法读取，请检查图片格式'), 422
            except ValueError as error:
                return jsonify(error=str(error)), 400
            with closing(library.connect()) as db, db:
                if group is not None:
                    db.execute('UPDATE mockup_templates SET product_group=? WHERE id=?', (group.strip(), identity))
                if layers:
                    result = db.execute('UPDATE mockup_templates SET name=?, image=?, mask=? WHERE id=?',
                                        (name.strip(), *layers, identity))
                else:
                    result = db.execute('UPDATE mockup_templates SET name=? WHERE id=?', (name.strip(), identity))
                if not result.rowcount:
                    return jsonify(error='找不到此模板'), 404
            return jsonify(ok=True)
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

    @routes.get('/templates/<int:identity>/mask')
    def template_mask(identity):
        with closing(library.connect()) as db:
            row = db.execute('SELECT mask FROM mockup_templates WHERE id=? AND mask IS NOT NULL',
                             (identity,)).fetchone()
        if not row:
            return jsonify(error='找不到此蒙版'), 404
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
