"""Compact texture search for case photos. All stored tiles are local to the worker."""

import faiss
import numpy as np
from PIL import Image

from .encoder import _rgb
from .materialize import scatter
from .print_core import SIDE, align_many, face_tiles, texture, tile

DIM = 105


def describe(images):
    # The upper third often contains the lens island.
    features = texture(images)[:,8:22,1:11]
    vectors = features.reshape(-1,7,2,5,2,3).mean(axis=(2,4)).reshape(-1,DIM).copy()
    faiss.normalize_L2(vectors)
    return vectors


def build(db,source,folder,identities):
    # A separate cache also upgrades pre-existing DINO snapshots without re-encoding.
    db.execute('CREATE TABLE IF NOT EXISTS print_tiles_v1(id TEXT PRIMARY KEY, tile BLOB)')
    count = len(identities)
    tiles = np.lib.format.open_memmap(folder/'tiles.npy',mode='w+',dtype='uint8',shape=(count,24,12,3))
    rows = db.execute('SELECT id,tile FROM print_tiles_v1 NOT INDEXED')
    missing = scatter(rows,identities,tiles,hex_keys=True)
    for start in range(0,len(missing),384):
        new = []
        for i in missing[start:start+384]:
            key = identities[i].tobytes().hex()
            path = source/(key+'.png')
            if path.is_symlink() or not path.is_file():
                raise ValueError('Missing or invalid case preview')
            tiles[i] = tile(_rgb(path))
            new.append((key,tiles[i].tobytes()))
        db.executemany('INSERT INTO print_tiles_v1 VALUES (?,?)',new)
        db.commit()
    tiles.flush()
    if count < 100000:
        index = faiss.IndexFlatIP(DIM)
    else:
        parts = 1024 if count < 400000 else 2048
        index = faiss.IndexIVFPQ(faiss.IndexFlatIP(DIM),DIM,parts,21,8,faiss.METRIC_INNER_PRODUCT)
        index.nprobe = parts//4
        subset = np.linspace(0,count-1,min(count,100000),dtype=int)
        training = np.empty((len(subset),DIM),dtype='f')
        for i in range(0,len(subset),1024):
            training[i:i+1024] = describe(tiles[subset[i:i+1024]])
        index.train(training)
    for i in range(0,count,1024):
        index.add(describe(tiles[i:i+1024]))
    with (folder/'texture.faiss').open('wb') as stream:
        faiss.write_index(index,faiss.PyCallbackIOWriter(stream.write))


class Prints:
    def __init__(self,folder,count):
        self.tiles = np.load(folder/'tiles.npy',mmap_mode='r')
        with (folder/'texture.faiss').open('rb') as stream:
            self.index = faiss.read_index(faiss.PyCallbackIOReader(stream.read))
        if self.tiles.shape!=(count,24,12,3) or self.index.ntotal!=count or self.index.d!=DIM:
            raise ValueError('Incomplete print index')

    def candidates(self, tiles):
        _,positions = self.index.search(describe(np.stack(tiles)),min(180,self.index.ntotal))
        return positions[positions>=0]

    def scores(self, tiles, positions):
        return align_many(tiles,self.tiles[positions])
