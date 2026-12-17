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


def align_many(queries, candidates):
    """Keep both the whole print and two unoccluded bands in a common coordinate frame."""
    refs = texture(np.stack(queries))[:,8:22,2:10].copy()
    masks = np.ones((3,14),dtype='f')
    masks[1,:6] = .1
    masks[2,8:] = .1
    weights = masks.T.copy()
    ref_energy = np.einsum('bhwc,bhwc->bh',refs,refs) @ weights
    all_scores = np.full(len(candidates),-1,dtype='f')
    for start in range(0,len(candidates),192):
        part = texture(candidates[start:start+192])
        best = all_scores[start:start+len(part)]
        for x in range(-1,2):
            slab = part[:,:,2+x:10+x].copy()
            energy = np.einsum('bhwc,bhwc->bh',slab,slab)
            for y in range(-2,3):
                aligned = slab[:,8+y:22+y]
                cost = energy[:,8+y:22+y] @ weights
                for ref,norm in zip(refs,ref_energy):
                    dots = np.einsum('bhwc,hwc->bh',aligned,ref) @ weights
                    scores = dots/np.sqrt(cost*norm+1e-8)
                    scores[:,1:] -= .08
                    np.maximum(best,np.max(scores,axis=1),out=best)
    return all_scores


def build(db,source,folder,identities):
    # A separate cache also upgrades pre-existing DINO snapshots without re-encoding.
    db.execute('CREATE TABLE IF NOT EXISTS print_tiles_v1(id TEXT PRIMARY KEY, tile BLOB)')
    count = len(identities)
    tiles = np.lib.format.open_memmap(folder/'tiles.npy',mode='w+',dtype='uint8',shape=(count,24,12,3))
    for start in range(0,count,384):
        keys = [identity.tobytes().hex() for identity in identities[start:start+384]]
        marks = ','.join('?' for _ in keys)
        cached = dict(db.execute(
            f'SELECT id,tile FROM print_tiles_v1 WHERE id IN ({marks})', keys))
        new = []
        for i,key in enumerate(keys,start):
            if key in cached:
                tiles[i] = np.frombuffer(cached[key],dtype='uint8').reshape(24,12,3)
            else:
                path = source/(key+'.png')
                if path.is_symlink() or not path.is_file():
                    raise ValueError('Missing or invalid case preview')
                tiles[i] = tile(_rgb(path))
                new.append((key,tiles[i].tobytes()))
        if new:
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
