"""Rank near-duplicate images using compact, crop-aware visual signatures."""

from itertools import groupby, islice

import numpy as np
from PIL import Image, ImageOps


VIEW_COUNT = 8
SIGNATURE = np.dtype([('bits', '<u8', 3), ('colors', 'u1', 48), ('ratio', '<i2')])
_frequency = np.arange(8)[:, None]
_DCT = np.cos(np.pi / 32 * _frequency * (np.arange(32) + 0.5))
_DCT[0] /= np.sqrt(2)
_CROP_PENALTY = np.array([0, .005, .024, .026, .026, .026, .026, .018], dtype=np.float32)


def _trim(image):
    pixels = np.asarray(image, dtype=np.int16)
    corners = pixels[[0, 0, -1, -1], [0, -1, 0, -1]]
    background = np.median(corners, axis=0).astype(np.int16)
    if np.count_nonzero(np.abs(corners - background).max(axis=1) <= 18) < 3:
        return image
    subject = (np.abs(pixels - background).max(axis=2) > 24)
    ys = np.flatnonzero(subject.sum(axis=1) >= max(2, image.width * .025))
    xs = np.flatnonzero(subject.sum(axis=0) >= max(2, image.height * .025))
    if not xs.size or not ys.size:
        return image
    bounds = (int(xs[0]), int(ys[0]), int(xs[-1] + 1), int(ys[-1] + 1))
    if bounds == (0, 0, image.width, image.height):
        return image
    if bounds[2] - bounds[0] < image.width * .55 or bounds[3] - bounds[1] < image.height * .55:
        return image
    return image.crop(bounds)


def _crop(image, fraction, x=.5, y=.5):
    width = max(1, round(image.width * fraction))
    height = max(1, round(image.height * fraction))
    left = round((image.width - width) * x)
    top = round((image.height - height) * y)
    return image.crop((left, top, left + width, top + height))


def _pack(bits):
    return np.packbits(bits).view('<u8')[0]


def _describe(image):
    gray = image.convert('L')
    pixels = np.asarray(gray.resize((32, 32), Image.Resampling.LANCZOS), dtype=np.float64)
    spectrum = (_DCT @ pixels @ _DCT.T).ravel()
    median = np.median(spectrum[1:])
    p_hash = spectrum > median + .015
    p_hash[0] = False
    horizontal = np.asarray(gray.resize((9, 8), Image.Resampling.LANCZOS), dtype=np.int16)
    vertical = np.asarray(gray.resize((8, 9), Image.Resampling.LANCZOS), dtype=np.int16)
    rgb = np.asarray(image.resize((4, 4), Image.Resampling.BOX))
    bits = (_pack(p_hash), _pack(np.diff(horizontal, axis=1) > 1),
            _pack(np.diff(vertical, axis=0) > 1))
    return bits, rgb.ravel(), round(512 * np.log2(image.width / image.height))


def _search_canvas(image):
    # Cap the working canvas for tall or narrow artwork while keeping proportions.
    if image.height > 180 or image.width > 180:
        image = ImageOps.contain(image, (180, 180), Image.Resampling.LANCZOS)
    return image


def signatures(image):
    image = _search_canvas(image)
    trimmed = _trim(image)
    views = [image, trimmed, _crop(image, .72)]
    views.extend(_crop(image, .72, x, y) for x, y in ((0, 0), (1, 0), (0, 1), (1, 1)))
    views.append(_crop(image, .86))
    result = np.empty(VIEW_COUNT, dtype=SIGNATURE)
    result[0] = _describe(image)
    result[1] = result[0] if trimmed is image else _describe(trimmed)
    for index in range(2, VIEW_COUNT):
        result[index] = _describe(views[index])
    return result


def _query_views(image):
    image = _search_canvas(image)
    trimmed = _trim(image)
    views = [(image, 0), (ImageOps.mirror(image), .028)]
    if trimmed is not image:
        views.extend(((trimmed, .003), (ImageOps.mirror(trimmed), .031)))
    query = np.array([_describe(view) for view, _ in views], dtype=SIGNATURE)
    return query, [penalty for _, penalty in views]


def _shortlist(distances, size):
    if len(distances) <= size:
        return np.arange(len(distances))
    return np.argpartition(distances, size - 1)[:size]


