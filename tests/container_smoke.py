"""Exercise the API and Linux filesystem path inside the production image."""

import random
from io import BytesIO
from os import name as os_name
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from zipfile import ZipFile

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
    image.save(share / 'outside.png')
    try:
        (folder / 'linked.png').symlink_to(share / 'outside.png')
    except OSError as error:
        if os_name != 'nt' or getattr(error, 'winerror', None) != 1314:
            raise

    app = create_app(dict(LIBRARY_ROOT=share, DATA_DIR=base / 'data',
                          LIBRARY_SUBDIR='test', SCAN_INTERVAL_SECONDS=0))
    with app.test_client() as client:
        assert client.get('/healthz').get_json() == {'ok': True}
        deadline = monotonic() + 10
        status = client.get('/api/status').get_json()
        while status['running'] and monotonic() < deadline:
            sleep(0.05)
            status = client.get('/api/status').get_json()
        assert status['status'] == 'complete' and status['indexed'] == 2, status
        items = client.get('/api/gallery').get_json()['items']
        assert {item['name'] for item in items} == {'sample.tif', 'distractor.png'}
        item = next(item for item in items if item['name'] == 'sample.tif')
        with Image.open(BytesIO(client.get(item['thumbnail']).data)) as thumb:
            assert thumb.size == (100, 50)
        for variant in (image, ImageOps.mirror(image), ImageOps.expand(image, 19, 'white')):
            reference = BytesIO()
            variant.save(reference, 'PNG')
            reference.seek(0)
            response = client.post('/api/search', data={'image': (reference, 'reference.png')})
            assert response.get_json()['items'][0]['name'] == item['name']
        assert client.post('/api/scan', json={'folder': '.'}).status_code == 400
        assert client.get('/api/status').get_json()['folder'] == 'test'

    reconfigured = create_app(dict(LIBRARY_ROOT=share, DATA_DIR=base / 'data',
                                   LIBRARY_SUBDIR='.', START_SCANNER=False,
                                   FILE_PASSWORD='smoke-only-password', FILE_WRITES=True))
    with reconfigured.test_client() as client:
        assert client.get('/api/status').get_json()['folder'] == '.'
        assert client.get(item['thumbnail']).status_code == 404
        assert client.get('/api/files').status_code == 401
        assert client.post('/api/files/session', json={'password': 'bad'}).status_code == 401
        credentials = client.post('/api/files/session', json={'password': 'smoke-only-password'}).get_json()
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
