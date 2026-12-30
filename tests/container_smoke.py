"""Exercise the API and Linux filesystem path inside the production image."""

import random
import sqlite3
import struct
from datetime import date
from io import BytesIO
from contextlib import closing
import json

from os import name as os_name
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep, time
from zipfile import ZipFile
from threading import Event
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageOps, TiffImagePlugin
from psd_tools import PSDImage

from app.matching import SearchIndex
from app import create_app
from app.geometry import Verifier, describe
from app.imaging import _merged_rgb, _srgb, detail_png, image_dimensions
from app.pinterest_public import parse_trends
from app.pattern_cache import PatternCache, parse_packet
from app.pattern_feed import board, event_groups, seed, pins, products, VC


with TemporaryDirectory() as temp:
    base = Path(temp)
    share = base / 'share'
    folder = share / 'test'
    folder.mkdir(parents=True)
    image = Image.new('RGB', (200, 100), 'white')
    ImageDraw.Draw(image).rectangle((25, 10, 140, 85), fill='navy')
    merged_psd = BytesIO()
    PSDImage.frompil(image).save(merged_psd)
    encoded = merged_psd.getvalue()
    preview, ratio = _merged_rgb(BytesIO(encoded), len(encoded))
    assert preview.tobytes() == image.tobytes() and ratio == 0.5
    assert _merged_rgb(BytesIO(encoded), 28) is None
    # 2x2 Photoshop composite, four PackBits planes with white-matted transparency.
    planes = b''.join(bytes([1, c, c]) * 2 for c in [200, 180, 140, 128])
    rgba = (b'8BPS' + struct.pack('>H6xHIIHH', 1, 4, 2, 2, 8, 3)
            + struct.pack('>IIIIhH', 0, 0, 6, 2, -1, 1) + struct.pack('>8H', *([3] * 8)) + planes)
    assert _merged_rgb(BytesIO(rgba), len(rgba)) is None
    assert _merged_rgb(BytesIO(rgba), len(rgba), white_canvas=True)[0].getpixel((0, 0)) == (200, 180, 140)
    # Every value/alpha combination must round identically to the historical
    # white composite. The export path keeps the original straight alpha.
    gradient = Image.new('RGBA', (256, 256))
    gradient.putdata([(v, 255-v, v//2, a) for a in range(256) for v in range(256)])
    pixels = gradient.tobytes()
    expected = Image.composite(gradient.convert('RGB'), Image.new('RGB', gradient.size, 'white'),
                               gradient.getchannel('A'))
    assert _srgb(gradient).tobytes() == expected.tobytes()
    assert _srgb(gradient, preserve_alpha=True).tobytes() == pixels
    gradient.info['icc_profile'] = b'invalid'
    assert _srgb(gradient).tobytes() == expected.tobytes()
    assert _srgb(gradient, preserve_alpha=True).tobytes() == pixels
    assert gradient.tobytes() == pixels
    layered_tiff = BytesIO()
    tags = TiffImagePlugin.ImageFileDirectory_v2()
    tags[37724] = b'x' * (2 * 1024**2)
    image.save(layered_tiff, 'TIFF', compression='tiff_lzw', tiffinfo=tags)
    layered_tiff.seek(0)
    assert image_dimensions(layered_tiff, 'layers.tif') == image.size
    with Image.open(BytesIO(detail_png(layered_tiff, 'layers.tif'))) as decoded:
        assert decoded.tobytes() == image.tobytes()
    image.save(folder / 'sample.tif')
    Image.new('RGB', image.size, 'tomato').save(folder / 'distractor.png')
    image.save(folder / 'ignored.pdf')
    for hidden in ('@eaDir', '#recycle'):
        (folder / hidden).mkdir()
        image.save(folder / hidden / 'ignored.png')
    image.save(share / 'outside.png')
    try:
        (folder / 'linked.png').symlink_to(share / 'outside.png')
    except OSError as error:
        if os_name != 'nt' or getattr(error, 'winerror', None) != 1314:
            raise

    detail_root = base / 'detail-root'
    nested = detail_root / '详情' / '款式 2' / 'SKU'
    nested.mkdir(parents=True)
    Image.new('RGB', (437, 163), 'teal').save(nested / '图 2.png')
    Image.new('RGB', (1289, 537), 'navy').save(nested / '图 10.tif')
    (nested / '说明.txt').write_text('ignored')
    app = create_app(dict(LIBRARY_ROOT=share, DATA_DIR=base / 'data',
                          LIBRARY_SUBDIR='test', SCAN_INTERVAL_SECONDS=0, START_SCANNER=False,
                          THUMBNAIL_DIR=base / 'thumbnails', DETAIL_ROOT=detail_root,
                          DETAIL_SOURCE_ID='/volume1/detail'))
    app.extensions['library']._run_scan(False)
    with app.test_client() as client:
        assert client.get('/healthz').get_json() == {'ok': True}
        assert client.get('/api/status').status_code == 401
        auth = dict(username='admin', password='adminadmin')
        member = app.test_client()
        assert member.post('/api/account/register', json=auth).status_code == 409
        registered = member.post('/api/account/register', json=dict(username='colleague', password='1'))
        assert registered.status_code == 201 and registered.json['role'] == 'member'
        mh = {'X-NAS-CSRF': registered.json['csrf']}
        assert member.get('/api/admin/market').status_code == 403
        assert member.post('/api/catalog/sizes', json={}, headers=mh).status_code == 403
        assert member.post('/api/scan', json={}, headers=mh).status_code == 403
        csrf = client.post('/api/account/login', json=auth).json['csrf']
        headers = {'X-NAS-CSRF': csrf}
        ref_url = '/api/pattern-reference'
        sample = app.extensions['pattern_cache'].snapshot['groups']['velvet']['items'][0]['image']
        with patch('app.pattern_reference.fetch') as download:
            assert client.post(ref_url, json={'image':sample}).status_code == 403
            assert member.post(ref_url, headers=mh, json={'image':sample+'other'}).status_code == 404
            assert not download.called
            download.return_value = b'<html>bad</html>'
            assert member.post(ref_url, headers=mh, json={'image':sample}).status_code == 502
            from io import BytesIO
            preview = BytesIO()
            Image.new('RGB',(64,64)).save(preview, 'PNG')
            download.return_value = preview.getvalue()
            response = client.post(ref_url, headers=headers, json={'image':sample})
            assert response.data == preview.getvalue() and response.mimetype == 'image/png'
        assert member.get('/api/admin/detail').status_code == 403
        assert member.post('/api/admin/detail/scan', json={}, headers=mh).status_code == 403
        assert client.post('/api/admin/detail/scan', json={'source': 'templates', 'folder': '../'}, headers=headers).status_code == 400

        def scan_details(folder, source='templates'):
            assert client.post('/api/admin/detail/scan', json={'source': source, 'folder': folder},
                               headers=headers).status_code == 202
            deadline = monotonic() + 5
            while monotonic() < deadline:
                status = client.get('/api/admin/detail').json
                if not status['running']:
                    return status
                sleep(0.02)
            raise AssertionError('Detail template scan timed out')

        assert not scan_details('/volume1/detail/详情','library')['error']
        templates = member.get('/api/detail').json
        archive_url = dict(scope=templates['scope'],template='款式 2',kind='psd')
        assert member.get('/api/detail/archive',query_string=archive_url).status_code==404
        assert member.get('/api/detail/archive',query_string=dict(archive_url,kind='lens')).status_code==400
        assert member.get('/api/gallery/arrivals').status_code==200
        scope = templates['scope']
        template, = templates['items']
        assert template['name'] == '款式 2' and template['files'] == ['SKU/图 2.png', 'SKU/图 10.tif']
        for filename, expected in zip(template['files'], [(437, 163), (1289, 537)]):
            url = dict(scope=scope, template=template['id'], file=filename)
            with member.get('/api/detail/preview', query_string=url) as view:
                assert view.status_code == 200
                assert Image.open(BytesIO(view.data)).size == expected
        with patch('app.details.detail_png', side_effect=AssertionError('cached preview was decoded again')):
            with member.get('/api/detail/preview', query_string=url) as cached:
                assert cached.status_code == 200 and cached.cache_control.private
                etag = cached.headers['ETag']
            assert member.get('/api/detail/preview', query_string=url, headers={'If-None-Match': etag}).status_code == 304
        Image.new('RGB', (441, 300), 'lime').save(nested / '图 10.tif')
        with member.get('/api/detail/preview', query_string=url, headers={'If-None-Match': etag}) as changed:
            assert changed.status_code == 200 and changed.headers['ETag'] != etag
            assert Image.open(BytesIO(changed.data)).size == (441, 300)
        groups = dict(groups=[dict(name='产品分类', options=['菲林', 'UV'])])
        assert client.post('/api/admin/detail/groups', json=groups, headers=headers).status_code == 200
        labels = dict(id=template['id'], scope=scope, labels={'产品分类': 'UV'}, tags=['磨砂'])
        assert member.post('/api/admin/detail/labels', json=labels, headers=mh).status_code == 403
        assert client.post('/api/admin/detail/labels', json=labels, headers=headers).status_code == 200
        assert not scan_details('详情')['error']
        assert scan_details('不存在')['error']
        query = {'group:产品分类': 'UV', 'q': '磨砂'}
        assert member.get('/api/detail', query_string=query).json['total'] == 1
        assert member.get('/api/detail', query_string={'group:产品分类': '菲林'}).json['total'] == 0
        deadline = monotonic() + 10
        status = client.get('/api/status').get_json()
        while status['running'] and monotonic() < deadline:
            sleep(0.05)
            status = client.get('/api/status').get_json()
        assert status['status'] == 'complete' and status['indexed'] == 2, status
        items = client.get('/api/gallery').get_json()['items']
        assert {item['name'] for item in items} == {'sample.tif', 'distractor.png'}
        def find_name(name, **filters):
            return client.get('/api/gallery', query_string=dict(filename=name, **filters)).json
        assert find_name('AMPle.TI')['items'][0]['name'] == 'sample.tif'
        assert find_name('sample', format='png')['total'] == 0
        assert find_name('%')['total'] == 0
        assert find_name('.')['total'] == 2
        assert find_name('.', page_size=1, page=2)['pages'] == 2
        with closing(app.extensions['library'].connect()) as db, db:
            db.execute("UPDATE asset_catalog SET path='目录/彩虹_100%.png' WHERE path='distractor.png'")
        assert find_name('彩虹_100%')['items'][0]['name'] == '彩虹_100%.png'
        assert find_name('目录')['total'] == 0
        with closing(app.extensions['library'].connect()) as db, db:
            db.execute("UPDATE asset_catalog SET path='目录/BLK1180彩虹.png' WHERE path='目录/彩虹_100%.png'")
            db.execute("UPDATE asset_catalog SET path='前缀-blk1180.tif' WHERE path='sample.tif'")
        code = find_name('bLk1180')
        assert not code['prefix'] and code['total']==2
        assert {r['name'] for r in code['items']}=={'BLK1180彩虹.png','前缀-blk1180.tif'}
        assert find_name('1180',quick=1)['total']==2
        assert find_name('Lk118',quick=1)['total']==2
        assert find_name('彩虹 1180',quick=1)['total']==1
        assert find_name('BLK-1180')['total']==2
        assert find_name('BLK1180',page=2,page_size=1)['pages']==2
        library = app.extensions['library']
        with patch.object(library, 'gallery', wraps=library.gallery) as lookup:
            assert find_name('BLK1180', quick=1) == code
            assert find_name('blk1180', quick=1) == code and lookup.call_count == 1
            assert find_name('blk1180', quick=1, format='tif')['total'] == 1
            assert find_name('BLK1180', quick=1, name_mode='prefix')['total'] == 1
            assert find_name('BLK1180', quick=1, name_mode='contains')['total'] == 2
            library.search_revision += 1
            assert find_name('BLK1180', quick=1) == code and lookup.call_count == 5
        assert find_name('blk1180',format='png',folder='目录',added_from=0)['total'] == 1
        assert find_name('blk1180',format='tif')['total'] == 1
        assert find_name('blk1180',format='tif',name_mode='prefix')['total'] == 0
        with closing(library.connect()) as db, db:
            db.execute("UPDATE asset_catalog SET path='前缀-BLK_1180.tif' WHERE path='前缀-blk1180.tif'")
        assert find_name('BLK1180')['total']==2
        assert find_name('BLK1180',name_mode='contains')['total']==1
        with closing(library.connect()) as db, db:
            db.execute("UPDATE asset_catalog SET path='前缀-blk1180.tif' WHERE path='前缀-BLK_1180.tif'")
        assert find_name('BLK1179')['total'] == 0
        assert find_name('BLK',name_mode='prefix')['total'] == 1
        assert client.get('/api/gallery?name_mode=unknown').status_code == 400
        with closing(app.extensions['library'].connect()) as db, db:
            db.execute("UPDATE asset_catalog SET path='目录/彩虹_100%.png' WHERE path='目录/BLK1180彩虹.png'")
            db.execute("UPDATE asset_catalog SET path='sample.tif' WHERE path='前缀-blk1180.tif'")
        with closing(app.extensions['library'].connect()) as db, db:
            db.execute("UPDATE asset_catalog SET path='distractor.png' WHERE path='目录/彩虹_100%.png'")
        assert client.get('/api/gallery', query_string={'filename':'x'*256}).status_code == 400
        previews = list((base / 'thumbnails').glob('*.png'))
        assert len(previews) == 2
        assert all(Image.open(path).width == 100 for path in previews)
        item = next(item for item in items if item['name'] == 'sample.tif')
        identity = item['thumbnail'].split('/')[-1]
        assert member.post('/api/ai/library', json={'id': identity}, headers=mh).status_code == 200
        assert member.get('/api/ai/library').json['items'][0]['id'] == identity
        assert client.get('/api/ai/library').json['items'] == []
        with Image.open(BytesIO(client.get(item['thumbnail']).data)) as thumb:
            assert thumb.size == (100, 50)
        for variant in (image, ImageOps.mirror(image), ImageOps.expand(image, 19, 'white')):
            reference = BytesIO()
            variant.save(reference, 'PNG')
            reference.seek(0)
            response = client.post('/api/search', data={'image': (reference, 'reference.png')})
            assert response.get_json()['items'][0]['name'] == item['name']
        reference = BytesIO()
        image.save(reference, format='PNG')
        data = reference.getvalue()

        def image_search(**options):
            return client.post('/api/search', data=dict(image=(BytesIO(data), 'query.png'), **options))

        lib = app.extensions['library']
        with patch.object(lib,'search_background',True), closing(lib.connect()) as db:
            assert lib._filename_candidates(db,'AMPle','auto')=={'sample.tif'}
            db.execute('CREATE TEMP TABLE matched_names(name TEXT PRIMARY KEY) WITHOUT ROWID')
            expr, params = lib._filename_filter('LK1180','auto')
            query = lib._candidate_query('SELECT rowid FROM asset_catalog INDEXED BY gallery_filename '
                                         'WHERE error IS NULL AND ' + expr)
            plan = [r[3] for r in db.execute('EXPLAIN QUERY PLAN ' + query, params)]
            assert any('SEARCH asset_catalog USING INDEX gallery_filename' in row for row in plan), plan
            assert find_name('MPle')['total']==1
            assert find_name('actor  png',format='png')['total']==1
            assert find_name('not-found')['total']==0
            with patch.object(lib.search_index,'versions',{-1:1}):
                assert lib._filename_candidates(db,'AMPle','auto') is None
                assert find_name('MPle')['total']==1
        packs = list((lib.db_path.parent / 'search-cache').glob('*.pack'))
        assert packs
        with closing(lib.connect()) as db:
            statements = []
            db.set_trace_callback(statements.append)
            restored = SearchIndex(db, cache_dir=packs[0].parent, namespace=lib.search_namespace)
            assert not any('SELECT path,id,format,search_features' in q for q in statements)
            assert restored.search(image, 1)[0][0][0] == 'sample.tif'
            dates = list(packs[0].parent.glob('*.dates'))
            assert dates and all(b.assets.details is not None for b in restored.blocks.values())
            statements.clear()
            restored.warm_gallery(db)
            assert not statements, 'warm restart should do no metadata reads'
            dates[0].write_bytes(b'corrupt')
            restored = SearchIndex(db, cache_dir=packs[0].parent, namespace=lib.search_namespace)
            filters = [dict(),dict(format='png'),dict(order='oldest',page_size=1),
                       dict(added_from=0,order='name'),dict(folder='missing')]
            expected = [find_name('.',**f) for f in filters]
            with patch.object(lib,'search_background',True), patch.object(lib,'search_index',restored):
                assert all(b.assets.details is None for b in restored.blocks.values())
                assert find_name('.')==expected[0]
                statements.clear()
                restored.warm_gallery(db)
                assert not any('asset_catalog NOT INDEXED' in s for s in statements)
                assert dates[0].stat().st_size>32
                assert all(b.assets.details is not None for b in restored.blocks.values())
                with patch.object(lib,'_candidate_query',side_effect=AssertionError('unexpected fallback')):
                    assert [find_name('.',**f) for f in filters]==expected
                    assert find_name('MPle tif')['total']==1
                    assert find_name('missing')['total']==0
            again = SearchIndex(db, cache_dir=packs[0].parent, namespace=lib.search_namespace)
            assert all(b.assets.details is not None for b in again.blocks.values())
            with db:
                db.execute("UPDATE assets SET width=width+1 WHERE path='sample.tif'")
                assert again.versions != dict(db.execute('SELECT block,version FROM search_blocks'))
                db.rollback()
            packs[0].write_bytes(b'incomplete')
            SearchIndex(db, cache_dir=packs[0].parent, namespace=lib.search_namespace)
            assert any('SELECT path,id,format,search_features' in q for q in statements)

        release = Event()
        def slow_verification(query, ranked, *args):
            release.wait(10)
            return [(asset, score, 'whole') for asset, score in ranked if score >= 94.5]
        asset = (item['path'], item['thumbnail'].rsplit('/', 1)[-1], item['format'])
        with patch.object(lib.search_index, 'search', return_value=[(asset, 100.0)]), \
             patch.object(lib, '_verify_regions', side_effect=slow_verification):
            try:
                pending = image_search(progressive='1', preview='0')
                assert pending.status_code == 202
                route = '/api/search/jobs/' + pending.json['ticket']
                for _ in range(100):
                    if pending.json.get('partial'):
                        break
                    sleep(.025)
                    pending = client.get(route)
                assert (pending.json.get('partial') or {}).get('items')
                assert member.get(route).status_code == 404
                assert client.get(route).status_code == 202
            finally:
                release.set()
            for _ in range(100):
                completed = client.get(route)
                if completed.status_code == 200:
                    break
                sleep(.02)
            assert completed.json['items'][0]['name'] == 'sample.tif' and 'preview' not in completed.json

        pending_file = folder / '尚未扫描.png'
        image.save(pending_file)
        entries = client.get('/api/files').json['items']
        unindexed = next(entry for entry in entries if entry['name'] == pending_file.name)
        assert 'thumbnail' not in unindexed
        with member.get(unindexed['preview_url']) as generated:
            assert generated.status_code == 200 and Image.open(BytesIO(generated.data)).size == (100, 50)
        pending_file.unlink()
        assert member.get(unindexed['preview_url']).status_code == 404
        # A nearly solid crop should still work as a visual similarity query.
        # Original retrieval with local evidence is exercised below.
        cropped = image_search(crop=json.dumps([.12, .1, .7, .85]), mode='similar', format='tif')
        assert cropped.status_code == 200
        assert [item['name'] for item in cropped.json['items']] == ['sample.tif'], cropped.json
        with patch('app.imaging.RENDER_LOCK') as background_lock:
            background_lock.__enter__.side_effect = AssertionError('small PNG should use the reference lock')
            assert image_search().status_code == 200
        assert image_search(folder='missing').get_json()['items'] == []
        assert image_search(folder='..').status_code == 400
        assert image_search(crop='[0,0,0.01,1]').status_code == 400

        assert client.post('/api/search/text', json={'query':'sample 蓝色'}).status_code == 404
        with closing(app.extensions['library'].connect()) as db, db:
            db.execute('INSERT INTO embeddings SELECT id, ? FROM assets WHERE error IS NULL', (bytes(1024),))
        similar = image_search(mode='similar', format='png').get_json()
        assert similar['mode'] == 'similar' and len(similar['items']) == 1
        assert similar['items'][0]['name'] == 'distractor.png'
        assert client.post('/api/scan', json={'folder': '.'}, headers={'X-NAS-CSRF': csrf}).status_code == 400
        assert client.get('/api/status').get_json()['folder'] == 'test'
        image_url = client.get('/api/gallery').get_json()['items'][0]['thumbnail']
        thumbnail_response = client.get(image_url)
        assert thumbnail_response.status_code == 200
        with patch.object(Path, 'read_bytes', side_effect=PermissionError):
            assert client.get(image_url).data == thumbnail_response.data
        assert thumbnail_response.cache_control.private and thumbnail_response.cache_control.max_age == 900
        assert client.get(image_url, headers={'If-None-Match': thumbnail_response.headers['ETag']}).status_code == 304

        with patch('app.library.os.scandir', side_effect=PermissionError(13, 'permission denied')):
            app.extensions['library']._run_scan(False)
        status = client.get('/api/status').get_json()
        assert status['status'] == 'partial' and status['scan_failures'] == 1
        assert status['indexed'] == 2
        problem, = client.get('/api/errors').get_json()['scan']
        assert problem['path'] == '.' and '读取权限不足' in problem['error']

        category = {'name': '样机图案', 'width': 200, 'height': 100}
        assert client.post('/api/catalog/sizes', json=category).status_code == 403
        catalog_headers = {'X-NAS-CSRF': csrf}
        added = client.post('/api/catalog/sizes', json=category, headers=catalog_headers)
        assert added.status_code == 201
        category_id = str(added.get_json()['id'])
        filtered = client.get(f'/api/gallery?format=tif&category={category_id}').get_json()
        assert filtered['total'] == 1 and filtered['items'][0]['width'] == 200
        sized_search = image_search(mode='similar', category=category_id, format='tif').json
        assert [item['name'] for item in sized_search['items']] == ['sample.tif'], sized_search

        with closing(app.extensions['library'].connect()) as db, db:
            previous_dimensions = tuple(db.execute(
                "SELECT width,height,added_at FROM assets WHERE path='distractor.png'").fetchone())
            db.execute("UPDATE assets SET width=101,height=200,added_at=1000000000 WHERE path='distractor.png'")
        choices = dict(name='样机图案', sizes=[dict(width=200,height=100), dict(width=101,height=200)])
        assert client.post('/api/catalog/sizes/' + category_id, json=choices, headers=catalog_headers).status_code == 200
        combo = client.get('/api/gallery', query_string=dict(category=category_id, page_size=1)).json
        assert combo['total'] == 2 and combo['pages'] == 2 and len(combo['items']) == 1
        quick = dict(added_from=0, page_size=1, quick=1)
        first_page = client.get('/api/gallery', query_string=quick).json
        assert first_page['total'] is None and first_page['pages'] is None and len(first_page['items']) == 1
        second_page = client.get('/api/gallery', query_string=dict(quick, page=2)).json
        assert second_page['total'] == 2 and second_page['pages'] == 2
        assert second_page['items'][0]['path'] != first_page['items'][0]['path']
        bounded = client.get('/api/gallery', query_string=dict(added_from=1000, added_until=1001)).json
        assert [item['name'] for item in bounded['items']] == ['distractor.png']
        assert client.get('/api/gallery?page_size=201').status_code == 400
        with closing(app.extensions['library'].connect()) as db, db:
            db.execute("UPDATE assets SET width=?,height=?,added_at=? WHERE path='distractor.png'", previous_dimensions)
        assert client.post('/api/catalog/sizes/' + category_id, json=category, headers=catalog_headers).status_code == 200

        library = app.extensions['library']
        with patch.object(library, 'search', wraps=library.search) as fuzzy:
            response = image_search(mode='similar')
            assert response.status_code == 200 and len(response.json['items']) == 2
            assert fuzzy.call_args.args[1] == 30

        templates = client.post('/api/catalog/templates', headers=catalog_headers, data={
            'templates': [(BytesIO(data), 'red.png'), (BytesIO(data), 'blue.png')],
            'x': '10', 'y': '12', 'width': '80', 'height': '76',
            'radius': '5', 'fit': 'cover', 'layer': 'back'
        })
        assert templates.status_code == 201 and templates.get_json()['count'] == 2
        settings = client.get('/api/catalog').get_json()
        assert [template['name'] for template in settings['templates']] == ['red', 'blue']
        bottom, overlay = BytesIO(), BytesIO()
        Image.new('RGB', (220, 440), 'blue').save(bottom, 'PNG')
        mask = Image.new('RGBA', (220, 440))
        ImageDraw.Draw(mask).rectangle((0, 0, 220, 28), fill='black')
        mask.save(overlay, 'PNG')
        layered = client.post('/api/catalog/templates', headers=catalog_headers, data={
            'product_group': '保护壳', 'names': ['分层'], 'backgrounds': (BytesIO(bottom.getvalue()), 'base.png'),
            'masks': (BytesIO(overlay.getvalue()), 'mask.png'),
        })
        assert layered.status_code == 201
        new_template = client.get('/api/catalog').json['templates'][-1]
        assert new_template['layered'] and new_template['name'] == '分层'
        assert new_template['product_group'] == '保护壳'
        legacy = settings['templates'][0]
        assert legacy['product_group'] == ''
        assert client.post(f"/api/catalog/templates/{legacy['id']}", headers=catalog_headers,
                           data=dict(name='红色', product_group='保护壳')).status_code == 200
        assert sum(t['product_group'] == '保护壳' for t in client.get('/api/catalog').json['templates']) == 2
        group_url = '/api/catalog/template-groups'
        members = [t for t in client.get('/api/catalog').json['templates'] if t['product_group']=='保护壳']
        change = dict(original='保护壳',product_group='彩银壳',versions=[str(t['revision']) for t in members],
                      ids=[str(t['id']) for t in members],names=['黑','蓝'],print_width='330',print_y='0')
        assert client.post(group_url,headers=catalog_headers,data=dict(change,print_x='190')).status_code==400
        assert client.post(group_url,headers=catalog_headers,data=dict(change,mask1=(BytesIO(overlay.getvalue()),'mask.png'))).status_code==400
        assert client.post(group_url,headers=catalog_headers,data=dict(change,ids=change['ids']+['0'],names=['黑','蓝','白'],
            mask2=(BytesIO(overlay.getvalue()),'mask.png'),base2=(BytesIO(bottom.getvalue()),'base.png'))).status_code==200
        assert client.post(group_url,headers=catalog_headers,data=change).status_code==409
        updated = [t for t in client.get('/api/catalog').json['templates'] if t['product_group']=='彩银壳']
        assert [t['name'] for t in updated]==['黑','蓝','白']
        assert all(t['print_area']==dict(width=330,y=0,fit='stretch') for t in updated)
        assert client.post(group_url,headers=catalog_headers,data=dict(change,original='彩银壳',
            versions=[str(t['revision']) for t in updated],removed=[str(updated[-1]['id'])])).status_code==200
        with client.get(f"/api/catalog/templates/{new_template['id']}/mask") as response:
            assert Image.open(BytesIO(response.data)).getpixel((80,80))[3] == 0
        for template in settings['templates']:
            preview = client.get(f"/api/catalog/templates/{template['id']}/image")
            assert preview.status_code == 200 and preview.mimetype == 'image/png'
        asset = client.get('/api/catalog/art/' + item['thumbnail'].rsplit('/', 1)[1])
        assert asset.status_code == 200 and asset.mimetype == 'image/png'

        Image.new('RGB', (92, 60), 'gold').save(folder / 'late.png')
        with closing(app.extensions['library'].connect()) as db, db:
            db.execute("UPDATE assets SET added_at=NULL, width=NULL, height=NULL WHERE path='sample.tif'")
        library = app.extensions['library']
        # Pin the previous snapshot while the scanner commits a new original.
        with patch.object(library, '_current_search_index', return_value=(library.search_index,None)):
            library._run_scan(False)
            with (folder / 'late.png').open('rb') as ref:
                match = client.post('/api/search', data={'image': (ref, 'query.png')})
            assert match.json['items'][0]['name'] == 'late.png'
        assert client.get('/api/gallery').get_json()['items'][0]['name'] == 'late.png'
        filtered = client.get(f'/api/gallery?order=oldest&category={category_id}').get_json()
        assert filtered['total'] == 2
        with closing(app.extensions['library'].connect()) as db:
            assert db.execute('SELECT COUNT(*) FROM embeddings').fetchone()[0] == 2
        late = client.get('/api/gallery').json['items'][0]
        (folder / 'late.png').unlink()
        app.extensions['library']._run_scan(False)
        assert client.get('/api/status').json['removed'] == 1
        assert client.get(late['thumbnail']).status_code == 404

    reconfigured = create_app(dict(LIBRARY_ROOT=share, DATA_DIR=base / 'data',
                                   LIBRARY_SUBDIR='.', START_SCANNER=False,
                                   ADMIN_PASSWORD='smoke-only-password', FILE_WRITES=True))
    with reconfigured.test_client() as client:
        auth = dict(auth, password='smoke-only-password')
        assert client.get('/api/files').status_code == 401
        assert client.post('/api/account/login', json=dict(auth,password='bad')).status_code == 401
        credentials = client.post('/api/account/login', json=auth).json
        assert client.get('/api/status').get_json()['folder'] == '.'
        assert client.get(item['thumbnail']).status_code == 404
        credentials.update(client.get('/api/files/session').json)
        assert client.get('/api/market').json['items'] == []
        preview = '<table><tr><td>sports game</td><td>10%</td></tr><tr><td>icy wallpaper</td><td>200%</td></tr></table>'
        items = parse_trends(preview)
        assert items[0]['name'] == 'icy wallpaper'
        with patch('app.markets.fetch_feed', return_value=items) as fetch:
            cfg = dict(hours=24, enabled=True, keywords=['手机壁纸', '蓝色配色'])
            result = client.post('/api/admin/market', json=cfg, headers={'X-NAS-CSRF':credentials['csrf']})
            assert all(result.json[key] == value for key, value in cfg.items())
            reconfigured.extensions['market_tick']()
            reconfigured.extensions['market_tick']()
            assert fetch.call_count == 1
            assert client.get('/api/market').json['items'][0]['name'] == 'icy wallpaper'
            client.post('/api/admin/market/refresh', headers={'X-NAS-CSRF':credentials['csrf']})
            fetch.side_effect = OSError()
            with patch('app.markets.mirror_feed', side_effect=OSError()):
                reconfigured.extensions['market_tick']()
            feed = client.get('/api/market').json
            assert feed['error'] and feed['items'][0]['name'] == 'icy wallpaper'
            assert feed['keywords'] == cfg['keywords']
        admin_headers = {'X-NAS-CSRF':credentials['csrf']}
        assert member.get('/api/admin/users').status_code == 403
        assert member.get('/api/admin/webhooks').status_code == 403
        new_member = dict(username='成员一', password='1')
        assert client.post('/api/admin/users', json=new_member, headers=admin_headers).status_code == 201
        colleague = reconfigured.test_client()
        assert colleague.post('/api/account/login', json=new_member).status_code == 200
        assert colleague.get('/api/gallery').status_code == 200
        assert client.delete('/api/admin/users/成员一', headers=admin_headers).status_code == 200
        assert colleague.get('/api/gallery').status_code == 401
        assert colleague.post('/api/account/login', json=new_member).status_code == 401
        assert client.delete('/api/admin/users/admin', headers=admin_headers).status_code == 404
        with patch('app.events.local_day', return_value=date(2026, 6, 19)):
            with patch('app.events.fetch_holidays', return_value=[
                    dict(date='2026-06-20', name='测试公共假日', local='', themes='', kind='公共假日'),
                    dict(date='2026-12-25', name='Christmas Day', local='', themes='', kind='公共假日')]):
                reconfigured.extensions['events_refresh']()
            br = client.get('/api/events?market=BR').json
            us = client.get('/api/events?market=US').json
            assert br['items'][0]['name'] == '测试公共假日'
            assert any(item['name'] == '六月节' for item in br['items'])
            assert any(item['name'] == '美国独立日' for item in us['items'])
            assert not any(item['name'] == '六月节' for item in us['items'])
            annual = client.get('/api/events?market=MX&year=2026').json
            assert any(item['days'] < 0 and item.get('emoji') for item in annual['items'])
            assert any('HOT SALE' in item['name'] for item in annual['items'])
            assert [i['holiday'] for i in annual['items'] if i['date'] == '2026-12-25'] == ['公共假日']
            assert client.get('/api/events?market=MX&year=2030').status_code == 400
        assert client.get('/api/events?market=XX').status_code == 400
        now = int(time())
        story = dict(time=now-60, sites=['us'], title='美国站费用变动', url='https://example.com/news',
                     source='Test', published=True, note='', category='fee')
        expired = dict(story, time=now-86401, title='过期情报')
        duplicate = dict(story, time=now-65, url=story['url'] + '?utm_source=radar', sites=['us', 'global'])
        trend = dict(time=now-90, title='手机壁纸 phone case benchmark',
                     url='https://example.com/cases', source='Test')
        shop = dict(time=now-30, title='TikTok Shop México', source='Example', url='https://news.google.com/rss/articles/a')
        official = dict(shop,url='https://newsroom.tiktok.com/story?lang=es-419')
        with patch('app.operations.newsroom',return_value=[official]), patch('app.operations.trade_news',return_value=[shop]), \
             patch('app.operations.shop_news', return_value=[]), \
             patch('app.operations.crossborder', return_value=[story, duplicate, expired]), \
             patch('app.operations.case_news', return_value=[trend]), patch('app.operations.rss', return_value=[]), \
             patch('app.operations.mirror_cases', return_value={'shop:MX': [
                 shop, shop, dict(shop, url='https://invalid.example/'), dict(shop, time=now+120),
                 dict(shop, time=now-8*86400), dict(shop, time=now-90000, title='TikTok Shop LIVE', url=shop['url']+'b')]}):
            with closing(reconfigured.extensions['library'].connect()) as scanning:
                scanning.execute('BEGIN IMMEDIATE')
                with patch('app.operations.sqlite3.connect', wraps=sqlite3.connect) as connections:
                    reconfigured.extensions['operations_refresh']()
                feed_connections = [c for c in connections.call_args_list
                                    if Path(c.args[0]).name == 'operations.sqlite3']
                assert len(feed_connections) == 1
        home_url = '/api/operations?view=home&market='
        with patch('app.operations.time', return_value=now):
            first_home = client.get(home_url + 'MX')
            tags = {'If-None-Match': first_home.headers['ETag']}
            same_home = client.get(home_url + 'MX', headers=tags)
            assert same_home.status_code == 304 and not same_home.data
            assert same_home.headers['Cache-Control'] == 'no-store'
            assert client.get(home_url + 'US', headers=tags).status_code == 200
            assert reconfigured.test_client().get(home_url+'MX', headers=tags).status_code == 401
        with patch('app.operations.time', return_value=now+86401):
            assert client.get(home_url+'MX', headers=tags).status_code == 200
        mx = client.get('/api/operations?market=MX').json
        for market in ('US','MX','BR','GB','CA','FR','DE','JP'):
            patterns = client.get('/api/operations?market=' + market).json['patterns']
            assert patterns['hot'] and patterns['events']
            assert all(30 < item['days'] <= 365 and patterns['collections'][item['collection']]
                       for item in patterns['events'])
            assert len({r['image'] for r in patterns['hot']}) == len(patterns['hot'])
            assert all('圣诞' not in r['tags'] for r in patterns['hot'])
            assert patterns['scenes']
            assert all(any(item.get('kind') == 'season' for item in group)
                       for group in patterns['collections'].values())
        assert [r['fresh'] for r in mx['shop']] == [True, False] and mx['shop_updated']
        assert mx['sources']['official']['rows'][0]['url'] == official['url']
        assert mx['sources']['trade']['rows'][0]['fresh']
        assert mx['shop_guide']['url'].startswith('https://newsroom.tiktok.com/')
        overview = client.get('/api/operations?market=US').json
        assert overview['shop'] == []
        assert overview['news'] == overview['news_all'] == [story] and overview['trends'] == [trend]
        assert overview['news_updated'] and not overview['news_retrying']
        assert overview['market'] == 'US' and overview['latest_news'] == story['time']
        assert overview['keywords'] == cfg['keywords']
        assert any(row['source'] == 'Apple' for row in overview['phone_history'])
        assert client.get('/api/operations?market=BR').json['news'] == [duplicate]
        settings = dict(name='设计组', platform='feishu', daily='00:00', enabled=True,
                        topics=['gallery', 'pinterest', 'radar'], markets=['GB','US','MX','BR','DE','FR','CA','JP'], item_limit=6, secret='secret')
        hook_path = '/api/admin/webhooks'
        assert client.post(hook_path, json=dict(settings, url='https://localhost/hook'),
                           headers=admin_headers).status_code == 400
        saved = client.post(hook_path, json=dict(settings, url='https://open.feishu.cn/open-apis/bot/v2/hook/example'),
                            headers=admin_headers)
        assert saved.status_code == 200
        hook = saved.json['id']
        with patch('app.notifications.send_message', return_value='') as deliver:
            tick = reconfigured.extensions['webhook_tick']
            tick()
            with closing(reconfigured.extensions['library'].connect()) as writer:
                writer.execute('BEGIN IMMEDIATE')
                assert tick() is False  # No write lock required for an idle poll.
                writer.rollback()
            assert deliver.call_count == 1
            message = deliver.call_args.args[1]
            assert all(term in message for term in ('今日入库图片', '手机壁纸', '英国活动与节日','美国活动与节日','日本活动与节日'))
            assert len(message.encode())<=1900
            assert client.post(f'{hook_path}/{hook}', headers=admin_headers).status_code == 202
            tick()
            assert deliver.call_count == 2
        channels = client.get(hook_path).json
        assert 'url' not in channels['channels'][0] and 'secret' not in channels['channels'][0]
        assert [row['state'] for row in channels['history']] == ['sent', 'sent']
        assert credentials['writable']
        headers = {'X-NAS-CSRF': credentials['csrf']}
        assert client.get('/api/files?folder=../escape').status_code == 400
        assert client.post('/api/files/folders', json={'folder': '.', 'name': 'exports'}).status_code == 403
        assert client.post('/api/files/folders', json={'folder': '.', 'name': 'exports'}, headers=headers).status_code == 201
        image_buffer = BytesIO()
        transparent = Image.new('RGBA', (800, 440), (200, 0, 10, 81))
        transparent.save(image_buffer, 'PNG')
        content = image_buffer.getvalue()
        for name in ('first.png', 'second.png'):
            assert client.post('/api/files/upload', headers=headers, data={
                'folder': 'exports', 'image': (BytesIO(content), name)}).status_code == 201
        assert client.post('/api/files/upload', headers=headers, data={
            'folder': 'exports', 'image': (BytesIO(content), 'first.png')}).status_code == 409
        assert client.post('/api/files/upload', headers=headers, data={
            'folder': 'exports', 'image': (BytesIO(content), 'archive.zip')}).status_code == 400
        assert client.get('/api/files/download?path=exports/first.png').data == content
        resume = '1' * 32
        upload = dict(folder='exports', name='resume.png', size=len(content), resume=resume)
        assert client.post('/api/files/uploads', json=upload, headers=headers).status_code == 201
        endpoint = '/api/files/uploads/' + resume
        chunk_headers = dict(headers, **{'X-Upload-Offset': '0'})
        chunk = client.post(endpoint, headers=chunk_headers, data=content[:12])
        assert chunk.get_json() == dict(offset=12, complete=False)
        assert not (share / 'exports' / 'resume.png').exists()
        assert client.post('/api/files/uploads', json=upload, headers=headers).get_json()['offset'] == 12
        assert client.post(endpoint, headers=chunk_headers, data=content[:12]).get_json()['offset'] == 12
        chunk_headers['X-Upload-Offset'] = '12'
        completed = client.post(endpoint, headers=chunk_headers, data=content[12:]).get_json()
        assert completed == dict(offset=len(content), complete=True)
        assert client.post('/api/files/uploads', json=upload, headers=headers).get_json() == completed
        assert (share / 'exports' / 'resume.png').read_bytes() == content

        def wait_idle():
            deadline = monotonic() + 12
            while uploads_library.progress['running'] and monotonic() < deadline:
                sleep(.05)
            assert not uploads_library.progress['running']

        uploads_library = reconfigured.extensions['library']
        wait_idle()
        with patch.object(uploads_library, '_scan_files', side_effect=AssertionError('unexpected full scan')):
            assert client.post('/api/files/upload', headers=headers, data={
                'folder': 'exports', 'image': (BytesIO(content), 'new.png')}).status_code == 201
            wait_idle()
        with closing(uploads_library.connect()) as db:
            indexed = dict(db.execute("SELECT path, added_at FROM assets WHERE path LIKE 'exports/%' AND error IS NULL"))
            assert set(indexed) == {'exports/' + name + '.png' for name in ('first','second','resume','new')}
            assert indexed['exports/new.png'] > indexed['exports/first.png']

        started = client.post('/api/files/exports', headers=headers,
                              json={'paths': ['exports/resume.png', 'missing.png'], 'format': 'png'})
        assert started.status_code == 202
        export = '/api/files/exports/' + started.get_json()['id']
        deadline = monotonic() + 5
        while (job := client.get(export).get_json())['state'] == 'running' and monotonic() < deadline:
            sleep(.05)
        assert job['state'] == 'ready' and job['done'] == 2 and job['failures'][0]['path'] == 'missing.png'
        with client.get(export + '/download') as response:
            with ZipFile(BytesIO(response.data)) as archive:
                assert 'exports/resume.png.png' in archive.namelist()
        with client.get(export + '/download', headers={'Range': 'bytes=0-3'}) as response:
            assert response.status_code == 206 and response.data.startswith(b'PK')
        (share / 'resume.png').write_bytes(b'existing')
        preview = client.post('/api/files/move', headers=headers,
                              json={'paths': ['exports/resume.png'], 'folder': '.', 'preview': True})
        assert preview.get_json()['conflicts'][0]['target'] == 'resume.png'
        assert (share / 'resume.png').read_bytes() == b'existing'
        paths = ['exports/first.png', 'exports/second.png']
        original = client.post('/api/files/export', headers=headers, json={'paths': paths})
        with ZipFile(BytesIO(original.data)) as archive:
            assert archive.read(paths[0]) == content
        converted = client.post('/api/files/export', headers=headers, json={'paths': paths, 'format': 'png', 'side': 200})
        with ZipFile(BytesIO(converted.data)) as archive, Image.open(BytesIO(archive.read(paths[1] + '.png'))) as output:
            assert output.size == (200, 110) and output.getpixel((0, 0))[3] == 81
        assert client.post('/api/files/move', headers=headers,
                           json={'paths': paths, 'folder': '.'}).get_json()['items'][1]['ok']
        assert (share / 'first.png').read_bytes() == content and not (share / paths[0]).exists()
        assert client.post('/api/search/text', json={'query': '红色包装'}).status_code == 404
        reconfigured.extensions['library'].scan(queue=True)
        deadline = monotonic() + 10
        while reconfigured.extensions['library'].progress['running'] and monotonic() < deadline:
            sleep(.05)


snapshot = seed()
fixture = dict(name='情人节', local='Valentine', themes='爱心', emoji='💝', date='2027-02-14')
selected, examples = event_groups([dict(fixture, days=d) for d in (-1, 0, 29, 30, 31, 365, 366)], snapshot['groups'])
assert [entry['days'] for entry in selected] == [31, 365] and examples['hearts']
pair, groups = event_groups([dict(fixture, days=45), dict(fixture, days=85, name='第二个情人节')], snapshot['groups'])
assert len(groups)==2 and pair[0]['collection'] != pair[1]['collection']
left, right = [{r['image'] for r in group[:3]} for group in groups.values()]
assert left and right and not left.intersection(right)
regional = [dict(fixture, days=50, name='德国统一日'), dict(fixture, days=50, name='German Unity Day',themes=''),
            dict(fixture, days=72, name='Ascension Day',themes=''), dict(fixture, days=85, name='Pentecost',themes='')]
matched, _ = event_groups(regional, snapshot['groups'])
assert [event['theme'] for event in matched] == ['patriot','sky','dove']
ranked = board(snapshot, [], ['豹纹'], [], [], int(time()))
assert ranked['hot'][0]['focused'] and '豹纹' in ranked['hot'][0]['tags']
assert any(row['shared'] for row in ranked['hot'])
stamp = int(time())
def art_pin(n, title, age=1):
    return dict(title=title, image=f'https://i.pinimg.com/{n}.jpg', time=stamp-age*86400,
                url=f'https://www.pinterest.com/pin/{n}/', source='Pinterest', tags=[])
sources = {'patternbank':[art_pin(1,'Floral garden'),art_pin(2,'Floral garden'),art_pin(3,'Dots',31)],
           'wallpaperdirect':[art_pin(4,'Flower sketch')], 'wallpaperscraft':[art_pin(5,'Ocean waves')],
           'wallhaven_nature':[dict(art_pin(6,'Scenery'), image='https://th.wallhaven.cc/orig/ab/abcdef.jpg',
                                    source='Wallhaven', url='https://wallhaven.cc/w/abcdef',favorites=12,palette=['#112233'])]}
packet = dict(groups={k:dict(items=v,updated=stamp) for k,v in sources.items()})
ideas = board(packet, [], ['花卉'], [], [], stamp)
assert len(ideas['wallpapers']) == 2 and len(ideas['motifs']) == 2
assert all(p['publishers']==2 and p['focused'] for p in ideas['motifs'])
assert not board(packet, [], [], [], [], stamp+31*86400)['wallpapers']
assert parse_packet(json.dumps(dict(packet,attempted=stamp)))['groups']==packet['groups']
assert not pins(b'<rss><channel><item><title>old</title><pubDate>Wed, 24 Apr 2024 12:00:00 GMT</pubDate></item></channel></rss>', 1797200000)
product = dict(title='Floral Phone Case', handle='floral-case', images=[dict(src='https://cdn.shopify.com/s/files/1/a.webp?v=42')])
assert products(json.dumps(dict(products=[product])), VC, 1)[0]['tags'] == ['花卉']
product['images'][0]['src'] = 'https://other.invalid/a.webp'
assert not products(json.dumps(dict(products=[product])), VC, 1)
with TemporaryDirectory() as cache_dir:
    cache = PatternCache(cache_dir)
    with patch('app.pattern_cache.fetch', side_effect=OSError()) as fetch_patterns:
        cache.refresh(dict(enabled=False, attempted=0, hours=1))
        assert not fetch_patterns.called
        cache.refresh(dict(enabled=False, attempted=-1, hours=1))
        assert fetch_patterns.called and cache.snapshot == snapshot
    invalid = dict(groups={'velvet':dict(items=[dict(snapshot['groups']['velvet']['items'][0],
                                                    url='javascript:alert(1)')],updated=1)},attempted=1)
    try:
        parse_packet(json.dumps(invalid))
        raise AssertionError('Invalid source accepted')
    except ValueError:
        pass

# Textured synthetic artwork tests the verifier against a rotated, partial crop.
rng = random.Random(183)
canvas = Image.new('RGB', (620, 480), 'white')
draw = ImageDraw.Draw(canvas)
for _ in range(190):
    x, y = rng.randrange(600), rng.randrange(460)
    color = rng.choice(('navy', 'tomato', 'darkcyan', 'dimgray', 'olive'))
    draw.rectangle((x, y, x + rng.randrange(6, 40), y + rng.randrange(5, 28)), fill=color)
    draw.line((x, y, x + 23, y - 15), fill='black', width=2)
partial = canvas.crop((145, 70, 480, 367)).rotate(11, Image.Resampling.BICUBIC,
                                              expand=True, fillcolor='white')
source, _ = describe(canvas)
reference, _ = describe(partial)
assert source and reference and Verifier(reference).score(source) >= 88

with TemporaryDirectory() as temp:
    root = Path(temp)
    share = root / 'share'
    share.mkdir()
    canvas.save(share / 'true-artwork.png')
    Image.new('RGB', canvas.size, 'tomato').save(share / 'same-color-distractor.png')
    thumbnail_dir = root / 'thumbnails'
    thumbnail_dir.mkdir()
    other_cache = thumbnail_dir / ('a'*64 + '.png')
    canvas.save(other_cache)
    art_app = create_app(dict(LIBRARY_ROOT=share, DATA_DIR=root / 'data',
                              THUMBNAIL_DIR=thumbnail_dir, START_SCANNER=False))
    art_library = art_app.extensions['library']
    with closing(art_library.connect()) as blocker, closing(art_library.connect()) as writer:
        writer.execute('PRAGMA busy_timeout=1')
        blocker.execute('BEGIN IMMEDIATE')
        with patch('app.library.sleep', side_effect=lambda _: blocker.rollback()) as pause:
            art_library._commit_scan_batch(writer, [], [], [], [])
        assert pause.call_count == 1 and not writer.in_transaction
        writer.execute('CREATE TEMP TABLE scan_work AS SELECT 0 AS entry')
        writer.executemany('INSERT INTO scan_work VALUES (?)', ((n,) for n in range(1, 601)))
        assert list(art_library._scan_work(writer)) == [(n,) for n in range(601)]
        # A single large scan statement yields to the search worker, resumes
        # without losing rows and does not leave a callback on the connection.
        bulk = 'SELECT count(*) FROM scan_work a CROSS JOIN scan_work b'
        with patch('app.library.sleep', side_effect=lambda _: art_library.search_active.clear()) as pause:
            art_library.search_active.set()
            with art_library._yield_during_reads(writer):
                assert writer.execute(bulk).fetchone()[0] == 601**2
            assert pause.call_count == 1
            art_library.search_active.set()
            assert writer.execute(bulk).fetchone()[0] == 601**2
            assert pause.call_count == 1
            art_library.search_active.clear()
    art_library._run_scan(False)
    assert other_cache.is_file()
    index = art_library._current_search_index(need_regions=True)[0]
    asset = next(asset for block in index.blocks.values() for asset in block.assets
                 if asset[0] == 'same-color-distractor.png')
    scene = Image.new('RGB', (615, 506), '#3a231e')
    scene.paste(partial, (58, 35))
    preliminary = []
    art_library._warm_matcher()
    regional = art_library.region_index
    _, sketch = describe(scene)
    locations = regional.candidates(sketch, 12)
    distractors = {str(i): -i for i in range(1, 9)}
    with patch.object(regional, 'candidates', return_value={**locations, **distractors}):
        result = art_library.search(scene, analysis=scene, interactive=True, on_candidates=preliminary.append)
    assert preliminary[-1]['items'] == result['items']
    assert result['items'][0]['name'] == 'true-artwork.png' and result['items'][0]['evidence'] == 'region'
    assert len(locations) == 1 and regional.candidates(sketch, 12, allowed=set()) == {}
    assert locations == regional.candidates(sketch, 12)
    del regional
    with closing(art_library.connect()) as db:
        actual = art_library._load_region_features(db, set(locations), locations)
        assert actual and actual[0][0] in locations
        stale = {key: -1 for key in locations}
        recovered = art_library._load_region_features(db, set(locations), stale)
        assert list(map(tuple, recovered)) == actual
    assert art_library.gallery(1, 1, formats=('PNG', 'JPG'))['total'] == 2
    assert art_library.gallery(2, 1, formats=('PNG',), order='oldest')['items']
    with closing(art_library.connect()) as db, db:
        assert art_library._format_counts(db) == {'PNG': 2}
        db.execute('DELETE FROM gallery_format_counts')
    assert art_library.gallery(1, formats=('PNG',))['total'] == 2
    art_library._seed_format_counts(index)
    with closing(art_library.connect()) as db:
        assert art_library._format_counts(db) == {'PNG': 2}
        db.execute("UPDATE assets SET error='bad' WHERE path='true-artwork.png'")
        assert art_library._format_counts(db)['PNG'] == 1
        db.execute("UPDATE assets SET error=NULL, format='JPEG' WHERE path='true-artwork.png'")
        assert art_library._format_counts(db) == {'PNG': 1, 'JPEG': 1}
        db.execute("INSERT OR REPLACE INTO assets SELECT * FROM assets WHERE format='JPEG'")
        assert art_library._format_counts(db) == {'PNG': 1, 'JPEG': 1}
        db.execute("DELETE FROM assets WHERE format='JPEG'")
        assert art_library._format_counts(db) == {'PNG': 1, 'JPEG': 0}
        db.rollback()
    with patch.object(index, 'search', return_value=[(asset, 70.8)]):
        result = art_library.search(scene, analysis=scene, interactive=True)
        assert [item['name'] for item in result['items']] == ['true-artwork.png'], result
        assert result['items'][0]['evidence'] == 'region'
        similar = art_library.search(scene, analysis=scene, interactive=True, similar=True, limit=2)
        assert similar['items'][0]['name']=='true-artwork.png' and similar['items'][0]['evidence']=='region'
        assert similar['items'][1]['name']=='same-color-distractor.png'
        missing = Image.new('RGB', (420, 300), 'gold')
        assert art_library.search(missing, analysis=missing, interactive=True)['items'] == []
    with closing(art_library.connect()) as db, db:
        db.execute('DELETE FROM region_sketches')
    art_library._backfill_region_sketches()
    art_library._backfill_region_sketches()
    with closing(art_library.connect()) as db:
        assert db.execute('SELECT count(*) FROM region_sketches').fetchone()[0] == 1
        from app.geometry import RegionIndex
        folder = art_library.db_path.parent / 'test-geometry'
        before = RegionIndex.cached(db,folder,'test')
        assert before.candidates(sketch,12)==locations
        number = next(iter(locations.values()))
        k = number // RegionIndex.block_size
        db.execute('INSERT INTO region_sketches VALUES (?,?,?)',
                   ((k+2)*RegionIndex.block_size,'a'*64,sketch))
        after = RegionIndex.cached(db,folder,'test',before)
        assert after.blocks[k][1] is before.blocks[k][1]
        assert len(after.rows)==2 and len(after.candidates(sketch,12))==2
        db.rollback()
        del before, after
    assert art_library.region_backfill_done
    art_library.region_index = None


# Legacy scan dates must not count a delayed historical import as today's upload.
with TemporaryDirectory() as scratch:
    base = Path(scratch)
    share = base / 'share'
    share.mkdir()
    Image.new('RGB',(50,80),'orange').save(share/'arrival.png')
    app = create_app(dict(LIBRARY_ROOT=share,LIBRARY_SUBDIR='.',DATA_DIR=base/'data',
                          START_SCANNER=False,SCAN_INTERVAL_SECONDS=0))
    lib = app.extensions['library']
    recent = int(time() - 2 * 86400) * 10**9
    with patch('app.library._arrival',return_value=recent):
        lib._run_scan(False)
        assert lib.gallery(1)['items'][0]['added_ms']==recent//10**6
        with closing(lib.connect()) as db,db:
            db.execute("DELETE FROM settings WHERE name='nas_arrivals_v1'")
            db.execute('UPDATE assets SET added_at=?',(int(time()) * 10**9,))
        lib._run_scan(False)
        assert lib.gallery(1)['items'][0]['added_ms']==recent//10**6
    c=app.test_client()
    auth=c.post('/api/account/login',json=dict(username='admin',password='adminadmin')).json
    assert c.get('/api/gallery/arrivals').json['slides'][0]['items'][0]['added_ms']==recent//10**6
    for folder in ('款式','镜头素材/A','镜头素材/B'):
        path=share/'详情'/folder
        path.mkdir(parents=True)
        (path/'a.psd').write_bytes(b'original')
        (path/'b.png').write_bytes(b'preview')
    assert c.post('/api/admin/detail/scan',json=dict(source='library',folder='详情'),
                  headers={'X-NAS-CSRF':auth['csrf']}).status_code==202
    for _ in range(100):
        response=c.get('/api/detail').json
        if response['total']==2:
            break
        sleep(.03)
    params=dict(scope=response['scope'],template='款式',kind='psd')
    for query,expected in [(params,['a.psd']),
                           (dict(params,template='镜头素材',kind='lens',group='A'),['A/a.psd','A/b.png'])]:
        with c.get('/api/detail/archive',query_string=query) as result:
            with ZipFile(BytesIO(result.data)) as bundle:
                assert bundle.namelist()==expected and bundle.testzip() is None
    for invalid in [dict(params,scope='stale'),dict(params,template='..'),dict(params,group='../')]:
        assert c.get('/api/detail/archive',query_string=invalid).status_code==404