class SignatureBlock:
    def __init__(self, rows):
        self.assets = []
        blocks = []
        for row in rows:
            self.assets.append((row['path'], row['id'], row['format']))
            blocks.append(row['search_features'])
        data = np.frombuffer(b''.join(blocks), dtype=SIGNATURE).reshape(-1, VIEW_COUNT)
        self.bits = np.ascontiguousarray(data['bits'].transpose(2, 0, 1))
        self.colors = np.ascontiguousarray(data['colors'])
        self.ratios = np.ascontiguousarray(data['ratio'])
        color_sum = self.colors.reshape(-1, VIEW_COUNT, 16, 3).sum(axis=2, dtype=np.uint16)
        self.means = np.ascontiguousarray((color_sum // 16).transpose(2, 0, 1), dtype=np.int16)

    @staticmethod
    def _shape(bits, query):
        phash = np.bitwise_count(bits[0] ^ query[0])
        horizontal = np.bitwise_count(bits[1] ^ query[1])
        vertical = np.bitwise_count(bits[2] ^ query[2])
        distance = phash.astype(np.float32) * (.44 / 63)
        distance += horizontal * np.float32(.16 / 64)
        distance += vertical * np.float32(.14 / 64)
        return distance

    def coarse(self, query):
        visual = self._shape(self.bits, query['bits'])
        mean = query['colors'].reshape(16, 3).mean(axis=0).astype(np.int16)
        gap = np.abs(self.means[0] - mean[0])
        gap += np.abs(self.means[1] - mean[1])
        gap += np.abs(self.means[2] - mean[2])
        visual += gap * np.float32(.12 / (3 * 255))
        visual += np.minimum(np.abs(self.ratios.astype(np.int32) - query['ratio']) * np.float32(.05 / 300), .05)
        visual += _CROP_PENALTY
        return visual.min(axis=1)

    def refine(self, indexes, queries, penalties):
        color = self.colors[indexes].astype(np.int16)
        ratio = self.ratios[indexes].astype(np.int32)
        bits = self.bits[:, indexes]
        best = np.full(len(indexes), np.inf, dtype=np.float32)
        for query, penalty in zip(queries, penalties):
            distance = self._shape(bits, query['bits'])
            color_gap = np.abs(color - query['colors']).mean(axis=2, dtype=np.float32)
            distance += color_gap * np.float32(.26 / 255)
            distance += np.minimum(np.abs(ratio - query['ratio']) * np.float32(.05 / 300), .05)
            distance += _CROP_PENALTY + penalty
            np.minimum(best, distance.min(axis=1), out=best)
        return [(self.assets[i], float(score)) for i, score in zip(indexes, best)]


# SQLite rowid ranges stay stable across scans. Only ranges touched by a committed
# mutation are replaced; an in-flight search keeps its immutable snapshot.
BLOCK_SIZE = 2048


class SearchIndex:
    def __init__(self, db, previous=None):
        self.versions = dict(db.execute('SELECT block,version FROM search_blocks'))
        self.blocks = dict(previous.blocks) if previous is not None else {}
        fields = 'SELECT rowid,path,id,format,search_features FROM assets'
        valid = 'error IS NULL AND search_features IS NOT NULL'
        if previous is None:
            rows = db.execute(f'{fields} NOT INDEXED WHERE {valid} ORDER BY rowid')
            for key, group in groupby(rows, key=lambda row: row[0] // BLOCK_SIZE):
                self.blocks[key] = SignatureBlock(group)
        else:
            for key, revision in self.versions.items():
                if previous.versions.get(key) == revision:
                    continue
                rows = db.execute(f'{fields} WHERE rowid>=? AND rowid<? AND {valid} ORDER BY rowid',
                                  (key * BLOCK_SIZE, (key + 1) * BLOCK_SIZE))
                block = SignatureBlock(rows)
                if block.assets:
                    self.blocks[key] = block
                else:
                    self.blocks.pop(key, None)

    def search(self, image, limit, include=None, recent=None):
        if (not self.blocks and not recent) or limit <= 0:
            return []
        queries, penalties = _query_views(image)
        count = max(limit * 4, 160)
        candidates = [[] for _ in queries]
        blocks = self.blocks.copy()
        first_recent = max(blocks, default=-1) + 1
        if recent:
            rows = (r for r in recent.values() if r['search_features'] is not None)
            key = first_recent
            while batch := list(islice(rows, BLOCK_SIZE)):
                blocks[key] = SignatureBlock(batch)
                key += 1
        for key, block in blocks.items():
            shadowed = recent if key < first_recent else None
            eligible = (np.flatnonzero([(not include or include(a)) and (not shadowed or a[0] not in shadowed)
                                        for a in block.assets]) if include or shadowed else None)
            if eligible is not None and not eligible.size:
                continue
            for query, pool in zip(queries, candidates):
                scores = block.coarse(query)
                distances = scores[eligible] if eligible is not None else scores
                top = _shortlist(distances, count)
                indexes = eligible[top] if eligible is not None else top
                pool.append((scores[indexes], key * BLOCK_SIZE + indexes))
        selected = []
        for pool in candidates:
            if pool:
                scores = np.concatenate([part[0] for part in pool])
                indexes = np.concatenate([part[1] for part in pool])
                selected.extend(indexes[_shortlist(scores, count)])
        ranked = []
        for key, group in groupby(np.unique(selected).astype(np.int64), key=lambda row: row // BLOCK_SIZE):
            local = np.fromiter(group, dtype=np.int64) % BLOCK_SIZE
            ranked.extend(blocks[key].refine(local, queries, penalties))
        ranked.sort(key=lambda pair: (pair[1], pair[0][0]))
        return [(asset, max(0, round(100 * (1 - distance), 1))) for asset, distance in ranked[:limit]]
