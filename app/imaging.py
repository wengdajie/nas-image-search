"""Render design files and describe their appearance at thumbnail resolution."""

import io
import os
import struct
import threading
from contextlib import nullcontext
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageChops, ImageCms, ImageOps

from .tiff import Directory, primary_canvas
from psd_tools import PSDImage, ParseLimits
from psd_tools.constants import ColorMode, Resource
from psd_tools.psd import PSD
from psd_tools.psd.color_mode_data import ColorModeData
from psd_tools.psd.header import FileHeader
from psd_tools.psd.image_data import ImageData
from psd_tools.psd.image_resources import ImageResources
from psd_tools.psd.layer_and_mask import LayerAndMaskInformation
from psd_tools.psd.parse_limits import parse_context


WIDTH = 100
ANALYSIS_SIDE = 640
RASTER_FORMATS = ('JPEG', 'PNG', 'TIFF', 'WEBP', 'GIF', 'BMP', 'ICO')
SUFFIXES = frozenset({'.jpg', '.jpeg', '.png', '.tif', '.tiff', '.webp', '.gif',
                      '.bmp', '.ico', '.psd', '.psb', '.ai'})
RENDER_LOCK = threading.Lock()  # Also serializes PDFium calls across threads.
REFERENCE_RENDER_LOCK = threading.Lock()
INTERACTIVE_RASTER = frozenset({'.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp'})
MAX_PSD_BYTES = 256 * 1024**2
MAX_RASTER_PIXELS = 64_000_000
DECODE_BUDGET = max(32, int(os.environ.get('GALLERY_DECODE_MB', '256'))) * 1024**2


def check_canvas(width, height, bytes_per_pixel):
    if width * height * bytes_per_pixel > DECODE_BUDGET:
        raise ImageRenderError('此画布超出单次解码预算，可嵌入 Photoshop 预览或调高 NAS_GALLERY_DECODE_MB')

class ImageRenderError(ValueError):
    """An image cannot be rendered within the supported formats or limits."""


def _psd_thumbnail(stream):
    # Skip layer and pixel data when the Photoshop JPEG preview is available.
    header = stream.read(26)
    if len(header) < 26 or header[:4] != b'8BPS' or header[4:6] not in (b'\x00\x01', b'\x00\x02'):
        raise ImageRenderError('PSD/PSB 文件头无效')
    height, width = struct.unpack_from('>II', header, 14)
    if not height or not width:
        raise ImageRenderError('PSD/PSB 画布尺寸无效')

    def read_length():
        return struct.unpack('>I', stream.read(4))[0]

    stream.seek(read_length(), io.SEEK_CUR)
    resources_size = read_length()
    end = stream.tell() + resources_size
    while stream.tell() + 12 <= end:
        signature, resource_id, name_size = struct.unpack('>4sHB', stream.read(7))
        if signature not in (b'8BIM', b'MeSa'):
            break
        stream.seek(name_size + ((name_size + 1) % 2), io.SEEK_CUR)
        size = read_length()
        next_resource = stream.tell() + size + (size % 2)
        if next_resource > end:
            break
        if resource_id in (1033, 1036) and 28 < size <= 8 * 1024**2:
            metadata = stream.read(28)
            if len(metadata) == 28 and metadata[:4] == b'\x00\x00\x00\x01':
                with Image.open(io.BytesIO(stream.read(size - 28)), formats=('JPEG',)) as preview:
                    if preview.width * preview.height <= 4_000_000:
                        return preview.copy(), height / width
        stream.seek(next_resource)
    return None


