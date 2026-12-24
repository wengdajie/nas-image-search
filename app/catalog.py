"""Named size filters and reusable pattern mockup templates."""

import hmac
import io
import json
import os
import secrets
from threading import Lock
from time import monotonic
from contextlib import closing
from pathlib import Path

from flask import Blueprint, jsonify, request, send_file, session
from PIL import Image, ImageOps

from .imaging import export_image, png_bytes
from .library import _stamp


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
CREATE TABLE IF NOT EXISTS mockup_straps (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, image BLOB NOT NULL,
    mode TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1
);
"""


class SearchPreview:
    """Reuse only the most recent gallery PNG, never an uploaded reference."""

    def __init__(self):
        self.lock = Lock()
        self.entry = None

    def offer(self, library, identity, data):
        # Spend at most two of the bytes saved per indexed asset. Small libraries
        # and oversized previews keep the existing browser upload path.
        if library.search_index is None or len(data) > min(1536 * 1024, library.search_loaded_count * 2):
            return None
        version = secrets.token_urlsafe(18)
        with self.lock:
            self.entry = (session['nas_csrf'], identity, version, monotonic(), data)
        return version

    def resolve(self, library, identity, version):
        with self.lock:
            if self.entry and monotonic() - self.entry[3] > 60:
                self.entry = None
            if not self.entry or self.entry[:3] != (session['nas_csrf'], identity, version):
                return None
            data = self.entry[4]
        # A rescan can replace the ID, or the file can change before the scan.
        with closing(library.connect()) as db:
            row = db.execute('SELECT path,mtime,ctime,size FROM assets WHERE id=? AND error IS NULL',
                             (identity,)).fetchone()
        if not row:
            raise FileNotFoundError
        with library._open_file(str(Path(library.folder) / row[0])) as stream:
            if _stamp(os.fstat(stream.fileno())) != tuple(row[1:]):
                raise FileNotFoundError
        return data


def bind_catalog(app, library):
    preview = app.extensions['search_preview'] = SearchPreview()
    routes = Blueprint('catalog', __name__, url_prefix='/api/catalog')
    with closing(library.connect()) as db:
        db.executescript(SCHEMA)
        with db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("""INSERT INTO size_options SELECT id,width,height FROM size_categories c
                          WHERE NOT EXISTS (SELECT 1 FROM size_options WHERE category=c.id)""")
            if 'audience' not in {r[1] for r in db.execute('PRAGMA table_info(mockup_straps)')}:
                db.execute("ALTER TABLE mockup_straps ADD COLUMN audience TEXT NOT NULL DEFAULT '中性'")
            columns = {row['name'] for row in db.execute('PRAGMA table_info(mockup_templates)')}
            if 'product_group' not in columns:
                db.execute("ALTER TABLE mockup_templates ADD COLUMN product_group TEXT NOT NULL DEFAULT ''")
            if 'mask' not in columns:
                db.execute('ALTER TABLE mockup_templates ADD COLUMN mask BLOB')
            if 'print_area' not in columns:
                db.execute('ALTER TABLE mockup_templates ADD COLUMN print_area TEXT')
            if 'revision' not in columns:
                db.execute('ALTER TABLE mockup_templates ADD COLUMN revision INTEGER NOT NULL DEFAULT 1')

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
                'SELECT id, name, product_group, x, y, width, height, radius, layer, fit, revision, print_area, mask IS NOT NULL AS layered '
                'FROM mockup_templates ORDER BY id')]
            for item in templates:
                item['print_area'] = json.loads(item['print_area'] or '{}')
            straps = [dict(row) for row in db.execute('SELECT id,name,mode,audience,revision FROM mockup_straps ORDER BY id')]
        return jsonify(categories=list(categories.values()), templates=templates, straps=straps)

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

    def print_area(form):
        area = {}
        for key, limit in [('width',500), ('height',800), ('x',500), ('y',800)]:
            value = form.get('print_' + key, '').strip()
            if value:
                if not value.isascii() or not value.isdigit() or len(value)>3 or int(value)>limit:
                    raise ValueError('请按 500 × 800 标准画布填写整数坐标及尺寸')
                area[key] = int(value)
        w, h = area.get('width',349), area.get('height',733)
        if not w or not h or area.get('x',0)+w > 500 or area.get('y',0)+h > 800:
            raise ValueError('贴图区必须在画布内，宽高不能为零')
        area['fit'] = form.get('print_fit','stretch')
        if area['fit'] not in ('stretch','cover','contain'):
            raise ValueError('请选择有效的图案填充方式')
        return json.dumps(area)

    @routes.post('/template-groups')
    def save_group():
        request.max_content_length = 48 * 1024**2
        group = request.form.get('product_group','').strip()
        names = [s.strip() for s in request.form.getlist('names')]
        if not group or len(group)>60 or not 1 <= len(names) <= 40:
            return jsonify(error='请填写产品组名称和 1–40 个颜色'), 400
        if any(not name or len(name)>60 for name in names) or len(set(names))!=len(names):
            return jsonify(error='组内颜色名称不能为空或重复，最多 60 字'), 400
        try:
            area = print_area(request.form)
            original = request.form.get('original','')
            ids = [int(v) for v in request.form.getlist('ids')]
            versions = [int(v) for v in request.form.getlist('versions')]
            removed = [int(v) for v in request.form.getlist('removed')]
            kept = [i for i in ids if i]
            if (len(ids)!=len(names) or len(kept+removed)!=len(set(kept+removed))
                    or any(i<0 or i>2**63-1 for i in ids+removed)):
                raise ValueError('颜色记录无效，请刷新后重试')
            rows = []
            for i, (identity, name) in enumerate(zip(ids,names)):
                base, mask = request.files.get(f'base{i}'), request.files.get(f'mask{i}')
                if bool(base)!=bool(mask) or (not identity and not base):
                    raise ValueError(f'请为「{name}」同时上传底图与透明蒙版')
                rows.append((identity, name, upload_layers(base,mask) if base else None))
        except (OSError, Image.DecompressionBombError):
            return jsonify(error='图片无法读取，请检查底图和透明蒙版'), 422
        except ValueError as error:
            return jsonify(error=str(error)), 400
        with closing(library.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            entries = db.execute('SELECT id,product_group,revision FROM mockup_templates ORDER BY id').fetchall()
            members = set(kept+removed)
            previous = [r for r in entries if r['product_group']==original and (original or r['id'] in members)]
            if ({r['id'] for r in previous} != members or [r['revision'] for r in previous] != versions
                    or (not original and len(members)>1)):
                return jsonify(error='该组已变更，请刷新后重新编辑'), 409
            if any(r['product_group']==group and r['id'] not in members for r in entries):
                return jsonify(error='该产品组已存在，请在列表中编辑并新增颜色'), 409
            if len(entries)-len(members)+len(rows)>40:
                return jsonify(error='最多可保存 40 个模板'), 409
            for identity,name,layers in rows:
                if not identity:
                    db.execute("""INSERT INTO mockup_templates(product_group,name,image,mask,print_area,x,y,width,height,radius,layer,fit)
                                  VALUES (?,?,?,?,?,0,0,100,100,0,'back','cover')""",(group,name,*layers,area))
                else:
                    fields = ',image=?,mask=?' if layers else ''
                    db.execute('UPDATE mockup_templates SET product_group=?,name=?,print_area=?,revision=revision+1'
                               + fields + ' WHERE id=?',(group,name,area,*(layers or ()),identity))
            db.executemany('DELETE FROM mockup_templates WHERE id=?', [(i,) for i in removed])
        return jsonify(count=len(rows))

    @routes.post('/straps')
    @routes.post('/straps/<int:identity>')
    def save_straps(identity=None):
        request.max_content_length = 48 * 1024**2
        audience = request.form.get('audience','中性')
        if audience not in ('女性','中性','男性'):
            return jsonify(error='挂绳人群标签无效'), 400
        mode = request.form.get('mode','side')
        label = request.form.get('name','').strip()
        uploads = [f for f in request.files.getlist('images') if f]
        if mode not in ('side','overlay') or (not identity and not uploads) or len(uploads)>(1 if identity else 12):
            return jsonify(error='一次可添加 1–12 张挂绳图片，编辑时仅限一张'), 400
        rows = []
        try:
            for upload in uploads:
                image = layer_image(upload, ('PNG','JPEG','WEBP'))
                if mode=='overlay' and image.getchannel('A').getextrema()[0]==255:
                    raise ValueError('叠加模式请上传有透明区域的挂绳图层')
                image.thumbnail((1000,1000))
                name = label if len(uploads)==1 and label else Path(upload.filename).stem.strip()
                rows.append((name, png_bytes(image)))
        except (OSError, Image.DecompressionBombError):
            return jsonify(error='挂绳图片无法读取'), 422
        except ValueError as error:
            return jsonify(error=str(error)), 400
        if not rows:
            rows.append((label,None))
        if any(not n or len(n)>60 for n,_ in rows):
            return jsonify(error='挂绳名称应为 1–60 字'), 400
        with closing(library.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            existing = {r['id']:r for r in db.execute('SELECT id,name,mode FROM mockup_straps')}
            if identity and identity not in existing:
                return jsonify(error='挂绳已移除'), 404
            if not identity and len(existing)+len(rows)>100:
                return jsonify(error='最多保存 100 个挂绳配件'), 409
            names = [r['name'] for i,r in existing.items() if i!=identity] + [n for n,_ in rows]
            if len(set(names))!=len(names):
                return jsonify(error='挂绳名称重复，请使用不同的款式或颜色名'), 409
            if identity:
                name,image = rows[0]
                if not image and mode=='overlay' and existing[identity]['mode']!='overlay':
                    return jsonify(error='改为叠加模式时请重新上传透明图层'), 400
                db.execute('UPDATE mockup_straps SET name=?,mode=?,audience=?,image=coalesce(?,image),revision=revision+1 WHERE id=?',
                           (name,mode,audience,image,identity))
            else:
                db.executemany('INSERT INTO mockup_straps(name,image,mode,audience) VALUES (?,?,?,?)',[(n,b,mode,audience) for n,b in rows])
        return jsonify(count=len(rows))

    @routes.delete('/straps/<int:identity>')
    def remove_strap(identity):
        with closing(library.connect()) as db, db:
            db.execute('DELETE FROM mockup_straps WHERE id=?',(identity,))
        return jsonify(ok=True)

    @routes.get('/straps/<int:identity>/image')
    def strap_image(identity):
        with closing(library.connect()) as db:
            row = db.execute('SELECT image FROM mockup_straps WHERE id=?',(identity,)).fetchone()
        if not row:
            return jsonify(error='挂绳已移除'), 404
        return send_file(io.BytesIO(row[0]), mimetype='image/png')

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
                    result = db.execute('UPDATE mockup_templates SET revision=revision+1,name=?, image=?, mask=? WHERE id=?',
                                        (name.strip(), *layers, identity))
                else:
                    result = db.execute('UPDATE mockup_templates SET revision=revision+1,name=? WHERE id=?', (name.strip(), identity))
                if not result.rowcount:
                    return jsonify(error='找不到此模板'), 404
            return jsonify(ok=True)
        try:
            position = placement(data)
        except ValueError as error:
            return jsonify(error=str(error)), 400
        with closing(library.connect()) as db, db:
            result = db.execute("""UPDATE mockup_templates SET revision=revision+1,name=?,x=?,y=?,width=?,height=?,radius=?,layer=?,fit=?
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
            row = db.execute('SELECT path,mtime,ctime,size FROM assets WHERE id=? AND error IS NULL',
                             (identity,)).fetchone()
        if not row:
            return jsonify(error='找不到此素材'), 404
        path = row[0]
        try:
            with library._open_file(str(Path(library.folder) / path)) as original:
                reuse = (request.headers.get('X-Search-Preview') == '1'
                         and app.config['REUSE_SEARCH_PREVIEW']
                         and _stamp(os.fstat(original.fileno())) == tuple(row[1:]))
                image, _ = export_image(original, path, 1000, alpha=True)
                reuse = reuse and _stamp(os.fstat(original.fileno())) == tuple(row[1:])
        except (OSError, ValueError, RuntimeError, Image.DecompressionBombError):
            return jsonify(error='素材暂时无法生成样机预览'), 422
        data = png_bytes(image)
        response = send_file(io.BytesIO(data), mimetype='image/png')
        if reuse:
            version = preview.offer(library, identity, data)
            if version:
                response.headers['X-Search-Preview'] = version
        return response

    app.register_blueprint(routes)
