"""Compare image-level ranking on held-out transforms. No pixels leave the host."""
from collections import defaultdict
import json
from .manifest import ID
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


def local_ranker(source, catalog):
    visual_spec = importlib.util.spec_from_file_location('visual',Path(__file__).parents[1]/'app'/'visual.py')
    visual = importlib.util.module_from_spec(visual_spec)
    visual_spec.loader.exec_module(visual)
    spec = importlib.util.spec_from_file_location('matching',Path(__file__).parents[1]/'app'/'matching.py')
    matching = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(matching)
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
    return visual,baseline,ids


def benchmark(source, target, encoder, size, seed=143, *, detail=False, product=False):
    catalog = Catalog(target,encoder,detail=detail,product=product)
    visual,baseline,ids = local_ranker(source,catalog)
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
                tiles = [] if product else None
                inputs = query_views(buf,tiles=tiles,layouts=catalog.layouts)
                ai = [r['id'] for r in catalog.search(encoder.encode(inputs),tiles=tiles)]
                times.append(perf_counter()-start)
                mixed = visual.combine(basic,ai,ranked[0][1])
                verified = [asset[1] for asset,score in ranked if score >= 94.5]
                mixed = list(dict.fromkeys(verified+mixed))[:30]
                results[kind].append([g.index(key)+1 if key in g else 999 for g in (basic,ai,mixed)])
    results['all'] = [row for rows in results.values() for row in rows]
    for kind, ranks in results.items():
        print(kind,len(ranks),'top1', (np.array(ranks)==1).sum(axis=0),'top5',(np.array(ranks)<=5).sum(axis=0))
    print('AI milliseconds p50 p95', np.round(np.percentile(times,[50,95])*1000,2))


def paired(source, target, encoder, manifest, *, detail=False):
    """Compare pre/post model and fusion on separate, locally labelled listing shots."""
    links = json.loads(manifest.read_text('utf8'))
    if not links or not isinstance(links,dict):
        raise ValueError('Missing query labels')
    queries = manifest.parent/'queries'
    targets = {}
    for key, value in links.items():
        identity = value[0] if isinstance(value,list) else value
        if not ID.fullmatch(key) or not ID.fullmatch(identity) or (queries/(key+'.png')).is_symlink():
            raise ValueError('Expected immutable image IDs')
        targets[identity] = None
    catalog = Catalog(target,encoder,detail=detail,product=True)
    for i,raw in enumerate(catalog.ids):
        key = raw.tobytes().hex()
        if key in links:
            raise ValueError('Evaluation photos must not be indexed')
        if key in targets:
            start = catalog.offsets[np.searchsorted(catalog.offsets,i,side='right')-1]
            targets[key] = catalog.ids[start].tobytes().hex()
    if None in targets.values():
        raise ValueError('Missing labelled designs')
    visual,baseline,_ = local_ranker(source,catalog)
    ranks,times = [],[]
    groups = defaultdict(list)
    detected = 0
    for key,value in links.items():
        expected = targets[value[0] if isinstance(value,list) else value]
        path = queries/(key+'.png')
        with Image.open(path) as img:
            ranked = baseline.search(thumb(img.convert('RGB')),30)
        basic = [a[1] for a,_ in ranked]
        verified = [a[1] for a,s in ranked if s>=94.5]
        def fusion(ai):
            order = visual.combine(basic,ai,ranked[0][1])
            return list(dict.fromkeys(verified+order))[:30]
        old = [r['id'] for r in catalog.search(encoder.encode(query_views(path)))]
        t = perf_counter()
        tiles = []
        inputs = query_views(path,tiles=tiles,layouts=catalog.layouts)
        new = [r['id'] for r in catalog.search(encoder.encode(inputs),tiles=tiles)]
        times.append((perf_counter()-t)*1000)
        detected += bool(tiles)
        orders = basic,old,new,fusion(old),fusion(new)
        ranks.append([order.index(expected)+1 if expected in order else 999 for order in orders])
        if isinstance(value,list) and len(value)>1:
            groups[value[1]].append(ranks[-1])
    print('Photo pairs',len(ranks),'detected',detected,'columns: gallery AI-before AI-after mixed-before mixed-after')
    for n in (1,5,30):
        print('top',n,(np.array(ranks)<=n).sum(axis=0))
    for i,rows in enumerate(groups.values()):
        print('Group',i+1,len(rows),'top 5',(np.array(rows)<=5).sum(axis=0))
    print('Model milliseconds p50 p95', np.round(np.percentile(times,[50,95]),2))
