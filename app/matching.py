"""Rank near-duplicate images using compact, crop-aware visual signatures."""

from bisect import bisect_left, bisect_right
import hashlib
import json
import os
from array import array
from sys import intern
from tempfile import NamedTemporaryFile
from time import perf_counter
from itertools import groupby, islice

import numpy as np
from PIL import Image, ImageOps


VIEW_COUNT = 8
SIGNATURE = np.dtype([('bits', '<u8', 3), ('colors', 'u1', 48), ('ratio', '<i2')])
_frequency = np.arange(8)[:, None]
_DCT = np.cos(np.pi / 32 * _frequency * (np.arange(32) + 0.5))
_DCT[0] /= np.sqrt(2)
_CROP_PENALTY = np.array([0, .005, .024, .026, .026, .026, .026, .018], dtype=np.float32)


def _trim(image, minimum_fraction=.55):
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
    if bounds[2] - bounds[0] < image.width * minimum_fraction or bounds[3] - bounds[1] < image.height * minimum_fraction:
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


def _perceptual_hash(gray):
    pixels = np.asarray(gray.resize((32, 32), Image.Resampling.LANCZOS), dtype=np.float64)
    spectrum = (_DCT @ pixels @ _DCT.T).ravel()
    median = np.median(spectrum[1:])
    p_hash = spectrum > median + .015
    p_hash[0] = False
    return _pack(p_hash)


def _color_grid(image):
    return np.asarray(image.resize((4, 4), Image.Resampling.BOX)).ravel()


def lower_colors(image):
    # These are precisely the two lower corner views of signatures().
    canvas = _search_canvas(image)
    return np.stack([_color_grid(_crop(canvas, .72, x, 1)) for x in (0, 1)])


def _describe(image):
    gray = image.convert('L')
    horizontal = np.asarray(gray.resize((9, 8), Image.Resampling.LANCZOS), dtype=np.int16)
    vertical = np.asarray(gray.resize((8, 9), Image.Resampling.LANCZOS), dtype=np.int16)
    bits = (_perceptual_hash(gray), _pack(np.diff(horizontal, axis=1) > 1),
            _pack(np.diff(vertical, axis=0) > 1))
    return bits, _color_grid(image), round(512 * np.log2(image.width / image.height))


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
    trimmed = _trim(image, minimum_fraction=.18)
    views = [(image, 0), (ImageOps.mirror(image), .028)]
    if trimmed is not image:
        views.extend(((trimmed, .003), (ImageOps.mirror(trimmed), .031)))
    query = np.array([_describe(view) for view, _ in views], dtype=SIGNATURE)
    return query, [penalty for _, penalty in views]


def _shortlist(distances, size):
    if len(distances) <= size:
        return np.arange(len(distances))
    return np.argpartition(distances, size - 1)[:size]


def _edge_sample(bits):
    # Two separated rows from each gradient, interleaved in a 32-bit word.
    h, v = bits[..., 1], bits[..., 2]
    return (((h >> 8) & 255) | ((h >> 32) & 65280) |
            (((v >> 16) & 255) << 16) | (((v >> 48) & 255) << 24)).astype(np.uint32)


def _layout(colors):
    tone = colors.reshape(*colors.shape[:-1],16,3).sum(axis=-1,dtype=np.uint16)
    return np.packbits(tone > tone.mean(axis=-1,keepdims=True),axis=-1).view('<u2')[...,0]


def _quadrants(colors):
    rgb = colors.reshape(*colors.shape[:-1],2,2,2,2,3).sum(axis=(-4,-2),dtype=np.uint16) // 4
    return ((rgb[...,0] & 224) | ((rgb[...,1] & 224) >> 3) | (rgb[...,2] >> 6)).astype('u1')


_PALETTE = np.array([[(i & 224)+16, ((i & 28)<<3)+16, ((i & 3)<<6)+32] for i in range(256)],dtype=np.int16)


# A parallel array for filename search, 24 bytes per asset. Existing signature
# packs stay compatible and the extra columns never enter the image ranker.
DETAILS = np.dtype([('mtime','i8'),('added','i8'),('width','i4'),('height','i4')])


