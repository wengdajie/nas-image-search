"""Compare image-level ranking on held-out transforms. No pixels leave the host."""
from collections import defaultdict
from io import BytesIO
import importlib.util
from pathlib import Path
import random
from time import perf_counter

import numpy as np
from PIL import Image, ImageOps
from .encoder import query_views
from .index import Catalog


def variants(image):
    w,h = image.size
    crop = image.crop((w//6,h//4,w*5//6,h*4//5))
    jpg = BytesIO()
    image.save(jpg,format='JPEG',quality=46)
    jpg.seek(0)
    yield 'jpeg', Image.open(jpg).convert('RGB')
    yield 'crop', crop
    yield 'flip-crop', ImageOps.mirror(crop)
    canvas = Image.new('RGB',(235,260),(160,135,112))
    layer = ImageOps.contain(image,(106,212)).convert('RGBA')
    layer = layer.rotate(14,Image.Resampling.BICUBIC,expand=True)
    canvas.paste(layer,(int((235-layer.width)/2),int((260-layer.height)/2)),layer)
    yield 'background',canvas
    # Avoid evaluating only the center crop used by the optional detail bank.
    off_center = image.crop((w//4, h//10, w, max(h//10+1,h*7//10)))
    yield 'off-center', off_center


def thumb(image):
    return image.resize((100,max(1,round(image.height*100/image.width))), Image.Resampling.LANCZOS)


def benchmark(source, target, encoder, size, seed=143, *, detail=False):
    visual_spec = importlib.util.spec_from_file_location('visual',Path(__file__).parents[1]/'app'/'visual.py')
    visual = importlib.util.module_from_spec(visual_spec)
    visual_spec.loader.exec_module(visual)
    spec = importlib.util.spec_from_file_location('matching',Path(__file__).parents[1]/'app'/'matching.py')
    matching = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(matching)
    catalog = Catalog(target,encoder,detail=detail)
    # Use identical deduplicated material for both rankers.
    ids = [catalog.ids[i].tobytes().hex() for i in catalog.offsets[:-1]]
    baseline = matching.SearchIndex.__new__(matching.SearchIndex)
    baseline.blocks = {}
    for start in range(0,len(ids),matching.BLOCK_SIZE):
        rows = []
        for key in ids[start:start+matching.BLOCK_SIZE]:
            with Image.open(source/(key+'.png')) as image:
                sig = matching.signatures(image.convert('RGB'))
            rows.append(dict(path=key,id=key,format='png',search_features=sig.tobytes()))
        baseline.blocks[start//matching.BLOCK_SIZE] = matching.SignatureBlock(rows)
    results, times = defaultdict(list), []
    # Reserve the first 100 development queries for tuning.
    reserved = set(random.Random(143).sample(ids, min(len(ids),100))) if seed != 143 else set()
    pool = [key for key in ids if key not in reserved]
    if not pool or size < 1:
        raise ValueError('No evaluation queries available')
    for key in random.Random(seed).sample(pool,min(len(pool),size)):
        with Image.open(source/(key+'.png')) as image:
            for kind, query in variants(image.convert('RGB')):
                ranked = baseline.search(thumb(query),30)
                basic = [a[1] for a,_ in ranked]
                start = perf_counter()
                buf = BytesIO()
                query.save(buf,format='PNG')
                inputs = query_views(buf)
                ai = [r['id'] for r in catalog.search(encoder.encode(inputs))]
                times.append(perf_counter()-start)
                mixed = visual.combine(basic,ai,ranked[0][1])
                verified = [asset[1] for asset,score in ranked if score >= 94.5]
                mixed = list(dict.fromkeys(verified+mixed))[:30]
                results[kind].append([g.index(key)+1 if key in g else 999 for g in (basic,ai,mixed)])
    results['all'] = [row for rows in results.values() for row in rows]
    for kind, ranks in results.items():
        print(kind,len(ranks),'top1', (np.array(ranks)==1).sum(axis=0),'top5',(np.array(ranks)<=5).sum(axis=0))
    print('AI milliseconds p50 p95', np.round(np.percentile(times,[50,95])*1000,2))
