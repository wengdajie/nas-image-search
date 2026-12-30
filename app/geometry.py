"""Shortlist detailed image regions and verify a shared geometric transform."""

from collections import OrderedDict
import hashlib
import mmap
import os
from tempfile import NamedTemporaryFile, TemporaryFile
from itertools import islice
from threading import Lock, local

import cv2
import numpy as np


cv2.setNumThreads(1)
_workers = local()
_BANDS = np.random.default_rng(4832).choice(256, size=22, replace=False).reshape(2, 11)
_POWERS = 1 << np.arange(11, dtype=np.uint16)
_SKETCH_WORDS = 64
_FOLDED = _SKETCH_WORDS // 2


def _fold(sketch):
    # Fold each ORB band separately. Original sketches remain intact in SQLite.
    halves = np.frombuffer(sketch,dtype='<u8').reshape(2,2,-1)
    return (halves[:,0] | halves[:,1]).ravel()


def _first_fingerprints(hashes):
    """Keep the same first occurrences as unique(return_index=True).

    A stable order makes the first row of every run authoritative. Compare
    adjacent entries a block at a time to avoid two full sorted key copies.
    """
    order = np.argsort(hashes, kind='stable')
    keep = np.zeros(len(order), dtype=bool)
    if len(order):
        keep[order[0]] = True
    for start in range(1, len(order), 16384):
        ids = order[start-1:start+16384]
        group = hashes[ids]
        keep[ids[1:]] = group[1:] != group[:-1]
    return keep


def describe(image):
    if not hasattr(_workers, 'orb'):
        _workers.orb = cv2.ORB_create(nfeatures=300, scaleFactor=1.16, nlevels=8,
                                      edgeThreshold=16, fastThreshold=10)
    gray = np.asarray(image.convert('L'))
    keypoints, descriptors = _workers.orb.detectAndCompute(gray, None)
    if descriptors is None or len(descriptors) < 9:
        return b'', b''
    points = np.asarray([point.pt for point in keypoints], dtype=np.float32) / max(image.size)
    packed = np.rint(points * 65535).astype('<u2').tobytes() + descriptors.tobytes()
    bits = np.unpackbits(descriptors, axis=1)
    words = (bits[:, _BANDS] * _POWERS).sum(axis=2, dtype=np.uint16)
    sketch = np.zeros(_SKETCH_WORDS * 64, dtype=np.uint8)
    sketch[words + np.array([0, 2048], dtype=np.uint16)] = 1
    return packed, np.packbits(sketch).tobytes()


def _unpack(packed):
    count = len(packed) // 36
    points = np.frombuffer(packed, dtype='<u2', count=count * 2).reshape(-1, 2)
    descriptors = np.frombuffer(packed, dtype=np.uint8, offset=count * 4).reshape(-1, 32)
    return points.astype(np.float32) / 65535, descriptors


