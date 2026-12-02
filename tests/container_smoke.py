"""Exercise the API and Linux filesystem path inside the production image."""

from io import BytesIO
from os import name as os_name
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from PIL import Image, ImageDraw, ImageOps

from app import create_app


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
                                   LIBRARY_SUBDIR='.', START_SCANNER=False))
    with reconfigured.test_client() as client:
        assert client.get('/api/status').get_json()['folder'] == '.'
        assert client.get(item['thumbnail']).status_code == 404
