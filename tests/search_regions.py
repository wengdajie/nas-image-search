"""Exercise both ORB scales on the large-library candidate path."""
import numpy as np,tempfile,hashlib
from app.geometry import RegionIndex, _first_fingerprints
from app.matching import SearchIndex,SignatureBlock,signatures
from tests.search_quality import artwork
def check_masks():
    rng = np.random.default_rng(512)
    for n in (0, 1, 16384, 16385, 32770):
        for unique in (1, max(1, n//2)):
            hashes = np.frombuffer(rng.bytes(unique * 16), dtype='V16')[rng.integers(0, unique, n)]
            expected = np.zeros(n, dtype=bool)
            expected[np.unique(hashes, return_index=True)[1]] = True
            np.testing.assert_array_equal(_first_fingerprints(hashes), expected)


check_masks()
rng=np.random.default_rng(75)
image=artwork(42)
sig=signatures(image).tobytes()
n=5500
rows=[dict(id=hashlib.sha256(str(i).encode()).hexdigest(),path=f'{i}.png',format='PNG',search_features=sig) for i in range(n)]
idx=SearchIndex.__new__(SearchIndex)
idx.blocks={0:SignatureBlock(rows)}
with tempfile.TemporaryDirectory() as d:
 data=np.packbits(rng.random((n,4096),dtype=np.float32)<.115,axis=1)
 obj=RegionIndex(((i,r['id'],data[i].tobytes()) for i,r in enumerate(rows)),d)
 ids=obj.candidates(data[4500].tobytes(),96,secondary=data[20].tobytes())
 assert len(ids)==96 and list(ids.values())[:2]==[4500,20]
 meta={}
 assert set(idx.local_order(image,list(ids),meta))==set(ids)==set(meta)
 mixed=obj.candidates(data[4500].tobytes(),192,secondary=tuple(data[k].tobytes() for k in (20,175,99)))
 assert list(mixed.values())[:4]==[4500,20,175,99]
 # Duplicate exports in other directories still need to be filterable.
 extra = np.asarray(obj.rows[:100]).copy()
 for i in range(len(extra)):
  extra['id'][i]=np.frombuffer(hashlib.sha256(('copy'+str(i)).encode()).digest(),dtype='u1')
 obj.blocks[1] = (None,extra)
 obj._compact(None, 4*1024*1024)
 assert sum(len(block) for block in obj._prefetched(False)) == n
 assert sum(len(block) for block in obj._prefetched(True)) == n+100
 alt = extra['id'][20].tobytes().hex()
 assert list(obj.candidates(data[20].tobytes(),1,allowed={alt})) == [alt]
 assert list(obj.candidates(data[20].tobytes(),1)) == [rows[20]['id']]
 del obj
