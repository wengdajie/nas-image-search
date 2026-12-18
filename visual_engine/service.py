"""Private, read-only image search HTTP API."""
from hmac import compare_digest, digest
import re
import os
from io import BytesIO
from threading import BoundedSemaphore
from time import monotonic

import numpy as np
from flask import Flask, jsonify, request
from PIL import Image

from .encoder import query_views


def warm_snapshot(catalog, budget):
    """Fault in complete read-only banks sequentially before accepting requests."""
    banks = [catalog,catalog.detail] if catalog.detail else [catalog]
    arrays = [a for bank in banks for a in (bank.offsets,bank.ids)]
    arrays.append(catalog.vectors)
    if catalog.prints:
        arrays.append(catalog.prints.tiles)
    if catalog.detail:
        arrays.append(catalog.detail.vectors)
    warmed = 0
    for array in arrays:
        if warmed + array.nbytes > budget:
            continue
        # Touch every mapped page, without allocating a second copy.
        np.frombuffer(array,dtype=np.uint8)[::4096].sum(dtype=np.uint64)
        warmed += array.nbytes
    return warmed


def create_app(encoder, catalog, token):
    if len(token) < 32 or not token.isascii():
        raise ValueError('Configure a random ASCII token of at least 32 characters')
    budget = max(0,int(os.getenv('VISUAL_WARM_MB','384')))*1024**2
    warmed = warm_snapshot(catalog,budget)
    # Compile the common batch shapes before accepting the first timed request.
    dummy = np.full((224,224,3),127,dtype='uint8')
    catalog.search(encoder.encode([dummy]*2),limit=1)
    if catalog.prints:
        catalog.search(encoder.encode([dummy]*3),limit=1,tiles=[dummy[:24,:12]])
    app = Flask(__name__)
    app.config['MAX_CONTENT_LENGTH'] = 4*1024*1024
    slot = BoundedSemaphore(1)

    allowed = os.getenv('VISUAL_NAS_IP','')
    if allowed:
        @app.before_request
        def restrict_client():
            if request.remote_addr not in (allowed,'127.0.0.1','::1'):
                return jsonify(error='Forbidden'),403

    @app.get('/healthz')
    def health():
        nonce = request.headers.get('X-Visual-Challenge','')
        count = catalog.meta['count']
        info = dict(ready=True,indexed=count,warmed_bytes=warmed)
        if re.fullmatch('[0-9a-f]{48}',nonce):
            info['proof'] = digest(token.encode(),f'visual-v1/{nonce}/{count}'.encode(),'sha256').hex()
        return jsonify(info)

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
                views = query_views(BytesIO(request.get_data(cache=False)),tiles=tiles,layouts=catalog.layouts,skip_solid=True)
                limit = min(200,max(1,int(request.args.get('limit',30))))
            except (OSError,ValueError,Image.DecompressionBombError):
                return jsonify(error='Invalid image or limit'),400
            # Ignore solid backgrounds instead of returning arbitrary high similarities.
            if not views:
                hits = []
            else:
                features = encoder.encode(views)
                hits = catalog.search(features,limit,tiles=tiles)
            return jsonify(items=hits, elapsed_ms=round((monotonic()-start)*1000),
                           indexed=catalog.meta['count'], engine=encoder.provider)
        finally:
            slot.release()
    return app