def _merged_rgb(stream, file_size, *, white_canvas=False):
    # Opaque 8-bit RGB needs no layer metadata to decode the saved merged image.
    header = FileHeader.read(stream)
    if (header.color_mode != ColorMode.RGB or header.channels not in ((3, 4) if white_canvas else (3,)) or header.depth != 8
            or header.width * header.height > MAX_RASTER_PIXELS):
        return None
    limit = ParseLimits(max_read_bytes=MAX_PSD_BYTES, max_total_bytes=MAX_PSD_BYTES)
    with parse_context(limit):
        color = ColorModeData.read(stream)
        resources = ImageResources.read(stream, 'macroman')
        version = resources.get_data(Resource.VERSION_INFO)
        if version is not None and not version.has_composite:
            return None
        field_size = 4 if header.version == 1 else 8
        length = int.from_bytes(stream.read(field_size), 'big')
        if stream.tell() + length + 2 > file_size:
            return None
        end = stream.tell() + length
        if header.channels == 4:
            # A negative layer count identifies Photoshop's merged
            # transparency channel. Extra spot/selection channels are unsafe.
            if length < field_size + 2:
                return None
            size = int.from_bytes(stream.read(field_size), 'big')
            if not 2 <= size <= length - field_size or int.from_bytes(stream.read(2), 'big', signed=True) >= 0:
                return None
        stream.seek(end)
        data = ImageData.read(stream)
    if header.channels == 4:
        # The saved composite is already matted against white. Indexing wants
        # exactly that background, unlike export, which needs straight alpha.
        check_canvas(header.width, header.height, 16)
        size = header.width, header.height
        if data.compression == 1:
            # Photoshop PackBits stores one length per scanline before the
            # four planes. Decode each plane in Pillow's native decoder.
            count = header.height * 4
            lengths = np.frombuffer(data.data, dtype='>u2' if header.version == 1 else '>u4', count=count)
            offset = lengths.nbytes
            if not lengths.min() or offset + int(lengths.sum()) > len(data.data):
                return None
            planes = []
            for length in lengths.reshape(4, -1).sum(axis=1):
                end = offset + int(length)
                planes.append(Image.frombytes('L', size, data.data[offset:end], 'packbits', 'L'))
                offset = end
            del lengths  # view into the compressed input
        else:
            planes = [Image.frombytes('L', size, raw) for raw in data.get_data(header, max_output_bytes=DECODE_BUDGET)]
        # Release the compressed input before allocating the merged RGB canvas.
        del data
        floor = ImageOps.invert(planes.pop())
        for channel in range(3):
            planes[channel] = ImageChops.lighter(planes[channel], floor)
        del floor
        image = Image.merge('RGB', planes)
        profile = resources.get_data(Resource.ICC_PROFILE)
        if profile:
            image.info['icc_profile'] = profile
        return image, header.height / header.width
    psd = PSDImage(PSD(header, color, resources, LayerAndMaskInformation(), data))
    psd._max_alloc_bytes = min(DECODE_BUDGET, 384 * 1024**2)
    image = psd.topil()
    return (image, header.height / header.width) if image is not None else None


