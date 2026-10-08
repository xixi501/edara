import hashlib
import math
import pytest
from edara.agent import store_v2 as state


@pytest.mark.parametrize('value', [None, True, -1, 1.25, -0.0, 1e100,
    {'中文':'\n\t☃', 'x':[1,None,False,{'b':2,'a':1}]},
    {'records':[{'text':'x'*4096,'index':i} for i in range(128)]}])
def test_streamed_digest_matches_original_bytes(value, monkeypatch):
    expected=hashlib.sha256(state.canonical_bytes(value)).hexdigest()
    def forbidden(_):
        raise AssertionError('Hashing must not allocate the complete serialized payload')
    monkeypatch.setattr(state,'canonical_bytes',forbidden)
    assert state.digest(value)==expected


@pytest.mark.parametrize('value',[math.nan,math.inf,{'x':object()}])
def test_streamed_digest_preserves_invalid_json_rejection(value):
    with pytest.raises(state.StateStoreError,match='finite JSON'):
        state.digest(value)


def test_single_large_string_is_encoded_in_bounded_chunks(monkeypatch):
    value={'nested_json':'\\"中文\n' * 100_000}
    expected=hashlib.sha256(state.canonical_bytes(value)).hexdigest()
    native=hashlib.sha256
    sizes=[]
    class MeasuredHash:
        def __init__(self):self.hash=native()
        def update(self,data):
            sizes.append(len(data));self.hash.update(data)
        def hexdigest(self):return self.hash.hexdigest()
    monkeypatch.setattr(state.hashlib,'sha256',MeasuredHash)
    assert state.digest(value)==expected
    assert max(sizes)<=65_536 and len(sizes)>10