class BlockAssets:
    details = None

    def gallery_row(self, slot):
        mtime,added,width,height = self.details[slot].tolist()
        return (*self[slot],mtime,added,width or None,height or None)

    def __init__(self, metadata):
        # Chinese paths often repeat a long directory name. Keep one byte
        # buffer per block and materialize strings only for returned assets.
        self.directories = {}
        self.parents = array('H')
        self.names = bytearray()
        self.offsets = array('I', [0])
        for path, _, _ in metadata:
            parent, _, name = path.rpartition('/')
            self.parents.append(self.directories.setdefault(parent, len(self.directories)))
            self.names.extend(name.encode('utf-8'))
            self.offsets.append(len(self.names))
        self.prefixes = [name + '/' if name else '' for name in self.directories]
        # A one-byte code replaces a Python pointer per file. Preserve arbitrary
        # format strings from older packs, even if there are more than 256.
        codes = dict.fromkeys(intern(row[2]) for row in metadata)
        self.format_names = tuple(codes)
        codes = {name: i for i, name in enumerate(self.format_names)}
        self.format_codes = array('B' if len(codes) <= 256 else 'H',
                                  (codes[row[2]] for row in metadata))
        try:
            self.identities = memoryview(bytes.fromhex(''.join(row[1] for row in metadata)))
            if any(len(row[1]) != 64 for row in metadata) or len(self.identities) != 32 * len(metadata):
                raise ValueError
        except ValueError:
            self.identities = [row[1] for row in metadata]

    def __len__(self):
        return len(self.format_codes)

    @property
    def formats(self):
        return map(self.format_names.__getitem__, self.format_codes)

    def path(self, index):
        start = self.offsets[index]
        end = self.offsets[index + 1]
        return self.prefixes[self.parents[index]] + self.names[start:end].decode('utf-8')

    def __iter__(self):
        return (self[i] for i in range(len(self)))

    def __getitem__(self, index):
        identity = (self.identities[32 * index:32 * (index + 1)].hex()
                    if isinstance(self.identities, memoryview) else self.identities[index])
        return self.path(index), identity, self.format_names[self.format_codes[index]]


