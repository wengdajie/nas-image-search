"""Render design files and describe their appearance at thumbnail resolution."""

import io
import math
import struct
import threading
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageCms, ImageOps
from psd_tools import PSDImage, ParseLimits


WIDTH = 100
RASTER_FORMATS = ('JPEG', 'PNG', 'TIFF', 'WEBP', 'GIF', 'BMP', 'ICO')
SUFFIXES = frozenset({'.jpg', '.jpeg', '.png', '.tif', '.tiff', '.webp', '.gif',
                      '.bmp', '.ico', '.psd', '.psb', '.ai'})
RENDER_LOCK = threading.Lock()  # Also serializes PDFium calls across threads.
MAX_PSD_BYTES = 256 * 1024**2
MAX_RASTER_PIXELS = 64_000_000

_freq = np.arange(8)[:, None]
_DCT = np.cos(np.pi / 32 * _freq * (np.arange(32) + 0.5))
_DCT[0] /= math.sqrt(2)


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


def _photoshop(stream):
    try:
        preview = _psd_thumbnail(stream)
    except (OSError, struct.error, Image.DecompressionBombError):
        preview = None
    if preview is not None:
        return preview
    if stream.seek(0, io.SEEK_END) > MAX_PSD_BYTES:
        raise ImageRenderError('大型 PSD/PSB 需要嵌入 Photoshop JPEG 缩略图')
    stream.seek(0)
    psd = PSDImage.open(stream, max_alloc_bytes=384 * 1024**2,
                        limits=ParseLimits(max_read_bytes=MAX_PSD_BYTES,
                                           max_total_bytes=MAX_PSD_BYTES))
    if psd.width * psd.height > MAX_RASTER_PIXELS:
        raise ImageRenderError('大画布 PSD/PSB 需要嵌入 Photoshop JPEG 缩略图')
    preview = psd.composite()
    if preview is None:
        raise ImageRenderError('没有可用的 Photoshop 合成预览')
    return preview, psd.height / psd.width


def _illustrator(stream):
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
            bitmap = page.render(scale=min(300 / width, 2400 / height), rev_byteorder=True)
            try:
                return bitmap.to_pil().copy(), height / width
            finally:
                bitmap.close()
        finally:
            page.close()


def _raster(stream):
    with Image.open(stream, formats=RASTER_FORMATS) as source:
        if source.width * source.height > MAX_RASTER_PIXELS:
            raise ImageRenderError('图片超过 6400 万像素')
        ratio = None
        if source.format == 'JPEG':
            ratio = source.height / source.width
            if source.getexif().get(274, 1) in (5, 6, 7, 8):
                ratio = 1 / ratio
            source.draft(None, (300, max(1, round(300 * source.height / source.width))))
        image = ImageOps.exif_transpose(source)
        return image, ratio if ratio is not None else image.height / image.width


def thumbnail(stream, filename):
    suffix = Path(filename).suffix.lower()
    if suffix not in SUFFIXES:
        raise ImageRenderError('请使用支持的图片格式')
    with RENDER_LOCK:
        if suffix in ('.psd', '.psb'):
            image, ratio = _photoshop(stream)
        elif suffix == '.ai':
            image, ratio = _illustrator(stream)
        else:
            image, ratio = _raster(stream)
        return _resize(image, ratio)


def _resize(image, ratio):
    height = max(1, round(WIDTH * ratio))
    if height > 16_000:
        raise ImageRenderError('图片纵横比超出缩略图范围')
    if image.mode.startswith('I;16') or image.mode in ('I', 'F'):
        reduced = image.convert('F').resize((WIDTH, height), Image.Resampling.BILINEAR)
        pixels = np.nan_to_num(np.asarray(reduced), nan=0, posinf=0, neginf=0)
        if image.mode.startswith('I;16') or (pixels.min() >= 0 and 255 < pixels.max() <= 65535):
            pixels = pixels / 257
        elif image.mode == 'F' and pixels.min() >= 0 and pixels.max() <= 1:
            pixels = pixels * 255
        return Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8)).convert('RGB')
    alpha = image.convert('RGBA').getchannel('A') if image.has_transparency_data else None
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
        image = Image.composite(image, Image.new('RGB', image.size, 'white'), alpha)
    resized = image.resize((WIDTH, height), Image.Resampling.LANCZOS)
    resized.info.clear()
    return resized


def _pack(bits):
    return np.packbits(bits).tobytes()


def features(image):
    gray = image.convert('L')
    pixels = np.asarray(gray.resize((32, 32), Image.Resampling.LANCZOS), dtype=np.float64)
    spectrum = (_DCT @ pixels @ _DCT.T).ravel()[1:]
    median = np.median(spectrum)
    gradient = np.asarray(gray.resize((9, 8), Image.Resampling.LANCZOS))
    colors = image.resize((4, 4), Image.Resampling.BOX).tobytes()
    return (_pack(spectrum > median + 0.01), _pack(gradient[:, 1:] > gradient[:, :-1]), colors)


def png_bytes(image):
    buffer = io.BytesIO()
    image.save(buffer, format='PNG', compress_level=3)
    return buffer.getvalue()
