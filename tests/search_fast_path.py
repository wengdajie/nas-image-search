"""Search regression checks, also runnable via stdin in the gallery container."""
import json
import os
import secrets
import sqlite3
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

import numpy as np
from PIL import Image

from app import create_app
from app.matching import BLOCK_SIZE, EXACT_BLOCKS, SearchIndex, signatures


def sample():
    rng = np.random.default_rng(1337)
    pixels = rng.integers(0, 256, (114, 100, 3), dtype=np.uint8)
    pixels[:40, :40] = [23, 10, 210]
    return Image.fromarray(pixels)


def check_index():
    image = sample()
    sig = signatures(image)
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE search_blocks(block INTEGER PRIMARY KEY, version INTEGER);
        CREATE TABLE assets(path TEXT, id TEXT, format TEXT, search_features BLOB,
                            mtime INTEGER DEFAULT 1, added_at INTEGER, width INTEGER, height INTEGER, error TEXT);
    """)
    def rows(key):
        for slot in range(BLOCK_SIZE):
            number = key*BLOCK_SIZE + slot
            data = sig.copy()
            # Same prefix, different 64-bit hash, plus a real full-hash collision.
            if slot not in (1, BLOCK_SIZE-1):
                data[0]['bits'][0] ^= np.uint64(slot+1) << (0 if slot < 8 else 32)
            if slot == 1:
                data[0]['colors'][0] ^= 1
            yield number, f'{number}.png', f'{number:064x}', 'PNG', data.tobytes()
    for key in (0, EXACT_BLOCKS-1, EXACT_BLOCKS):
        db.execute('INSERT INTO search_blocks VALUES (?,1)', (key,))
        db.executemany('INSERT INTO assets(rowid,path,id,format,search_features) VALUES(?,?,?,?,?)', rows(key))
    idx = SearchIndex(db)
    assert len(idx.exact_shards) == 2
    assert idx.blocks[0].id_order.itemsize == 2 and idx.blocks[0].assets.format_codes.itemsize == 1
    ids = [f'{i:064x}' for i in (3, 511, 65535, 65536)]
    assert sorted(a[1] for _, _, _, a in idx.locate(ids)) == ids
    def compare(index, **kwargs):
        actual = index.search(image, 60, original=True, **kwargs)
        with patch.object(index, 'exact_shards', None):
            expected = index.search(image, 60, original=True, **kwargs)
        assert actual == expected
        return [a[0] for a, score in actual if score == 100]
    assert compare(idx) == ['2047.png','65535.png','67583.png']
    assert compare(idx, include=lambda asset: asset[0].startswith('65')) == ['65535.png']
    recent = {'65535.png':dict(search_features=None),
              'new.png':dict(path='new.png', id='f'*64, format='PNG', search_features=sig.tobytes())}
    assert compare(idx, recent=recent) == ['2047.png','67583.png','new.png']
    # Common hash bucket falls back to scanning. Only the changed shard is rebuilt.
    db.execute('UPDATE assets SET search_features=? WHERE rowid < 300', (sig.tobytes(),))
    db.execute('UPDATE search_blocks SET version=2 WHERE block=0')
    updated = SearchIndex(db, idx)
    assert updated.exact_shards[EXACT_BLOCKS] is idx.exact_shards[EXACT_BLOCKS]
    assert len(compare(updated)) == 60
    assert len(compare(idx)) == 3
    db.execute('DELETE FROM assets WHERE rowid>=65536')
    db.execute('UPDATE search_blocks SET version=2 WHERE block=?', (EXACT_BLOCKS,))
    removed = SearchIndex(db, updated)
    assert EXACT_BLOCKS not in removed.exact_shards
    with patch.dict(os.environ, GALLERY_FAST_ORIGINAL='0'):
        assert not SearchIndex(db, removed).exact_shards
    with patch('app.matching._exact_shard', side_effect=MemoryError):
        assert len(compare(SearchIndex(db))) == 60
    db.close()


def check_api(base):
    share = base/'share'
    share.mkdir()
    path = share/'photo.png'
    sample().save(path)
    password = secrets.token_hex()
    app = create_app(dict(LIBRARY_ROOT=share, DATA_DIR=base/'data', START_SCANNER=False,
                          SCAN_INTERVAL_SECONDS=0, ADMIN_PASSWORD=password, VISUAL_ENDPOINT=''))
    library = app.extensions['library']
    library._run_scan(False)
    library._current_search_index()
    def signed_in():
        c = app.test_client()
        assert c.post('/api/account/login',json=dict(username='admin',password=password)).status_code == 200
        return c
    client = signed_in()
    asset = client.get('/api/gallery').json['items'][0]['thumbnail'].split('/')[-1]
    url = '/api/catalog/art/' + asset
    headers = {'X-Search-Preview':'1'}
    assert 'X-Search-Preview' not in client.get(url, headers=headers).headers
    with patch.object(library,'search_loaded_count',826136):
        art = client.get(url, headers=headers)
    ref = dict(asset_id=asset, asset_version=art.headers['X-Search-Preview'])
    def search(c=client, **kwargs):
        return c.post('/api/search', data=kwargs)
    assert search(signed_in(), **ref).json['search_status'] == 'preview_expired'
    assert search(**ref, image=(BytesIO(art.data),'file.png')).status_code == 400
    for opts in [dict(mode='original'), dict(mode='similar'), dict(mode='similar', format='png'),
                 dict(mode='similar', crop=json.dumps([0,0,.75,.9])), dict(folder='missing')]:
        cached = search(**ref, **opts).json
        upload = search(image=(BytesIO(art.data),'file.png'), **opts).json
        assert cached['reference_source'] == 'gallery' and upload['reference_source'] == 'upload'
        assert cached['items'] == upload['items'] and cached['preview'] == upload['preview']
        assert cached['search_status'] == ('ok' if cached['items'] else 'empty')
        assert {'prepare','queue','decode','matching','local','shortlist','live_check',
                'index_wait','visual_wait','verification','preview','server'} <= cached['timing_ms'].keys()
        assert cached['counts']['ranked'] >= 0
    assert search(image=(BytesIO(b'bad'),'file.png')).json['search_status'] == 'decode_error'
    release = Event()
    original = library.search
    def blocked(*args, **kwargs):
        release.wait(5)
        return original(*args, **kwargs)
    with patch.object(library, 'search', side_effect=blocked):
        try:
            job = search(**ref, progressive='1')
            assert job.status_code == 202
            route = '/api/search/jobs/' + job.json['ticket'] + '?wait=1'
            assert search(**ref).json['search_status'] == 'busy'
            assert signed_in().get(route).status_code == 404
            assert client.get(route).status_code == 202
        finally:
            release.set()
        result = client.get(route)
        for _ in range(10):
            if result.status_code != 202:
                break
            result = client.get(route)
        assert result.status_code == 200 and 'exact_lookup' in result.json['timing_ms']
    path.write_bytes(b'changed')
    assert search(**ref).json['search_status'] == 'stale_asset'
    with patch('app.catalog.monotonic', return_value=float('inf')):
        assert search(**ref).json['search_status'] == 'preview_expired'
    assert search(image=(BytesIO(art.data),'file.png')).status_code == 200


if __name__ == '__main__':
    with patch.dict(os.environ, GALLERY_FAST_ORIGINAL='1', GALLERY_REUSE_PREVIEW='1'):
        check_index()
        with TemporaryDirectory() as tmp:
            check_api(Path(tmp))
    print('Exact lookup, collisions, incremental snapshots, permissions, preview and timing checks passed')
