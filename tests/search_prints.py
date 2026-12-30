"""Offline regression tests. Run against the gallery image without a model worker."""
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import secrets
import sqlite3
import tempfile
from unittest.mock import patch

import numpy as np
from PIL import Image

from app import create_app
from app.matching import _describe, _layout, signatures
from app.print_search import make_query, shortlist, locate


def png(im):
    stream = BytesIO()
    im.save(stream, format='PNG')
    stream.seek(0)
    return stream


def check_reads(lib):
    timing = {'counts': dict(read_rows=0, read_batches=0, read_bytes=0)}
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE regions(id TEXT PRIMARY KEY, data BLOB)')
    db.executemany('INSERT INTO regions VALUES (?,?)', [('a', b'1'), ('b', b'2'), ('c', b'3')])
    db.commit()
    statements = []
    db.set_trace_callback(statements.append)
    assert lib._load_region_features(db, {'a','b','c'}, {'c':3}) == [
        ('a', b'1'), ('b', b'2'), ('c', b'3')]
    assert len(statements) == 1
    db.set_trace_callback(None)
    assert dict(lib._load_region_features(db, {'a','c','deleted'}, {'c':2})) == {
        'a': b'1', 'c': b'3'}
    assert lib._load_region_features(db, {'deleted'}, {}) == []
    with patch.object(lib, 'connect', return_value=db) as connect:
        with lib._query_reader(timing) as reader:
            assert not connect.called
            for ids in (['b', 'a'], ['c', 'b']):
                rows = lib._region_rows(ids, {'a': 1, 'b': 2, 'c': 1}, timing, reader)
                assert [k for k, _ in rows] == ids and not db.in_transaction
            assert db.execute('PRAGMA query_only').fetchone()[0] == 1
            assert connect.call_count == 1
        assert timing['counts']['read_rows'] == 3 and timing['counts']['region_cache_hits'] == 1
        with lib._query_reader({}) as reader:
            assert lib._region_rows(['c'], {}, None, reader) == [('c', b'3')]
            assert connect.call_count == 1
    try:
        db.execute('SELECT 1')
    except sqlite3.ProgrammingError:
        return
    raise AssertionError('reader was not closed')


def check_query(face):
    pairs, layout, means = make_query(face)
    padded = Image.fromarray(np.pad(np.asarray(face.resize((50, 100))),
                                    ((0, 0), (3, 3), (0, 0)), mode='edge'))
    expected = [tuple(_describe(padded.crop((left, y, left + 36, y + 72)))[0][0]
                      for left in (x, x + 14))
                for y in (20, 24, 28) for x in (0, 3, 6)]
    assert pairs == expected
    colors = signatures(face)[5:7]['colors']
    np.testing.assert_array_equal(layout, _layout(colors))
    np.testing.assert_array_equal(means, colors.reshape(2, 16, 3).mean(axis=1).astype(np.int16))


def check(base):
    root = base/'lib'
    (root/'prints').mkdir(parents=True)
    rng = np.random.default_rng(17)
    design = Image.fromarray(rng.integers(0, 256, (24, 12, 3), dtype=np.uint8)).resize((100, 200))
    check_query(design)
    check_query(design.resize((53, 101)))
    design.save(root/'prints'/'design.png')
    photo = Image.new('RGB', (240, 240), '#aaaabb')
    photo.paste(design, (70, 20))
    photo.save(root/'photo.png')
    password = secrets.token_hex()
    app = create_app(dict(LIBRARY_ROOT=root, DATA_DIR=base/'data', START_SCANNER=False,
                          SCAN_INTERVAL_SECONDS=0, ADMIN_PASSWORD=password, VISUAL_ENDPOINT=''))
    lib = app.extensions['library']
    lib._run_scan(False)
    index, _ = lib._current_search_index()
    check_reads(lib)
    client = app.test_client()
    assert client.post('/api/account/login', json=dict(username='admin',password=password)).status_code == 200
    def run(mode='product', **other):
        return client.post('/api/search', data=dict(mode=mode, image=(png(photo), 'q.png'), **other)).json
    crop = json.dumps([70/240, 20/240, 170/240, 220/240])
    assert run('original')['items'][0]['name'] == 'photo.png'
    result = run(crop=crop)
    assert result['print_location'] == 'manual' and result['items'][0]['name'] == 'design.png', result
    assert result['items'][0]['evidence'] == 'print'
    assert run(crop=crop, folder='missing')['items'] == []
    assert run(crop=crop, format='jpg')['items'] == []
    assert run(crop=crop, folder='prints')['items'] == result['items']
    assert run('original')['items'][0]['name'] == 'photo.png'
    original_cache = lib.thumbnails
    lib.thumbnails = base/'empty-cache'
    lib.thumbnails.mkdir()
    assert run(crop=crop)['items'] == result['items']
    with patch.object(lib, '_print_thumbnail', side_effect=PermissionError):
        assert run(crop=crop)['items'] == result['items']
    with (base/'oversized').open('wb') as stream:
        stream.truncate(4 * 1024 * 1024 + 1)
    assert lib._print_thumbnail(base/'oversized') is None
    assert lib._print_thumbnail(root/'photo.png') == (root/'photo.png').read_bytes()
    lib.thumbnails = original_cache
    recent = {'prints/design.png': dict(search_features=None)}
    assert not list(shortlist(index, [design], None, recent))
    recent['new.png'] = dict(path='new.png', id='b'*64, format='PNG', search_features=signatures(design).tobytes())
    assert [a[0] for a in shortlist(index, [design], None, recent)] == ['new.png']
    with closing(lib.connect()) as db, db:
        db.execute('DELETE FROM asset_catalog WHERE path=?', ('prints/design.png',))
    assert not run(crop=crop)['items']
    app.config['PRINT_SEARCH'] = False
    assert run()['search_status'] == 'disabled'
    assert not client.get('/api/status').json['print_search']
    (base/'data'/'case-layouts.json').write_bytes(b'broken')
    assert locate(Image.new('RGB', (120, 120)), base/'data', False) == ([], 'missing')


with tempfile.TemporaryDirectory() as temp:
    check(Path(temp))
print('Query reader, ordering, print isolation, live delta, scope and rollback passed')
