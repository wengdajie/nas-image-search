"""Search history must not change the candidate set or the ranking."""
from collections import OrderedDict
from threading import Lock
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from app.library import Library


class Snapshot(SimpleNamespace):
    pass


def fixture():
    lib = Library.__new__(Library)
    lib.region_features_lock = Lock()
    lib.region_features = OrderedDict((name, name.encode()) for name in 'abcd')
    lib.region_misses = ()
    lib.cached_revision = lib.search_revision = 1
    lib.region_confirmation = None
    lib.search_index = Snapshot()
    lib.region_index = Snapshot(rows=range(4096), candidates=lambda *a, **k: {})
    return lib


def run(lib, names, blob=b'query', allowed=None, timing=None):
    ranked = [((k+'.png', k, 'PNG'), 81) for k in names]
    image = Image.new('RGB', (64, 64))
    with patch('app.library.describe', return_value=(blob, b'sketch')):
        return lib._verify_regions(image, ranked, lib.region_index, 60, allowed=allowed,
                                   timing=timing, index=lib.search_index)


with patch('app.library.Verifier') as verifier:
    score = verifier.return_value.score
    score.side_effect = lambda data: {b'a':91, b'b':97, b'c':86}.get(data, 0)
    lib = fixture()
    run(lib, 'a')
    # Even when two different crops share the same whole-image candidate
    # prefix, the region index can produce a different, better candidate.
    with patch.object(lib.region_index, 'candidates', return_value={}) as find:
        assert run(lib, 'a')[0][1] == 91
        assert not find.called
        different = Image.new('RGB', (64,64), 'red')
        with patch('app.library.describe', return_value=(b'query', b'sketch')):
            lib._verify_regions(different, [(('a.png','a','PNG'),81)], lib.region_index,
                                60, index=lib.search_index)
        assert find.call_count == 1
    expected = run(fixture(), 'bc')
    actual = run(lib, 'bc')
    assert actual == expected, (actual, expected)
    assert [r[0][1] for r in actual] == ['b','c']
    assert run(lib, 'bc') == expected
    assert run(lib, 'c', allowed={'c'}) == expected[1:]

    # Recheck positives, reuse only rejected pairs on matching inputs.
    score.reset_mock()
    assert run(lib, 'bd') == expected[:1]
    assert score.call_count == 2
    timing = {'counts': {'verified': 0}}
    assert run(lib, 'bd', timing=timing) == expected[:1]
    assert score.call_count == 3 and timing['counts']['verified'] == 1
    assert not run(lib, 'd', allowed={'d'})
    assert score.call_count == 4
    assert not run(lib, 'd', blob=b'other')
    skip = {'counts': {'verified': 0}}
    assert not run(lib, 'd', blob=b'other', timing=skip)
    assert skip['counts']['verification_skips'] == 1 and score.call_count == 5
    lib.cached_revision = lib.search_revision = 2
    assert not run(lib, 'd', blob=b'other')
    assert score.call_count == 6
    lib.region_features['d'] = b'b'
    assert run(lib, 'd', blob=b'other')[0][1] == 97
    assert score.call_count == 7

    # Same primary and folded sketch, but a different alternate scale.
    lib = fixture()
    image = Image.new('RGB', (120, 120))
    score.side_effect = None
    score.return_value = 0
    for alternate, calls in [(b'x', 4), (b'x', 4), (b'y', 8)]:
        with patch('app.library.describe', side_effect=[(x,b's') for x in (b'primary',alternate,b'2',b'3')]):
            assert not lib._verify_regions(image, [(('d.png','d','PNG'), 81)], lib.region_index,
                                           60, index=lib.search_index)
        assert score.call_count == 7+calls
print('Region ordering, query isolation, snapshot and verification reuse passed')
