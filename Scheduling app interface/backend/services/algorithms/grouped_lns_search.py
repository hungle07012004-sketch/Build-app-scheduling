# App-owned copy of experiments/min_tardy_enhanced_v5/search.py; research source remains unchanged.
"""Isolated adaptive tardy search. Physical feasibility belongs to V5 decoder."""
from collections import defaultdict
from dataclasses import dataclass
import gzip
import hashlib
import json
import math
import itertools
import random
import time
from experiments.min_tardy_jobs_v5 import objectives as o
from backend.services.algorithms.grouped_lns_encoding import pack, gene_digest

h=o.hybrid
p=h.previous
OPS=('insertion','swap','block','pair','lns','random')

class SearchTimeLimit(Exception):
    """Cooperative stop at a search boundary; never interrupt physical decoding."""

def key(m):
    if not all(math.isfinite(v) for v in m[:3]):return (math.inf,math.inf,math.inf)
    return m[2],m[1],m[0]

def digest(ch):return gene_digest(ch)

def distance(a,b):
    ea=set(zip(a,a[1:]));eb=set(zip(b,b[1:]))
    return 1-len(ea&eb)/max(1,len(ea))

def decoder(data):
    Parent=o.canonical_decoder_class()
    class FullDecoder(Parent):
        def __init__(self,data):
            super().__init__(data);self.raw=None;self.error=None;self.work_estimate=h.estimates(data)
        def decode(self,chromosome,keep_schedule=False,validate_chromosome=True):
            self.raw=None;self.error=None
            try:
                metrics,rows=super().decode(chromosome,keep_schedule=True,validate_chromosome=validate_chromosome)
            except RuntimeError as exc:
                self.error=str(exc);raise
            self.raw=rows
            return metrics,rows
    return FullDecoder(data)

def guidance(dec,raw):
    pre={};vis={};partners=defaultdict(set)
    for row in raw:
        if row.get('Operation_Code')=='PRE':pre[row['Job_ID']]=row['Start_Min']
        if row.get('Operation_Code')=='VISUAL':vis[row['Job_ID']]=row['Completion_Min']
        if row['Event_Type']=='2C_BATCH':
            ids=row['Job_ID'].split(';')
            for j in ids:partners[j].update(set(ids)-{j})
    completion=dict(dec.completions)
    return dict(completion=completion,pre=pre,visual=vis,partners={j:sorted(v) for j,v in partners.items()},
        tardiness={j:max(0.,completion[j]-dec.due[j]) for j in dec.jobs})

@dataclass
class Elite:
    genes: bytes | tuple[int, ...]
    metrics: tuple
    guide: dict
    raw_gzip: bytes
    certificate: dict

def validate(raw,data,metrics):
    from backend.services.algorithms.grouped_lns_adapter import checked_raw
    verified=checked_raw(raw,data)
    if key(metrics)!=(verified['tardy_jobs'],verified['total_tardiness_min'],verified['makespan_min']):
        raise ValueError('Search/independent validation metrics differ')
    return verified,[]

def focused_genes(center,dec,rng):
    g=center.guide
    late=[i for i in center.genes if g['completion'][dec.jobs[i]]>dec.due[dec.jobs[i]]+o.EPS_APP]
    if not late:return list(center.genes)
    # Small actual lateness is a salvageability HEURISTIC, not a feasibility LB.
    late.sort(key=lambda i:(g['tardiness'][dec.jobs[i]]/max(1,dec.work_estimate[dec.jobs[i]]),g['tardiness'][dec.jobs[i]]))
    focus=late[:min(30,len(late))]
    near=[i for i in center.genes if abs(g['completion'][dec.jobs[i]]-dec.due[dec.jobs[i]])<1440]
    return focus+near or late

