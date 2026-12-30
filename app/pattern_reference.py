"""Authenticated handoff of a published thumbnail, never a user-supplied remote resource."""
from io import BytesIO
from threading import BoundedSemaphore

from flask import Response, jsonify, request
from PIL import Image

from .pattern_cache import valid_url
from .phone_case_feed import FEED_ERRORS, fetch

ORIGINS = ('cdn.shopify.com', 'i.pinimg.com', 'th.wallhaven.cc')


def reference(url):
    raw = fetch(url, 'image/jpeg,image/png,image/webp', 4 * 1024 * 1024)
    with Image.open(BytesIO(raw), formats=('JPEG', 'PNG', 'WEBP')) as image:
        if image.width * image.height > 4_000_000 or max(image.size) > 8192:
            raise ValueError('Oversized preview')
        image.load()
        return Response(raw, mimetype=Image.MIME[image.format], headers={'Cache-Control':'private, no-store'})


def bind_references(app, cache):
    slot = BoundedSemaphore(1)

    @app.post('/api/pattern-reference')
    def pattern_reference():
        if not request.content_length or request.content_length > 4096:
            return jsonify(error='无效图片请求'), 400
        body = request.get_json(silent=True)
        url = body.get('image') if isinstance(body, dict) else None
        if not isinstance(url, str) or not any(
                row.get('image') == url for group in cache.snapshot['groups'].values()
                for row in group['items']) or not valid_url(url, ORIGINS):
            return jsonify(error='该图片已更新，请刷新灵感列表'), 404
        if not slot.acquire(False):
            return jsonify(error='另一张灵感图正在读取，请稍后重试'), 429
        try:
            return reference(url)
        except (FEED_ERRORS + (Image.DecompressionBombError, SyntaxError)):
            return jsonify(error='无法读取来源图片，请稍后重试或查看出处'), 502
        finally:
            slot.release()