def _photoshop(stream, target, *, embedded=True, white_canvas=False):
    try:
        preview = _psd_thumbnail(stream) if embedded else None
    except (OSError, struct.error, Image.DecompressionBombError):
        preview = None
    if preview is not None and max(preview[0].size) >= target:
        return (*preview, 'Photoshop 嵌入 JPEG 预览')
    file_size = stream.seek(0, io.SEEK_END)
    if file_size > MAX_PSD_BYTES:
        if preview is not None:
            return (*preview, 'Photoshop 嵌入 JPEG 预览')
        raise ImageRenderError('大型 PSD/PSB 需要嵌入 Photoshop JPEG 缩略图')
    stream.seek(0)
    header = FileHeader.read(stream)
    try:
        check_canvas(header.width, header.height, max(12, header.channels * (header.depth // 8) * 3))
    except ImageRenderError:
        if preview is not None:
            return (*preview, 'Photoshop 嵌入 JPEG 预览')
        raise
    if target is not None:
        stream.seek(0)
        try:
            merged = _merged_rgb(stream, file_size, white_canvas=white_canvas)
            if merged is not None:
                return (*merged, 'Photoshop 合成画面')
        except (OSError, ValueError, TypeError, struct.error, IndexError):
            pass
    stream.seek(0)
    try:
        psd = PSDImage.open(stream, max_alloc_bytes=min(DECODE_BUDGET, 384 * 1024**2),
                            limits=ParseLimits(max_read_bytes=MAX_PSD_BYTES,
                                               max_total_bytes=MAX_PSD_BYTES))
        if psd.width * psd.height > MAX_RASTER_PIXELS:
            raise ImageRenderError('大画布 PSD/PSB 需要嵌入 Photoshop JPEG 缩略图')
        composite = psd.composite()
        if composite is None:
            raise ImageRenderError('没有可用的 Photoshop 合成预览')
    except Exception:
        if preview is not None:
            return (*preview, 'Photoshop 嵌入 JPEG 预览')
        raise
    return composite, psd.height / psd.width, 'Photoshop 合成画面'


def _illustrator(stream, target):
    if not stream.read(12).startswith(b'%PDF-'):
        raise ImageRenderError('请在 Illustrator 中勾选「创建 PDF 兼容文件」后重新保存')
    stream.seek(0)
    with pdfium.PdfDocument(stream) as document:
        if len(document) == 0:
            raise ImageRenderError('AI 文件中没有画板')
        page = document[0]
        try:
            text_page = page.get_textpage()
            try:
                text = ' '.join(text_page.get_text_range().casefold().split())
            finally:
                text_page.close()
            if ('saved without pdf content' in text
                    or ('without pdf' in text and 'create pdf compatible file' in text)
                    or ('没有 pdf' in text and '创建 pdf 兼容文件' in text)):
                raise ImageRenderError('请在 Illustrator 中勾选「创建 PDF 兼容文件」后重新保存')
            width, height = page.get_size()
            if width <= 0 or height <= 0:
                raise ImageRenderError('AI 画板尺寸无效')
            if target is None and (width + 1) * (height + 1) > MAX_RASTER_PIXELS:
                raise ImageRenderError('AI 画板超过 6400 万像素')
            scale = 1 if target is None else target / max(width, height)
            check_canvas(max(1, round(width * scale)), max(1, round(height * scale)), 12)
            bitmap = page.render(scale=scale, rev_byteorder=True)
            try:
                return bitmap.to_pil().copy(), height / width
            finally:
                bitmap.close()
        finally:
            page.close()


def _raster(stream, target):
    header = stream.read(4)
    stream.seek(0)
    is_tiff = header in (b'II*\x00', b'MM\x00*', b'II+\x00', b'MM\x00+')
    canvas = primary_canvas(stream, check_canvas) if is_tiff else nullcontext(stream)
    with canvas as pixels, Image.open(pixels, formats=RASTER_FORMATS) as source:
        if source.width * source.height > MAX_RASTER_PIXELS:
            raise ImageRenderError('图片超过 6400 万像素')
        ratio = None
        if source.format == 'JPEG' and target is not None:
            ratio = source.height / source.width
            if source.getexif().get(274, 1) in (5, 6, 7, 8):
                ratio = 1 / ratio
            scale = min(1, target / max(source.size))
            source.draft(None, tuple(max(1, round(dimension * scale)) for dimension in source.size))
        check_canvas(source.width, source.height, 12)
        image = ImageOps.exif_transpose(source)
        return image, ratio if ratio is not None else image.height / image.width


def _decode(stream, filename, target):
    suffix = Path(filename).suffix.lower()
    if suffix not in SUFFIXES:
        raise ImageRenderError('请使用支持的图片格式')
    if suffix in ('.psd', '.psb'):
        return _photoshop(stream, target)
    if suffix == '.ai':
        return (*_illustrator(stream, target), 'AI 的 PDF 兼容预览 · 第一画板')
    return (*_raster(stream, target), None)


def image_dimensions(stream, filename):
    suffix = Path(filename).suffix.lower()
    if suffix == '.ai':
        return None, None
    try:
        if suffix in ('.tif', '.tiff'):
            return Directory(stream).dimensions()
        if suffix in ('.psd', '.psb'):
            header = stream.read(26)
            if len(header) != 26 or header[:4] != b'8BPS':
                return None, None
            height, width = struct.unpack_from('>II', header, 14)
            return (width, height) if width and height else (None, None)
        with Image.open(stream, formats=RASTER_FORMATS) as source:
            width, height = source.size
            if source.getexif().get(274, 1) in (5, 6, 7, 8):
                return height, width
            return width, height
    finally:
        stream.seek(0)


def thumbnail(stream, filename):
    with RENDER_LOCK:
        image, ratio, _ = _decode(stream, filename, 300)
        return _thumbnail(image, ratio)


def search_images(stream, filename, *, interactive=False, scan_dimensions=None):
    lock = RENDER_LOCK
    suffix = Path(filename).suffix.lower()
    if scan_dimensions is not None and suffix not in ('.psd', '.psb', '.ai'):
        width, height = scan_dimensions
        if width and height and width * height <= 4_000_000:
            lock = nullcontext()
    if interactive and suffix in INTERACTIVE_RASTER:
        width, height = image_dimensions(stream, filename)
        if width and height and width * height <= 12_000_000:
            # Small reference images can decode while a design file is being scanned.
            lock = REFERENCE_RENDER_LOCK
    with lock:
        if scan_dimensions is not None and suffix in ('.psd', '.psb'):
            image, ratio, _ = _photoshop(stream, ANALYSIS_SIDE, white_canvas=True)
        else:
            image, ratio, _ = _decode(stream, filename, ANALYSIS_SIDE)
        prepared = _srgb(image)
        del image
        return _thumbnail(prepared, ratio), _bounded(prepared, ratio, ANALYSIS_SIDE)


def analysis_image(stream, filename):
    with RENDER_LOCK:
        image, ratio, _ = _decode(stream, filename, ANALYSIS_SIDE)
        return _bounded(_srgb(image), ratio, ANALYSIS_SIDE)


def detail_png(stream, filename):
    """Encode the native canvas as PNG without resampling it."""
    suffix = Path(filename).suffix.lower()
    try:
        with RENDER_LOCK:
            if suffix in ('.psd', '.psb'):
                image, _, _ = _photoshop(stream, None, embedded=False)
            elif suffix == '.ai':
                image, _ = _illustrator(stream, None)
            else:
                image, _ = _raster(stream, None)
            return png_bytes(_srgb(image, preserve_alpha=True))
    except ImageRenderError:
        raise
    except Exception as error:
        raise ImageRenderError('无法解码原尺寸预览') from error


def export_image(stream, filename, side, *, alpha):
    with RENDER_LOCK:
        image, ratio, source = _decode(stream, filename, side)
        return _bounded(_srgb(image, alpha), ratio, side), source


def validate_upload(stream, filename):
    suffix = Path(filename).suffix.lower()
    try:
        if suffix in ('.psd', '.psb'):
            version = b'\0\1' if suffix == '.psd' else b'\0\2'
            if stream.read(6) != b'8BPS' + version:
                raise ImageRenderError('Photoshop 文件头和扩展名不匹配')
        elif suffix == '.ai':
            if not stream.read(5).startswith(b'%PDF-'):
                raise ImageRenderError('AI 文件需要包含 PDF 兼容预览')
        else:
            with Image.open(stream, formats=RASTER_FORMATS) as image:
                expected = {'.jpg': 'JPEG', '.jpeg': 'JPEG', '.tif': 'TIFF', '.tiff': 'TIFF'}.get(
                    suffix, suffix[1:].upper())
                if image.format != expected:
                    raise ImageRenderError('文件内容与扩展名不匹配')
    finally:
        stream.seek(0)


def _thumbnail(image, ratio):
    height = max(1, round(WIDTH * ratio))
    if height > 16_000:
        raise ImageRenderError('图片纵横比超出缩略图范围')
    return _scale(_srgb(image), (WIDTH, height))


def _bounded(image, ratio, side):
    width = min(image.width, side, max(1, int(side / ratio)))
    height = max(1, min(side, round(width * ratio)))
    return _scale(image, (width, height))


def _srgb(image, preserve_alpha=False):
    if image.mode in ('RGB', 'RGBA') and not image.info.get('icc_profile'):
        if (image.mode == 'RGB' and not image.has_transparency_data) or (image.mode == 'RGBA' and preserve_alpha):
            return image
        if image.mode == 'RGBA':
            # Pillow can read the alpha mask directly from the source. No
            # separate RGBA copy, alpha plane or full-sized RGB conversion.
            canvas = Image.new('RGB', image.size, 'white')
            canvas.paste(image, mask=image)
            return canvas
    alpha = None
    if image.has_transparency_data:
        alpha = (image if image.mode == 'RGBA' else image.convert('RGBA')).getchannel('A')
    if image.mode.startswith('I;16') or image.mode in ('I', 'F'):
        return image
    profile = image.info.get('icc_profile')
    if profile and image.mode in ('RGB', 'RGBA', 'CMYK', 'LAB', 'L'):
        try:
            image = ImageCms.profileToProfile(image, io.BytesIO(profile),
                                              ImageCms.createProfile('sRGB'), outputMode='RGB')
        except (OSError, ValueError, ImageCms.PyCMSError):
            image = image.convert('RGB')
    else:
        image = image.convert('RGB')
    if alpha is not None:
        if preserve_alpha:
            image.putalpha(alpha)
        else:
            canvas = Image.new('RGB', image.size, 'white')
            canvas.paste(image, mask=alpha)
            image = canvas
    image.info.clear()
    return image


def _scale(image, dimensions):
    if image.mode.startswith('I;16') or image.mode in ('I', 'F'):
        reduced = image.convert('F').resize(dimensions, Image.Resampling.BILINEAR)
        pixels = np.nan_to_num(np.asarray(reduced), nan=0, posinf=0, neginf=0)
        if image.mode.startswith('I;16') or (pixels.min() >= 0 and 255 < pixels.max() <= 65535):
            pixels = pixels / 257
        elif image.mode == 'F' and pixels.min() >= 0 and pixels.max() <= 1:
            pixels = pixels * 255
        return Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8)).convert('RGB')
    resized = image.resize(dimensions, Image.Resampling.LANCZOS)
    resized.info.clear()
    return resized


def png_bytes(image):
    buffer = io.BytesIO()
    image.save(buffer, format='PNG', compress_level=3)
    return buffer.getvalue()