class SignatureBlock:
    def __init__(self, rows, *, metadata=None, data=None):
        if metadata is None:
            metadata = [(row['path'], row['id'], row['format']) for row in rows]
            data = np.frombuffer(b''.join(row['search_features'] for row in rows), dtype=SIGNATURE).reshape(-1, VIEW_COUNT)
        self.assets = BlockAssets(metadata)
        if isinstance(self.assets.identities, memoryview):
            keys = np.frombuffer(self.assets.identities, dtype='>u4')[::8]
            self.id_order = np.argsort(keys).astype(np.uint16)
            self.id_keys = keys[self.id_order].astype(np.uint32, copy=False)
        self.bits = data['bits'].transpose(2, 1, 0)
        self.phashes = np.ascontiguousarray(self.bits[0])
        self.colors = data['colors']
        self.ratios = np.ascontiguousarray(data['ratio'].T)
        color_sum = self.colors.reshape(-1, VIEW_COUNT, 16, 3).sum(axis=2, dtype=np.uint16)
        self.means = np.ascontiguousarray((color_sum // 16).transpose(2, 1, 0), dtype=np.uint8)
        # Ten bytes per view keep broad similarity queries off random NAS pages.
        self.layout = _layout(self.colors)
        self.edges = _edge_sample(data['bits'])
        self.palette = _quadrants(self.colors)

    @staticmethod
    def _shape(bits, query):
        phash = np.bitwise_count(bits[0] ^ query[0])
        horizontal = np.bitwise_count(bits[1] ^ query[1])
        vertical = np.bitwise_count(bits[2] ^ query[2])
        distance = phash.astype(np.float32) * (.44 / 63)
        distance += horizontal * np.float32(.16 / 64)
        distance += vertical * np.float32(.14 / 64)
        return distance

    def coarse(self, query, mean):
        # The gradients live on disk. Read them only after a global shortlist
        # has been assembled from the resident pHashes and color means.
        visual = np.bitwise_count(self.phashes ^ query['bits'][0]).astype(np.float32) * (.74 / 63)
        gap = np.abs(self.means[0] - mean[0])
        gap += np.abs(self.means[1] - mean[1])
        gap += np.abs(self.means[2] - mean[2])
        visual += gap * np.float32(.12 / (3 * 255))
        visual += np.minimum(np.abs(self.ratios.astype(np.int32) - query['ratio']) * np.float32(.05 / 300), .05)
        visual += _CROP_PENALTY[:, None]
        return visual

    def compact(self, indexes, queries, penalties):
        layout = self.layout[indexes]
        edges = self.edges[indexes]
        hashes = self.phashes[:, indexes].T
        colors = _PALETTE[self.palette[indexes]]
        ratios = self.ratios[:, indexes].T.astype(np.int32)
        best = np.full(len(indexes),np.inf,dtype=np.float32)
        for q, penalty in zip(queries, penalties):
            d = np.bitwise_count(hashes ^ q['bits'][0]) * np.float32(.36 / 63)
            d += np.bitwise_count(layout ^ _layout(q['colors'])) * np.float32(.12 / 16)
            d += np.bitwise_count(edges ^ _edge_sample(q['bits'])) * np.float32(.20 / 32)
            d += np.abs(colors - _PALETTE[_quadrants(q['colors'])]).mean(axis=(2,3,4),dtype=np.float32) * np.float32(.32/255)
            d += np.minimum(np.abs(ratios - q['ratio']) * np.float32(.05/300), .05)
            d += _CROP_PENALTY + penalty
            np.minimum(best,d.min(axis=1),out=best)
        return best

    def refine(self, indexes, queries, penalties, original):
        color = self.colors[indexes].astype(np.int16)
        ratio = self.ratios[:, indexes].T.astype(np.int32)
        bits = self.bits[:, :, indexes].transpose(0, 2, 1)
        best = np.full(len(indexes), np.inf, dtype=np.float32)
        for query, penalty in zip(queries, penalties):
            distance = self._shape(bits, query['bits'])
            color_gap = np.abs(color - query['colors']).mean(axis=2, dtype=np.float32)
            ratio_gap = np.abs(ratio - query['ratio'])
            distance += color_gap * np.float32(.26 / 255)
            if not original:
                # A consistent exposure change across patches is less significant than rearranged artwork.
                differences = (color-query['colors']).reshape(len(indexes),VIEW_COUNT,16,3)
                contrast = np.abs(differences-differences.mean(axis=2,keepdims=True,dtype=np.float32)).mean(axis=(2,3))
                distance += np.maximum(contrast - 10,0) * np.float32(.0014)
            distance += np.minimum(ratio_gap * np.float32(.05 / 300), .05)
            distance += _CROP_PENALTY + penalty
            if original:
                distance[:, 2:] += .016
                # A tightly matching indexed crop is strong evidence even
                # though the query does not contain the original borders.
                if int(query['bits'][0]).bit_count() >= 20 and np.ptp(query['colors'].reshape(16, 3), axis=0).max() >= 55:
                    close = (color_gap[:, 2:] <= 10) & (ratio_gap[:, 2:] <= 24)
                    distance[:, 2:] -= close * (_CROP_PENALTY[2:] + .016 - .009)
            if _mostly_solid(query):
                # Resize halos can change the hashes of a mostly solid color
                # block. Its color, shape ratio and uniformity still agree.
                colors = color[:, :2].reshape(-1, 2, 16, 3)
                solid = np.ptp(colors, axis=2).max(axis=2) <= 52
                close = solid & (color_gap[:, :2] <= 12) & (ratio_gap[:, :2] <= 36)
                solid_distance = .032 + color_gap[:, :2] * .0017 + ratio_gap[:, :2] * .00027
                distance[:, :2] = np.minimum(distance[:, :2], np.where(close, solid_distance, np.inf))
            np.minimum(best, distance.min(axis=1), out=best)
        return [(self.assets[i], float(score)) for i, score in zip(indexes, best)]

    def possible_originals(self, queries, penalties, cutoff, original, near):
        possible = np.zeros(len(self.assets), dtype=bool)
        for query, penalty in zip(queries, penalties):
            # A perceptual-hash distance alone can exceed the entire score
            # budget. Compare gradients and spatial colors only for survivors.
            view_cost = _CROP_PENALTY.copy()
            if original:
                view_cost[2:] = .009
            max_bits = np.floor((cutoff - view_cost - penalty) * (63 / .44))
            mismatches = np.bitwise_count(self.phashes ^ query['bits'][0])
            possible |= (mismatches <= max_bits[:, None]).any(axis=0)
            if not penalty and int(query['bits'][0]).bit_count() >= 20:
                # Keep a separate route into geometry verification for
                # compressed screenshots just outside the strict cutoff.
                views, indexes = np.nonzero(mismatches <= 12)
                if indexes.size:
                    mean = query['colors'].reshape(16, 3).mean(axis=0)
                    delta = np.abs(self.means[:, views, indexes] - mean[:, None]).mean(axis=0)
                    aspect = np.abs(self.ratios[views, indexes].astype(np.int32) - query['ratio'])
                    scores = mismatches[views, indexes] + delta / 6 + aspect / 40
                    for j in _shortlist(scores, 8):
                        if scores[j] <= 15:
                            near.append((float(scores[j]), int(indexes[j])))
            if _mostly_solid(query):
                mean = query['colors'].reshape(16, 3).mean(axis=0).astype(np.int16)
                gap = np.abs(self.means[:, :2] - mean[:, None, None]).sum(axis=0)
                ratio = np.abs(self.ratios[:2].astype(np.int32) - query['ratio'])
                possible |= ((gap <= 39) & (ratio <= 36)).any(axis=0)
        return np.flatnonzero(possible)


def _mostly_solid(query):
    tiles = query['colors'].reshape(16, 3)
    return np.ptp(tiles, axis=0).max() <= 52 and np.ptp(tiles.mean(axis=0)) >= 35


# SQLite rowid ranges stay stable across scans. Only ranges touched by a committed
# mutation are replaced; an in-flight search keeps its immutable snapshot.
BLOCK_SIZE = 2048
# Each immutable shard covers exactly the range representable by uint16 slots.
EXACT_BLOCKS = 65536 // BLOCK_SIZE


def _exact_shard(blocks, base):
    parts = [(k, blocks[k]) for k in range(base, base + EXACT_BLOCKS) if k in blocks]
    count = sum(len(block.assets) for _, block in parts)
    prefixes = np.empty(count, dtype=np.uint32)
    slots = np.empty(count, dtype=np.uint16)
    start = 0
    for k, block in parts:
        n = len(block.assets)
        prefixes[start:start+n] = block.phashes[0] >> 32
        slots[start:start+n] = np.arange(n, dtype=np.uint16) + (k - base) * BLOCK_SIZE
        start += n
    order = np.argsort(prefixes)
    keys = prefixes[order]
    # 1 KiB per shard bounds the binary search by the first byte of the hash.
    starts = np.searchsorted(keys, np.arange(256, dtype=np.uint32) << 24)
    offsets = np.append(starts, count).astype(np.uint32)
    return memoryview(keys), memoryview(slots[order]), memoryview(offsets)


class SearchIndex:
    exact_shards = None

    def __init__(self, db, previous=None, *, cache_dir=None, namespace='', progress=None):
        if previous is not None and previous.namespace != namespace:
            previous = None
        self.versions = dict(db.execute('SELECT block,version FROM search_blocks'))
        self.namespace = namespace
        self.cache_dir = cache_dir
        self.blocks = dict(previous.blocks) if previous is not None else {}
        if cache_dir:
            try:
                cache_dir.mkdir(exist_ok=True)
            except OSError:
                cache_dir = None
        if previous is None:
            keys = range(db.execute('SELECT coalesce(max(rowid),0) FROM assets').fetchone()[0] // BLOCK_SIZE + 1)
        else:
            keys = (k for k,v in self.versions.items() if previous.versions.get(k) != v)
        dirty = set()
        loaded = 0
        for key in keys:
            dirty.add(key - key % EXACT_BLOCKS)
            path = cache_dir / f'{key}.pack' if cache_dir else None
            version = f'1/{namespace}/{self.versions.get(key,0)}\n'.encode()
            block = None
            if path:
                try:
                    with path.open('rb') as stream:
                        if stream.readline(128) == version:
                            digest = stream.read(32)
                            header = stream.readline(32 * 1024**2)
                            meta = json.loads(header)
                            offset = stream.tell()
                            raw = stream.read(BLOCK_SIZE * VIEW_COUNT * SIGNATURE.itemsize + 1)
                            width = VIEW_COUNT * SIGNATURE.itemsize
                            if (len(meta) <= BLOCK_SIZE and len(raw) == len(meta) * width
                                    and hashlib.sha256(header + raw).digest() == digest):
                                shape = (len(meta), VIEW_COUNT)
                                if meta and os.name != 'nt':
                                    data = np.memmap(stream, dtype=SIGNATURE, mode='r', offset=offset, shape=shape)
                                else:
                                    data = np.frombuffer(raw, dtype=SIGNATURE).reshape(shape)
                                block = SignatureBlock((), metadata=meta, data=data)
                except (OSError, ValueError, TypeError):
                    pass
            if block is not None:
                self._load_details(key, block.assets)
            if block is None:
                rows = db.execute("""SELECT path,id,format,search_features,mtime,COALESCE(added_at,mtime),width,height
                                  FROM assets WHERE rowid>=? AND rowid<?
                                  AND error IS NULL AND search_features IS NOT NULL ORDER BY rowid""",
                                  (key * BLOCK_SIZE, (key + 1) * BLOCK_SIZE)).fetchall()
                block = SignatureBlock(rows)
                if path:
                    tmp = None
                    try:
                        with NamedTemporaryFile(dir=cache_dir, delete=False) as out:
                            tmp = out.name
                            out.write(version)
                            metadata = list(block.assets)
                            header = json.dumps(metadata, ensure_ascii=False).encode() + b'\n'
                            raw = b''.join(row['search_features'] for row in rows)
                            out.write(hashlib.sha256(header + raw).digest())
                            out.write(header)
                            offset = out.tell()
                            out.write(raw)
                        os.replace(tmp, path)
                        if block.assets and os.name != 'nt':
                            data = np.memmap(path, dtype=SIGNATURE, mode='r', offset=offset,
                                             shape=(len(block.assets), VIEW_COUNT))
                            block = SignatureBlock((), metadata=metadata, data=data)
                    except OSError:
                        cache_dir = None
                    finally:
                        if tmp and os.path.exists(tmp):
                            try:
                                os.unlink(tmp)
                            except OSError:
                                pass
                block.assets.details = np.fromiter(
                    ((r[4],r[5],r[6] or 0,r[7] or 0) for r in rows),DETAILS,count=len(rows))
                if block.assets:
                    self._save_details(key, block.assets)
            if block.assets:
                self.blocks[key] = block
            else:
                self.blocks.pop(key, None)
            loaded += len(block.assets)
            if progress and previous is None:
                progress(loaded)
        self._prepare_exact(previous, dirty)
        if progress:
            progress(sum(len(b.assets) for b in self.blocks.values()))

    def _prepare_exact(self, previous, dirty):
        # The table is optional and never persisted. Old snapshots remain usable
        # during refresh. Avoid allocating tables for tiny or very sparse ranges.
        self.exact_shards = {}
        self.exact_fallback = tuple(self.blocks)
        if os.getenv("GALLERY_FAST_ORIGINAL", "1").lower() in ("0", "no", "off", "false"):
            return
        prior = getattr(previous, 'exact_shards', None) or {}
        sizes = {}
        for key, block in self.blocks.items():
            base = key - key % EXACT_BLOCKS
            sizes[base] = sizes.get(base, 0) + len(block.assets)
        for base, size in sizes.items():
            if size < BLOCK_SIZE:
                continue
            if base in prior and base not in dirty:
                self.exact_shards[base] = prior[base]
            else:
                try:
                    self.exact_shards[base] = _exact_shard(self.blocks, base)
                except MemoryError:
                    break  # uncovered blocks use the original exhaustive check

        self.exact_fallback = tuple(k for k in self.blocks if k - k % EXACT_BLOCKS not in self.exact_shards)

    def _exact_candidates(self, blocks, first_recent, phash):
        prefix = int(phash) >> 32
        if self.exact_shards:
            fallback = list(self.exact_fallback)
            # Recent rows have synthetic, consecutive keys not in the snapshot.
            fallback.extend(range(first_recent, first_recent + len(blocks) - len(self.blocks)))
        else:
            fallback = blocks
        bucket = prefix >> 24
        for base, (keys, slots, offsets) in (self.exact_shards or {}).items():
            end = offsets[bucket + 1]
            start = bisect_left(keys, prefix, offsets[bucket], end)
            if start == end or keys[start] != prefix:
                continue
            stop = bisect_right(keys, prefix, start, end)
            if stop - start > 256:
                # Common hashes are cheaper to scan with vector operations.
                fallback.extend(k for k in range(base, base + EXACT_BLOCKS) if k in self.blocks)
                continue
            for slot in slots[start:stop]:
                offset, i = divmod(slot, BLOCK_SIZE)
                key = base + offset
                if blocks[key].phashes[0, i] == phash:
                    yield key, i
        for key in fallback:
            for i in np.flatnonzero(blocks[key].phashes[0] == phash):
                yield key, i

    def locate(self, ids):
        """Resolve external hints only against this gallery's resident IDs."""
        keys = np.array([int(identity[:8], 16) for identity in ids], dtype=np.uint32)
        for block in self.blocks.values():
            if not isinstance(block.assets.identities, memoryview):
                continue
            pos = np.searchsorted(block.id_keys, keys)
            mask = np.flatnonzero(block.id_keys[pos.clip(max=len(block.id_keys)-1)] == keys)
            for j in mask:
                cursor = pos[j]
                # Prefixes route the lookup only. Multiple IDs can share one.
                while cursor < len(block.id_keys) and block.id_keys[cursor] == keys[j]:
                    i = int(block.id_order[cursor])
                    asset = block.assets[i]
                    if asset[1] == ids[j]:
                        yield j, block, i, asset
                        break
                    cursor += 1

    def _detail_digest(self, key, assets, payload):
        token = f'gallery-v1/{self.namespace}/{key}/{self.versions.get(key,0)}'.encode()
        checksum = hashlib.sha256(token)
        checksum.update(assets.identities)
        checksum.update(payload)
        return checksum.digest()

    def _load_details(self, key, assets):
        if not self.cache_dir or not isinstance(assets.identities,memoryview):
            return
        length = len(assets)*DETAILS.itemsize
        try:
            with (self.cache_dir/f'{key}.dates').open('rb') as stream:
                digest = stream.read(32)
                payload = stream.read(length+1)
            if len(payload)==length and digest==self._detail_digest(key,assets,payload):
                assets.details = np.frombuffer(payload,dtype=DETAILS)
        except OSError:
            pass

    def _save_details(self, key, assets):
        if not self.cache_dir or not isinstance(assets.identities,memoryview):
            return
        tmp = None
        try:
            payload = assets.details.tobytes()
            with NamedTemporaryFile(dir=self.cache_dir, delete=False) as stream:
                tmp = stream.name
                stream.write(self._detail_digest(key,assets,payload))
                stream.write(payload)
            os.replace(tmp,self.cache_dir/f'{key}.dates')
        except OSError:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def warm_gallery(self, db):
        """Join old packs to one sequential catalog read, never 800k disk seeks."""
        pending = [(k,b.assets) for k,b in self.blocks.items() if b.assets.details is None]
        if not pending:
            return
        db.execute('BEGIN')
        if self.versions != dict(db.execute('SELECT block,version FROM search_blocks')):
            return
        # Repair isolated evictions from a bounded range, without reading the
        # full catalog or loading the large signature BLOBs into Python.
        if len(pending)<=8:
            for key,assets in pending:
                rows = db.execute("""SELECT id,mtime,COALESCE(added_at,mtime),width,height
                    FROM assets WHERE rowid>=? AND rowid<? AND error IS NULL
                    AND search_features IS NOT NULL ORDER BY rowid""",
                    (key*BLOCK_SIZE,(key+1)*BLOCK_SIZE)).fetchall()
                if len(rows)==len(assets) and all(r[0]==assets[i][1] for i,r in enumerate(rows)):
                    assets.details = np.fromiter(((mt,added,w or 0,h or 0) for _,mt,added,w,h in rows),
                                                 dtype=DETAILS,count=len(rows))
                    self._save_details(key,assets)
            db.rollback()
            return
        count = db.execute('SELECT indexed FROM asset_counts WHERE id=1').fetchone()[0]
        if not 0 < count <= 1_200_000:
            return
        rows = db.execute("""SELECT id,mtime,COALESCE(added_at,mtime),width,height
                             FROM asset_catalog NOT INDEXED WHERE error IS NULL""")
        records = np.fromiter(((bytes.fromhex(key),(mt,added,w or 0,h or 0))
                               for key,mt,added,w,h in rows),
                              dtype=[('id','V32'),('detail',DETAILS)],count=count)
        db.rollback()
        order = records['id'].argsort()
        keys = records['id'][order]
        for key,assets in pending:
            if not isinstance(assets.identities,memoryview):
                continue
            ids = np.frombuffer(assets.identities,dtype='V32')
            slots = keys.searchsorted(ids)
            if np.all(slots<count) and np.array_equal(keys[slots],ids):
                assets.details = records['detail'][order[slots]]
                self._save_details(key,assets)

    def local_order(self, image, ids, metadata=None):
        """Use resident thumbnail palettes to prioritize geometrically plausible crops."""
        if len(ids) < 12:
            return ids
        q = np.array([_describe(_search_canvas(image))],dtype=SIGNATURE)[0]
        query = q['colors'].reshape(16,3).astype(np.float32)
        mean = query.mean(axis=0)
        spread = query.std(axis=0)
        costs = np.full(len(ids), np.inf)
        for j,block,i,asset in self.locate(ids):
            if metadata is not None:
                metadata[ids[j]] = asset
            rgb = _PALETTE[block.palette[i]].reshape(VIEW_COUNT,4,3)
            delta = np.abs(block.means[:,:,i].T - mean)
            chroma = block.means[:,:,i].T - mean
            tone = np.abs(chroma - chroma.mean(axis=1,keepdims=True)).mean(axis=1)
            texture = np.abs(rgb.std(axis=1) - spread).mean(axis=1)
            shape = np.bitwise_count(block.phashes[:,i] ^ q['bits'][0])
            costs[j] = (delta.mean(axis=1) + tone + .45*texture + .7*shape).min()
        # Keep strong geometry-only candidates for recolored or occluded designs.
        by_color = [ids[i] for i in np.argsort(costs,kind='stable') if np.isfinite(costs[i])]
        return list(dict.fromkeys(by_color[:3]+ids[:2]+by_color[:7]+ids[:8]+by_color[:12]+ids))

    def snapshot(self, recent):
        """Overlay the live delta without changing the published blocks."""
        blocks = self.blocks.copy()
        first_recent = max(blocks, default=-1) + 1
        changed_dirs = {path.rpartition('/')[0] for path in recent} if recent else set()
        if recent:
            rows = (r for r in recent.values() if r['search_features'] is not None)
            key = first_recent
            while batch := list(islice(rows, BLOCK_SIZE)):
                blocks[key] = SignatureBlock(batch)
                key += 1
        return blocks, first_recent, changed_dirs

    def search(self, image, limit, include=None, recent=None, *, original=False, minimum=None,
               timing=None):
        if (not self.blocks and not recent) or limit <= 0:
            return []
        start = perf_counter()
        queries, penalties = _query_views(image)
        if timing is not None:
            timing['query_features'] = round((perf_counter() - start) * 1000, 3)
        if not original and minimum is None:
            # Mirrored prints are as useful as direct matches in similarity mode.
            penalties = [min(p,.012) for p in penalties]
        blocks, first_recent, changed_dirs = self.snapshot(recent)
        if original:
            bits, colors, ratio = queries[0]
            if int(bits[0]).bit_count() >= 10 and np.ptp(colors.reshape(16, 3), axis=0).max() >= 30:
                exact = []
                lookup_start = perf_counter()
                for key, i in self._exact_candidates(blocks, first_recent, bits[0]):
                    block = blocks[key]
                    shadowed = recent if key < first_recent else None
                    if (block.ratios[0, i] == ratio and np.array_equal(block.bits[:, 0, i], bits)
                            and np.array_equal(block.colors[i, 0], colors)):
                        asset = block.assets[i]
                        if (not shadowed or asset[0] not in shadowed) and (not include or include(asset)):
                            exact.append(asset)
                    if len(exact) > limit * 2:
                        exact.sort()
                        del exact[limit:]
                if timing is not None:
                    timing['exact_lookup'] = round((perf_counter() - lookup_start) * 1000, 3)
                if exact:
                    return [(asset, 100.) for asset in sorted(exact)[:limit]]
        count = max(limit * 8, 256)
        compact = not original and minimum is None and len(blocks)>8 and not _mostly_solid(queries[0])
        means = [q['colors'].reshape(16,3).mean(axis=0).astype(np.int16) for q in queries]
        canvas = _search_canvas(image)
        rotations = [_describe(canvas.transpose(op)) for op in
                     (Image.Transpose.ROTATE_90, Image.Transpose.ROTATE_180, Image.Transpose.ROTATE_270)]
        rotated_hits = [[] for _ in rotations]
        candidates = [[] for _ in queries]
        full_candidates = [[] for _ in queries]
        cutoff = (100 - minimum + .051) / 100 if minimum is not None else None
        ranked = []
        near = []
        for key, block in blocks.items():
            shadowed = recent if key < first_recent else None
            if shadowed and changed_dirs.isdisjoint(block.assets.directories):
                shadowed = None
            eligible = None
            if cutoff is not None:
                block_near = []
                eligible = block.possible_originals(queries, penalties, cutoff, original, block_near)
                for score, i in block_near:
                    if ((not shadowed or block.assets.path(i) not in shadowed)
                            and (not include or include(block.assets[i]))):
                        near.append((score, key * BLOCK_SIZE + i))
                remaining = eligible if not (include or shadowed) else [
                    i for i in eligible if (not shadowed or block.assets.path(i) not in shadowed)
                    and (not include or include(block.assets[i]))]
                if len(remaining):
                    ranked.extend((asset, score) for asset, score in
                                  block.refine(np.asarray(remaining), queries, penalties, original)
                                  if score <= cutoff)
                    if len(ranked) > limit * 4:
                        ranked.sort(key=lambda pair: (pair[1], pair[0][0]))
                        del ranked[limit:]
                eligible = None
            elif include:
                eligible = np.flatnonzero([(not shadowed or a[0] not in shadowed) and include(a)
                                          for a in block.assets])
            elif shadowed:
                eligible = np.flatnonzero([block.assets.path(i) not in shadowed for i in range(len(block.assets))])
            if eligible is not None and not eligible.size:
                continue
            # Compare full-frame hashes first. Only plausible rotated originals
            # need the more expensive spatial-color and gradient comparison.
            for (bits, colors, ratio), hits in zip(rotations, rotated_hits):
                if int(bits[0]).bit_count() < 10:
                    continue
                mask = (np.bitwise_count(block.phashes[0] ^ bits[0]) <= 8)
                mask &= np.abs(block.ratios[0].astype(np.int32) - ratio) < 75
                if eligible is not None:
                    allowed = np.zeros(len(mask), dtype=bool)
                    allowed[eligible] = True
                    mask &= allowed
                ids = np.flatnonzero(mask)
                if cutoff is not None and (include or shadowed):
                    ids = np.array([i for i in ids if (not shadowed or block.assets.path(i) not in shadowed)
                                    and (not include or include(block.assets[i]))], dtype=np.intp)
                if len(ids):
                    dist = block._shape(block.bits[:, 0, ids], bits)
                    gap = np.abs(block.colors[ids,0].astype(np.int16) - colors).mean(axis=1)
                    dist += gap * np.float32(.26 / 255) + .008
                    dist += np.abs(block.ratios[0, ids].astype(np.int32) - ratio) * np.float32(.05 / 300)
                    for i in _shortlist(dist, limit):
                        if cutoff is None or dist[i] <= cutoff:
                            hits.append((block.assets[ids[i]], float(dist[i])))
                    if len(hits) > limit * 4:
                        hits.sort(key=lambda pair: (pair[1], pair[0][0]))
                        del hits[limit:]
            if cutoff is not None:
                continue
            for query, mean, pool, full_pool in zip(queries, means, candidates, full_candidates):
                views = block.coarse(query, mean)
                channels = [(views.min(axis=0), pool, count)]
                if original:
                    channels.append((views[:2].min(axis=0), full_pool, limit))
                for scores, target, budget in channels:
                    distances = scores[eligible] if eligible is not None else scores
                    top = _shortlist(distances, budget)
                    indexes = eligible[top] if eligible is not None else top
                    target.append((scores[indexes], key * BLOCK_SIZE + indexes))
        selected = []
        if near:
            selected = list(dict.fromkeys(index for _, index in sorted(near)))[:12]
        for pool, budget in [(pool, count) for pool in candidates] + [(pool, limit) for pool in full_candidates]:
            if pool:
                scores = np.concatenate([part[0] for part in pool])
                indexes = np.concatenate([part[1] for part in pool])
                selected.extend(indexes[_shortlist(scores, budget)])
        selected = np.unique(selected).astype(np.int64)
        if compact and len(selected) > 8:
            distances = []
            for key, group in groupby(selected, key=lambda row: row // BLOCK_SIZE):
                local = np.fromiter(group, dtype=np.int64) % BLOCK_SIZE
                distances.append(blocks[key].compact(local, queries, penalties))
            costs = np.concatenate(distances)
            order = np.argsort(costs,kind='stable')
            # Re-read full gradients for a bounded shortlist, including less obvious crops.
            exact = order[:12]
            for pos in order[len(exact):len(exact)+limit]:
                key, i = divmod(int(selected[pos]),BLOCK_SIZE)
                ranked.append((blocks[key].assets[i], max(.09,float(costs[pos])+.045)))
            selected = np.sort(selected[exact])
        for key, group in groupby(selected, key=lambda row: row // BLOCK_SIZE):
            local = np.fromiter(group, dtype=np.int64) % BLOCK_SIZE
            ranked.extend(blocks[key].refine(local, queries, penalties, original))
        best = dict(ranked)
        for hits in rotated_hits:
            for asset, score in hits:
                best[asset] = min(best.get(asset, 1.), score)
        ranked = list(best.items())
        ranked.sort(key=lambda pair: (pair[1], pair[0][0]))
        return [(asset, max(0, round(100 * (1 - distance), 1))) for asset, distance in ranked[:limit]]