class RegionIndex:
    # Sketch pages live in the OS file cache and can be reclaimed under pressure.
    record = np.dtype([('id', 'u1', 32), ('row_number', '<i8'),
                       ('matrix', '<u8', _FOLDED), ('density', '<f4')])

    block_size = 16384

    @classmethod
    def cached(cls, db, directory, namespace, previous=None, *, budget=0):
        """Immutable, replaceable ranges. Never rescan unchanged SQLite pages."""
        directory.mkdir(exist_ok=True)
        high = db.execute('SELECT max(row_number) FROM region_sketches').fetchone()[0]
        versions = dict(db.execute('SELECT block,version FROM region_versions'))
        obj = cls.__new__(cls)
        obj.blocks = {}
        obj.samples = {}
        obj._lock = Lock()
        obj._recent = OrderedDict()
        obj.frequency = np.zeros(_FOLDED * 64, dtype=np.uint32)
        count = 0
        for key in range(high // cls.block_size + 1 if high is not None else 0):
            tag = f'{namespace}/{versions.get(key,0)}/2\n'.encode()
            saved = getattr(previous, 'blocks', {}).get(key)
            if saved and saved[0] == tag:
                part = saved[1]
            else:
                path = directory / f'{key}.orb'
                try:
                    with path.open('rb') as f:
                        if f.readline(128) != tag:
                            raise ValueError
                        length = int(f.readline(32))
                        offset = f.tell()
                        if not 0 <= length <= cls.block_size or os.fstat(f.fileno()).st_size != offset + length * cls.record.itemsize:
                            raise ValueError
                        part = np.memmap(f, dtype=cls.record, mode='r', offset=offset, shape=(length,)) if length else ()
                except (OSError, ValueError):
                    lo = key * cls.block_size
                    batch = db.execute('SELECT row_number,identity,sketch FROM region_sketches '
                                       'WHERE row_number>=? AND row_number<? ORDER BY row_number',
                                       (lo, lo + cls.block_size))
                    # Bound temporary memory and close the writer before atomic replacement.
                    part = cls._pack(list(batch))
                    with NamedTemporaryFile(dir=directory, delete=False) as f:
                        tmp = f.name
                        f.write(tag + f'{len(part)}\n'.encode())
                        offset = f.tell()
                        f.write(memoryview(part))
                    try:
                        os.replace(tmp, path)
                        if len(part):
                            part = np.memmap(path, dtype=cls.record, mode='r', offset=offset, shape=(len(part),))
                    except PermissionError:
                        # Windows may still hold the preceding snapshot open.
                        os.unlink(tmp)
            obj.blocks[key] = (tag,part)
            if len(part):
                if saved and saved[1] is part:
                    obj.samples[key] = previous.samples[key]
                else:
                    sample = np.ascontiguousarray(part['matrix'][::32])
                    obj.samples[key] = np.unpackbits(sample.view('u1'), axis=1).sum(axis=0, dtype=np.uint32)
                obj.frequency += obj.samples[key]
                count += len(part)
        obj.rows = range(count)
        if (previous and len(obj.blocks)==len(previous.blocks)
                and all(previous.blocks.get(key,(None,))[0]==tag for key,(tag,_) in obj.blocks.items())):
            return previous
        obj._compact(previous, budget)
        return obj

    def _compact(self, previous, budget):
        """Use one representative per distinct local sketch for unfiltered recall.

        The full on-disk blocks remain authoritative for directory/format filters.
        Reuse immutable arrays on refresh, including their duplicate masks.
        """
        self.compact = {}
        self.distinct = None
        if not budget or len(self.rows) < 4096:
            return
        # Cap temporary memory for the sorted 128-bit fingerprints. Libraries
        # beyond this window continue down the ordinary mapped path.
        parts = []
        previous_parts = getattr(previous, 'compact', {})
        for key, (_, part) in self.blocks.items():
            if not len(part):
                continue
            if len(parts) == 64:
                break
            prior = previous_parts.get(key)
            if prior is not None and prior[0] is part:
                hashes = prior[1]
            else:
                # Each row is already contiguous, even in the strided record array.
                hashes = np.fromiter((hashlib.sha256(row).digest()[:16] for row in part['matrix']),
                                     dtype='V16', count=len(part))
            parts.append((key, part, hashes))
        if not parts:
            return
        keep = _first_fingerprints(np.concatenate([chunk for _,_,chunk in parts]))
        if len(keep) == len(self.rows):
            self.distinct = int(keep.sum())
        offset = 0
        # Leave room for in-flight queries still holding the previous snapshot.
        free = budget - sum(v[3].nbytes for v in previous_parts.values())
        for key,part,hashes in parts:
            mask = keep[offset:offset+len(part)]
            offset += len(part)
            prior = previous_parts.get(key)
            if prior is not None and prior[0] is part and np.array_equal(prior[2],mask):
                self.compact[key] = prior
                continue
            nbytes = int(mask.sum()) * self.record.itemsize
            if nbytes <= free:
                self.compact[key] = (part,hashes,mask,np.asarray(part)[mask])
                free -= nbytes

    @classmethod
    def _pack(cls, batch):
        page = np.empty(len(batch), dtype=cls.record)
        if len(batch):
            numbers, ids, sketches = zip(*batch)
            page['row_number'] = numbers
            page['id'] = np.frombuffer(bytes.fromhex(''.join(ids)), dtype='u1').reshape(-1,32)
            halves = np.frombuffer(b''.join(sketches),dtype='<u8').reshape(-1,2,2,16)
            page['matrix'] = (halves[:,:,0] | halves[:,:,1]).reshape(-1,_FOLDED)
            page['density'] = np.sqrt(np.bitwise_count(page['matrix']).sum(axis=1, dtype=np.uint16))
        return page

    def __init__(self, rows, directory):
        self.file = TemporaryFile(dir=directory)
        self._recent = OrderedDict()
        self._lock = Lock()
        rows = iter(rows)
        count = 0
        frequency = np.zeros(_FOLDED * 64, dtype=np.uint32)
        while batch := list(islice(rows, 1024)):
            page = self._pack(batch)
            sample = np.ascontiguousarray(page['matrix'][::32])
            frequency += np.unpackbits(sample.view('u1'), axis=1).sum(axis=0, dtype=np.uint32)
            self.file.write(page.tobytes())
            count += len(batch)
        self.file.flush()
        self.rows = np.memmap(self.file, dtype=self.record, mode='r', shape=(count,)) if count else ()
        self.frequency = frequency
        self.blocks = {0:(None,self.rows)}

    def _prefetched(self, filtered):
        # A small sliding window overlaps the next sequential read with scoring.
        # The kernel remains free to evict these pages on memory-limited hosts.
        compact = {} if filtered else getattr(self, 'compact', {})
        blocks = [compact[key][3] if key in compact else part for key,(_,part) in self.blocks.items() if len(part)]
        advance = 3
        for i,block in enumerate(blocks):
            if hasattr(mmap, 'MADV_WILLNEED'):
                for next_block in blocks[0 if i == 0 else i+advance:i+advance+1]:
                    try:
                        if isinstance(next_block, np.memmap):
                            next_block._mmap.madvise(mmap.MADV_WILLNEED)
                    except (OSError,ValueError,AttributeError):
                        pass
            yield block

    def candidates(self, sketch, limit=50, allowed=None, secondary=b''):
        if not sketch or limit <= 0:
            return {}
        # Each immutable snapshot owns its own cache. Filtered searches
        # have a different eligibility set and must never use this shortcut.
        scales = secondary if isinstance(secondary,tuple) else (secondary,)
        key = (sketch, scales, limit)
        if allowed is None:
            with self._lock:
                if key in self._recent:
                    self._recent.move_to_end(key)
                    return self._recent[key].copy()
        queries = []
        for blob in (sketch, *scales):
            if not blob:
                continue
            folded = _fold(blob)
            bits = np.unpackbits(folded.view('u1')).astype(bool)
            if bits.any():
                infrequent = self.frequency <= np.median(self.frequency[bits])
                queries.append((folded, np.packbits(bits & infrequent).view('<u8')))
        if not queries:
            return {}
        pools = [[] for _ in queries]
        # Preserve raw overlap as an independent vote. A rare-only ranking loses
        # crops containing common repeated details (gems, petals, outlines).
        depth = max(limit * 2, 96)
        for block in self._prefetched(allowed is not None):
            for offset in range(0,len(block),4096):
                page = block[offset:offset+4096]
                eligible = (np.flatnonzero([k.tobytes().hex() in allowed for k in page['id']])
                            if allowed is not None else None)
                n = min(depth, len(eligible) if eligible is not None else len(page))
                if not n:
                    continue
                # A single scale can read the strided view directly. Pack
                # once only when multiple scales will reuse the same page.
                matrix = page['matrix']
                if len(queries) > 1:
                    matrix = np.ascontiguousarray(matrix)
                density = np.maximum(page['density'], 1)
                for (query, selective), pool in zip(queries, pools):
                    hits = np.bitwise_count(matrix & query).sum(axis=1,dtype=np.uint16)
                    scores = hits / density
                    if eligible is not None:
                        scores = scores[eligible]
                    ids = np.argpartition(scores, -n)[-n:]
                    values = scores[ids]
                    if eligible is not None:
                        ids = eligible[ids]
                    # Copy only candidates that can still enter the global list.
                    if pool and len(pool[0]) == depth:
                        mask = values >= pool[0][-1]
                        ids, values = ids[mask], values[mask]
                    if not len(ids):
                        continue
                    rows = page[ids]
                    if pool:
                        values = np.concatenate((pool[0],values))
                        rows = np.concatenate((pool[1],rows))
                    order = np.argsort(-values, kind='stable')[:depth]
                    pool[:] = [values[order], rows[order]]
        rankings = []
        for pool, (_, selective) in zip(pools,queries):
            if not pool:
                continue
            values, rows = pool
            rare = np.bitwise_count(rows['matrix'] & selective).sum(axis=1,dtype=np.uint16)
            weighted = values + 1.5 * rare / np.maximum(1,rows['density'])
            rankings.extend((rows,rows[np.argsort(-weighted,kind='stable')]))
        result = {}
        seen = set()
        # Interleave scales. Duplicate exports must not consume the whole
        # disk budget; retain the original order for small libraries.
        large = len(self.rows) >= 4096
        if not rankings:
            return {}
        raw = list(range(0,len(rankings),2))
        order = raw + raw + [i+1 for i in raw] if large else [1]
        positions = [0] * len(rankings)
        while rankings and len(result) < limit:
            before = len(result)
            for j in order:
                while positions[j] < len(rankings[j]):
                    row = rankings[j][positions[j]]
                    positions[j] += 1
                    fingerprint = row['matrix'].tobytes() if large else row['id'].tobytes()
                    if fingerprint not in seen:
                        seen.add(fingerprint)
                        result[row['id'].tobytes().hex()] = int(row['row_number'])
                        break
                if len(result) == limit:
                    break
            if len(result) == before:
                break
        if allowed is None:
            with self._lock:
                self._recent[key] = result.copy()
                if len(self._recent) > 32:
                    self._recent.popitem(last=False)
        return result


class Verifier:
    def __init__(self, packed):
        self.query_points, self.query_bits = _unpack(packed)
        self.matcher = cv2.BFMatcher(cv2.NORM_HAMMING)

    def score(self, packed):
        points, descriptors = _unpack(packed)
        pairs = self.matcher.knnMatch(self.query_bits, descriptors, k=2)
        good = sorted((pair[0] for pair in pairs if len(pair) == 2 and pair[0].distance <= 68
                       and pair[0].distance < .79 * pair[1].distance),
                      key=lambda item: item.distance)
        unique = {}
        for match in good:
            unique.setdefault(match.trainIdx, match.queryIdx)
        if len(unique) < 9:
            return 0
        first = self.query_points[list(unique.values())]
        second = points[list(unique)]
        _, verified = cv2.estimateAffinePartial2D(first, second, method=cv2.RANSAC,
                                                   ransacReprojThreshold=.015, maxIters=600,
                                                   confidence=.985, refineIters=4)
        score = self._support(first, second, verified, 9, .37)
        if score >= 88 or len(unique) < 14:
            return score
        # Scene photos can introduce shear and projective distortion.
        transform, perspective = cv2.findHomography(first, second, cv2.RANSAC, .013,
                                                    maxIters=400, confidence=.985)
        if transform is None or not np.isfinite(transform).all():
            return score
        return max(score, self._support(first, second, perspective, 12, .52))

    @staticmethod
    def _support(first, second, verified, minimum, fraction):
        if verified is None:
            return 0
        inliers = verified.ravel().astype(bool)
        count = int(inliers.sum())
        if count < minimum or count < fraction * len(first):
            return 0
        spread = np.ptp(first[inliers], axis=0)
        target_spread = np.ptp(second[inliers], axis=0)
        if min(spread) < .09 or min(target_spread) < .045:
            return 0
        # Matches along a logo edge or a row of repeating motifs cannot
        # constrain a two-dimensional image transform.
        if (cv2.contourArea(cv2.convexHull(first[inliers])) < .003
                or cv2.contourArea(cv2.convexHull(second[inliers])) < .001):
            return 0
        return round(79 + 12 * min(count / 65, 1) + 5 * count / len(first)
                     + 3 * min(float(np.prod(spread)) / .4, 1), 1)
