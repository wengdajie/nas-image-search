"""Single-thread, in-memory search comparison. No gallery database or network required."""
import argparse
import hashlib
import json
from pathlib import Path
from time import perf_counter_ns
from types import SimpleNamespace

import numpy as np
from PIL import Image

from app import matching as m
from search_quality import artwork, thumbnail, variants


def rank_baseline(pilot=None):
    """Record the complete ordered (asset, score) transcript, not just top hits."""
    if pilot:
        folder = Path(pilot) / 'holdout'
        labels = json.loads((folder / 'links.json').read_text('utf8'))
        def rgb(path):
            with Image.open(path) as source:
                image = source.convert('RGBA')
            result = Image.new('RGB', image.size, 'white')
            result.paste(image, mask=image.getchannel('A'))
            return result
        assets = [(p.stem, rgb(p)) for p in sorted((folder/'targets').glob('*.png'))]
        queries = [(v[0], rgb(folder/'queries'/(k+'.png'))) for k, v in sorted(labels.items())]
    else:
        assets = [(str(i), thumbnail(artwork(i))) for i in range(500)]
        queries = [(str(i), thumbnail(image)) for i in range(80) for _, image in variants(i, artwork(i))]
    rows = [dict(path=name, id=hashlib.sha256(name.encode()).hexdigest(), format='png',
                 search_features=m.signatures(image).tobytes()) for name, image in assets]
    index = m.SearchIndex.__new__(m.SearchIndex)
    index.blocks = {i//50:m.SignatureBlock(rows[i:i+50]) for i in range(0, len(rows), 50)}
    digest = hashlib.sha256()
    ranks = []
    for goal, image in queries:
        hits = [(a[0], score) for a, score in index.search(image, 30)]
        digest.update(json.dumps(hits).encode())
        ranks.append(next((i for i, (key, _) in enumerate(hits, 1) if key == goal), 999))
    print('queries', len(queries), 'top1/5/30', [sum(i <= k for i in ranks) for k in (1,5,30)],
          'transcript', digest.hexdigest())


def exact_replay(pilot):
    """Index real signatures, with copies in separate export directories."""
    targets = []
    for sub in ('pairs', 'verification', 'holdout'):
        for path in sorted((Path(pilot)/sub/'targets').glob('*.png')):
            with Image.open(path) as source:
                image = source.convert('RGBA')
            rgb = Image.new('RGB', image.size, 'white')
            rgb.paste(image, mask=image.getchannel('A'))
            targets.append(rgb)
    if not targets:
        raise ValueError("No original images in the pilot")
    features = [m.signatures(t).tobytes() for t in targets]
    n = max(m.BLOCK_SIZE * 2, len(features))
    rows = [dict(path=f'export/{i}.png', id=hashlib.sha256(str(i).encode()).hexdigest(),
                 format='PNG', search_features=features[i % len(features)]) for i in range(n)]
    index = m.SearchIndex.__new__(m.SearchIndex)
    index.blocks = {i//m.BLOCK_SIZE:m.SignatureBlock(rows[i:i+m.BLOCK_SIZE])
                    for i in range(0,n,m.BLOCK_SIZE)}
    index._prepare_exact(None, set())
    shards = index.exact_shards
    assert shards
    hits = 0
    for i, image in enumerate(targets):
        index.exact_shards = None
        before = index.search(image, 60, original=True, minimum=94.5)
        index.exact_shards = shards
        after = index.search(image, 60, original=True, minimum=94.5)
        assert after == before
        hits += any(a[0] == rows[i]['path'] for a, score in after)
    print('exact queries', len(targets), 'identical ordered results, targets found', hits)


def performance(count, repeats):
    # Allocate only real first-view keys for unrelated rows. One fully populated
    # block exercises the normal pixel preprocessing and collision checks.
    rng = np.random.default_rng(314159)
    query = thumbnail(artwork(177))
    sig = m.signatures(query)
    bank = rng.integers(0, 2**64, count, dtype=np.uint64)
    block = m.BLOCK_SIZE
    if count < block or repeats < 1:
        raise ValueError("count must be >=2048 and repeats >=1")
    index = m.SearchIndex.__new__(m.SearchIndex)
    index.blocks = {i//block:SimpleNamespace(assets=range(len(bank[i:i+block])),
                                           phashes=bank[None, i:i+block])
                    for i in range(0, count, block)}
    data = np.repeat(sig[None], block, axis=0)
    data['bits'][:, 0, 0] = bank[:block]
    data[0] = sig
    meta = [(str(i), f'{i:064x}', 'png') for i in range(block)]
    index.blocks[0] = m.SignatureBlock([], metadata=meta, data=data)
    start = perf_counter_ns()
    index._prepare_exact(None, set())
    shards = index.exact_shards
    assert shards, 'GALLERY_FAST_ORIGINAL must be enabled'
    print('rows', count, 'build_ms', round((perf_counter_ns()-start)/1e6, 2),
          'shard_bytes', sum(x.nbytes for pair in shards.values() for x in pair))
    for stage in ('lookup', 'search'):
        samples = [[], []]
        for i in range(repeats+4):
            key = bank[rng.integers(block, count)] if count > block else sig[0]['bits'][0]
            results = []
            for enabled in (i%2, 1-i%2):
                index.exact_shards = shards if enabled else None
                t = perf_counter_ns()
                if stage == 'lookup':
                    result = list(index._exact_candidates(index.blocks, len(index.blocks), key))
                else:
                    result = index.search(query, 60, original=True)
                duration = (perf_counter_ns()-t)/1e6
                if i >= 4:
                    samples[enabled].append(duration)
                results.append(result)
            assert results[0] == results[1] and results[0]
        print(stage, 'scan/index ms p50,p95', np.round(np.percentile(samples, [50,95], axis=1).T, 4).tolist())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pilot')
    parser.add_argument('--count', type=int, default=826136)
    parser.add_argument('--repeats', type=int, default=120)
    args = parser.parse_args()
    performance(args.count, args.repeats)
    rank_baseline()
    if args.pilot:
        rank_baseline(args.pilot)
        exact_replay(args.pilot)
