"""CPU container test. Only generated fixtures are used."""
from hashlib import sha256
import gc
import hmac
from unittest import mock
import os
from pathlib import Path
import secrets
import sqlite3
from contextlib import closing
import tempfile
from types import SimpleNamespace

from PIL import Image, ImageDraw
from visual_engine.encoder import Encoder
from visual_engine.index import Catalog, build_snapshot, encode_folder
from visual_engine.manifest import export
from visual_engine.service import create_app, warm_snapshot
from visual_engine.product import locate
from visual_engine.layouts import Layouts, register
from visual_engine.materialize import scatter
from visual_engine.encoder import query_views
from visual_engine.prints import align_many, describe, tile
from io import BytesIO
import numpy as np


def run(root):
    # Shuffled payloads, stale rows and IDs ending in zeros across batch boundaries.
    ids = [i.to_bytes(32,'little') for i in range(1040)]
    target = np.zeros((1039,2),dtype='<i4')
    rows = [(ids[i],np.array([i,i+1],dtype='<i4').tobytes()) for i in range(1040) if i!=17]
    keys = np.frombuffer(b''.join(ids[:1039]),dtype='V32')
    missing = scatter(reversed(rows),keys,target)
    assert missing.tolist()==[17]
    assert target[1038].tolist()==[1038,1039] and target[0].tolist()==[0,1]
    assert scatter([(ids[17].hex(),rows[1][1])],keys,target,hex_keys=True).size==1038
    assert target[17].tolist()==[1,2]
    try:
        scatter([(ids[0],b'bad')],keys,target)
        assert False, 'malformed vector accepted'
    except ValueError:
        pass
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
    database = root/'gallery.sqlite3'
    with closing(sqlite3.connect(database)) as db, db:
        db.execute('CREATE TABLE asset_catalog(id TEXT, error TEXT)')
        db.executemany('INSERT INTO asset_catalog VALUES (?,NULL)',[(k,) for k in keys])
        db.execute('INSERT INTO asset_catalog VALUES (?,?)',('b'*64,'unreadable'))
    manifest = root/'selected.txt'
    with manifest.open('w',encoding='utf8') as output:
        export(database,output)
    # Staging a partial transfer may populate the cache but must never publish it.
    staged = encode_folder(source,index,encoder,batch=2,workers=2,manifest=manifest,
                           product=True,cache_only=True)
    assert not staged['published'] and staged['encoded']==2 and not (index/'CURRENT').exists()
    assert encode_folder(source,index,encoder,cache_only=True)['encoded']==0
    meta = encode_folder(source,index,encoder,manifest=manifest)
    assert meta['count']==3 and meta['distinct']==2
    current = index/'CURRENT'
    generation = current.read_bytes()
    manifest.write_text(keys[0]+'\n',encoding='utf8')
    try:
        encode_folder(source,index,encoder,manifest=manifest)
    except ValueError:
        pass
    else:
        raise AssertionError('Partial manifest accepted')
    assert current.read_bytes()==generation
    assert encode_folder(source,index,encoder)==meta and current.read_bytes()==generation
    encode_folder(source,index,encoder,detail=True)
    try:
        Catalog(index,encoder,product=True)
    except ValueError:
        pass
    else:
        raise AssertionError('Missing texture bank accepted')
    meta = encode_folder(source,index,encoder,product=True)
    assert meta['product']==1
    generation = current.read_bytes()
    assert encode_folder(source,index,encoder,product=True)==meta
    assert current.read_bytes()==generation
    catalog = Catalog(index,encoder,detail=True,product=True)
    photo = Image.new('RGB',(128,128),'#82665a')
    drawing = ImageDraw.Draw(photo)
    drawing.rounded_rectangle((42,12,90,114),radius=6,fill='navy',outline='white',width=2)
    drawing.ellipse((48,19,65,36),fill='#cecece')
    tilted = photo.rotate(18,fillcolor='#82665a')
    # A calibrated studio wall is reusable across products and image resolutions.
    assert catalog.layouts.match(photo) is None
    studio = photo.copy()
    ImageDraw.Draw(studio).rectangle((0,0,22,127),fill='white')
    studio.save(root/'example.png')
    corners = (42,12,42,114,90,114,90,12)
    register(index,'desk',root/'example.png',corners)
    layouts = Layouts(index)
    assert layouts.match(photo) is None
    assert layouts.match(studio.resize((128,190))) is None
    changed = studio.copy()
    ImageDraw.Draw(changed).rectangle((44,40,88,96),fill='red')
    rectified = layouts.match(changed.resize((256,256)))
    assert rectified.size==(48,96) and rectified.getpixel((24,48))==(255,0,0)
    changed.save(root/'changed.png')
    marks = []
    assert len(query_views(root/'changed.png',tiles=marks,layouts=layouts))==3
    assert np.array_equal(marks[0],tile(layouts.match(changed)))
    try:
        register(index,'desk',root/'example.png',[0]*8)
        assert False, 'degenerate quadrilateral accepted'
    except ValueError:
        assert Layouts(index).match(studio) is not None
    assert abs(locate(tilted)[0][1]+18)<=3
    assert not locate(Image.new('RGB',(120,120),'white'))
    buf = BytesIO()
    tilted.save(buf,format='PNG')
    tiles = []
    views = query_views(buf,tiles=tiles)
    assert len(tiles)==1 and len(views)==3
    reference = tile(photo)
    assert align_many([reference],np.stack([reference]))[0]>.99
    rng = np.random.default_rng(87)
    candidates = rng.integers(0,256,(400,24,12,3),dtype=np.uint8)
    for i, occluded in ((5,slice(0,13)),(396,slice(17,None))):
        probe = candidates[i].copy()
        probe[occluded] = 80
        assert align_many([probe],candidates).argmax()==i
    together = align_many([candidates[0],candidates[-1]],candidates)
    assert together[0]>.99 and together[-1]>.99
    assert np.isfinite(align_many([np.zeros_like(reference)],candidates)).all()
    assert np.isfinite(describe(np.zeros((2,24,12,3),'uint8'))).all()
    assert catalog.search(encoder.encode(views),tiles=tiles)
    assert warm_snapshot(catalog,0)==0
    assert 0<warm_snapshot(catalog,8192)<=8192
    with mock.patch.dict(os.environ, VISUAL_NAS_IP='192.168.1.2'):
        client = create_app(encoder,catalog,token).test_client()
    assert client.get('/healthz',environ_base={'REMOTE_ADDR':'192.168.1.3'}).status_code==403
    assert 'proof' not in client.get('/healthz').json
    nonce = secrets.token_hex(24)
    health = client.get('/healthz',headers={'X-Visual-Challenge':nonce}).json
    message = f"visual-v1/{nonce}/{catalog.meta['count']}".encode()
    assert health['ready'] and health['proof']==hmac.digest(token.encode(),message,'sha256').hex()
    assert client.post('/v1/search').status_code==401
    headers = {'Authorization':'Bearer '+token}
    assert client.post('/v1/search',data=b'invalid',headers=headers).status_code==400
    solid = BytesIO()
    Image.new('RGB',(80,40),'navy').save(solid,format='PNG')
    assert client.post('/v1/search',data=solid.getvalue(),headers=headers).json['items']==[]
    response = client.post('/v1/search',data=buf.getvalue(),headers=headers)
    assert response.status_code==200 and len(response.json['items'])==2
    for i, key in enumerate(keys):
        response = client.post('/v1/search?limit=1',headers=headers,data=(source/(key+'.png')).read_bytes())
        assert response.status_code==200 and len(response.json['items'])==1
        row = response.json['items'][0]
        assert row['similarity']>.99 and row['copies']==(1 if i==0 else 2)
        assert row['id']==(keys[0] if i==0 else min(keys[1:]))
    (source/(keys[0]+'.png')).unlink()
    encode_folder(source,index,encoder)
    try:
        Catalog(index,encoder,detail=True)
    except ValueError:
        pass
    else:
        raise AssertionError('Mismatched detail snapshot accepted')
    assert Catalog(index,encoder).meta['count']==2 and catalog.meta['count']==3
    try:
        Catalog(index,SimpleNamespace(key='wrong model'))
    except ValueError:
        pass
    else:
        raise AssertionError('A different encoder must not use this index')
    # Publish a pair. Simulate a loss of the input after finishing the full bank.
    from unittest.mock import patch
    pair = build_snapshot(source,index,encoder,detail=True)
    pair_pointer = current.read_bytes()
    assert pair_pointer.decode().splitlines()==[meta['generation'] for meta in pair]
    standalone = index/'detail-v1'/'CURRENT'
    detail_pointer = standalone.read_bytes()
    standalone.write_text('f'*32)
    assert Catalog(index,encoder,detail=True).meta['count']==2
    standalone.write_bytes(detail_pointer)
    def interrupt(*args, **kwargs):
        if kwargs.get('detail'):
            raise OSError('incomplete second bank')
        return encode_folder(*args,**kwargs)
    added = source/('e'*64+'.png')
    added.write_bytes((source/(keys[1]+'.png')).read_bytes())
    with patch('visual_engine.index.encode_folder',side_effect=interrupt):
        try:
            build_snapshot(source,index,encoder,detail=True)
            assert False, 'partial pair unexpectedly published'
        except OSError:
            pass
    assert current.read_bytes()==pair_pointer and standalone.read_bytes()==detail_pointer
    assert Catalog(index,encoder,detail=True).meta['count']==2
    added.unlink()
    # A versioned ID is immutable. A new, damaged preview must not replace CURRENT.
    (source/('c'*64+'.png')).write_bytes(b'bad')
    generation = current.read_bytes()
    try:
        encode_folder(source,index,encoder)
    except ValueError:
        assert (index/'failed-previews.txt').read_text().splitlines()==['c'*64]
    else:
        raise AssertionError('Damaged preview accepted')
    assert generation==current.read_bytes()
    # Force two complete lookup chunks and a short tail with a shared digest.
    damaged = source/('c'*64+'.png')
    damaged.unlink()
    duplicate = (source/(keys[1]+'.png')).read_bytes()
    for n in range(770):
        path = source/(sha256(f'duplicate-{n}'.encode()).hexdigest()+'.png')
        path.write_bytes(duplicate)
    checkpoint = encode_folder(source,index,encoder,64,workers=4,cache_only=True)
    assert not (index/'failed-previews.txt').exists()
    assert checkpoint == dict(count=772,encoded=0,published=False)
    assert generation == current.read_bytes()
    meta = encode_folder(source,index,encoder,64,workers=4)
    assert meta['distinct']==1 and meta['count']==772
    merged = Catalog(index,encoder)
    assert merged.offsets.tolist()==[0,772]
    assert merged.search(np.asarray(merged.vectors[:1],dtype='f'))[0]['copies']==772
    del client, catalog, merged


with tempfile.TemporaryDirectory() as tmp:
    run(Path(tmp))
    gc.collect()
print('Visual model, checkpoint, deduplication, authentication and snapshot checks passed')
