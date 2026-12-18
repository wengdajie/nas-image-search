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
from .materialize import scatter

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
    """Pack missing previews into full inference batches, even on sparse updates."""
    previous = None
    waiting = []
    seen = 0
    while paths := list(islice(files,384)):
        ids = [(p.stem,) for p in paths]
        db.executemany('INSERT INTO selected VALUES (?)',ids)
        marks = ','.join('?' for _ in paths)
        known = {r[0] for r in db.execute(
            f'SELECT id FROM images WHERE version=? AND id IN ({marks})',
            (key, *(p.stem for p in paths)))}
        for path in paths:
            seen += 1
            if path.stem not in known:
                waiting.append((path,pool.submit(_decode,path,detail,product)))
            if len(waiting)==batch:
                if previous is not None:
                    yield previous
                previous = (seen,waiting)
                seen,waiting = 0,[]
    if previous is not None:
        yield previous
    if seen:
        yield seen,waiting


def _active(target):
    # A single atomic pointer can pin both banks, including across process restarts.
    parts = (target/'CURRENT').read_text('ascii').splitlines()
    if len(parts) not in (1,2) or not all(re.fullmatch('[a-f0-9]{32}',p) for p in parts):
        raise ValueError('Invalid generation')
    return parts


def _activate(target, *generations):
    tmp = target/(uuid4().hex+'.tmp')
    tmp.write_text('\n'.join(generations),encoding='ascii')
    tmp.replace(target/'CURRENT')


def build_snapshot(source, target, encoder, *, detail=False, product=False, cache_only=False, **options):
    """Only expose a new pair once both immutable banks cover the same IDs."""
    target = Path(target)
    full = encode_folder(source,target,encoder,product=product,cache_only=cache_only,
                         activate=not detail,**options)
    if not detail:
        return [full]
    extra = encode_folder(source,target,encoder,detail=True,cache_only=cache_only,
                          activate=False,**options)
    if not cache_only:
        if full['signature'] != extra['signature'] or full['count'] != extra['count']:
            raise ValueError('Gallery changed during build. Existing snapshot retained.')
        _activate(target,full['generation'],extra['generation'])
        # This secondary pointer is for standalone detail tools and cache reuse.
        # Gallery readers use only the pinned pair above.
        _activate(target/'detail-v1',extra['generation'])
    return [full,extra]


def encode_folder(source, target, encoder, batch=8, *, detail=False, manifest=None, product=False,
                  workers=2, cache_only=False, activate=True):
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
        db.execute('PRAGMA cache_size=-65536')
        db.execute('CREATE TABLE IF NOT EXISTS images (version TEXT, id TEXT, digest BLOB, PRIMARY KEY(version,id))')
        db.execute('CREATE TABLE IF NOT EXISTS vectors (version TEXT, digest BLOB, data BLOB, PRIMARY KEY(version,digest))')
        db.execute('CREATE TEMP TABLE selected(id TEXT PRIMARY KEY)')
        if product:
            db.execute('CREATE TABLE IF NOT EXISTS print_tiles_v1(id TEXT PRIMARY KEY, tile BLOB)')
        failures = 0
        rejected = target/'failed-previews.txt'
        rejected.unlink(missing_ok=True)
        for length,tasks in _prefetch(db,files,batch,encoder.key,detail,product,pool):
            pending, added, tiles = {}, [], []
            for path,task in tasks:
                try:
                    identity,digest,image,texture = task.result()
                except (OSError, ValueError, SyntaxError):
                    # A bad preview must not discard the other batches or publish a partial index.
                    with rejected.open('a',encoding='ascii') as log:
                        log.write(path.stem+'\n')
                    failures += 1
                    if failures >= 1024:
                        db.commit()
                        raise ValueError(f'Too many unreadable previews. Check {rejected}') from None
                    continue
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
            if count % 1000 < length:
                print('indexed',count,'new vectors',new,'seconds',round(monotonic()-started,1),flush=True)
        db.commit()
        if failures:
            raise ValueError(f'{failures} unreadable previews. Repair IDs in {rejected} and resume. Existing snapshot retained.')
        if not count:
            raise ValueError('No SHA-256 named PNG previews. Existing snapshot retained.')
        if cache_only:
            return dict(count=count,encoded=new,published=False)
        fingerprint = hashlib.sha256(encoder.key.encode())
        for (identity,) in db.execute('SELECT id FROM selected ORDER BY id'):
            fingerprint.update(bytes.fromhex(identity))
        signature = fingerprint.hexdigest()
        try:
            generation = _active(target)[0]
            base = target/generation
            meta = json.loads((base/'meta.json').read_text('utf8'))
            files = ['index.faiss','vectors.npy','ids.bin','offsets.npy']
            if product:
                files.extend(['tiles.npy','texture.faiss'])
            if (meta.get('signature') == signature and meta.get('count') == count
                    and (not product or meta.get('product') == 1)
                    and all((base/file).is_file() for file in files)):
                return dict(meta,generation=generation)
        except (FileNotFoundError, ValueError):
            pass
        db.execute('CREATE TEMP TABLE current AS SELECT i.id,i.digest FROM images i NOT INDEXED CROSS JOIN selected USING(id) WHERE i.version=?',(encoder.key,))
        db.execute('CREATE INDEX current_digest ON current(digest,id)')
        return publish(db, target, encoder.key, count, signature, source if product else None,activate=activate)


