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
_SKETCH_BITS = _SKETCH_WORDS * 64
_REGION_PAGE = 32768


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
    record = np.dtype([('id', 'u1', 32), ('density', '<f4')])

    def __init__(self, rows, directory):
        self.file = TemporaryFile(dir=directory)
        self.sketches = TemporaryFile(dir=directory)
        rows = iter(rows)
        count = 0
        frequency = np.zeros(_SKETCH_BITS, dtype=np.uint32)
        while batch := list(islice(rows, _REGION_PAGE)):
            page = np.empty(len(batch), dtype=self.record)
            sketches = np.empty((len(batch), _SKETCH_BITS // 8), dtype=np.uint8)
            for i, (identity, sketch) in enumerate(batch):
                page['id'][i] = np.frombuffer(bytes.fromhex(identity), dtype='u1')
                sketches[i] = np.frombuffer(sketch, dtype='u1')
            page['density'] = np.sqrt(np.bitwise_count(sketches).sum(axis=1, dtype=np.uint16))
            frequency += np.unpackbits(sketches[::32], axis=1).sum(axis=0, dtype=np.uint32)
            # Each column is the membership bitset for one ORB sketch bin.
            # A query reads only the bins it contains, even on a cold cache.
            for column in range(0, sketches.shape[1], 8):
                values = np.unpackbits(sketches[:, column:column + 8], axis=1)
                self.sketches.write(np.packbits(np.ascontiguousarray(values.T), axis=1))
            self.file.write(page.tobytes())
            count += len(batch)
        self.file.flush()
        self.sketches.flush()
        self.rows = np.memmap(self.file, dtype=self.record, mode='r', shape=(count,)) if count else ()
        self.postings = (np.memmap(self.sketches, dtype='u1', mode='r',
                                   shape=(self.sketches.tell(),)) if count else ())
        self.frequency = frequency

    def candidates(self, sketch, limit=50, allowed=None):
        if not sketch:
            return []
        bits = np.flatnonzero(np.unpackbits(np.frombuffer(sketch, dtype='u1')))
        if not bits.size:
            return []
        popularity = self.frequency[bits]
        rare = popularity <= np.median(popularity)
        selected = np.concatenate((bits[rare], bits[~rare]))
        rare_count = np.count_nonzero(rare)
        best = []
        for offset in range(0, len(self.rows), _REGION_PAGE):
            page = self.rows[offset:offset + _REGION_PAGE]
            stride = (len(page) + 7) // 8
            pos = offset // 8 * _SKETCH_BITS
            memberships = self.postings[pos:pos + stride * _SKETCH_BITS].reshape(_SKETCH_BITS, stride)
            votes = np.unpackbits(memberships[selected], axis=1, count=len(page))
            hits = votes.sum(axis=0, dtype=np.uint16)
            rare_hits = votes[:rare_count].sum(axis=0, dtype=np.uint16)
            del votes
            scores = (hits + 1.5 * rare_hits) / np.maximum(page['density'], 1)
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
