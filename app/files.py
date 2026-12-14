"""Authenticated operations within the configured gallery directory."""

from urllib.parse import urlencode
from collections import OrderedDict
from contextlib import closing
import errno
import hmac
import io
import os
import secrets
import shutil
import stat
import tempfile
from pathlib import Path
from threading import Lock, Thread
from time import monotonic, sleep
from zipfile import ZIP_STORED, ZipFile

from flask import Blueprint, jsonify, request, send_file, session
from PIL import Image

from .imaging import ImageRenderError, SUFFIXES, export_image, validate_upload, thumbnail, png_bytes
from .library import _linked, _stamp


FORMATS = {'png': 'PNG', 'jpg': 'JPEG', 'webp': 'WEBP', 'tif': 'TIFF'}
MAX_UPLOAD = 256 * 1024**2
MAX_ARCHIVE = 1024**3
MAX_RESUMABLE = 2 * 1024**3
CHUNK_SIZE = 4 * 1024**2
TRANSFER_TTL = 3600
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


def _transfer(library, paths, output_format, side, *, output=None, progress=None):
    output = output if output is not None else tempfile.TemporaryFile()
    try:
        total = 0
        failed = []
        sources = []
        added = 0
        with ZipFile(output, 'w', compression=ZIP_STORED, allowZip64=True) as package:
            for path in paths:
                failure = None
                try:
                    with _original(library, path) as source:
                        if output_format:
                            image, origin = export_image(source, path, side, alpha=output_format != 'jpg')
                            with io.BytesIO() as encoded:
                                image.save(encoded, format=FORMATS[output_format])
                                total += encoded.tell()
                                if total > MAX_ARCHIVE:
                                    raise FileError('导出超过 1 GiB，请减少本次选择', 413)
                                package.writestr(path + '.' + output_format, encoded.getvalue())
                            if origin:
                                sources.append(f'{path}\t{origin}')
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
                    failure = f'{path}\t{_error_text(error)[0]}'
                    failed.append(failure)
                if progress is not None:
                    progress(added + len(failed), failure)
            if not added:
                raise FileError('所选文件均无法导出' + ('，' + failed[0].split('\t', 1)[1] if failed else ''), 422)
            if failed:
                package.writestr('_export-errors.txt', '\n'.join(failed))
            if sources:
                package.writestr('_export-sources.txt', '\n'.join(sources))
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
    enabled = bool(app.config['ADMIN_PASSWORD'])
    writable = enabled and app.config['FILE_WRITES']
    routes = Blueprint('files', __name__, url_prefix='/api/files')
    preview_slot = Lock()
    preview_cache = OrderedDict()
    transfers_lock = Lock()
    uploads = {}
    exports = {}
    export_folder = tempfile.TemporaryDirectory(prefix='nas-exports-') if enabled else None

    def prune_transfers():
        cutoff = monotonic() - TRANSFER_TTL
        for identity, upload in list(uploads.items()):
            if upload['touched'] < cutoff and upload['lock'].acquire(blocking=False):
                try:
                    if upload['stream'] is not None:
                        upload['stream'].close()
                    del uploads[identity]
                finally:
                    upload['lock'].release()
        for identity, job in list(exports.items()):
            if job['state'] != 'running' and job['touched'] < cutoff:
                try:
                    job['archive'].unlink(missing_ok=True)
                except PermissionError:
                    continue
                del exports[identity]

    if enabled and app.config['START_SCANNER']:
        def reap_transfers():
            while True:
                sleep(60)
                if library.decoder:
                    library.decoder.close_if_idle()
                with transfers_lock:
                    prune_transfers()

        Thread(target=reap_transfers, daemon=True, name='transfer-cleanup').start()

    @routes.before_request
    def guard():
        name = request.endpoint
        if name == 'files.session_info':
            return
        if not enabled:
            raise FileError('请先配置 Docker 项目的管理员密码', 403)
        csrf = session.get('nas_csrf')
        if not csrf:
            raise FileError('请先登录文件管理', 401)
        if request.method == 'POST':
            provided = request.headers.get('X-NAS-CSRF', '')
            if not hmac.compare_digest(provided.encode(), csrf.encode()):
                raise FileError('管理会话已失效，请重新登录', 403)
        if name in ('files.upload', 'files.upload_start', 'files.upload_chunk', 'files.mkdir',
                    'files.move') and not writable:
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
                       max_selection=MAX_SELECTED, max_upload_mb=MAX_RESUMABLE // 1024**2,
                       chunk_size=CHUNK_SIZE)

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
                if _linked(metadata) or child.name in ('@eaDir', '#recycle'):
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
                                  size=0 if directory_flag else metadata.st_size, version=metadata.st_mtime_ns))
        items.sort(key=lambda item: (not item['folder'], item['name'].casefold(), item['name']))
        count = len(items)
        visible = items[(page-1)*60:page*60]
        paths = [item['path'] for item in visible if not item['folder']]
        if paths:
            marks = ','.join('?' for _ in paths)
            with closing(library.connect()) as db:
                previews = dict(db.execute(f'SELECT path,id FROM asset_catalog WHERE path IN ({marks}) AND error IS NULL', paths))
            for item in visible:
                if item['folder']:
                    continue
                item['preview_url'] = '/api/files/thumbnail?' + urlencode(dict(path=item['path'], v=item['version']))
                if item['path'] in previews:
                    item['thumbnail'] = '/api/thumb/' + previews[item['path']]
        return jsonify(folder=folder, items=visible, total=count,
                       page=page, pages=max(1, (count + 59)//60))

    @routes.get('/thumbnail')
    def file_thumbnail():
        path = _relative(request.args.get('path'))
        if not preview_slot.acquire(blocking=False):
            return jsonify(error='正在生成其他预览'), 503, {'Retry-After':'1'}
        try:
            relative = _scope(library, path)
            with library._open_file(relative) as stream:
                stamp = _stamp(os.fstat(stream.fileno()))
                key = path, stamp
                image = preview_cache.get(key)
                if image is None:
                    if library.decoder:
                        image, = library.decoder.convert(library.source, relative, stamp, preview_only=True)
                    else:
                        image = png_bytes(thumbnail(stream, path))
                    if _stamp(os.fstat(stream.fileno())) != stamp:
                        return jsonify(error='文件已更新'), 409
                    preview_cache[key] = image
                    while sum(map(len, preview_cache.values())) > 8 * 1024**2 or len(preview_cache) > 256:
                        preview_cache.popitem(last=False)
                if key in preview_cache:
                    preview_cache.move_to_end(key)
            response = send_file(io.BytesIO(image), mimetype='image/png', max_age=300)
            response.cache_control.public = False
            response.cache_control.private = True
            response.vary.add('Cookie')
            return response
        except (FileNotFoundError, NotADirectoryError):
            return jsonify(error='文件已移动'), 404
        except (ValueError, OSError):
            return jsonify(error='无法生成此文件的预览'), 422
        finally:
            preview_slot.release()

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
        library.note_upload(folder, name)
        return jsonify(name=name), 201

    @routes.post('/uploads')
    def upload_start():
        data = _body()
        folder = _relative(data.get('folder', '.'), folder=True)
        name = _name(data.get('name'))
        size = data.get('size')
        identity = data.get('resume')
        if type(size) is not int or not 0 < size <= MAX_RESUMABLE:
            raise FileError('文件大小须在 1 字节至 2 GiB 之间', 413)
        if not isinstance(identity, str) or len(identity) != 32 or any(
                char not in '0123456789abcdef' for char in identity):
            raise FileError('上传会话标识无效')
        with transfers_lock:
            prune_transfers()
            existing = uploads.get(identity)
            if existing:
                if (existing['folder'], existing['name'], existing['size']) != (folder, name, size):
                    raise FileError('上传信息已变化，请重新选择文件', 409)
                existing['touched'] = monotonic()
                return jsonify(offset=existing['offset'], complete=existing['stream'] is None)
            if sum(upload['stream'] is not None for upload in uploads.values()) >= 4:
                raise FileError('上传空间正被占用，请稍后再试', 429)
            if len(uploads) >= 64:
                receipts = (key for key, upload in uploads.items() if upload['stream'] is None)
                del uploads[min(receipts, key=lambda key: uploads[key]['touched'])]
            with library.open_directory(_scope(library, folder)) as directory:
                target, options = _dir_entry(directory, name)
                try:
                    os.stat(target, follow_symlinks=False, **options)
                except FileNotFoundError:
                    pass
                else:
                    raise FileExistsError(name)
                if isinstance(directory, int):
                    disk = os.fstatvfs(directory)
                    free = disk.f_bavail * disk.f_frsize
                else:
                    free = shutil.disk_usage(directory).free
                if size > free or size > shutil.disk_usage(tempfile.gettempdir()).free:
                    raise FileError('NAS 可用空间不足', 507)
            uploads[identity] = dict(folder=folder, name=name, size=size, offset=0,
                                     stream=tempfile.TemporaryFile(), touched=monotonic(), lock=Lock())
        return jsonify(offset=0, complete=False), 201

    @routes.post('/uploads/<identity>')
    def upload_chunk(identity):
        request.max_content_length = CHUNK_SIZE
        length = request.content_length
        if length is None or length > CHUNK_SIZE:
            raise FileError('分块大小上限为 4 MiB', 413)
        try:
            offset = int(request.headers.get('X-Upload-Offset', ''))
        except ValueError as error:
            raise FileError('缺少有效的上传位置') from error
        block = request.get_data()
        with transfers_lock:
            prune_transfers()
            upload = uploads.get(identity)
            if not upload:
                raise FileError('此上传已过期，请重新选择文件', 404)
            if not upload['lock'].acquire(blocking=False):
                raise FileError('正在写入此文件，请稍后重试', 409)
        try:
            upload['touched'] = monotonic()
            stream = upload['stream']
            current = upload['offset']
            if stream is None or offset != current:
                return jsonify(offset=current, complete=stream is None)
            if current + len(block) > upload['size'] or (not block and current != upload['size']):
                raise FileError('分块与申报的文件大小不符')
            if block:
                stream.seek(current)
                stream.write(block)
                stream.flush()
                upload['offset'] += len(block)
            if upload['offset'] < upload['size']:
                return jsonify(offset=upload['offset'], complete=False)
            stream.seek(0)
            try:
                validate_upload(stream, upload['name'])
                with library.open_directory(_scope(library, upload['folder'])) as directory:
                    _write(directory, upload['name'], stream)
            except (ImageRenderError, FileExistsError):
                stream.close()
                with transfers_lock:
                    del uploads[identity]
                raise
            stream.close()
            upload['stream'] = None
            upload['touched'] = monotonic()
        finally:
            upload['lock'].release()
        library.note_upload(upload['folder'], upload['name'])
        return jsonify(offset=upload['offset'], complete=True)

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

    def export_options(data):
        paths = _paths(data)
        chosen = data.get('format')
        if chosen is not None and (not isinstance(chosen, str) or chosen not in FORMATS):
            raise FileError('请选择 PNG、JPG、WebP 或 TIFF')
        side = data.get('side', 1600)
        if type(side) is not int or not 100 <= side <= 4096:
            raise FileError('输出长边需在 100 到 4096 像素之间')
        return paths, chosen, side

    def export_name(chosen):
        return f'gallery-{chosen}.zip' if chosen else 'gallery-originals.zip'

    @routes.post('/export')
    def export():
        paths, chosen, side = export_options(_body())
        archive = _transfer(library, paths, chosen, side)
        name = export_name(chosen)
        return send_file(archive, as_attachment=True, download_name=name,
                         mimetype='application/zip', conditional=False)

    @routes.post('/exports')
    def export_start():
        paths, chosen, side = export_options(_body())
        identity = secrets.token_hex(16)
        archive = Path(export_folder.name) / (identity + '.zip')
        job = dict(archive=archive, state='running', done=0, total=len(paths),
                   failures=[], name=export_name(chosen), touched=monotonic())
        with transfers_lock:
            prune_transfers()
            if any(item['state'] == 'running' for item in exports.values()):
                raise FileError('已有批量导出正在运行，请稍后再试', 429)
            if len(exports) >= 2:
                oldest = min(exports, key=lambda key: exports[key]['touched'])
                exports[oldest]['archive'].unlink(missing_ok=True)
                del exports[oldest]
            exports[identity] = job

        def progress(done, failed):
            with transfers_lock:
                job['done'] = done
                if failed:
                    path, detail = failed.split('\t', 1)
                    job['failures'].append(dict(path=path, error=detail))

        def work():
            try:
                with archive.open('w+b') as output:
                    _transfer(library, paths, chosen, side, output=output, progress=progress)
                with transfers_lock:
                    job.update(state='ready', touched=monotonic())
            except Exception as error:
                app.logger.info('Export could not finish', exc_info=True)
                archive.unlink(missing_ok=True)
                with transfers_lock:
                    job.update(state='failed', error=_error_text(error)[0], touched=monotonic())

        Thread(target=work, daemon=True, name='batch-export').start()
        return jsonify(id=identity), 202

    @routes.get('/exports/<identity>')
    def export_status(identity):
        with transfers_lock:
            prune_transfers()
            job = exports.get(identity)
            if job is None:
                raise FileError('导出任务已过期', 404)
            return jsonify({key: value for key, value in job.items() if key not in ('archive', 'touched')})

    @routes.get('/exports/<identity>/download')
    def export_download(identity):
        with transfers_lock:
            prune_transfers()
            job = exports.get(identity)
            if job is None or job['state'] != 'ready':
                raise FileError('导出文件暂不可用', 404)
            return send_file(job['archive'], as_attachment=True, download_name=job['name'],
                             mimetype='application/zip')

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
        if data.get('preview') is True:
            conflicts = []
            seen = set()
            with library.open_directory(_scope(library, target)) as directory:
                for path in paths:
                    name = rename or Path(path).name
                    destination = name if target == '.' else f'{target}/{name}'
                    if path != destination:
                        entry, options = _dir_entry(directory, name)
                        try:
                            os.stat(entry, follow_symlinks=False, **options)
                            exists = True
                        except FileNotFoundError:
                            exists = False
                        if exists or name.casefold() in seen:
                            conflicts.append(dict(path=path, target=destination))
                    seen.add(name.casefold())
            return jsonify(conflicts=conflicts, folder=target)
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
