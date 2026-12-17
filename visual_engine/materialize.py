"""Copy SQLite payloads in physical row order into digest-ordered snapshots."""
from itertools import islice
import numpy as np


def scatter(rows, identities, destination, *, hex_keys=False):
    """Match each row to a unique destination, ignoring stale cache entries.

    Only the ID permutation and a small batch of payloads occupy the heap.
    V32 preserves trailing zero bytes in binary digests.
    """
    count = len(destination)
    if identities.shape!=(count,) or identities.dtype!=np.dtype('V32'):
        raise ValueError('Expected one 32-byte ID per destination')
    order = identities.argsort()
    keys = identities[order]
    if np.any(keys[1:]==keys[:-1]):
        raise ValueError('Duplicate snapshot ID')
    missing = np.ones(count,dtype=bool)
    rows = iter(rows)
    while block := list(islice(rows,1024)):
        ids = [bytes.fromhex(key) if hex_keys else key for key,_ in block]
        if not all(len(key)==32 for key in ids):
            raise ValueError('Invalid cached ID')
        lookup = np.frombuffer(b''.join(ids),dtype='V32')
        slots = keys.searchsorted(lookup)
        valid = np.flatnonzero(slots<count)
        take = valid[keys[slots[valid]]==lookup[valid]]
        if not len(take):
            continue
        positions = order[slots[take]]
        if any(len(block[i][1])!=destination.strides[0] for i in take):
            raise ValueError('Invalid cached feature length')
        data = b''.join(block[i][1] for i in take)
        destination[positions] = np.frombuffer(data,dtype=destination.dtype).reshape(
            len(take),*destination.shape[1:])
        missing[positions] = False
    return np.flatnonzero(missing)
