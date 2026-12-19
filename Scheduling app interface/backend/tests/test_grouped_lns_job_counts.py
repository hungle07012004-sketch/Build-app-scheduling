"""Job-count compatibility, real C0 decoding, finite permutation accounting."""
import copy
import gzip
import json
import math
from datetime import datetime,timedelta
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import pytest
from backend.models.schemas import SolverSettings
from backend.services import optimization_service
from backend.services.algorithms import grouped_lns_adapter as adapter
from backend.services.algorithms.grouped_lns_encoding import pack,gene_digest
from backend.services.result_standardizer import standardize
from backend.tests.test_integration import wait_result
from backend.tests.test_v5 import instance


def count_fixture(n):
    data=instance()
    template=copy.deepcopy(data)
    for field in ('jobs','job_operations','precedence','oil_cycles'):
        data[field]=[]
        entries=[r for r in template[field] if r['job_id']=='J001']
        for i in range(n):
            jid=f'J{i+1:04}'
            for row in entries:
                row=copy.deepcopy(row);row['job_id']=jid
                if 'oil_cycle_id' in row:row['oil_cycle_id']=row['oil_cycle_id'].replace('J001',jid)
                data[field].append(row)
    data['metadata']['size']=n
    origin=datetime.fromisoformat(data['metadata']['origin_datetime'])
    data['metadata']['horizon_end_min']=100000
    data['metadata']['horizon_end_datetime']=(origin+timedelta(minutes=100000)).isoformat(sep=' ')
    for windows in data['resource_windows'].values():windows[0]['end_min']=100000
    return data


@pytest.mark.parametrize('n',[1,2,3,4,5,6,8,9,32,256,300])
def test_count_support_without_hard_cap(n,tmp_path):
    data=count_fixture(n);original=copy.deepcopy(data)
    path=tmp_path/'input.json';path.write_text(json.dumps(data),encoding='utf-8')
    result=adapter.solve(path,SolverSettings(grouped_max_decodes=32).model_dump())
    checked=standardize(adapter.MODE,result,data)
    assert checked['feasible'],checked
    expected=min(32,math.factorial(n)) if n<=8 else 32
    assert result['unique_full_decoder_calls']==expected
    assert result['effective_decodes_per_attempt']==expected
    assert result['requested_decodes_per_attempt']==32
    assert result['total_jobs']==n
    assert set(result['best_chromosome'])=={j['job_id'] for j in data['jobs']}
    assert len(result['best_chromosome'])==n
    trace=json.loads(gzip.decompress((tmp_path/'glns/seed-42/trace.json.gz').read_bytes()))
    assert len(trace)==len({tuple(r['genes']) for r in trace})==expected
    assert any(max(r['genes'])>=255 for r in trace) if n>255 else True
    assert data==original


def test_small_input_default_budget_stops_at_unique_space(tmp_path):
    data=count_fixture(4)
    path=tmp_path/'input.json';path.write_text(json.dumps(data),encoding='utf-8')
    result=adapter.solve(path,SolverSettings().model_dump())
    assert result['unique_full_decoder_calls']==24
    assert result['search_stop_reason']=='permutation_space_exhausted'
    assert result['audit_decoder_calls']==0 and result['initialization_decoder_calls']==1
    assert result['requested_decodes_per_attempt']==12000
    assert result['effective_decodes_per_attempt']==24


def test_encoding_keeps_legacy_hashes_and_large_gene_identity():
    import hashlib
    assert pack(range(180))==bytes(range(180))
    assert gene_digest(range(180))==hashlib.sha256(bytes(range(180))).hexdigest()
    assert pack(range(300))==tuple(range(300))
    different=list(range(300));different[256],different[257]=different[257],different[256]
    assert gene_digest(range(300))!=gene_digest(different)


@pytest.mark.parametrize('n',[1,300])
def test_api_accepts_tiny_and_large_counts(client,monkeypatch,n):
    monkeypatch.setattr(optimization_service,'ProcessPoolExecutor',lambda **kw:ThreadPoolExecutor(max_workers=1))
    data=count_fixture(n)
    upload=client.post('/api/input/upload',files={'file':('counts.json',json.dumps(data),'application/json')})
    assert upload.status_code==200,upload.text
    body=dict(dataset_id=upload.json()['id'],job_ids=[j['job_id'] for j in data['jobs']],
              horizon_start=data['metadata']['origin_datetime'],horizon_end=data['metadata']['horizon_end_datetime'],
              algorithms=[adapter.MODE],settings=dict(grouped_max_decodes=32,runs=1,due_group_days=1))
    preview=client.post('/api/schedules/preview',json=body)
    assert preview.status_code==200 and preview.json()['availability'][adapter.MODE]['available'],preview.text
    valid=client.post('/api/schedules/validate',json=body)
    assert valid.status_code==200 and valid.json()['valid'],valid.text
    started=client.post('/api/schedules/run',json=body)
    assert started.status_code==202,started.text
    result=wait_result(client,started.json()['run_id'])
    assert result['selected']['feasible'],result
    assert result['selected']['metadata']['total_jobs']==n
    assert client.get('/api/schedules/'+started.json()['run_id']+'/export.xlsx').status_code==200


def test_exact180_trajectory_matches_old_search(tmp_path,monkeypatch):
    from backend.services.algorithms import grouped_lns_guidance as production
    from experiments.due_group_guided_lns_v5.guidance import search_class as historical_search_class
    root=Path(__file__).resolve().parents[2]
    content=(root/'experiments/app_grouped_lns_verification_180_v5/results/frozen180.json').read_bytes()
    path=tmp_path/'input.json';path.write_bytes(content)
    settings=SolverSettings(grouped_max_decodes=32,due_group_days=1).model_dump()
    new=adapter.solve(path,settings,evidence_dir=tmp_path/'new')
    monkeypatch.setattr(production,'search_class',historical_search_class)
    # Old engine has no new count fields; parity tests use its actual trace instead.
    from experiments.min_tardy_enhanced_v5.search import decoder
    from backend.solver_v5 import solve_improved_ga_instance as ga
    data=json.loads(content);dec=decoder(data)
    warm=min(ga._deterministic_seeds(dec,True),key=lambda ch:ga.structural_surrogate(ch,dec))
    Class,_=historical_search_class(data,1)
    from experiments.min_tardy_enhanced_v5 import search
    class OldAppSearch(Class):
        def validate_elite(self,ch,metrics,raw):
            adapter.checked_raw(raw,self.data)
            self.validations+=1
            return search.Elite(ch,metrics,search.guidance(self.dec,raw),gzip.compress(json.dumps(raw).encode()),{'status':'PASS'})
    old_folder=tmp_path/'old';old_folder.mkdir()
    old=OldAppSearch(data,warm,42,32,old_folder,lambda s:None).run()
    new_trace=json.loads(gzip.decompress((tmp_path/'new/seed-42/trace.json.gz').read_bytes()))
    assert new_trace==old['trace']
    assert new['schedule']==old['raw_schedule']
