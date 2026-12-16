"""Exercise both ORB scales on the large-library candidate path."""
import numpy as np,tempfile,hashlib
from app.geometry import RegionIndex
from app.matching import SearchIndex,SignatureBlock,signatures
from tests.search_quality import artwork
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
 del obj
