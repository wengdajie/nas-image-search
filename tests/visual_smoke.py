"""CPU container test. Only generated fixtures are used."""
from hashlib import sha256
import gc
import os
from pathlib import Path
import secrets
import tempfile
from types import SimpleNamespace

from PIL import Image, ImageDraw
from visual_engine.encoder import Encoder
from visual_engine.index import Catalog, encode_folder
from visual_engine.service import create_app


def run(root):
    source, index = root/'previews', root/'index'
    source.mkdir()
    encoder = Encoder(os.getenv('VISUAL_MODELS', '/models'), os.getenv('VISUAL_PRECISION','fp32'))
    token = secrets.token_hex(32)
    keys = [sha256(bytes([i])).hexdigest() for i in range(3)]
    for i, key in enumerate(keys):
        image = Image.new('RGB',(100,160),'white')
        draw = ImageDraw.Draw(image)
        if i == 0:
            draw.rectangle((25,35,75,125),'blue')
        else:
            draw.ellipse((10,40,90,120),'red')
        image.save(source/(key+'.png'))
    meta = encode_folder(source,index,encoder)
    assert meta['count']==3 and meta['distinct']==2
    current = index/'CURRENT'
    generation = current.read_bytes()
    assert encode_folder(source,index,encoder)==meta and current.read_bytes()==generation
    catalog = Catalog(index,encoder)
    client = create_app(encoder,catalog,token).test_client()
    assert client.get('/healthz').json['ready']
    assert client.post('/v1/search').status_code==401
    headers = {'Authorization':'Bearer '+token}
    assert client.post('/v1/search',data=b'invalid',headers=headers).status_code==400
    for i, key in enumerate(keys):
        response = client.post('/v1/search?limit=1',headers=headers,data=(source/(key+'.png')).read_bytes())
        assert response.status_code==200 and len(response.json['items'])==1
        row = response.json['items'][0]
        assert row['similarity']>.99 and row['copies']==(1 if i==0 else 2)
        assert row['id']==(keys[0] if i==0 else min(keys[1:]))
    (source/(keys[0]+'.png')).unlink()
    encode_folder(source,index,encoder)
    assert Catalog(index,encoder).meta['count']==2 and catalog.meta['count']==3
    try:
        Catalog(index,SimpleNamespace(key='wrong model'))
    except ValueError:
        pass
    else:
        raise AssertionError('A different encoder must not use this index')
    # A versioned ID is immutable. A new, damaged preview must not replace CURRENT.
    (source/('c'*64+'.png')).write_bytes(b'bad')
    generation = current.read_bytes()
    try:
        encode_folder(source,index,encoder)
    except OSError:
        pass
    else:
        raise AssertionError('Damaged preview accepted')
    assert generation==current.read_bytes()
    del client, catalog


with tempfile.TemporaryDirectory() as tmp:
    run(Path(tmp))
    gc.collect()
print('Visual model, checkpoint, deduplication, authentication and snapshot checks passed')
