"""Exercise the API and Linux filesystem path inside the production image."""

import random
from io import BytesIO
from contextlib import closing
import json

import numpy as np
from os import name as os_name
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from zipfile import ZipFile
from unittest.mock import patch

import onnxruntime
from PIL import Image, ImageDraw, ImageOps

from app import create_app
from app.geometry import Verifier, describe


assert 'CPUExecutionProvider' in onnxruntime.get_available_providers()

with TemporaryDirectory() as temp:
    base = Path(temp)
    share = base / 'share'
    folder = share / 'test'
    folder.mkdir(parents=True)
    image = Image.new('RGB', (200, 100), 'white')
    ImageDraw.Draw(image).rectangle((25, 10, 140, 85), fill='navy')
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

    app = create_app(dict(LIBRARY_ROOT=share, DATA_DIR=base / 'data',
                          LIBRARY_SUBDIR='test', SCAN_INTERVAL_SECONDS=0,
                          THUMBNAIL_DIR=base / 'thumbnails', ADMIN_PASSWORD='smoke-only-password', REGISTRATION_CODE='smoke-invite-code'))
    with app.test_client() as client:
        assert client.get('/healthz').get_json() == {'ok': True}
        assert client.get('/api/status').status_code == 401
        auth = dict(username='admin', password='smoke-only-password')
        member = app.test_client()
        assert member.post('/api/account/register', json=dict(auth, invite='bad')).status_code == 403
        registered = member.post('/api/account/register', json=dict(username='colleague', password='private-password', invite='smoke-invite-code'))
        assert registered.status_code == 201 and registered.json['role'] == 'member'
        mh = {'X-NAS-CSRF': registered.json['csrf']}
        assert member.get('/api/admin/market').status_code == 403
        assert member.post('/api/catalog/sizes', json={}, headers=mh).status_code == 403
        assert member.post('/api/scan', json={}, headers=mh).status_code == 403
        csrf = client.post('/api/account/login', json=auth).json['csrf']
        deadline = monotonic() + 10
        status = client.get('/api/status').get_json()
        while status['running'] and monotonic() < deadline:
            sleep(0.05)
            status = client.get('/api/status').get_json()
        assert status['status'] == 'complete' and status['indexed'] == 2, status
        items = client.get('/api/gallery').get_json()['items']
        assert {item['name'] for item in items} == {'sample.tif', 'distractor.png'}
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

        cropped = image_search(crop=json.dumps([.12, .1, .7, .85]), format='tif')
        assert cropped.status_code == 200
        assert [item['name'] for item in cropped.get_json()['items']] == ['sample.tif']
        assert image_search(folder='missing').get_json()['items'] == []
        assert image_search(folder='..').status_code == 400
        assert image_search(crop='[0,0,0.01,1]').status_code == 400

        semantic = app.extensions['semantic']
        semantic.enabled = True

        class MockClip:
            def text(self, query):
                return np.ones(512, dtype=np.float32) / np.sqrt(512)

            def image(self, query):
                return self.text(None)

        semantic.model = MockClip()
        vector = semantic.model.text(None).astype('<f2').tobytes()
        with closing(app.extensions['library'].connect()) as db, db:
            db.execute('INSERT INTO embeddings SELECT id, ? FROM assets WHERE error IS NULL', (vector,))
        semantic._publish()
        match = client.post('/api/search/text', json={'query': 'sample 蓝色'}).get_json()
        assert match['items'][0]['name'] == 'sample.tif'
        similar = image_search(mode='similar', format='png').get_json()
        assert similar['mode'] == 'similar' and len(similar['items']) == 1
        assert similar['items'][0]['name'] == 'distractor.png'
        assert client.post('/api/scan', json={'folder': '.'}, headers={'X-NAS-CSRF': csrf}).status_code == 400
        assert client.get('/api/status').get_json()['folder'] == 'test'

        def denied(root, *, onerror):
            onerror(PermissionError(13, 'permission denied', str(root)))
            return iter(())

        with patch('app.library.os.walk', denied):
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
        assert image_search(category=category_id, format='tif').get_json()['items'][0]['name'] == 'sample.tif'

        templates = client.post('/api/catalog/templates', headers=catalog_headers, data={
            'templates': [(BytesIO(data), 'red.png'), (BytesIO(data), 'blue.png')],
            'x': '10', 'y': '12', 'width': '80', 'height': '76',
            'radius': '5', 'fit': 'cover', 'layer': 'back'
        })
        assert templates.status_code == 201 and templates.get_json()['count'] == 2
        settings = client.get('/api/catalog').get_json()
        assert [template['name'] for template in settings['templates']] == ['red', 'blue']
        for template in settings['templates']:
            preview = client.get(f"/api/catalog/templates/{template['id']}/image")
            assert preview.status_code == 200 and preview.mimetype == 'image/png'
        asset = client.get('/api/catalog/art/' + item['thumbnail'].rsplit('/', 1)[1])
        assert asset.status_code == 200 and asset.mimetype == 'image/png'

        Image.new('RGB', (92, 60), 'gold').save(folder / 'late.png')
        with closing(app.extensions['library'].connect()) as db, db:
            db.execute("UPDATE assets SET added_at=NULL, width=NULL, height=NULL WHERE path='sample.tif'")
        app.extensions['library']._run_scan(False)
        assert client.get('/api/gallery').get_json()['items'][0]['name'] == 'late.png'
        filtered = client.get(f'/api/gallery?order=oldest&category={category_id}').get_json()
        assert filtered['total'] == 2
        with closing(app.extensions['library'].connect()) as db:
            assert db.execute('SELECT COUNT(*) FROM embeddings').fetchone()[0] == 2

    reconfigured = create_app(dict(LIBRARY_ROOT=share, DATA_DIR=base / 'data',
                                   LIBRARY_SUBDIR='.', START_SCANNER=False,
                                   ADMIN_PASSWORD='smoke-only-password', REGISTRATION_CODE='smoke-invite-code', FILE_WRITES=True))
    with reconfigured.test_client() as client:
        assert client.get('/api/files').status_code == 401
        assert client.post('/api/account/login', json=dict(auth,password='bad')).status_code == 401
        credentials = client.post('/api/account/login', json=auth).json
        assert client.get('/api/status').get_json()['folder'] == '.'
        assert client.get(item['thumbnail']).status_code == 404
        credentials.update(client.get('/api/files/session').json)
        assert client.get('/api/market').json['region'] == 'US'
        with patch('app.markets.fetch_feed', return_value=[{'name':'checked'}]) as fetch:
            config = dict(hours=24, regions=['US','FR'], pinterest='test-token', kalodata='test-key')
            result = client.post('/api/admin/market', json=config, headers={'X-NAS-CSRF':credentials['csrf']})
            assert result.status_code == 200 and 'test-token' not in result.get_data(as_text=True)
            reconfigured.extensions['market_tick']()
            reconfigured.extensions['market_tick']()
            assert fetch.call_count == 4
            assert client.get('/api/market?region=FR').json['feeds']['kalodata']['items'][0]['name'] == 'checked'
            client.post('/api/admin/market/refresh', headers={'X-NAS-CSRF':credentials['csrf']})
            fetch.side_effect = OSError()
            reconfigured.extensions['market_tick']()
            feed = client.get('/api/market?region=FR').json['feeds']['kalodata']
            assert feed['error'] and feed['items'][0]['name'] == 'checked'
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
        assert client.post('/api/search/text', json={'query': '红色包装'}).status_code == 503
        reconfigured.extensions['library'].scan(queue=True)
        deadline = monotonic() + 10
        while reconfigured.extensions['library'].progress['running'] and monotonic() < deadline:
            sleep(.05)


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
