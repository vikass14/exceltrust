import pytest
from exceltrust.exceptions import CheckpointError
from exceltrust.orchestration.checkpoint import CheckpointStore

@pytest.fixture
def store(tmp_path):
    s = CheckpointStore(tmp_path / 'checkpoint.json', 'run', 'config')
    s.register('f', 'a'*64, str(tmp_path/'source.xlsx'))
    s.transition('f', 'running')
    s.transition('f', 'validated', 'b'*64)
    return s

def test_intent_persists_and_is_idempotent(store, tmp_path):
    dest = str(tmp_path/'out.xlsx')
    store.prepare_publication('f', dest, 'b'*64)
    before = store.path.read_bytes()
    store.prepare_publication('f', dest, 'b'*64)
    assert store.path.read_bytes() == before
    reopened = CheckpointStore(store.path, 'run', 'config')
    assert reopened.get('f')['publication_intent']['destination_reference'] == dest

@pytest.mark.parametrize('conflict', ['path', 'checksum', 'failed'])
def test_conflicting_intent(store, tmp_path, conflict):
    dest = str(tmp_path/'out.xlsx')
    store.prepare_publication('f', dest, 'b'*64)
    before = store.path.read_bytes()
    with pytest.raises(CheckpointError):
        if conflict == 'failed':
            store.transition('f', 'failed')
        else:
            store.prepare_publication('f', dest if conflict == 'checksum' else dest+'2', 'c'*64 if conflict == 'checksum' else 'b'*64)
    assert store.path.read_bytes() == before

def test_defensive_copy(store):
    record = store.get('f')
    record['recovery_history'].append({'action':'invalid'})
    assert store.get('f')['recovery_history'] == []

def test_pre_replace_failure(store, monkeypatch):
    before = store.path.read_bytes()
    def fail(*args, **kwargs):
        raise OSError('injected')
    with monkeypatch.context() as m:
        m.setattr('exceltrust.orchestration.checkpoint.json.dump', fail)
        with pytest.raises(CheckpointError):
            store.record_recovery('f', 'test', 'test')
    assert store.path.read_bytes() == before
    assert store.get('f')['recovery_count'] == 0

def test_post_replace_failure_requires_reload(store, monkeypatch):
    def fail():
        raise OSError('injected')
    with monkeypatch.context() as m:
        m.setattr(store, '_sync_directory', fail)
        with pytest.raises(CheckpointError):
            store.record_recovery('f', 'test', 'test')
        with pytest.raises(CheckpointError):
            store.get('f')
    store.reload()
    assert store.get('f')['recovery_count'] == 1
