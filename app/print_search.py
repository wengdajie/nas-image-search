"""Opt-in case-to-art search using the existing in-memory gallery signatures."""
import heapq
import io
from itertools import islice
from time import monotonic

import numpy as np
from PIL import Image

from visual_engine.layouts import Layouts
from visual_engine.product import faces
from visual_engine.print_core import align_many, face_tiles, tile
from .matching import _layout, _perceptual_hash, lower_colors

# Bound random thumbnail I/O independently of gallery size.
MAX_READS = 24
POOL = 384


def locate(rgb, directory, manual):
    if min(rgb.size) < 12:
        return [], 'missing'
    if manual:
        return [rgb], 'manual'
    try:
        calibrated = Layouts(directory).match(rgb)
    except (ValueError, TypeError, KeyError, OSError, AttributeError, OverflowError):
        calibrated = None
    if calibrated is not None:
        return [calibrated], 'layout'
    if .36 <= rgb.width / rgb.height <= .63:
        return [rgb], 'portrait'
    found = list(faces(rgb))
    return (found, 'edges') if found else ([], 'missing')


def make_query(face, *, calibrated=False):
    # Shift the visible lower windows together to tolerate small location
    # errors. Edge padding avoids artificial black stripes at the sides.
    canvas = np.asarray(face.resize((50, 100)))
    padded = Image.fromarray(np.pad(canvas, ((0, 0), (3, 3), (0, 0)), mode='edge'))
    gray = padded.convert('L')
    pairs = []
    # Smaller vertical shifts are an opt-in trial for known studio layouts.
    shift = 3 if calibrated else 4
    for y in (24 - shift, 24, 24 + shift):
        for x in (0, 3, 6):
            pairs.append(tuple(_perceptual_hash(gray.crop((left, y, left + 36, y + 72)))
                               for left in (x, x + 14)))
    colors = lower_colors(face)
    means = colors.reshape(2, 16, 3).mean(axis=1).astype(np.int16)
    return pairs, _layout(colors), means


def distance(block, query):
    pairs, layout, means = query
    scores = np.full(len(block.assets), 128, dtype=np.uint8)
    for left, right in pairs:
        hits = (np.bitwise_count(block.phashes[5] ^ left)
                + np.bitwise_count(block.phashes[6] ^ right))
        np.minimum(scores, hits, out=scores)
    scores = scores.astype(np.float32)
    for i in range(2):
        scores += np.bitwise_count(block.layout[:, i + 5] ^ layout[i])
        for channel in range(3):
            delta = block.means[channel, i + 5].astype(np.int16) - means[i, channel]
            scores += abs(delta) * np.float32(.015)
    return scores


def shortlist(index, detected, include, recent, *, calibrated=False):
    queries = [make_query(face, calibrated=calibrated) for face in detected]
    blocks, first_recent, changed = index.snapshot(recent)
    pool = []
    for key, block in blocks.items():
        # Skip blocks of square product photos before reading their hashes.
        if not len(block.assets) or (block.ratios[0, 0] > -160 and block.ratios[0].min() > -160):
            continue
        scores = distance(block, queries[0])
        for query in queries[1:]:
            np.minimum(scores, distance(block, query), out=scores)
        shadow = recent if key < first_recent and not changed.isdisjoint(block.assets.directories) else None
        if include or shadow:
            for i, asset in enumerate(block.assets):
                if (include and not include(asset)) or (shadow and asset[0] in shadow):
                    scores[i] = np.inf
        # Restrict to portrait artwork. Square product photos would otherwise
        # win by matching their own background, including the uploaded photo.
        scores[block.ratios[0] > -160] = np.inf
        n = min(POOL, len(scores))
        top = np.argpartition(scores, n - 1)[:n]
        if len(pool) == POOL:
            top = top[scores[top] < -pool[0][0]]
        for i in top:
            if np.isfinite(scores[i]):
                item = (-float(scores[i]), -key, -int(i))
                if len(pool) < POOL:
                    heapq.heappush(pool, item)
                elif item > pool[0]:
                    heapq.heapreplace(pool, item)
    seen = set()
    for _, key, slot in sorted(pool, reverse=True):
        block, i = blocks[-key], -slot
        stamp = (block.phashes[0, i], block.phashes[5, i], block.phashes[6, i],
                 block.means[:, 0, i].tobytes())
        if stamp not in seen:
            seen.add(stamp)
            yield block.assets[i]


def search_prints(index, rgb, directory, manual, include, recent, read, timing, *, layout_trial=False):
    start = monotonic()
    detected, method = locate(rgb, directory, manual)
    if not detected:
        return [], method
    refs = [view for face in detected if min(face.size) >= 8 for view in face_tiles(face)]
    if not refs:
        return [], 'missing'
    timing['print_locate'] = round(1000 * (monotonic() - start))
    candidates = shortlist(index, detected, include, recent, calibrated=layout_trial and method == 'layout')
    assets, tiles = [], []
    selected = list(islice(candidates, MAX_READS))
    reading = monotonic()
    timing['print_recall'] = round(1000 * (reading - start)) - timing['print_locate']
    for asset in selected:
        try:
            blob = read(asset[1])
            if blob:
                with Image.open(io.BytesIO(blob)) as img:
                    if img.width * img.height > 2_000_000:
                        continue
                    tiles.append(tile(img.convert('RGB')))
                    assets.append(asset)
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
    timing['print_reads'] = round(1000 * (monotonic() - reading))
    if not assets:
        return [], method
    scores = align_many(refs, np.stack(tiles))
    return [(assets[i], round(float(scores[i]) * 100, 2))
            for i in np.argsort(-scores, kind='stable') if scores[i] >= .55], method
