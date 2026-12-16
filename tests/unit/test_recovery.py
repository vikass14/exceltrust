import pytest
from exceltrust.governance.checksum import sha256_file
from exceltrust.orchestration.recovery import RecoveryManager

@pytest.fixture
def prepared(tmp_path):
    source = tmp_path/'source.xlsx'
    dest = tmp_path/'output.xlsx'
    source.write_bytes(b'synthetic source')
    dest.write_bytes(b'synthetic output')
    checksum = sha256_file(dest)
    record = {'status':'validated', 'source_checksum':sha256_file(source),
              'destination_checksum':checksum, 'publication_intent':{
                  'destination_reference':str(dest), 'expected_checksum':checksum}}
    return record, source, dest

@pytest.mark.parametrize('case,expected', [
    ('valid','reconcile'), ('published','skip'), ('missing','manual_review'),
    ('corrupt','manual_review'), ('source_changed','manual_review'),
    ('source_missing','manual_review'), ('wrong_path','manual_review'),
    ('wrong_intent_hash','manual_review'), ('no_intent','manual_review'),
    ('running','manual_review'), ('failed','manual_review'), ('rejected','manual_review'),
    ('symlink','manual_review'), ('no_destination','manual_review')])
def test_recovery_decisions(prepared, case, expected):
    record, source, dest = prepared
    if case == 'published': record['status'] = 'published'
    elif case == 'missing': dest.unlink()
    elif case == 'corrupt': dest.write_bytes(b'changed')
    elif case == 'source_changed': source.write_bytes(b'changed')
    elif case == 'source_missing': source.unlink()
    elif case == 'wrong_path':
        other = dest.with_name('other.xlsx'); other.write_bytes(dest.read_bytes()); dest = other
    elif case == 'wrong_intent_hash': record['publication_intent']['expected_checksum'] = '0'*64
    elif case == 'no_intent': record.pop('publication_intent')
    elif case in {'running','failed','rejected'}: record['status'] = case
    elif case == 'symlink':
        other = dest.with_name('link.xlsx'); other.symlink_to(dest); dest = other
    elif case == 'no_destination': dest = None
    assert RecoveryManager().assess(record, source, dest).action == expected