def publish(db, target, key, count, signature, source=None, *, activate=True):
    generation = uuid4().hex
    out = target/generation
    out.mkdir()
    size = db.execute('SELECT count(distinct digest) FROM current').fetchone()[0]
    vectors = np.lib.format.open_memmap(out/'vectors.npy', mode='w+',dtype='<f2',shape=(size,DIM))
    offsets = np.zeros(size+1,dtype='<i8')
    digests = np.empty(size,dtype='V32')
    with (out/'ids.bin').open('wb') as ids:
        previous, pos = None, -1
        for identity,digest in db.execute('SELECT id,digest FROM current ORDER BY digest,id'):
            if previous != digest:
                pos += 1
                previous = digest
                digests[pos] = digest
                offsets[pos] = ids.tell()//32
            ids.write(bytes.fromhex(identity))
    rows = db.execute('SELECT digest,data FROM vectors NOT INDEXED WHERE version=?',(key,))
    if len(scatter(rows,digests,vectors)):
        raise ValueError('Snapshot is missing embeddings. Existing snapshot retained.')
    del digests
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
    if activate:
        _activate(target,generation)
    return dict(meta,generation=generation)


class Catalog:
    def __init__(self, target, encoder, *, detail=False, product=False, _pinned=None):
        target = Path(target)
        parts = _active(target) if _pinned is None else [_pinned]
        generation = parts[0]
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
            extra = Catalog(target/'detail-v1',encoder,_pinned=parts[1] if len(parts)==2 else None)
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
        cosine = exact @ features.T
        scores = cosine.max(axis=1)
        prints = {}
        if tiles and self.prints:
            texture = self.prints.scores(tiles,positions)
            # Repeated studio backgrounds can dominate whole-image similarity.
            # Rank the rectified print separately and retain a bounded alternative.
            if len(features)>2:
                detail = .5*(cosine[:,2:].max(axis=1)+texture)
                for j in np.argsort(-detail)[:4]:
                    if detail[j]>=.45 and texture[j]>=.35:
                        prints[int(j)] = len(prints)+1
            # Keep full-image near duplicates and let the aligned print break visual ties.
            scores = np.where(scores>=.97,scores,.5*(scores+texture))
        result = []
        ranked = np.argsort(-scores)[:limit].tolist()
        if prints and limit>=5:
            # Keep the overall winner. Use the tail for missing print candidates.
            kept = list(dict.fromkeys(ranked[:1]+list(prints)+ranked))[:limit]
            ranked = sorted(kept,key=lambda j:-scores[j])
        for j in ranked:
            i = positions[j]
            start,stop = self.offsets[i:i+2]
            result.append(dict(id=self.ids[start].tobytes().hex(),similarity=round(float(scores[j]),6),
                               copies=int(stop-start)))
            if j in prints:
                result[-1]['print_rank'] = prints[j]
        return result
