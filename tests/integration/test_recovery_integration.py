import json
import os
from pathlib import Path
import pytest
from openpyxl import Workbook
from typer.testing import CliRunner
from exceltrust.cli import app
from exceltrust.config import PipelineConfig
from exceltrust.exceptions import CheckpointError, PipelineError
from exceltrust.governance.checksum import sha256_file
from exceltrust.orchestration.checkpoint import CheckpointStore
from exceltrust.pipeline import ExcelTrustPipeline

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Local POSIX durability required')

@pytest.fixture
def settings(tmp_path):
    source = tmp_path/'source'; source.mkdir()
    dest = tmp_path/'destination'; dest.mkdir()
    for name in ('a.xlsx','b.xlsx'):
        wb = Workbook(); wb.active.append(['ID','Age']); wb.active.append(['001',25]); wb.save(source/name); wb.close()
    return PipelineConfig.model_validate({'source':{'type':'local','local_path':str(source),'extensions':['.xlsx']},
        'destination':{'type':'local','local_path':str(dest)},
        'processing':{'engine':'openpyxl','recalculate_formulas':False,'allow_cached_formula_values':True},
        'orchestration':{'failure_policy':'continue'}})

def interrupted(settings, monkeypatch, after):
    original = ExcelTrustPipeline._publish
    def fail(self, *args, **kwargs):
        if after: original(self,*args,**kwargs)
        raise OSError('injected publication interruption')
    with monkeypatch.context() as m:
        m.setattr(ExcelTrustPipeline,'_publish',fail)
        summary = ExcelTrustPipeline(settings).run()
    assert summary['recovery_required_files'] == 1
    assert summary['processed_files'] == 1
    assert summary['unprocessed_files'] == 1
    root = Path(summary['output_directory'])
    return root, summary

def test_before_publication(settings, monkeypatch):
    root, _ = interrupted(settings,monkeypatch,False)
    assert list((root/'values_only').glob('*.xlsx')) == []
    result = ExcelTrustPipeline(settings).recover(root,apply=True)
    assert result['results'][0]['action'] == 'manual_review'
    assert list((root/'values_only').glob('*.xlsx')) == []

def test_after_publication_reconcile_and_repeat(settings, monkeypatch):
    root, summary = interrupted(settings,monkeypatch,True)
    checkpoint = root/'governance'/'checkpoint.json'
    audit = root/'governance'/'audit.jsonl'
    files = list((root/'values_only').glob('*.xlsx')); assert len(files)==1
    checksum = sha256_file(files[0]); before = checkpoint.read_bytes(); audit_before = audit.read_bytes()
    pipeline = ExcelTrustPipeline(settings)
    assert pipeline.recover(root)['results'][0]['action']=='reconcile'
    assert checkpoint.read_bytes()==before and audit.read_bytes()==audit_before
    assert pipeline.recover(root,apply=True)['results'][0]['action']=='reconciled'
    store = CheckpointStore(checkpoint,summary['run_id'],settings.configuration_hash())
    record = next(iter(store.records().values()))
    assert record['status']=='published' and record['recovery_count']==1
    after = checkpoint.read_bytes()
    assert pipeline.recover(root,apply=True)['results'][0]['action']=='skip'
    assert checkpoint.read_bytes()==after
    assert list((root/'values_only').glob('*.xlsx'))==files
    assert sha256_file(files[0])==checksum

@pytest.mark.parametrize('case',['corrupt','missing','source_changed'])
def test_recovery_refuses_changed_evidence(settings,monkeypatch,case):
    root,_=interrupted(settings,monkeypatch,True)
    dest=next((root/'values_only').glob('*.xlsx'))
    if case=='corrupt': dest.write_bytes(b'changed')
    elif case=='missing': dest.unlink()
    else: (Path(settings.source.local_path)/'a.xlsx').write_bytes(b'changed')
    checkpoint=root/'governance'/'checkpoint.json'; before=checkpoint.read_bytes()
    assert ExcelTrustPipeline(settings).recover(root,apply=True)['results'][0]['action']=='manual_review'
    assert checkpoint.read_bytes()==before

def test_checkpoint_completion_failure(settings,monkeypatch):
    original=CheckpointStore.transition
    def fail(self,file_id,status,destination_checksum=None):
        if status=='published': raise CheckpointError('injected')
        return original(self,file_id,status,destination_checksum)
    with monkeypatch.context() as m:
        m.setattr(CheckpointStore,'transition',fail)
        summary=ExcelTrustPipeline(settings).run()
    assert summary['recovery_required_files']==1 and summary['unprocessed_files']==1
    assert ExcelTrustPipeline(settings).recover(summary['output_directory'],apply=True)['results'][0]['action']=='reconciled'

def test_outside_run_directory(settings,tmp_path):
    with pytest.raises(PipelineError): ExcelTrustPipeline(settings).recover(tmp_path)

def test_tampered_checkpoint(settings,monkeypatch):
    root,_=interrupted(settings,monkeypatch,True)
    path=root/'governance'/'checkpoint.json'; data=json.loads(path.read_text()); data['state']['files'].clear(); path.write_text(json.dumps(data))
    with pytest.raises(CheckpointError): ExcelTrustPipeline(settings).recover(root,apply=True)

def test_cli_manual_review_exit(settings,monkeypatch,tmp_path):
    root,_=interrupted(settings,monkeypatch,False)
    config=tmp_path/'config.yaml'; config.write_text(settings.model_dump_json())
    result=CliRunner().invoke(app,['recover','--config',str(config),'--run-directory',str(root)])
    assert result.exit_code==2, result.output
    assert 'manual_review' in result.output
