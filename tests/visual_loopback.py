"""Run from the checkout with a real pilot snapshot. Never contacts the NAS."""
from argparse import ArgumentParser
from concurrent.futures import Future
from types import SimpleNamespace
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


def test(directory, device, detail, product, models, photos, exclude_pairs, prior_thumbs=None,index=None,replays=()):
    spec = importlib.util.spec_from_file_location('visual',Path.cwd()/'app'/'visual.py')
    visual = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(visual)
    encoder = Encoder(models or directory, device=device)
    catalog = Catalog(index or directory/'index',encoder,detail=detail,product=product)
    token = secrets.token_hex(32)
    server = create_server(create_app(encoder,catalog,token),host='127.0.0.1',port=0,threads=2)
    thread = Thread(target=server.run,daemon=True)
    thread.start()
    url = 'http://127.0.0.1:'+str(server.effective_port)
    client = visual.VisualClient(url,token,catalog.meta['count'])
    timings = []
    count = min(24,catalog.meta['distinct'])
    hits = captures = 0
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
                screen = Image.new('RGB',(image.width+10,image.height+20),'#eeeeee')
                screen.paste(image,(5,10))
                candidates = client.submit(screen).result(timeout=3)
                captures += key in list(candidates)[:5]
        print('Simulated screenshot top5',captures,'of',count)
        print('Local HTTP exact top1',hits,'of',count,'ms p50/p95/max',np.round(np.percentile(timings,[50,95,100]),1))
        if hits < .95*count:
            raise RuntimeError('Exact match threshold missed')
        report = dict(indexed=catalog.meta['count'],exact=hits,exact_total=count,screen_top5=captures,
                      exact_p95=float(np.percentile(timings,95)))
        # Similarity alone must never turn a blank input into an identified design.
        blank = client.submit(Image.new('RGB',(120,240),'white')).result(timeout=3)
        if client.state['mode'] != 'joint' or blank:
            raise RuntimeError('Blank input check failed')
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
            replay = {}
            for path in replays:
                cases = json.loads(path.read_bytes())
                if replay.keys() & cases.keys():
                    raise ValueError('Duplicate replay cases')
                replay.update(cases)
            merged_hits = 0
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
                if key in replay:
                    local = replay.pop(key)['hits']
                    payload = dict(items=[dict(thumbnail='/api/thumb/'+i,score=s,evidence=e) for i,s,e in local])
                    task = Future()
                    task.set_result(result)
                    stub = SimpleNamespace(visual_assets=lambda ids:{i:dict(thumbnail='/api/thumb/'+i) for i in ids})
                    client.merge(task,payload,stub)
                    merged_hits += any(row['thumbnail'].endswith('/'+design) for row in payload['items'][:5])
                ranks.append(list(result).index(design)+1 if design in result else 999)
            if replay:
                raise ValueError('Unmatched replay queries')
            if replays:
                report['merged_top5'] = merged_hits
                print('Replayed gallery top5',merged_hits)
            assert ranks, 'All designs overlap prior evaluations'
            print('Excluded prior photos or duplicate designs', len(labels)-len(ranks))
            found = sum(rank<=5 for rank in ranks)
            report.update(total=len(times),photo_p95=float(np.percentile(times,95)),
                          **{f'top{n}':sum(rank<=n for rank in ranks) for n in (1,5,30)})
            print('Photos top1/top5/top30', [report[f'top{n}'] for n in (1,5,30)])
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
    return report


if __name__ == '__main__':
    parser = ArgumentParser()
    parser.add_argument('directory', type=Path)
    parser.add_argument('--device',default='cpu')
    parser.add_argument('--detail',action='store_true')
    parser.add_argument('--product',action='store_true')
    parser.add_argument('--model-dir',type=Path)
    parser.add_argument('--index',type=Path)
    parser.add_argument('--pairs',type=Path)
    parser.add_argument('--prior-thumbs',type=Path,help='Older previews for IDs reused from the cache')
    parser.add_argument('--exclude-pairs',type=Path,
                        help='Exclude earlier queries and all equivalent indexed artwork')
    parser.add_argument('--report',type=Path)
    parser.add_argument('--replay',action='append',type=Path,default=[])
    args = parser.parse_args()
    report = test(args.directory,args.device,args.detail,args.product,args.model_dir,args.pairs,args.exclude_pairs,args.prior_thumbs,args.index,args.replay)
    if args.report:
        args.report.write_text(json.dumps(report),encoding='utf8')
