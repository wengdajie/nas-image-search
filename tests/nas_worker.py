"""Small, isolated end-to-end exercise for the NAS jobs. Run in the NAS worker image."""
from pathlib import Path
from io import BytesIO
import hashlib
import json
import os
import sqlite3
import tempfile
import sys

sys.path.insert(0, str(Path.cwd()))
if (Path.cwd()/'nas_index.py').exists():
    import nas_index as job
    import nas_publish as pub
else:
    from visual_engine import nas_index as job, nas_publish as pub
    os.environ['PYTHONPATH'] = str(Path(pub.__file__).resolve().parents[1])
import numpy as np
from PIL import Image


def exercise():
    job.wait_ready = lambda: None
    job.SOURCE = 'file:gallery.db?mode=ro'
    keys = [hashlib.sha256(bytes([n])).hexdigest() for n in range(6)]
    digest = hashlib.sha256()
    with Path('selected.txt').open('w') as f:
        for key in keys:
            f.write(key+'\n')
            digest.update(bytes.fromhex(key))
        f.write(f'END {len(keys)} {digest.hexdigest()}\n')
    with sqlite3.connect('gallery.db') as db:
        db.execute('create table thumbnails(id text primary key, image blob)')
        for i,key in enumerate(reversed(keys)):
            b = BytesIO()
            Image.new('RGB',(100,150),(10,20,i%3)).save(b,format='PNG')
            db.execute('insert into thumbnails values(?,?)',(key,b.getvalue()))
    for name in job.BANKS:
        with sqlite3.connect(name) as db:
            db.executescript("""
            create table images(version text,id text,digest blob, primary key(version,id));
            create table vectors(version text,digest blob,data blob, primary key(version,digest));
            create table print_tiles_v1(id text primary key,tile blob);
            """)
            db.execute('insert into images values(?,?,?)',(job.KEY,'a'*64,b'x'*32))
    class Fake:
        def encode(self,batch):
            return np.ones((1,384),dtype='f')
    job.model = Fake
    job.plan()
    job.process()
    job.plan()
    assert json.loads(job.STATE.read_text())['phase']=='verified'
    pub.publish()
    assert len(Path('CURRENT').read_text().splitlines())==2
    from visual_engine.index import Catalog
    from types import SimpleNamespace
    catalog = Catalog(Path.cwd(),SimpleNamespace(key=job.KEY),detail=True,product=True)
    assert catalog.meta['count']==catalog.detail.meta['count']==len(keys)
    assert set(v.tobytes().hex() for v in catalog.ids)==set(keys)
    assert catalog.meta['distinct']==3
    print('NAS queue, reuse, dual publication and reader checks passed')


if __name__=='__main__':
    start = Path.cwd()
    with tempfile.TemporaryDirectory(dir=start) as tmp:
        try:
            os.chdir(tmp)
            exercise()
        finally:
            os.chdir(start)
