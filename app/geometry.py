"""Shortlist detailed image regions and verify a shared geometric transform."""

from collections import OrderedDict
import os
from tempfile import TemporaryFile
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

    def __init__(self, rows, directory):
        self.file = TemporaryFile(dir=directory)
        self._recent = OrderedDict()
        self._lock = Lock()
        rows = iter(rows)
        count = 0
        frequency = np.zeros(_FOLDED * 64, dtype=np.uint32)
        while batch := list(islice(rows, 1024)):
            page = np.empty(len(batch), dtype=self.record)
            for i, (row_number, identity, sketch) in enumerate(batch):
                page['row_number'][i] = row_number
                page['id'][i] = np.frombuffer(bytes.fromhex(identity), dtype='u1')
                page['matrix'][i] = _fold(sketch)
            page['density'] = np.sqrt(np.bitwise_count(page['matrix']).sum(axis=1, dtype=np.uint16))
            sample = np.ascontiguousarray(page['matrix'][::32])
            frequency += np.unpackbits(sample.view('u1'), axis=1).sum(axis=0, dtype=np.uint32)
            self.file.write(page.tobytes())
            count += len(batch)
        self.file.flush()
        self.rows = np.memmap(self.file, dtype=self.record, mode='r', shape=(count,)) if count else ()
        self.frequency = frequency

    def candidates(self, sketch, limit=50, allowed=None, secondary=b''):
        if not sketch or limit <= 0:
            return {}
        # Each immutable snapshot owns its own cache. Filtered searches
        # have a different eligibility set and must never use this shortcut.
        key = (sketch, secondary, limit)
        if allowed is None:
            with self._lock:
                if key in self._recent:
                    self._recent.move_to_end(key)
                    return self._recent[key].copy()
        queries = []
        for blob in (sketch, secondary):
            if not blob:
                continue
            folded = _fold(blob)
            bits = np.unpackbits(folded.view('u1')).astype(bool)
            if bits.any():
                infrequent = self.frequency <= np.median(self.frequency[bits])
                queries.append((folded, np.packbits(bits & infrequent).view('<u8')))
        if not queries:
            return {}
        if hasattr(os, 'posix_fadvise'):
            try:
                os.posix_fadvise(self.file.fileno(), 0, 0, os.POSIX_FADV_SEQUENTIAL)
            except OSError:
                pass
        pools = [[] for _ in queries]
        for offset in range(0, len(self.rows), 2048):
            page = self.rows[offset:offset + 2048]
            eligible = (np.flatnonzero([key.tobytes().hex() in allowed for key in page['id']])
                        if allowed is not None else np.arange(len(page)))
            n = min(limit, len(eligible))
            if not n:
                continue
            density = np.maximum(page['density'], 1)
            for (query, selective), best in zip(queries, pools):
                shared = page['matrix'] & query
                hits = np.bitwise_count(shared).sum(axis=1, dtype=np.uint16)
                rare = np.bitwise_count(shared & selective).sum(axis=1, dtype=np.uint16)
                scores = (hits + 1.5 * rare) / density
                top = eligible[np.argpartition(scores[eligible], -n)[-n:]]
                best.extend((float(scores[i]), page['id'][i].tobytes().hex(), int(page['row_number'][i]))
                            for i in top)
        for pool in pools:
            pool.sort(reverse=True)
        # Preserve the main ranking and reserve a third of the same disk-read
        # budget for crops whose feature scale changed in the screenshot.
        primary = limit - limit // 3 if len(pools) == 2 else limit
        result = {identity: row for _, identity, row in pools[0][:primary]}
        if len(pools) == 2:
            for _, identity, row in pools[1][:limit]:
                if len(result) >= limit:
                    break
                result[identity] = row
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
