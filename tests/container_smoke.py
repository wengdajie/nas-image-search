"""Exercise the API and Linux filesystem path inside the production image."""

from io import BytesIO
from pathlib import Path
from os import name as os_name
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from PIL import Image, ImageDraw

from app import create_app


with TemporaryDirectory() as temp:
    base = Path(temp)
    share = base / 'share'
    folder = share / 'test'
    folder.mkdir(parents=True)
    image = Image.new('RGB', (200, 100), 'white')
    ImageDraw.Draw(image).rectangle((25, 10, 140, 85), fill='navy')
    image.save(folder / 'sample.tif')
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
        assert status['status'] == 'complete' and status['indexed'] == 1, status
        item, = client.get('/api/gallery').get_json()['items']
        assert item['name'] == 'sample.tif'
        with Image.open(BytesIO(client.get(item['thumbnail']).data)) as thumb:
            assert thumb.size == (100, 50)
        reference = BytesIO()
        image.save(reference, 'PNG')
        reference.seek(0)
        response = client.post('/api/search', data={'image': (reference, 'reference.png')})
        match, = response.get_json()['items']
        assert match['name'] == item['name'] and match['score'] == 100
        assert client.post('/api/scan', json={'folder': '..'}).status_code == 400
