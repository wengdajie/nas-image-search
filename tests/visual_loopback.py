"""Run from the checkout with a real pilot snapshot. Never contacts the NAS."""
from argparse import ArgumentParser
import importlib.util
import json
from visual_engine.manifest import ID
from pathlib import Path
import secrets
from threading import Thread
from time import perf_counter
import numpy as np
from PIL import Image
from waitress import create_server

from visual_engine.encoder import Encoder
from visual_engine.index import Catalog
from visual_engine.service import create_app


def design_id(entry):
    return entry[0] if isinstance(entry,list) else entry


def test(directory, device, detail, product, models, photos, exclude_pairs, prior_thumbs=None):
    spec = importlib.util.spec_from_file_location('visual',Path.cwd()/'app'/'visual.py')
    visual = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(visual)
    encoder = Encoder(models or directory, device=device)
    catalog = Catalog(directory/'index',encoder,detail=detail,product=product)
    token = secrets.token_hex(32)
    server = create_server(create_app(encoder,catalog,token),host='127.0.0.1',port=0,threads=2)
    thread = Thread(target=server.run,daemon=True)
    thread.start()
    url = 'http://127.0.0.1:'+str(server.effective_port)
    client = visual.VisualClient(url,token)
    timings = []
    count = min(24,catalog.meta['distinct'])
    hits = 0
    try:
        for pos in np.linspace(0,catalog.meta['distinct']-1,count,dtype=int):
            key = catalog.ids[catalog.offsets[pos]].tobytes().hex()
            path = directory/'thumbs'/(key+'.png')
            if prior_thumbs and not path.exists():
                path = prior_thumbs/(key+'.png')
            with Image.open(path) as image:
                image.load()
                t = perf_counter()
                result = client.submit(image).result(timeout=3)
                timings.append((perf_counter()-t)*1000)
                assert result
                hits += int(next(iter(result))==key)
        print('Local HTTP exact top1',hits,'of',count,'ms p50/p95/max',np.round(np.percentile(timings,[50,95,100]),1))
        assert hits >= .95*count
        if photos:
            times = []
            labels = json.loads(photos.read_text('utf8'))
            prior = json.loads(exclude_pairs.read_text('utf8')) if exclude_pairs else {}
            expected = {design_id(v):None for v in [*labels.values(),*prior.values()]}
            for i,identity in enumerate(catalog.ids):
                key = identity.tobytes().hex()
                assert key not in labels
                if key in expected:
                    start = catalog.offsets[np.searchsorted(catalog.offsets,i,side='right')-1]
                    expected[key] = catalog.ids[start].tobytes().hex()
            assert None not in expected.values()
            reserved = {expected[design_id(v)] for v in prior.values()}
            reserved.update(expected[design_id(entry)] for key,entry in labels.items() if key in prior)
            ranks = []
            for key,entry in labels.items():
                design = expected[design_id(entry)]
                if design in reserved:
                    continue
                assert ID.fullmatch(key)
                with Image.open(photos.parent/'queries'/(key+'.png')) as image:
                    image.load()
                    start = perf_counter()
                    result = client.submit(image).result(timeout=3)
                    times.append(1000*(perf_counter()-start))
                assert result
                ranks.append(list(result).index(design)+1 if design in result else 999)
            assert ranks, 'All designs overlap prior evaluations'
            print('Excluded prior photos or duplicate designs', len(labels)-len(ranks))
            found = sum(rank<=5 for rank in ranks)
            print('Photos top1/top5/top30', [sum(rank<=n for rank in ranks) for n in (1,5,30)])
            print('Local HTTP photo top5',found,'of',len(times),'ms p50/p95/max',
                  np.round(np.percentile(times,[50,95,100]),1))
    finally:
        server.close()
        thread.join(timeout=2)
    image = Image.new('RGB',(120,180))
    result = {'items':[]}
    task = client.submit(image)
    assert task.result(timeout=3)=={}
    client.merge(task,result,None)
    assert result=={'items':[]} and client.submit(image) is None
    client.worker.shutdown()
    print('Offline fallback and cooldown passed')


if __name__ == '__main__':
    parser = ArgumentParser()
    parser.add_argument('directory', type=Path)
    parser.add_argument('--device',default='cpu')
    parser.add_argument('--detail',action='store_true')
    parser.add_argument('--product',action='store_true')
    parser.add_argument('--model-dir',type=Path)
    parser.add_argument('--pairs',type=Path)
    parser.add_argument('--prior-thumbs',type=Path,help='Older previews for IDs reused from the cache')
    parser.add_argument('--exclude-pairs',type=Path,
                        help='Exclude earlier queries and all equivalent indexed artwork')
    args = parser.parse_args()
    test(args.directory,args.device,args.detail,args.product,args.model_dir,args.pairs,args.exclude_pairs,args.prior_thumbs)
