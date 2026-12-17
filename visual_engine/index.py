"""Resumable embedding jobs, immutable snapshots and exact candidate re-ranking."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from itertools import islice
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from time import monotonic
from uuid import uuid4

import faiss
import numpy as np

from .encoder import DIM, _rgb, canvas
from .manifest import ID, selected

faiss.omp_set_num_threads(min(8,max(1,int(os.getenv('VISUAL_THREADS','2')))))


def _decode(path, detail, product):
    if path.is_symlink() or not path.is_file():
        raise ValueError('Expected a regular PNG preview for '+path.stem)
    rgb = _rgb(path)
    image = canvas(rgb,detail)
    texture = None
    if product:
        from .prints import tile
        texture = tile(rgb).tobytes()
    return path.stem,hashlib.sha256(image).digest(),image,texture


def _prefetch(db, files, batch, key, detail, product, pool):
    """Keep at most two batches in flight. Only this thread accesses SQLite."""
    previous = None
    while paths := list(islice(files,batch)):
        ids = [(p.stem,) for p in paths]
        db.executemany('INSERT INTO selected VALUES (?)',ids)
        marks = ','.join('?' for _ in paths)
        known = {r[0] for r in db.execute(
            f'SELECT id FROM images WHERE version=? AND id IN ({marks})',
            (key, *(p.stem for p in paths)))}
        tasks = [pool.submit(_decode,p,detail,product) for p in paths if p.stem not in known]
        if previous is not None:
            yield previous
        previous = (len(paths),tasks)
    if previous is not None:
        yield previous


def encode_folder(source, target, encoder, batch=8, *, detail=False, manifest=None, product=False,
                  workers=2, cache_only=False):
    """Source must be a completed snapshot of scoped, content-versioned NAS previews."""
    if not 1 <= workers <= 8 or not 1 <= batch <= 64:
        raise ValueError('Use 1–8 decoder threads and a batch size of 1–64')
    source, target = Path(source),Path(target)
    if detail:
        product = False
        target = target/'detail-v1'
    target.mkdir(parents=True,exist_ok=True)
    files = selected(source,manifest) if manifest else (
        p for p in source.glob('*.png') if ID.fullmatch(p.stem) and not p.is_symlink())
    started = monotonic()
    count = new = 0
    with closing(sqlite3.connect(target/'features.sqlite3')) as db, ThreadPoolExecutor(workers) as pool:
        db.execute('PRAGMA cache_size=-32768')
        db.execute('CREATE TABLE IF NOT EXISTS images (version TEXT, id TEXT, digest BLOB, PRIMARY KEY(version,id))')
        db.execute('CREATE TABLE IF NOT EXISTS vectors (version TEXT, digest BLOB, data BLOB, PRIMARY KEY(version,digest))')
        db.execute('CREATE TEMP TABLE selected(id TEXT PRIMARY KEY)')
        if product:
            db.execute('CREATE TABLE IF NOT EXISTS print_tiles_v1(id TEXT PRIMARY KEY, tile BLOB)')
        for length,tasks in _prefetch(db,files,batch,encoder.key,detail,product,pool):
            pending, added, tiles = {}, [], []
            for task in tasks:
                identity,digest,image,texture = task.result()
                added.append((encoder.key,identity,digest))
                if texture is not None:
                    tiles.append((identity,texture))
                pending[digest] = image
            if tiles:
                db.executemany('INSERT OR IGNORE INTO print_tiles_v1 VALUES (?,?)',tiles)
            if pending:
                marks = ','.join('?' for _ in pending)
                for digest, in db.execute(
                        f'SELECT digest FROM vectors WHERE version=? AND digest IN ({marks})',
                        (encoder.key,*pending)):
                    del pending[digest]
            if pending:
                features = encoder.encode(list(pending.values()))
                db.executemany('INSERT OR IGNORE INTO vectors VALUES (?,?,?)',
                               [(encoder.key,d,v.astype('<f2').tobytes()) for d,v in zip(pending,features)])
                new += len(pending)
            db.executemany('INSERT OR REPLACE INTO images VALUES (?,?,?)',added)
            count += length
            if count % 512 < length:
                db.commit()
            if count % 1000 < batch:
                print('indexed',count,'new vectors',new,'seconds',round(monotonic()-started,1),flush=True)
        db.commit()
        if not count:
            raise ValueError('No SHA-256 named PNG previews. Existing snapshot retained.')
        if cache_only:
            return dict(count=count,encoded=new,published=False)
        fingerprint = hashlib.sha256(encoder.key.encode())
        for (identity,) in db.execute('SELECT id FROM selected ORDER BY id'):
            fingerprint.update(bytes.fromhex(identity))
        signature = fingerprint.hexdigest()
        try:
            generation = (target/'CURRENT').read_text('ascii').strip()
            if re.fullmatch('[a-f0-9]{32}',generation):
                base = target/generation
                meta = json.loads((base/'meta.json').read_text('utf8'))
                files = ['index.faiss','vectors.npy','ids.bin','offsets.npy']
                if product:
                    files.extend(['tiles.npy','texture.faiss'])
                if (meta.get('signature') == signature and meta.get('count') == count
                        and (not product or meta.get('product') == 1)
                        and all((base/file).is_file() for file in files)):
                    return meta
        except (FileNotFoundError, ValueError):
            pass
        db.execute('CREATE TEMP TABLE current AS SELECT i.id,i.digest FROM images i JOIN selected USING(id) WHERE i.version=?',(encoder.key,))
        db.execute('CREATE INDEX current_digest ON current(digest,id)')
        return publish(db, target, encoder.key, count, signature, source if product else None)


def publish(db, target, key, count, signature, source=None):
    generation = uuid4().hex
    out = target/generation
    out.mkdir()
    size = db.execute('SELECT count(distinct digest) FROM current').fetchone()[0]
    vectors = np.lib.format.open_memmap(out/'vectors.npy', mode='w+',dtype='<f2',shape=(size,DIM))
    offsets = np.zeros(size+1,dtype='<i8')
    with (out/'ids.bin').open('wb') as ids:
        previous, pos = None, -1
        rows = db.execute('SELECT id,digest FROM current ORDER BY digest,id')
        while block := list(islice(rows,384)):
            digests = set(digest for _,digest in block)
            digests.discard(previous)
            if digests:
                marks = ','.join('?' for _ in digests)
                payloads = dict(db.execute(
                    f'SELECT digest,data FROM vectors WHERE version=? AND digest IN ({marks})',
                    (key,*digests)))
            for identity,digest in block:
                if previous != digest:
                    pos += 1
                    previous = digest
                    vectors[pos] = np.frombuffer(payloads[digest],dtype='<f2')
                    offsets[pos] = ids.tell()//32
                ids.write(bytes.fromhex(identity))
    offsets[-1] = count
    np.save(out/'offsets.npy',offsets)
    vectors.flush()
    if size < 100000:
        index = faiss.IndexFlatIP(DIM)
    else:
        nlist = 1024 if size < 400000 else 2048
        index = faiss.IndexIVFPQ(faiss.IndexFlatIP(DIM),DIM,nlist,48,8,faiss.METRIC_INNER_PRODUCT)
        index.nprobe = nlist//4
        sample = np.linspace(0,size-1,min(size,100000),dtype=int)
        training = vectors[sample].astype('f')
        faiss.normalize_L2(training)
        index.train(training)
        del training
    for start in range(0,size,4096):
        block = vectors[start:start+4096].astype('f')
        faiss.normalize_L2(block)
        index.add(block)
    # Python handles Unicode paths on Windows, unlike Faiss's narrow fopen.
    with (out/'index.faiss').open('wb') as f:
        faiss.write_index(index,faiss.PyCallbackIOWriter(f.write))
    meta = dict(version=key,signature=signature,count=count,distinct=size,index=type(index).__name__)
    if source is not None:
        from .prints import build
        ids = np.memmap(out/'ids.bin',mode='r',dtype='V32')
        build(db,source,out,ids[offsets[:-1]])
        meta['product'] = 1
    (out/'meta.json').write_text(json.dumps(meta),encoding='utf8')
    tmp = target/(generation+'.tmp')
    tmp.write_text(generation,encoding='ascii')
    tmp.replace(target/'CURRENT')
    return meta


class Catalog:
    def __init__(self, target, encoder, *, detail=False, product=False):
        target = Path(target)
        generation = (target/'CURRENT').read_text('ascii').strip()
        if not re.fullmatch('[a-f0-9]{32}',generation):
            raise ValueError('Invalid generation')
        base = target/generation
        self.meta = json.loads((base/'meta.json').read_text('utf8'))
        if self.meta['version'] != encoder.key:
            raise ValueError('Model or preprocessing changed. Rebuild required.')
        with (base/'index.faiss').open('rb') as f:
            self.index = faiss.read_index(faiss.PyCallbackIOReader(f.read))
        if isinstance(self.index,faiss.IndexIVFPQ):
            setting = os.getenv('VISUAL_PROBES','auto')
            probes = self.index.nlist//4 if setting=='auto' else int(setting)
            self.index.nprobe = min(self.index.nlist,max(1,probes))
        self.vectors = np.load(base/'vectors.npy',mmap_mode='r')
        self.ids = np.memmap(base/'ids.bin',mode='r',dtype='V32')
        self.offsets = np.load(base/'offsets.npy',mmap_mode='r')
        if (self.index.ntotal != len(self.vectors) or self.index.d != DIM or
                len(self.offsets)!=len(self.vectors)+1 or self.offsets[-1]!=len(self.ids)):
            raise ValueError('Incomplete snapshot')

        self.layouts = None
        self.prints = None
        if product:
            from .prints import Prints
            from .layouts import Layouts
            self.layouts = Layouts(target)
            if self.meta.get('product') != 1:
                raise ValueError('Rebuild with --product before enabling product lookup')
            self.prints = Prints(base,len(self.vectors))
        self.detail = None
        if detail:
            extra = Catalog(target/'detail-v1',encoder)
            if not self.meta.get('signature') or extra.meta.get('signature') != self.meta['signature']:
                raise ValueError('Detail and full indexes must share a source snapshot')
            self.detail = extra

    def search(self, features, limit=30, *, tiles=()):
        main = self._rank(features,limit,tiles)
        # The detail bank is unrectified. Its raw cosine cannot be mixed with
        # texture-adjusted scores from a detected phone face.
        if self.detail is None or (tiles and self.prints):
            return main
        # Only one model call. Use the same query vectors against both indexes.
        best = {row['id']:row for row in main}
        for row in self.detail._rank(features,limit):
            row['similarity'] -= .025
            if row['id'] not in best or row['similarity'] > best[row['id']]['similarity']:
                best[row['id']] = row
        return sorted(best.values(),key=lambda r:-r['similarity'])[:limit]

    def _rank(self, features, limit, tiles=()):
        # Multiple query views vote for the best matching artwork.
        _,hits = self.index.search(features,min(self.index.ntotal,max(200,limit)))
        positions = np.unique(hits[hits>=0])
        if tiles and self.prints:
            positions = np.union1d(positions,self.prints.candidates(tiles))
        exact = self.vectors[positions].astype('f')
        faiss.normalize_L2(exact)
        scores = (exact @ features.T).max(axis=1)
        if tiles and self.prints:
            texture = self.prints.scores(tiles,positions)
            # Keep full-image near duplicates and let the aligned print break visual ties.
            scores = np.where(scores>=.97,scores,.5*(scores+texture))
        result = []
        for j in np.argsort(-scores)[:limit]:
            i = positions[j]
            start,stop = self.offsets[i:i+2]
            result.append(dict(id=self.ids[start].tobytes().hex(),similarity=round(float(scores[j]),6),
                               copies=int(stop-start)))
        return result
