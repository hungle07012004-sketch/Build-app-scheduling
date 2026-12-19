"""Exact prepared selections, fixed dues, physical witnesses and the App path."""
import copy
import gzip
import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from openpyxl import load_workbook
import pytest
from backend.models.schemas import ScheduleRequest
from backend.services import input_service,optimization_service,v5_service
from backend.services.algorithms import grouped_lns_adapter as adapter
from backend.services.deadline_service import register_on_time_reference,load_on_time_reference,keep_on_time_result
from backend.services.subset_reference_service import input_signature
from backend.database.db import dump
from backend.tests.test_integration import wait_result

ROOT=Path(__file__).resolve().parents[2]/'experiments/prepared_subset_references_v5/results'


def source_data():return json.loads((ROOT/'dataset.json').read_text(encoding='utf-8'))


def request(data,n,**changes):
    values=dict(dataset_id='test',job_ids=[j['job_id'] for j in data['jobs'][:n]],
        horizon_start=data['metadata']['origin_datetime'],horizon_end=data['metadata']['horizon_end_datetime'])
    values.update(changes)
    return ScheduleRequest(**values)


def test_all_prepared_artifacts_and_blocked_prefixes():
    data=source_data();original=copy.deepcopy(data);manifest=json.loads((ROOT/'manifest.json').read_text())
    assert manifest['deadline_changes']==manifest['physical_rule_changes']==0
    assert sum(s['status']=='ready' for s in data['metadata']['prepared_subsets'])==15
    for n in range(10,180,10):
        frozen=v5_service.freeze(data,request(data,n))
        if n in (90,130):
            issues=v5_service.validate(frozen)
            assert any('key totals not divisible by 10' in e['message'] for e in issues)
            assert 'on_time_reference' not in frozen['metadata']
            continue
        assert v5_service.validate(frozen)==[]
        assert frozen['metadata']['on_time_reference_selection']['jobs']==n
        signature=input_signature(frozen)
        assert frozen['metadata']['on_time_reference']['input_signature']==signature
        raw=json.loads(gzip.decompress((ROOT/f'jobs-{n:03}/reference_raw.json.gz').read_bytes()))
        metrics=adapter.checked_raw(raw,frozen)
        item=next(i for i in manifest['sets'] if i['jobs']==n)
        assert metrics['tardy_jobs']==metrics['total_tardiness_min']==0
        assert metrics['makespan_min']==item['makespan_min']
        assert {j['job_id']:j['due_min'] for j in frozen['jobs']}=={j['job_id']:j['due_min'] for j in data['jobs'][:n]}
        trace=json.loads(gzip.decompress((ROOT/f'jobs-{n:03}/trace.json.gz').read_bytes()))
        assert len(trace)==len({tuple(r['genes']) for r in trace})==item['unique_full_calls']
    assert data==original


def test_same_count_different_jobs_due_horizon_and_model_do_not_match(monkeypatch):
    data=source_data()
    tail=request(data,140,job_ids=[j['job_id'] for j in data['jobs'][-140:]])
    assert 'on_time_reference' not in v5_service.freeze(data,tail)['metadata']
    changed=copy.deepcopy(data);changed['jobs'][0]['due_min']+=1
    assert 'on_time_reference' not in v5_service.freeze(changed,request(changed,140))['metadata']
    shorter=request(data,140,horizon_end='2026-11-29T06:00:00')
    assert 'on_time_reference' not in v5_service.freeze(data,shorter)['metadata']
    changed=copy.deepcopy(data);changed['setup_matrix']['BTA']['BTB']+=1
    assert 'on_time_reference' not in v5_service.freeze(changed,request(changed,140))['metadata']
    monkeypatch.setattr(adapter,'model_version',lambda:'different-model')
    assert 'on_time_reference' not in v5_service.freeze(data,request(data,140))['metadata']


@pytest.mark.parametrize('n',[10,140,170])
def test_api_uses_exact_reference_reruns_and_exports(client,monkeypatch,n):
    monkeypatch.setattr(optimization_service,'ProcessPoolExecutor',lambda **kw:ThreadPoolExecutor(max_workers=1))
    data=source_data();req=request(data,n);frozen=v5_service.freeze(data,req)
    raw=json.loads(gzip.decompress((ROOT/f'jobs-{n:03}/reference_raw.json.gz').read_bytes()))
    register_on_time_reference(frozen,raw)
    signature=input_signature(frozen)
    frozen['metadata']['on_time_reference']['input_signature']=signature
    data['metadata']['subset_on_time_references'][signature]=frozen['metadata']['on_time_reference']
    upload=client.post('/api/input/upload',files={'file':('prepared.json',dump(data),'application/json')})
    assert upload.status_code==200,upload.text
    dataset_id=upload.json()['id']
    assert len(upload.json()['prepared_subsets'])==17
    body=req.model_dump();body.update(dataset_id=dataset_id,algorithms=[adapter.MODE],
        settings=dict(grouped_max_decodes=32,grouped_time_limit=10,runs=1))
    valid=client.post('/api/schedules/validate',json=body)
    assert valid.status_code==200 and valid.json()['valid'],valid.text
    started=client.post('/api/schedules/run',json=body)
    assert started.status_code==202,started.text
    result=wait_result(client,started.json()['run_id']);selected=result['selected']
    assert selected['feasible'] and selected['tardy_jobs']==0,result
    assert selected['makespan_min']<=adapter.checked_raw(raw,frozen)['makespan_min']
    meta=selected['metadata']
    assert meta['on_time_reference_warm_start'] and meta['on_time_reference_policy']
    assert meta['on_time_reference_selection']['jobs']==n
    assert meta['unique_full_decoder_calls']==32
    assert client.get('/api/schedules/'+result['run_id']+'/result?validate_export=true').status_code==200
    excel=client.get('/api/schedules/'+result['run_id']+'/export.xlsx')
    assert excel.status_code==200
    book=load_workbook(BytesIO(excel.content),read_only=True)
    summary=dict(book['Schedule Summary'].values)
    assert summary['Tardy jobs']==0 and book['Deadline Comparison'].max_row==n+1
    assert summary['Reference job count']==n
    book.close()
    # A corrupted signature is rejected even when the raw schedule remains feasible.
    frozen['metadata']['on_time_reference']['input_signature']='corrupt'
    with pytest.raises(ValueError,match='does not match'):load_on_time_reference(frozen)


def test_reference_retention_preserves_time_limit_and_charge_metadata(client):
    data=source_data();frozen=v5_service.freeze(data,request(data,140))
    raw=json.loads(gzip.decompress((ROOT/'jobs-140/reference_raw.json.gz').read_bytes()))
    metrics=adapter.checked_raw(raw,frozen)
    candidate=dict(feasible=True,tardy_jobs=1,total_tardiness_min=10,makespan_min=metrics['makespan_min']-1,
        runtime_sec=2,metadata=dict(search_stop_reason='time_limit',time_limit_sec_per_attempt=1,
            unique_full_decoder_calls=7,on_time_reference_warm_start=True))
    selected=keep_on_time_result(adapter.MODE,candidate,frozen,(raw,metrics))
    assert selected['feasible'] and selected['tardy_jobs']==0
    assert selected['metadata']['deadline_reference_retained']
    assert selected['metadata']['unique_full_decoder_calls']==7
    assert selected['metadata']['search_stop_reason']=='time_limit'
    assert selected['metadata']['on_time_reference_selection']['jobs']==140
