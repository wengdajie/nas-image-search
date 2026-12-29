"""Replay private pairs/{queries,targets} style fixtures without publishing any images."""
from collections import Counter
import hashlib
from io import BytesIO
import json
from pathlib import Path
from argparse import ArgumentParser
from time import perf_counter

import numpy as np
from PIL import Image

from app.matching import SearchIndex, SignatureBlock, signatures
from app.print_search import MAX_READS, search_prints


def image(path):
    with Image.open(path) as im:
        return Image.alpha_composite(Image.new('RGBA', im.size, 'white'), im.convert('RGBA')).convert('RGB')


def main(root, splits, compare):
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
    for split in splits:
        folder = root/split
        stats = [Counter(), Counter()]
        changes = Counter()
        elapsed = [[], []]
        links = json.loads((folder/'links.json').read_bytes())
        for j, (name, (goal, _)) in enumerate(links.items()):
            rgb = image(folder/'queries'/(name+'.png'))
            target = targets[goal]
            runs = {}
            # Alternate order to avoid rewarding the second run for warmer inputs.
            for trial in ((j % 2, 1 - j % 2) if compare else (0,)):
                reads = []

                def read(identity):
                    reads.append(identity)
                    return blobs[identity]

                start = perf_counter()
                results, method = search_prints(index, rgb, root/'full'/'index', False, None,
                                                None, read, {}, layout_trial=bool(trial))
                elapsed[trial].append((perf_counter()-start)*1000)
                assert len(reads) <= MAX_READS
                ids = [asset[1] for asset, _ in results]
                hits = dict(recalled=target in reads)
                for n in (1, 5, MAX_READS):
                    hits[f'top{n}'] = target in ids[:n]
                stats[trial].update(hits)
                stats[trial][method] += 1
                runs[trial] = (hits, ids)
            if compare:
                (base, before), (candidate, after) = runs[0], runs[1]
                for key in base:
                    changes[key+'_lost'] += base[key] and not candidate[key]
                    changes[key+'_gained'] += candidate[key] and not base[key]
                changes['other_added'] += len(set(after)-set(before)-{target})
                changes['other_removed'] += len(set(before)-set(after)-{target})
        for trial, times in enumerate(elapsed):
            if times:
                print(split, 'layout trial' if trial else 'default', len(rows), 'designs',
                      len(times), 'queries', dict(stats[trial]), 'local ms p50/p95/p99',
                      np.round(np.percentile(times, [50,95,99]), 2))
        if compare:
            print('paired changes', dict(changes))


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--both', action='store_true', help='also evaluate verification')
    parser.add_argument('--compare-layout', action='store_true', help='test smaller calibrated shifts')
    args = parser.parse_args()
    main(args.root, ('holdout', 'verification') if args.both else ('holdout',), args.compare_layout)
