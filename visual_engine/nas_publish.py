"""Publish paired FAISS snapshots in independent, memory-limited passes."""
import hashlib
import json
import os
from contextlib import ExitStack, closing
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import numpy as np
if __package__:
    from . import nas_index as worker
else:
    import nas_index as worker

# Private NAS installs can unpack the pinned CPU wheel here, without network access.
sys.path.insert(0, str(Path(__file__).resolve().parent/'libs'))
PART = 16384


def layout(db, dest):
    ids, _ = worker.manifest()
    digest = hashlib.sha256(worker.KEY.encode())
    digest.update(memoryview(ids).cast('B'))
    entries = np.empty(len(ids),dtype=[('digest','V32'),('id','V32')])
    found = np.zeros(len(ids),dtype=bool)
    rows = db.execute('select id,digest from images not indexed where version=?',(worker.KEY,))
    for block in worker.blocks(rows):
        slots,valid = worker.positions(ids,(r[0] for r in block))
        if not len(valid):
            continue
        data = np.frombuffer(b''.join(r[1] for r in block),dtype='V32')
        entries['digest'][slots] = data[valid]
        entries['id'][slots] = ids[slots]
        found[slots] = True
    if not found.all():
        raise ValueError('Incomplete bank')
    del ids,found
    entries.sort(order=['digest','id'])
    starts = np.r_[0, np.flatnonzero(entries['digest'][1:]!=entries['digest'][:-1])+1]
    np.save(dest/'offsets.npy',np.r_[starts,len(entries)].astype('<i8'))
    entries['id'].tofile(dest/'ids.bin')
    entries['digest'][starts].tofile(dest/'digests.bin')
    return dict(count=len(entries),distinct=len(starts),version=worker.KEY,signature=digest.hexdigest())


