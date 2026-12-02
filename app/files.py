"""Authenticated operations within the configured gallery directory."""

import errno
import hashlib
import hmac
import io
import os
import secrets
import shutil
import stat
import tempfile
from collections import OrderedDict
from datetime import timedelta
from pathlib import Path
from threading import Lock
from time import monotonic
from zipfile import ZIP_STORED, ZipFile

from flask import Blueprint, jsonify, request, send_file, session
from PIL import Image

from .imaging import ImageRenderError, SUFFIXES, export_image, validate_upload
from .library import _linked, _stamp


FORMATS = {'png': 'PNG', 'jpg': 'JPEG', 'webp': 'WEBP', 'tif': 'TIFF'}
MAX_UPLOAD = 256 * 1024**2
MAX_ARCHIVE = 1024**3
MAX_SELECTED = 40
TRANSFER_BLOCK = 1024**2


class FileError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _relative(path, *, folder=False):
    if folder and path == '.':
        return path
    if (not isinstance(path, str) or not path or len(path) > 1024 or '\\' in path
            or ':' in path or any(ord(char) < 32 for char in path)
            or any(piece in ('', '.', '..') for piece in path.split('/'))):
        raise FileError('请选择图库内的有效相对路径')
    if os.name == 'nt' and any(piece.endswith(('.', ' ')) or Path(piece).is_reserved()
                               for piece in path.split('/')):
        raise FileError('请选择普通文件名或目录名')
    try:
        path.encode('utf-8')
    except UnicodeError as error:
        raise FileError('路径包含无法编码的字符') from error
    if not folder and Path(path).suffix.lower() not in SUFFIXES:
        raise FileError('请使用支持的图片或设计文件格式')
    return path


def _name(name, *, folder=False):
    _relative(name, folder=folder)
    if '/' in name or name in ('.', '..') or len(name.encode('utf-8')) > 220:
        raise FileError('请输入有效的文件名或目录名')
    return name


def _scope(library, path):
    return str(Path(library.folder) / path)


def _paths(payload):
    paths = payload.get('paths')
    if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_SELECTED:
        raise FileError(f'每次可选择 1 至 {MAX_SELECTED} 个文件')
    return list(dict.fromkeys(_relative(path) for path in paths))


def _body():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise FileError('请求需包含 JSON 对象')
    return payload


def _dir_entry(directory, name):
    if isinstance(directory, int):
        return name, {'dir_fd': directory}
    return directory / name, {}


def _unlink(directory, name):
    target, options = _dir_entry(directory, name)
    os.unlink(target, **options)


