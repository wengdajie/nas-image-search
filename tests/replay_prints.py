"""Replay private pairs/{queries,targets} style fixtures without publishing any images."""
from collections import Counter
import hashlib
from io import BytesIO
import json
from pathlib import Path
import sys
from time import perf_counter

import numpy as np
from PIL import Image

from app.matching import SearchIndex, SignatureBlock, signatures
from app.print_search import search_prints


def image(path):
    with Image.open(path) as im:
        return Image.alpha_composite(Image.new('RGBA', im.size, 'white'), im.convert('RGBA')).convert('RGB')


def main(root):
    rows, targets, blobs = [], {}, {}
    for split in ('holdout', 'pairs', 'verification'):
        folder = root/split
        for goal, _ in json.loads((folder/'links.json').read_bytes()).values():
            design = image(folder/'targets'/(goal+'.png'))
            key = hashlib.sha256(design.tobytes()).hexdigest()
            targets[goal] = key
            if key not in blobs:
                stream = BytesIO()
                design.save(stream, format='PNG')
                blobs[key] = stream.getvalue()
                rows.append(dict(path=key+'.png', id=key, format='PNG', search_features=signatures(design).tobytes()))
    index = SearchIndex.__new__(SearchIndex)
    index.blocks = {0: SignatureBlock(rows)}
    stats = Counter(designs=len(rows))
    elapsed = []
    folder = root/'holdout'
    for name, (goal, _) in json.loads((folder/'links.json').read_bytes()).items():
        rgb = image(folder/'queries'/(name+'.png'))
        reads = set()

        def read(identity):
            reads.add(identity)
            return blobs[identity]

        start = perf_counter()
        results, method = search_prints(index, rgb, root/'full'/'index', False, None, None, read, {})
        elapsed.append((perf_counter()-start)*1000)
        stats['queries'] += 1
        stats[method] += 1
        stats['recalled'] += targets[goal] in reads
        for n in (1, 5, 24):
            stats[f'top{n}'] += any(asset[1] == targets[goal] for asset, _ in results[:n])
    print(dict(stats), 'local ms p50/p95/p99', np.round(np.percentile(elapsed, [50,95,99]), 2))


if __name__ == '__main__':
    main(Path(sys.argv[1]))
