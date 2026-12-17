"""Exercise optional visual hints through the gallery's authenticated search route."""
from concurrent.futures import Future
from io import BytesIO
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image, ImageDraw
from app import create_app
from app.visual import VisualClient, VisualHits


with TemporaryDirectory() as tmp:
    base = Path(tmp)
    share = base/'share'
    share.mkdir()
    image = Image.new('RGB',(120,220),'white')
    ImageDraw.Draw(image).ellipse((14,28,96,135),'navy')
    image.save(share/'original.png')
    Image.new('RGB',image.size,'coral').save(share/'variant.png')
    password = secrets.token_hex()
    app = create_app(dict(LIBRARY_ROOT=share,DATA_DIR=base/'data',START_SCANNER=False,
                          ADMIN_PASSWORD=password,SCAN_INTERVAL_SECONDS=0,
                          VISUAL_ENDPOINT='http://127.0.0.1:8671',VISUAL_TOKEN=secrets.token_hex(32)))
    library = app.extensions['library']
    library._run_scan(False)
    client = app.test_client()
    assert client.post('/api/account/login',json=dict(username='admin',password=password)).status_code==200
    data = (share/'original.png').read_bytes()
    def search(mode='similar', **kwargs):
        response = client.post('/api/search',data=dict(image=(BytesIO(data),'ref.png'),mode=mode,**kwargs))
        assert response.status_code==200, response.status_code
        return response.json

    with patch.object(VisualClient,'submit') as submit:
        local = search(mode='original')
        assert local['items'][0]['name']=='original.png'
        assert search(format='png')['items']
        submit.assert_not_called()
        keys = {row['name']:row['thumbnail'].split('/')[-1] for row in client.get('/api/gallery').json['items']}
        extra = keys['variant.png']
        fake = 'e'*64
        task = Future()
        task.set_result({fake:.99,extra:.83})
        submit.return_value = task
        with patch.object(library.search_index,'search',return_value=[(('original.png',keys['original.png'],'PNG'),99)]):
            result = search()
            assert result['visual']
            assert [item['name'] for item in result['items']]==['original.png','variant.png']
            assert result['items'][1]['evidence']=='visual'
            print_hits = VisualHits()
            print_hits.update({extra:.83,fake:.99})
            print_hits.print_ranks = {fake:1,extra:2}
            ready = Future()
            ready.set_result(print_hits)
            same_scene = [dict(thumbnail=f'/api/thumb/{i}',score=98,evidence='whole') for i in range(10)]
            merged = {'items':same_scene}
            VisualClient.merge(ready,merged,library)
            assert merged['items'][0]==same_scene[0]
            assert merged['items'][1]['name']=='variant.png'
            assert merged['items'][2:]==same_scene[1:]
            with patch.dict(library.recent_search,{'variant.png':{}}):
                assert not library.visual_assets([extra])
            with patch.object(library,'last_invalidation',library.cached_revision+1):
                assert not library.visual_assets([extra])
            submit.return_value = Future()
            assert 'visual' not in search()
            submit.return_value = None
            assert 'visual' not in search()
print('Gallery route, scope checks, verified evidence and slow-worker fallback passed')