def move(center,dec,rng,operator,restarting=False):
    seq=list(center.genes);n=len(seq);focus=focused_genes(center,dec,rng)
    gene=rng.choice(focus if rng.random()<.85 else seq);at=seq.index(gene)
    if operator=='insertion':
        if at:
            positions=[max(0,at-d) for d in (1,2,4,8,16,32)]+[rng.randrange(at)]
            target=rng.choice(positions)
        else:target=rng.randrange(n)
        seq.insert(target,seq.pop(at))
    elif operator=='swap':
        # Earlier PRE predecessors are candidate blockers, not proven causes.
        targets=list(range(max(0,at-24),at))
        if targets:
            targets.sort(key=lambda k:(dec.due[dec.jobs[seq[k]]]-center.guide['completion'][dec.jobs[seq[k]]]),reverse=True)
            target=rng.choice(targets[:max(2,len(targets)//2)])
        else:target=rng.randrange(n)
        seq[at],seq[target]=seq[target],seq[at]
    elif operator=='block':
        a=at;b=min(n,at+rng.randint(1,5))
        if rng.random()<.4:
            while a and dec.product[dec.jobs[seq[a-1]]]==dec.product[dec.jobs[gene]] and at-a<10:a-=1
            while b<n and dec.product[dec.jobs[seq[b]]]==dec.product[dec.jobs[gene]] and b-a<14:b+=1
        block=seq[a:b];del seq[a:b]
        target=rng.randrange(min(len(seq),a)+1) if rng.random()<.8 else rng.randrange(len(seq)+1)
        seq[target:target]=block
    elif operator=='pair':
        pairs=[]
        for j,ps in center.guide['partners'].items():
            for partner in ps:
                if j<partner:
                    gap=abs(center.guide['visual'][j]-center.guide['visual'][partner])
                    salvage=min(center.guide['tardiness'][j],center.guide['tardiness'][partner])
                    pairs.append((gap/(1+salvage/1440),dec.job_index[j],dec.job_index[partner]))
        if not pairs:return move(center,dec,rng,'insertion',restarting)
        _,a,b=rng.choice(sorted(pairs,reverse=True)[:min(10,len(pairs))]);i,j=seq.index(a),seq.index(b)
        if i>j:i,j=j,i
        if rng.random()<.75:seq.insert(i+1,seq.pop(j))
        else:seq.insert(j-1,seq.pop(i))
    elif operator=='lns':
        count=rng.randint(6,24 if restarting else 14)
        targets=set(rng.sample(focus,min(len(focus),max(2,count//2))))
        for i in list(targets):
            pos=seq.index(i)
            if pos:targets.add(seq[pos-1])
            targets.update(dec.job_index[j] for j in center.guide['partners'].get(dec.jobs[i],[]))
        remaining=[i for i in seq if i not in targets];rng.shuffle(remaining)
        removed=list(targets)+remaining[:max(0,count-len(targets))]
        rng.shuffle(removed);removed=removed[:count];chosen=set(removed);rest=[i for i in seq if i not in chosen]
        strategy=rng.choice(('edd','slack','product','random'))
        if strategy=='edd':removed.sort(key=lambda i:dec.due[dec.jobs[i]])
        elif strategy=='slack':removed.sort(key=lambda i:dec.due[dec.jobs[i]]-dec.work_estimate[dec.jobs[i]])
        elif strategy=='product':removed.sort(key=lambda i:(dec.product[dec.jobs[i]],dec.due[dec.jobs[i]]))
        for i in removed:
            old=seq.index(i)
            if strategy=='random':target=rng.randrange(len(rest)+1)
            elif strategy=='product':
                slots=[k+1 for k,v in enumerate(rest) if dec.product[dec.jobs[v]]==dec.product[dec.jobs[i]]]
                target=rng.choice(slots) if slots else rng.randrange(len(rest)+1)
            else:
                edd=next((k for k,v in enumerate(rest) if dec.due[dec.jobs[v]]>dec.due[dec.jobs[i]]),len(rest))
                target=rng.choice([edd,rng.randrange(min(old,len(rest))+1)])
            rest.insert(target,i)
        seq=rest
    elif operator=='random':
        for _ in range(rng.randint(1,6 if restarting else 3)):
            a,b=rng.sample(range(n),2)
            if rng.random()<.5:seq[a],seq[b]=seq[b],seq[a]
            else:seq.insert(b,seq.pop(a))
    else:raise ValueError('Unknown operator')
    assert len(seq)==n and set(seq)==set(center.genes)
    from backend.solver_v5.solve_improved_ga_instance import repair_product_change_remainders
    child=repair_product_change_remainders(pack(seq),dec)
    assert dec.valid_chromosome_indices(child)
    return child

def surrogate(ch,center,dec):
    # Skeleton-slot estimate: retain actual PRE start time at each anchor slot,
    # add that candidate job's observed PRE-to-final-2C elapsed duration. Ignore
    # changed setup/queues/calendar/pairing: this is NEVER a reported actual KPI.
    g=center.guide;slots=[g['pre'][dec.jobs[i]] for i in center.genes]
    pred=[];count=0;total=0.
    for pos,i in enumerate(ch):
        j=dec.jobs[i];ready=max(dec.release[j],dec.element[j],dec.loop[j])
        completion=max(slots[pos],ready)+(g['completion'][j]-g['pre'][j])
        count+=completion>dec.due[j]+o.EPS_APP;total+=max(0.,completion-dec.due[j]);pred.append(completion)
    return int(count),total,max(pred)

def select_screen(pool,center,dec,rng,take=8):
    scored=sorted(pool,key=lambda item:(surrogate(item[0],center,dec),digest(item[0])))
    k=min(take,len(scored));greedy=max(1,k//2);selected=scored[:greedy]
    rest=[x for x in scored if x not in selected]
    # Two diverse candidates plus uniform exploration; screening is fixed.
    for _ in range(min(2,k-len(selected))):
        x=max(rest,key=lambda z:min(distance(z[0],q[0]) for q in selected))
        selected.append(x);rest.remove(x)
    if len(selected)<k:selected+=rng.sample(rest,k-len(selected))
    return selected,[x for x in pool if x not in selected]

class Search:
    def __init__(self,data,warm,seed,budget,folder,log):
        self.data=data;self.dec=decoder(data);self.rng=random.Random(seed);self.seed=seed
        self.audit_rng=random.Random(seed^0xA0D17);self.budget=budget;self.audit_budget=budget//12
        self.main_budget=budget-self.audit_budget;self.folder=folder;self.log=log
        self.cache={};self.trace=[];self.archive=[];self.leader=None;self.discarded={};self.audit_rows=[]
        self.stats={op:dict(proposed=0,trials=0,reward=0.,improvements=0) for op in OPS}
        self.requests=0;self.hits=0;self.validations=0;self.improvements=0;self.restarts=0;self.last_improvement=0
        self.screened=0;self.proposed=0;self.round=0;self.warm=pack(warm);self.validation_wall=0.
        self.trajectory=[];self.restarting=0;self.started=time.perf_counter()
        self.time_limit_sec=None;self.stop_reason=None;self.last_heartbeat=0.;self.phase='initialization'
    def heartbeat(self,phase=None,force=False):
        if phase:self.phase=phase
        elapsed=time.perf_counter()-self.started
        if not force and elapsed-self.last_heartbeat<10:return
        self.last_heartbeat=elapsed
        best=key(self.leader.metrics) if self.leader else None
        payload=dict(seed=self.seed,iteration=len(self.cache),limit=self.budget,phase=self.phase,
            elapsed_sec=elapsed,time_limit_sec=self.time_limit_sec,updated_at=time.time(),
            best_tardy_jobs=best[0] if best else None,best_total_tardiness_min=best[1] if best else None,
            best_makespan_min=best[2] if best else None,scope='Unique full decodes')
        temporary=self.folder/'progress.tmp'
        temporary.write_text(json.dumps(payload,allow_nan=False),encoding='utf-8')
        temporary.replace(self.folder/'progress.json')
    def check_limits(self):
        self.heartbeat()
        if self.time_limit_sec is not None and time.perf_counter()-self.started>=self.time_limit_sec:
            self.stop_reason='time_limit'
            raise SearchTimeLimit()
    def validate_elite(self,ch,metrics,raw):
        tick=time.perf_counter();k,_=validate(raw,self.data,metrics)
        self.validation_wall+=time.perf_counter()-tick;self.validations+=1
        return Elite(ch,metrics,guidance(self.dec,raw),gzip.compress(json.dumps(raw,separators=(',',':')).encode(),compresslevel=1),
            dict(status='PASS',full_decode_index=len(self.cache),raw_sha256=hashlib.sha256(json.dumps(raw,separators=(',',':')).encode()).hexdigest(),tardy_jobs=k['tardy_jobs']))
    def evaluate(self,ch,operator,phase):
        self.phase='screening_audit' if phase=='screening_audit' else 'initialization' if operator=='initialization' else 'decoding'
        self.check_limits()
        ch=pack(ch);self.requests+=1
        if ch in self.cache:self.hits+=1;return self.cache[ch]
        if len(self.cache)>=self.budget:raise AssertionError('Decode budget exceeded')
        if not self.dec.valid_chromosome_indices(ch):raise AssertionError('Corrupt permutation')
        before=key(self.leader.metrics) if self.leader else (math.inf,math.inf,math.inf)
        metrics=self.dec.decode_indices(ch);self.cache[ch]=metrics
        improved=key(metrics)<before
        self.trace.append(dict(index=len(self.cache),phase=phase,operator=operator,genes=list(ch),candidate_sha256=digest(ch),
            cmax_min=metrics[0],total_tardiness_min=metrics[1],tardy_jobs=metrics[2],feasible=math.isfinite(metrics[0]),
            decoder_error=self.dec.error,incumbent_improved=improved))
        if math.isfinite(metrics[0]):
            # Every archived entry is independently validated before admission.
            diverse=not self.archive or min(distance(ch,x.genes) for x in self.archive)>.025
            eligible=improved or (len(self.cache)%16==0 and diverse and
                (len(self.archive)<12 or metrics[2]<=self.leader.metrics[2]+4))
            if eligible:
                elite=self.validate_elite(ch,metrics,self.dec.raw)
                candidates=self.archive+[elite]
                best=sorted(candidates,key=lambda x:key(x.metrics))[:8]
                rest=[x for x in candidates if x not in best]
                while len(best)<12 and rest:
                    pick=max(rest,key=lambda x:min(distance(x.genes,y.genes) for y in best))
                    best.append(pick);rest.remove(pick)
                self.archive=best
                if improved:self.leader=elite
        if improved:
            if self.leader is None:raise AssertionError('Missing validated incumbent')
            self.improvements+=1;self.last_improvement=len(self.cache)
            self.trajectory.append(dict(evaluation=len(self.cache),**dict(zip(('tardy_jobs','total_tardiness_min','cmax_min'),key(metrics)))))
        if operator in self.stats:
            s=self.stats[operator];s['trials']+=1
            # Proposal-adaptation rewards only; objective remains exact lexicographic.
            reward=(10 if metrics[2]<before[0] else 2) if improved else (.1 if math.isfinite(metrics[0]) else 0.)
            s['reward']+=reward;s['improvements']+=int(improved)
        self.heartbeat(force=len(self.cache)==1)
        return metrics
    def checkpoint(self,label):
        payload=dict(seed=self.seed,budget=self.budget,completed_unique_decodes=len(self.cache),rng_state=self.rng.getstate(),
            operator_stats=self.stats,archive=[dict(genes=list(e.genes),metrics=e.metrics,certificate=e.certificate) for e in self.archive],
            cache=[dict(genes=list(ch),metrics=m) for ch,m in self.cache.items()],requests=self.requests,cache_hits=self.hits,
            restarts=self.restarts,trajectory=self.trajectory,
            note='Evidence checkpoint; automatic exact resume is not implemented. Raw validated leader stored alongside.')
        p.save_json(self.folder/f'checkpoint-{label}.json',payload)
        with (self.folder/f'leader-{label}.json.gz').open('xb') as f:f.write(self.leader.raw_gzip)
    def choose_center(self):
        if self.restarting:
            self.restarting-=1
            far=sorted(self.archive,key=lambda x:distance(x.genes,self.leader.genes),reverse=True)
            return self.rng.choice(far[:max(1,len(far)//2)])
        if self.rng.random()<.65:return self.leader
        ranked=sorted(self.archive,key=lambda x:key(x.metrics))
        return self.rng.choices(ranked,weights=[1/math.sqrt(i+1) for i in range(len(ranked))],k=1)[0]
    def run(self):
        self.heartbeat(force=True)
        try:
            return self._run_search()
        except SearchTimeLimit:
            if self.leader is None:
                raise ValueError('Min Tardy reached its time limit before finding a feasible schedule. Increase the Min Tardy time limit or check batching/calendar constraints.') from None
            return self.finish(key(self.leader.metrics))

    def _run_search(self):
        if len(self.dec.jobs)<=5 or (len(self.dec.jobs)<=8 and self.budget==math.factorial(len(self.dec.jobs))):
            return self.run_small()
        # Initialization is counted, with exact verified warm start first.
        try:
            initial=h.initial_population(self.dec,self.rng,24,self.warm)
        except RuntimeError:
            if len(self.dec.jobs)<=8:
                return self.run_small()
            raise
        assert initial[0]==self.warm
        for ch in initial:self.evaluate(ch,'initialization','native')
        last_checkpoint=0;last_restart=0
        while len(self.cache)<self.main_budget:
            if len(self.cache)-self.last_improvement>=128 and len(self.cache)-last_restart>=128:
                self.restarts+=1;self.restarting=6;last_restart=len(self.cache)
            center=self.choose_center();pool=[];seen=set();attempts=0
            weights=[.25+self.stats[op]['reward']/math.sqrt(1+self.stats[op]['trials']) for op in OPS]
            while len(pool)<24 and attempts<2400:
                self.phase='candidate_generation';self.check_limits()
                attempts+=1
                op=self.rng.choices(OPS,weights=weights,k=1)[0]
                if self.restarting and self.rng.random()<.6:op='lns'
                ch=move(center,self.dec,self.rng,op,bool(self.restarting))
                self.stats[op]['proposed']+=1
                if ch not in self.cache and ch not in seen:pool.append((ch,op));seen.add(ch)
            if not pool:
                # Degenerate/repaired neighborhoods can exhaust reachable proposals.
                # Report actual calls instead of hanging or charging cache hits.
                break
            selected,discarded=select_screen(pool,center,self.dec,self.rng,min(8,self.main_budget-len(self.cache)))
            self.proposed+=len(pool);self.screened+=len(discarded)
            for ch,op in discarded:self.discarded[ch]=dict(operator=op,anchor_sha256=digest(center.genes),predicted=surrogate(ch,center,self.dec))
            for ch,op in selected:self.evaluate(ch,op,'native')
            self.round+=1
            if len(self.cache)//256>last_checkpoint:
                last_checkpoint=len(self.cache)//256;self.checkpoint(str(len(self.cache)))
                self.log(f'progress seed={self.seed} calls={len(self.cache)}/{self.budget} best={key(self.leader.metrics)} archive={len(self.archive)} restarts={self.restarts}')
        pool=[ch for ch in self.discarded if ch not in self.cache]
        sampled=self.audit_rng.sample(pool,min(len(pool),self.audit_budget));before=key(self.leader.metrics)
        for ch in sampled:
            meta=self.discarded[ch];m=self.evaluate(ch,meta['operator'],'screening_audit')
            self.audit_rows.append(dict(candidate_sha256=digest(ch),**meta,actual_metrics=m,
                feasible=math.isfinite(m[0]),better_than_pre_audit=key(m)<before))
        return self.finish(before)

    def run_small(self):
        # All unique permutations are bounded (at most8!=40320). No operators
        # requiring two genes, fixed24 population or screened-out audit quota.
        self.audit_budget=0;self.main_budget=self.budget
        self.evaluate(self.warm,'initialization','native')
        pool=[pack(p) for p in itertools.permutations(range(len(self.dec.jobs))) if pack(p)!=self.warm]
        self.rng.shuffle(pool)
        for ch in pool:
            if len(self.cache)>=self.budget:break
            self.evaluate(ch,'enumeration','small_instance')
        return self.finish((math.inf,math.inf,math.inf))

    def finish(self,before):
        if self.leader is None:
            raise ValueError('No physically feasible schedule was found within the evaluated permutations; check batching/calendar or increase the budget.')
        actual=len(self.cache)
        assert actual==self.dec.full_calls==len(self.dec.seen)<=self.budget
        assert key(self.leader.metrics)==min(key(m) for m in self.cache.values())
        self.checkpoint('final')
        self.phase='finished';self.heartbeat(force=True)
        return dict(chromosome=[self.dec.jobs[i] for i in self.leader.genes],genes=list(self.leader.genes),metrics=self.leader.metrics,
            raw_schedule=json.loads(gzip.decompress(self.leader.raw_gzip)),archive=self.archive,
            counts=dict(unique_full_decodes=actual,native_decodes=actual-len(self.audit_rows),audit_decodes=len(self.audit_rows),
                initialization_decodes=sum(r['operator']=='initialization' for r in self.trace),
                stop_reason=self.stop_reason or ('permutation_space_exhausted' if len(self.dec.jobs)<=8 and actual==math.factorial(len(self.dec.jobs))
                    else 'decoder_budget' if actual==self.budget else 'candidate_space_exhausted'),
                requests=self.requests,cache_hits=self.hits,feasible_candidates=sum(math.isfinite(m[0]) for m in self.cache.values()),
                infeasible_candidates=sum(not math.isfinite(m[0]) for m in self.cache.values()),
                independently_validated_archive_admissions=self.validations,incumbent_improvements=self.improvements-1,
                restarts=self.restarts,proposed=self.proposed,screened_out=self.screened,
                audit_candidates_better_than_pre_audit=sum(a['better_than_pre_audit'] for a in self.audit_rows),
                audit_rescued=bool(self.audit_rows) and key(self.leader.metrics)<before,physical_full_reconstructions_for_validation=0),
            operator_stats=self.stats,trace=self.trace,audits=self.audit_rows,trajectory=self.trajectory,
            validation_wall_sec=self.validation_wall,runtime_sec=time.perf_counter()-self.started)
