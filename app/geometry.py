"""Shortlist detailed image regions and verify a shared geometric transform."""

from tempfile import TemporaryFile
from itertools import islice
from threading import local

import cv2
import numpy as np


cv2.setNumThreads(1)
_workers = local()
_BANDS = np.random.default_rng(4832).choice(256, size=22, replace=False).reshape(2, 11)
_POWERS = 1 << np.arange(11, dtype=np.uint16)
_SKETCH_WORDS = 64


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
    record = np.dtype([('id', 'u1', 32), ('matrix', '<u8', _SKETCH_WORDS), ('density', '<f4')])

    def __init__(self, rows, directory):
        self.file = TemporaryFile(dir=directory)
        rows = iter(rows)
        count = 0
        while batch := list(islice(rows, 1024)):
            page = np.empty(len(batch), dtype=self.record)
            for i, (identity, sketch) in enumerate(batch):
                page['id'][i] = np.frombuffer(bytes.fromhex(identity), dtype='u1')
                page['matrix'][i] = np.frombuffer(sketch, dtype='<u8')
            page['density'] = np.sqrt(np.bitwise_count(page['matrix']).sum(axis=1, dtype=np.uint16))
            self.file.write(page.tobytes())
            count += len(batch)
        self.file.flush()
        self.rows = np.memmap(self.file, dtype=self.record, mode='r', shape=(count,)) if count else ()

    def candidates(self, sketch, limit=36, allowed=None):
        if not sketch:
            return []
        query = np.frombuffer(sketch, dtype='<u8')
        best = []
        for offset in range(0, len(self.rows), 2048):
            page = self.rows[offset:offset + 2048]
            scores = np.bitwise_count(page['matrix'] & query).sum(axis=1, dtype=np.uint16) / page['density']
            eligible = (np.flatnonzero([key.tobytes().hex() in allowed for key in page['id']])
                        if allowed is not None else np.arange(len(page)))
            n = min(limit, len(eligible))
            if n:
                top = eligible[np.argpartition(scores[eligible], -n)[-n:]]
                best.extend((float(scores[i]), page['id'][i].tobytes().hex()) for i in top)
        best.sort(reverse=True)
        return [key for _, key in best[:limit]]


class Verifier:
    def __init__(self, packed):
        self.query_points, self.query_bits = _unpack(packed)
        self.matcher = cv2.BFMatcher(cv2.NORM_HAMMING)

    def score(self, packed):
        points, descriptors = _unpack(packed)
        pairs = self.matcher.knnMatch(self.query_bits, descriptors, k=2)
        good = sorted((a for a, b in pairs if a.distance <= 68 and a.distance < .79 * b.distance),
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
        if verified is None:
            return 0
        inliers = verified.ravel().astype(bool)
        count = int(inliers.sum())
        if count < 9 or count < .37 * len(unique):
            return 0
        spread = np.ptp(first[inliers], axis=0)
        target_spread = np.ptp(second[inliers], axis=0)
        if min(spread) < .09 or min(target_spread) < .045:
            return 0
        return round(79 + 12 * min(count / 65, 1) + 5 * count / len(unique)
                     + 3 * min(float(np.prod(spread)) / .4, 1), 1)
