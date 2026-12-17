"""Run from the checkout with a real pilot snapshot. Never contacts the NAS."""
from argparse import ArgumentParser
import importlib.util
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


def test(directory, device, detail):
    spec = importlib.util.spec_from_file_location('visual',Path.cwd()/'app'/'visual.py')
    visual = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(visual)
    encoder = Encoder(directory, device=device)
    catalog = Catalog(directory/'index',encoder,detail=detail)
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
            with Image.open(directory/'thumbs'/(key+'.png')) as image:
                image.load()
                t = perf_counter()
                result = client.submit(image).result(timeout=3)
                timings.append((perf_counter()-t)*1000)
                assert result
                hits += int(next(iter(result))==key)
        print('Local HTTP exact top1',hits,'of',count,'ms p50/p95/max',np.round(np.percentile(timings,[50,95,100]),1))
        assert hits >= .95*count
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
    args = parser.parse_args()
    test(args.directory,args.device,args.detail)
