"""Exercise the large-catalog path offline. Synthetic vectors measure mechanics only."""
from contextlib import closing
import argparse
import gc
from pathlib import Path
import sqlite3
import tempfile
from time import perf_counter
from types import SimpleNamespace

import faiss
import numpy as np

from visual_engine.index import Catalog, DIM, publish


def exercise(target, count=100_000):
    rng = np.random.default_rng(627)
    queries = []
    started = perf_counter()
    with closing(sqlite3.connect(target/'fixtures.db')) as db:
        db.execute('CREATE TABLE current (id TEXT, digest BLOB)')
        db.execute('CREATE TABLE vectors (version TEXT, digest BLOB, data BLOB, PRIMARY KEY(version,digest))')
        for pos in range(0,count,1000):
            vectors = rng.standard_normal((1000,DIM),dtype='f')
            faiss.normalize_L2(vectors)
            queries.append((pos,vectors[0].copy()))
            ids = [i.to_bytes(32,'big') for i in range(pos,pos+1000)]
            db.executemany('INSERT INTO current VALUES (?,?)',[(key.hex(),key) for key in ids])
            db.executemany("INSERT INTO vectors VALUES ('test',?,?)",
                           [(key,v.astype('<f2').tobytes()) for key,v in zip(ids,vectors)])
        db.execute('CREATE INDEX current_digest ON current(digest,id)')
        db.commit()
        meta = publish(db,target,'test',count,'fixture')
        assert meta['index']=='IndexIVFPQ'
    catalog = Catalog(target,SimpleNamespace(key='test'))
    print('IVF-PQ',count,'build seconds',round(perf_counter()-started,1))
    hits, times, noisy_queries = 0, [], []
    for pos,vector in queries:
        t = perf_counter()
        result = catalog.search(vector[None,:],30)
        times.append(1000*(perf_counter()-t))
        key = pos.to_bytes(32,'big').hex()
        hits += result[0]['id']==key
        # Add independent noise to model a query with imperfect cosine similarity.
        noisy = vector[None,:] + .07*rng.standard_normal((1,DIM),dtype='f')
        faiss.normalize_L2(noisy)
        noisy_queries.append((key,noisy))
    print('Exact self-retrieval',hits,'of',len(queries),'ms p50/p95',np.round(np.percentile(times,[50,95]),2))
    for probes in (32,128,256,512):
        catalog.index.nprobe = probes
        partial, times = 0, []
        for key, noisy in noisy_queries:
            start = perf_counter()
            partial += key in [row['id'] for row in catalog.search(noisy,5)]
            times.append(1000*(perf_counter()-start))
        print('Probes',probes,'perturbed-vector top5',partial,'of',len(queries),
              'p95 ms',round(float(np.percentile(times,95)),2),flush=True)
    assert hits==len(queries)


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--count',type=int,choices=(100_000,800_000),default=100_000)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir='.') as tmp:
        exercise(Path(tmp),args.count)
        gc.collect()
