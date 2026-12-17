"""Compact texture search for case photos. All stored tiles are local to the worker."""

import faiss
import numpy as np
from PIL import Image

from .encoder import _rgb

SIDE = (12,24)
DIM = 105


def tile(image):
    return np.asarray(image.resize(SIDE,Image.Resampling.BILINEAR))


def face_tiles(face):
    """Keep the actual case and add a white-backed view for translucent prints."""
    yield tile(face)
    pixels = np.asarray(face).astype('f')
    region = pixels[len(pixels)//3:,2:-2]
    base = np.median(region,axis=(0,1))
    if not 75 < base.mean() < 210 or np.ptp(base) >= 60:
        return
    distance = np.linalg.norm(pixels-base,axis=-1)
    if (distance<27).mean() > .25:
        opacity = np.clip((48-distance)/32,0,1)[...,None]
        neutral = np.clip(pixels+opacity*(255-base),0,255).astype('uint8')
        yield tile(Image.fromarray(neutral))


def texture(images):
    values = images.astype('f')
    # Neutralize smooth changes in illumination while retaining local hue and edges.
    color = values - values.mean(axis=3,keepdims=True)
    smooth = (np.roll(values,2,1)+np.roll(values,-2,1)+
              np.roll(values,2,2)+np.roll(values,-2,2))*.25
    return .8*color + values - smooth


def describe(images):
    # The upper third often contains the lens island.
    features = texture(images)[:,8:22,1:11]
    vectors = features.reshape(-1,7,2,5,2,3).mean(axis=(2,4)).reshape(-1,DIM).copy()
    faiss.normalize_L2(vectors)
    return vectors


def align(query, candidates):
    """Allow small shifts after rectification. Score bounded subsets to limit RAM."""
    ref = texture(query[None])[:,8:22,2:10].reshape(-1)
    ref /= np.linalg.norm(ref)+1e-6
    best = np.full(len(candidates),-1,dtype='f')
    for start in range(0,len(candidates),128):
        part = texture(candidates[start:start+128])
        scores = best[start:start+len(part)]
        for y in range(-2,3):
            for x in range(-1,2):
                block = part[:,8+y:22+y,2+x:10+x].reshape(len(part),-1).copy()
                faiss.normalize_L2(block)
                np.maximum(scores,(block*ref).sum(axis=1),out=scores)
    return best


def build(db,source,folder,identities):
    # A separate cache also upgrades pre-existing DINO snapshots without re-encoding.
    db.execute('CREATE TABLE IF NOT EXISTS print_tiles_v1(id TEXT PRIMARY KEY, tile BLOB)')
    count = len(identities)
    tiles = np.lib.format.open_memmap(folder/'tiles.npy',mode='w+',dtype='uint8',shape=(count,24,12,3))
    for i, identity in enumerate(identities):
        key = identity.tobytes().hex()
        row = db.execute('SELECT tile FROM print_tiles_v1 WHERE id=?',(key,)).fetchone()
        if row is None:
            path = source/(key+'.png')
            if path.is_symlink() or not path.is_file():
                raise ValueError('Missing or invalid case preview')
            tiles[i] = tile(_rgb(path))
            db.execute('INSERT INTO print_tiles_v1 VALUES (?,?)',(key,tiles[i].tobytes()))
        else:
            tiles[i] = np.frombuffer(row[0],dtype='uint8').reshape(24,12,3)
        if (i+1)%1024==0:
            db.commit()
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
        batch = self.tiles[positions]
        return np.maximum.reduce([align(t,batch) for t in tiles])
