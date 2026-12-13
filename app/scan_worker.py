"""Run expensive scan decoders separately from the HTTP server on Linux."""
import base64
import json
import os
from pathlib import Path
import select
import subprocess
import sys
from threading import Lock
from time import monotonic

from .geometry import describe
from .imaging import DECODE_BUDGET, ImageRenderError, png_bytes, search_images, thumbnail
from .matching import signatures


def render(stream, path, dimensions):
    image, analysis = search_images(stream, path, scan_dimensions=dimensions)
    packed, sketch = describe(analysis)
    return signatures(image).tobytes(), png_bytes(image), packed, sketch


class ScanDecoder:
    def __init__(self):
        self.process = None
        self.completed = 0
        self.lock = Lock()
        self.last_used = 0.

    def close_if_idle(self):
        if self.lock.acquire(blocking=False):
            try:
                if monotonic() - self.last_used >= 60:
                    self.close()
            finally:
                self.lock.release()

    def close(self):
        if self.process is not None:
            try:
                self.process.stdin.close()
            except BrokenPipeError:
                pass
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait()
            self.process.stdout.close()
            self.process = None

    def convert(self, root, relative, stamp, *, preview_only=False):
        with self.lock:
            if self.process is None or self.completed >= 128:
                self.close()
                self.process = subprocess.Popen(
                    [sys.executable, '-m', 'app.scan_worker'], stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, text=True, encoding='utf-8')
                self.completed = 0
            try:
                message = json.dumps([str(root), str(relative), stamp, preview_only])
                self.process.stdin.write(message + '\n')
                self.process.stdin.flush()
                if not select.select([self.process.stdout], [], [], 120)[0]:
                    raise TimeoutError('文件解码超时')
                line = self.process.stdout.readline()
                if not line:
                    raise BrokenPipeError()
                answer = json.loads(line)
            except (BrokenPipeError, TimeoutError, ValueError):
                self.close()
                raise ImageRenderError('文件解码超过资源或时间限制，可使用嵌入预览后重新扫描') from None
            self.last_used = monotonic()
            self.completed += 1
            if 'errno' in answer:
                raise OSError(answer['errno'], answer['error'])
            if 'error' in answer:
                raise ImageRenderError(answer['error'])
            blobs = tuple(base64.b64decode(blob) for blob in answer['images'])
            return blobs if preview_only else (tuple(answer['dimensions']), blobs)


def main():
    import resource
    from .library import Library, _stamp, open_scoped_file, render_error_message

    # Reserve only the configured amount above the already imported runtime.
    # Unlike a container OOM, an allocation failure here affects one scan item.
    virtual_pages = int(Path('/proc/self/statm').read_text().split()[0])
    ceiling = virtual_pages * os.sysconf('SC_PAGE_SIZE') + DECODE_BUDGET
    resource.setrlimit(resource.RLIMIT_AS, (ceiling, ceiling))
    os.nice(8)
    try:
        Path('/proc/self/oom_score_adj').write_text('600')
    except OSError:
        pass
    for message in sys.stdin:
        try:
            root, relative, stamp, preview_only = json.loads(message)
            with open_scoped_file(Path(root), relative) as stream:
                if _stamp(os.fstat(stream.fileno())) != tuple(stamp):
                    raise FileNotFoundError(2, '文件已变更')
                dimensions = None if preview_only else Library._read_dimensions(stream, relative)
                blobs = (png_bytes(thumbnail(stream, relative)),) if preview_only else render(stream, relative, dimensions)
                if _stamp(os.fstat(stream.fileno())) != tuple(stamp):
                    raise FileNotFoundError(2, '文件已变更')
                answer = {'images': [base64.b64encode(b).decode('ascii') for b in blobs], 'dimensions': dimensions}
        except OSError as exc:
            if exc.errno:
                answer = {'errno': exc.errno, 'error': '无法读取文件'}
            else:
                answer = {'error': render_error_message(exc)}
        except Exception as exc:
            answer = {'error': render_error_message(exc)}
        print(json.dumps(answer), flush=True)


if __name__ == '__main__':
    main()
