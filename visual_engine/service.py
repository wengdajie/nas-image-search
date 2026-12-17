"""Private, read-only image search HTTP API."""
from hmac import compare_digest
from io import BytesIO
from threading import BoundedSemaphore
from time import monotonic

import numpy as np
from flask import Flask, jsonify, request
from PIL import Image

from .encoder import query_views


def create_app(encoder, catalog, token):
    if len(token) < 32 or not token.isascii():
        raise ValueError('Configure a random ASCII token of at least 32 characters')
    # Compile the common batch shapes before accepting the first timed request.
    dummy = np.full((224,224,3),127,dtype='uint8')
    catalog.search(encoder.encode([dummy]*2),limit=1)
    if catalog.prints:
        catalog.search(encoder.encode([dummy]*3),limit=1,tiles=[dummy[:24,:12]])
    app = Flask(__name__)
    app.config['MAX_CONTENT_LENGTH'] = 4*1024*1024
    slot = BoundedSemaphore(1)

    @app.get('/healthz')
    def health():
        return jsonify(ready=True)

    @app.post('/v1/search')
    def search():
        auth = request.headers.get('Authorization','')
        if not auth.isascii() or not compare_digest(auth,'Bearer '+token):
            return jsonify(error='Unauthorized'),401
        if not slot.acquire(blocking=False):
            return jsonify(error='Busy'),503
        try:
            start = monotonic()
            try:
                tiles = [] if catalog.prints else None
                views = query_views(BytesIO(request.get_data(cache=False)),tiles=tiles,layouts=catalog.layouts)
                limit = min(200,max(1,int(request.args.get('limit',30))))
            except (OSError,ValueError,Image.DecompressionBombError):
                return jsonify(error='Invalid image or limit'),400
            features = encoder.encode(views)
            hits = catalog.search(features,limit,tiles=tiles)
            return jsonify(items=hits, elapsed_ms=round((monotonic()-start)*1000),
                           indexed=catalog.meta['count'], engine=encoder.provider)
        finally:
            slot.release()
    return app