def pack(rows, keys, dest, tile):
    """Use disk buckets to avoid random writes to a 600+ MB memory map."""
    order = keys.argsort()
    sorted_keys = keys[order]
    shape = (24,12,3) if tile else (384,)
    dtype = np.dtype('u1' if tile else '<f2')
    record = np.dtype([('index','<u4'),('data',dtype,shape)])
    with ExitStack() as stack:
        files = [stack.enter_context((dest/f'{i}.bucket').open('wb',buffering=65536))
                 for i in range((len(keys)+PART-1)//PART)]
        for block in worker.blocks(rows,512):
            lookup = np.frombuffer(b''.join(bytes.fromhex(k) if tile else k for k,_ in block),dtype='V32')
            slots = sorted_keys.searchsorted(lookup)
            ok = np.flatnonzero(slots<len(keys))
            for j in ok[sorted_keys[slots[ok]]==lookup[ok]]:
                index = int(order[slots[j]])
                data = block[j][1]
                if len(data)!=record.itemsize-4:
                    raise ValueError('Invalid payload size')
                files[index//PART].write((index%PART).to_bytes(4,'little')+data)
    del sorted_keys,order
    path = dest/('tiles.npy' if tile else 'vectors.npy')
    out = np.lib.format.open_memmap(path,mode='w+',dtype=dtype,shape=(len(keys),*shape))
    for i in range(len(files)):
        worker.wait_ready()
        bucket = dest/f'{i}.bucket'
        data = np.fromfile(bucket,dtype=record)
        start = i*PART
        if not np.array_equal(np.sort(data['index']),np.arange(min(PART,len(keys)-start))):
            raise ValueError('Missing vectors or tiles')
        out[start+data['index']] = data['data']
        out.flush()
        bucket.unlink()


def faiss_stage(dest, tile, check=False):
    import faiss
    if tile:
        from visual_engine.prints import describe
    faiss.omp_set_num_threads(1)
    source = np.load(dest/('tiles.npy' if tile else 'vectors.npy'),mmap_mode='r')
    path = dest/('texture.faiss' if tile else 'index.faiss')
    count = len(source)
    dim = 105 if tile else 384

    def features(indices):
        if tile:
            return describe(source[indices])
        data = source[indices].astype('f')
        if not np.isfinite(data).all():
            raise ValueError('Invalid vector')
        faiss.normalize_L2(data)
        return data

    if check:
        index = faiss.read_index(str(path))
        if index.ntotal!=count or index.d!=dim or not index.is_trained:
            raise ValueError('Bad snapshot')
        if index.search(features(slice(0,1)),1)[1][0,0]<0:
            raise ValueError('Lookup failed')
        return
    if count < 30000:
        index = faiss.IndexFlatIP(dim)
    else:
        # Bound training RAM. Use the same PQ widths and exact reranking as the workstation.
        index = faiss.IndexIVFPQ(faiss.IndexFlatIP(dim),dim,512,21 if tile else 48,8,faiss.METRIC_INNER_PRODUCT)
        index.nprobe = 128
        indices = np.linspace(0,count-1,20480,dtype=int)
        training = np.empty((len(indices),dim),dtype='f')
        for start in range(0,len(indices),256):
            training[start:start+256] = features(indices[start:start+256])
        index.train(training)
        del training
    for start in range(0,count,512):
        worker.wait_ready()
        index.add(features(slice(start,start+512)))
    faiss.write_index(index,str(path))


def stage(name,bank,dest):
    if name in ('index','texture','check','check_tiles'):
        faiss_stage(dest,name in ('texture','check_tiles'),name.startswith('check'))
        return
    with closing(worker.connect(worker.BANKS[bank])) as db:
        if name=='layout':
            meta = layout(db,dest)
            if not bank:
                meta['product']=1
            (dest/'meta.json').write_text(json.dumps(meta))
        elif name=='vectors':
            keys = np.fromfile(dest/'digests.bin',dtype='V32')
            rows = db.execute('select digest,data from vectors not indexed where version=?',(worker.KEY,))
            pack(rows,keys,dest,False)
        elif name=='tiles':
            keys = np.fromfile(dest/'ids.bin',dtype='V32')[np.load(dest/'offsets.npy')[:-1]]
            pack(db.execute('select id,tile from print_tiles_v1 not indexed'),keys,dest,True)
        else:
            raise ValueError(name)


def publish():
    state = json.loads(worker.STATE.read_text())
    if state.get('phase')!='verified' or not state['detail']==state['full']==state['total']:
        raise ValueError('Both banks required')
    _,signature = worker.manifest()
    if state['manifest']!=signature:
        raise ValueError('Changed manifest')
    state.setdefault('generations',[uuid4().hex,uuid4().hex])
    state.setdefault('done',[])
    worker.save(state)
    meta = []
    for bank,base in enumerate([Path('.'),Path('detail-v1')]):
        dest = base/state['generations'][bank]
        dest.mkdir(parents=True,exist_ok=True)
        for name in ['layout','vectors','index','check']+([] if bank else ['tiles','texture','check_tiles']):
            key = f'{bank}/{name}'
            if key in state['done']:
                continue
            worker.wait_ready()
            print('Publishing',key,flush=True)
            subprocess.run([sys.executable,'-u',str(Path(__file__).resolve()),name,str(bank),str(dest)],check=True)
            state['done'].append(key)
            worker.save(state)
        meta.append(json.loads((dest/'meta.json').read_text()))
    if meta[0]['signature']!=meta[1]['signature'] or any(m['count']!=state['total'] for m in meta):
        raise ValueError('Snapshot mismatch')
    for base,gens in [(Path('detail-v1'),state['generations'][1:]),(Path('.'),state['generations'])]:
        tmp = base/'CURRENT.tmp'
        tmp.write_text('\n'.join(gens),encoding='ascii')
        tmp.replace(base/'CURRENT')
    state['phase']='complete'
    worker.save(state)


if __name__=='__main__':
    if len(sys.argv)>1:
        stage(sys.argv[1],int(sys.argv[2]),Path(sys.argv[3]))
    else:
        publish()
