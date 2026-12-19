"""Time boundaries return validated incumbents; progress is not decode-only."""
import gzip
import json
import pytest
from backend.models.schemas import SolverSettings
from backend.services.algorithms import grouped_lns_adapter as adapter
from backend.services.algorithms import grouped_lns_search as search
from backend.services.algorithms import grouped_lns_guidance as guidance
from backend.services.progress_service import read_progress
from backend.services.result_standardizer import standardize
from backend.tests.test_grouped_lns_job_counts import count_fixture


@pytest.mark.parametrize('boundary,expected', [('initialization',1),('decoding',25),('screening_audit',31),('small_instance',2)])
def test_time_limit_returns_actual_best_and_counts(tmp_path,monkeypatch,boundary,expected):
    clock=[0.]
    monkeypatch.setattr(search.time,'perf_counter',lambda:clock[0])
    original=search.Search.evaluate
    def evaluate(self,ch,operator,phase):
        result=original(self,ch,operator,phase)
        if ((boundary=='initialization' and operator=='initialization') or
            (boundary=='decoding' and operator!='initialization' and phase=='native') or
            phase==boundary):
            clock[0]=2.
        return result
    monkeypatch.setattr(search.Search,'evaluate',evaluate)
    data=count_fixture(4 if boundary=='small_instance' else 9)
    path=tmp_path/'instance.json';path.write_text(json.dumps(data))
    result=adapter.solve(path,SolverSettings(grouped_max_decodes=32,grouped_time_limit=1).model_dump())
    assert result['search_stop_reason']=='time_limit'
    assert result['unique_full_decoder_calls']==expected
    assert result['audit_decoder_calls']==(1 if boundary=='screening_audit' else 0)
    assert standardize(adapter.MODE,result,data)['feasible']
    trace=json.loads(gzip.decompress((tmp_path/'glns/seed-42/trace.json.gz').read_bytes()))
    assert len(trace)==expected
    assert adapter.key(result['returned_metrics'])==min((r['tardy_jobs'],r['total_tardiness_min'],r['cmax_min']) for r in trace)
    progress=read_progress(path,adapter.MODE)
    assert progress['phase']=='finished' and progress['iteration']==expected
    assert progress['best_tardy_jobs']==result['tardy_jobs']


def test_time_limit_interrupts_repair_before_next_decode(tmp_path,monkeypatch):
    clock=[0.];monkeypatch.setattr(search.time,'perf_counter',lambda:clock[0])
    original=guidance.GroupGuidedRepair.score
    def expire(self,*args,**kwargs):
        clock[0]=2.
        return original(self,*args,**kwargs)
    monkeypatch.setattr(guidance.GroupGuidedRepair,'score',expire)
    data=count_fixture(9);path=tmp_path/'instance.json';path.write_text(json.dumps(data))
    result=adapter.solve(path,SolverSettings(grouped_max_decodes=32,grouped_time_limit=1).model_dump())
    assert result['search_stop_reason']=='time_limit'
    assert result['unique_full_decoder_calls']==24
    assert standardize(adapter.MODE,result,data)['feasible']


def test_no_feasible_incumbent_on_expiry_is_explicit(tmp_path,monkeypatch):
    def expire(self):
        self.stop_reason='time_limit'
        raise search.SearchTimeLimit()
    monkeypatch.setattr(search.Search,'check_limits',expire)
    path=tmp_path/'instance.json';path.write_text(json.dumps(count_fixture(9)))
    with pytest.raises(ValueError,match='before finding a feasible schedule'):
        adapter.solve(path,SolverSettings(grouped_max_decodes=32,grouped_time_limit=1).model_dump())


def test_progress_before_first_decode_and_damaged_sidecar_fallback(tmp_path):
    from backend.services.progress_service import log_path
    folder=tmp_path/'glns/seed-42';folder.mkdir(parents=True)
    path=tmp_path/'instance.json'
    value=dict(iteration=0,limit=12000,phase='initialization',elapsed_sec=10.,updated_at=100.,
        time_limit_sec=600.,best_tardy_jobs=None,best_total_tardiness_min=None,best_makespan_min=None)
    (folder/'progress.json').write_text(json.dumps(value))
    assert read_progress(path,adapter.MODE)==value
    (folder/'progress.json').write_text('{broken')
    log_path(path,adapter.MODE).write_text('calls=256/12000 best=(7, 153716.329, 66840.62)')
    assert read_progress(path,adapter.MODE)['iteration']==256


def test_runtime_setting_validation():
    assert SolverSettings().grouped_time_limit==600
    for value in (0,-1,7201,float('inf'),float('nan')):
        with pytest.raises(ValueError):SolverSettings(grouped_time_limit=value)