def _exclusive(directory, name, stream):
    target, options = _dir_entry(directory, name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
    fd = os.open(target, flags, 0o664, **options)
    try:
        with os.fdopen(fd, 'wb') as output:
            shutil.copyfileobj(stream, output, TRANSFER_BLOCK)
    except BaseException:
        _unlink(directory, name)
        raise


def _write(directory, name, stream):
    temporary = '.nas-upload-' + secrets.token_hex(12)
    _exclusive(directory, temporary, stream)
    try:
        if isinstance(directory, int):
            try:
                os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            except OSError as error:
                if error.errno not in (errno.EOPNOTSUPP, errno.EPERM, errno.ENOSYS, errno.EXDEV):
                    raise
                fd = os.open(temporary, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
                with os.fdopen(fd, 'rb') as staged:
                    _exclusive(directory, name, staged)
        else:
            os.rename(directory / temporary, directory / name)
    finally:
        try:
            _unlink(directory, temporary)
        except FileNotFoundError:
            pass


def _error_text(error):
    if isinstance(error, FileError):
        return str(error), error.status
    if isinstance(error, FileExistsError):
        return '同名文件或目录已存在，已保留原件', 409
    if isinstance(error, FileNotFoundError):
        return '该文件或目录已不可用', 404
    if isinstance(error, (ImageRenderError, Image.UnidentifiedImageError, Image.DecompressionBombError)):
        return str(error) if isinstance(error, ImageRenderError) else '无法识别图片内容', 422
    if isinstance(error, PermissionError) or getattr(error, 'errno', None) in (errno.EROFS, errno.ELOOP):
        return '当前目录禁止此操作，请检查挂载方式和 NAS 权限', 403
    return '文件操作失败，请检查 NAS 空间和目录权限', 422


def _original(library, item):
    return library._open_file(_scope(library, item))


def _transfer(library, paths, output_format, side):
    output = tempfile.TemporaryFile()
    try:
        total = 0
        failed = []
        added = 0
        with ZipFile(output, 'w', compression=ZIP_STORED, allowZip64=True) as package:
            for path in paths:
                try:
                    with _original(library, path) as source:
                        if output_format:
                            image = export_image(source, path, side, alpha=output_format != 'jpg')
                            with io.BytesIO() as encoded:
                                image.save(encoded, format=FORMATS[output_format])
                                total += encoded.tell()
                                if total > MAX_ARCHIVE:
                                    raise FileError('导出超过 1 GiB，请减少本次选择', 413)
                                package.writestr(path + '.' + output_format, encoded.getvalue())
                        else:
                            total += os.fstat(source.fileno()).st_size
                            if total > MAX_ARCHIVE:
                                raise FileError('导出超过 1 GiB，请减少本次选择', 413)
                            with package.open(path, 'w', force_zip64=True) as target:
                                shutil.copyfileobj(source, target, TRANSFER_BLOCK)
                    added += 1
                except FileError:
                    raise
                except (OSError, ValueError, RuntimeError, Image.DecompressionBombError) as error:
                    failed.append(f'{path}\t{_error_text(error)[0]}')
            if not added:
                raise FileError('所选文件均无法导出' + ('，' + failed[0].split('\t', 1)[1] if failed else ''), 422)
            if failed:
                package.writestr('_export-errors.txt', '\n'.join(failed))
        output.seek(0)
        return output
    except BaseException:
        output.close()
        raise


def _move(library, path, destination, name):
    parent = str(Path(path).parent)
    with _original(library, path) as source, library.open_directory(_scope(library, destination)) as target_dir:
        if parent == destination and Path(path).name == name:
            return
        before = os.fstat(source.fileno())
        _write(target_dir, name, source)
        with library.open_directory(_scope(library, parent)) as original_dir:
            source.close()
            current, options = _dir_entry(original_dir, Path(path).name)
            after = os.stat(current, follow_symlinks=False, **options)
            if _linked(after) or _stamp(after) != _stamp(before) or after.st_ino != before.st_ino:
                raise FileError('源文件在移动过程中有变更，原件和副本均已保留', 409)
            os.unlink(current, **options)


def bind_files(app, library):
    password = app.config['FILE_PASSWORD']
    enabled = len(password) >= 12
    writable = enabled and app.config['FILE_WRITES']
    if enabled:
        app.secret_key = hashlib.pbkdf2_hmac('sha256', password.encode(), b'nas-file-manager-v1', 300000)
        app.config.update(SESSION_COOKIE_NAME='nas_gallery_manager', SESSION_COOKIE_HTTPONLY=True,
                          SESSION_COOKIE_SAMESITE='Strict', PERMANENT_SESSION_LIFETIME=timedelta(hours=8))
    routes = Blueprint('files', __name__, url_prefix='/api/files')
    attempts = OrderedDict()
    auth_lock = Lock()

    @routes.before_request
    def guard():
        name = request.endpoint
        if name in ('files.session_info', 'files.login'):
            return
        if not enabled:
            raise FileError('请在项目中设置文件管理密码', 403)
        csrf = session.get('nas_csrf')
        if not csrf:
            raise FileError('请先登录文件管理', 401)
        if request.method == 'POST':
            provided = request.headers.get('X-NAS-CSRF', '')
            if not hmac.compare_digest(provided.encode(), csrf.encode()):
                raise FileError('管理会话已失效，请重新登录', 403)
        if name in ('files.upload', 'files.mkdir', 'files.move') and not writable:
            raise FileError('请在项目中启用图库写入', 403)

    @routes.errorhandler(FileError)
    @routes.errorhandler(OSError)
    @routes.errorhandler(ImageRenderError)
    @routes.errorhandler(Image.DecompressionBombError)
    def errors(error):
        message, status = _error_text(error)
        return jsonify(error=message), status

    @routes.get('/session')
    def session_info():
        return jsonify(enabled=enabled, writable=writable, csrf=session.get('nas_csrf') if enabled else None,
                       max_selection=MAX_SELECTED, max_upload_mb=MAX_UPLOAD // 1024**2)

    @routes.post('/session')
    def login():
        if not enabled:
            raise FileError('请在项目中设置至少 12 字符的文件管理密码', 403)
        data = request.get_json(silent=True)
        entered = data.get('password') if isinstance(data, dict) else None
        if not isinstance(entered, str) or len(entered) > 1024:
            raise FileError('请输入管理密码')
        address = request.remote_addr
        with auth_lock:
            now = monotonic()
            previous, count = attempts.get(address, (0, 0))
            if now - previous >= 60:
                count, previous = 0, now
            if count >= 8:
                raise FileError('尝试次数过多，请稍后重试', 429)
            if not hmac.compare_digest(entered.encode(), password.encode()):
                attempts[address] = (previous, count + 1)
                attempts.move_to_end(address)
                if len(attempts) > 1024:
                    attempts.popitem(last=False)
                raise FileError('管理密码错误', 401)
            attempts.pop(address, None)
        session.clear()
        session.permanent = True
        session['nas_csrf'] = secrets.token_urlsafe(24)
        return session_info()

    @routes.post('/logout')
    def logout():
        session.clear()
        return jsonify(ok=True)

    @routes.get('')
    def listing():
        folder = _relative(request.args.get('folder', '.'), folder=True)
        page = request.args.get('page', 1, type=int)
        if not 1 <= page <= 1_000_000:
            raise FileError('页码超出范围')
        items = []
        with library.open_directory(_scope(library, folder)) as directory, os.scandir(directory) as children:
            for child in children:
                try:
                    metadata = child.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if _linked(metadata):
                    continue
                directory_flag = stat.S_ISDIR(metadata.st_mode)
                if not directory_flag and (not stat.S_ISREG(metadata.st_mode)
                                           or Path(child.name).suffix.lower() not in SUFFIXES):
                    continue
                path = (folder + '/' if folder != '.' else '') + child.name
                try:
                    _relative(path, folder=directory_flag)
                except FileError:
                    continue
                items.append(dict(name=child.name, path=path, folder=directory_flag,
                                  size=0 if directory_flag else metadata.st_size))
        items.sort(key=lambda item: (not item['folder'], item['name'].casefold(), item['name']))
        count = len(items)
        return jsonify(folder=folder, items=items[(page-1)*60:page*60], total=count,
                       page=page, pages=max(1, (count + 59)//60))

    @routes.post('/upload')
    def upload():
        request.max_content_length = MAX_UPLOAD + 1024**2
        folder = _relative(request.form.get('folder', '.'), folder=True)
        incoming = request.files.get('image')
        if not incoming or not incoming.filename:
            raise FileError('请选择上传文件')
        name = _name(incoming.filename)
        if incoming.stream.seek(0, io.SEEK_END) > MAX_UPLOAD:
            raise FileError('单文件上限为 256 MiB', 413)
        incoming.stream.seek(0)
        validate_upload(incoming.stream, name)
        with library.open_directory(_scope(library, folder)) as directory:
            _write(directory, name, incoming.stream)
        library.scan(queue=True)
        return jsonify(name=name), 201

    @routes.post('/folders')
    def mkdir():
        data = _body()
        folder = _relative(data.get('folder', '.'), folder=True)
        name = _name(data.get('name'), folder=True)
        with library.open_directory(_scope(library, folder)) as directory:
            target, options = _dir_entry(directory, name)
            os.mkdir(target, mode=0o775, **options)
        return jsonify(name=name), 201

    @routes.get('/download')
    def download():
        path = _relative(request.args.get('path'))
        stream = _original(library, path)
        return send_file(stream, as_attachment=True, download_name=Path(path).name,
                         mimetype='application/octet-stream', conditional=False)

    @routes.post('/export')
    def export():
        data = _body()
        paths = _paths(data)
        chosen = data.get('format')
        if chosen is not None and (not isinstance(chosen, str) or chosen not in FORMATS):
            raise FileError('请选择 PNG、JPG、WebP 或 TIFF')
        side = data.get('side', 1600)
        if type(side) is not int or not 100 <= side <= 4096:
            raise FileError('输出长边需在 100 到 4096 像素之间')
        archive = _transfer(library, paths, chosen, side)
        name = f'gallery-{chosen}.zip' if chosen else 'gallery-originals.zip'
        return send_file(archive, as_attachment=True, download_name=name,
                         mimetype='application/zip', conditional=False)

    @routes.post('/move')
    def move():
        data = _body()
        paths = _paths(data)
        target = _relative(data.get('folder', '.'), folder=True)
        rename = data.get('name')
        if rename is not None and len(paths) != 1:
            raise FileError('批量移动会保留文件名，重命名时只选择一个文件')
        if rename is not None:
            _name(rename)
            if Path(rename).suffix.lower() != Path(paths[0]).suffix.lower():
                raise FileError('重命名请保留原扩展名，转换格式请使用导出')
        results = []
        for path in paths:
            try:
                _move(library, path, target, rename or Path(path).name)
                results.append(dict(path=path, ok=True))
            except (OSError, FileError) as error:
                results.append(dict(path=path, ok=False, error=_error_text(error)[0]))
        library.scan(queue=True)
        return jsonify(items=results)

    app.register_blueprint(routes)
