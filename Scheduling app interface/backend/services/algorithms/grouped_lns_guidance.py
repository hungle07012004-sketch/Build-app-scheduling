# App-owned copy of experiments/due_group_guided_lns_v5/guidance.py; research source remains unchanged.
"""Soft grouping layered on the successful feasibility-aware LNS architecture."""
import ast
import inspect
import math
import textwrap
from backend.services.algorithms.grouped_lns_encoding import pack
from experiments.due_date_grouping_ga_v5.due_date_grouping import DueDateGrouping
from backend.services.algorithms.grouped_lns_repair import (
    FeasibilityAwareLNSRepair as Base, repaired_move, clone_run, original as search)


class GroupGuidedRepair(Base):
    def __init__(self,data,days):
        super().__init__(data)
        self.groups=DueDateGrouping(data,days*1440)
        self.partner_decisions=[]

    def slots(self,rest,block,seq):
        base=super().slots(rest,block,seq)
        j=self.jobs[block[0]];gid=self.groups.membership[j]
        anchors=[k+1 for k,v in enumerate(rest) if self.groups.membership[self.jobs[v]]==gid]
        anchors.sort(key=lambda k:(self.product(rest[k-1])!=self.product(block[0]),
            abs(self.lb[self.jobs[rest[k-1]]]['starts']['PRE']-self.lb[j]['starts']['PRE']),abs(k-base[0])))
        # Keep baseline slots and add at most two group-near opportunities.
        # Scoring count is bounded at ten; no full decoder in this method.
        return list(dict.fromkeys(base+anchors[:2]))[:10]

    def partner(self,gene,candidates,center,dec):
        j=self.jobs[gene]
        def rank(v):
            k=self.jobs[v]
            # Isolated calendar-aware lower estimates plus anchor VISUAL as a
            # conditional estimate. No partner gene or physical assignment.
            projected=max(self.lb[k]['visual_lb'],center.guide['visual'][k])
            target=max(self.lb[j]['visual_lb'],center.guide['visual'][j])
            wait=abs(projected-target)
            return wait, max(projected,target), abs(self.groups.membership[k]-self.groups.membership[j]),v
        chosen=min(candidates,key=rank)
        self.partner_decisions.append(dict(job=j,candidates=[self.jobs[v] for v in candidates],preferred=self.jobs[chosen],estimated_gap_min=rank(chosen)[0]))
        return chosen

    def score(self,center,dec,rest,block,position,inserted):
        if hasattr(self,'check_stop'):self.check_stop()
        score,detail=super().score(center,dec,rest,block,position,inserted)
        prefix=frozenset(rest[:position]);pred=self.jobs[rest[position-1]] if position else None
        ready=self.pre_end[pred] if pred else 0
        visuals={};clean=0
        for gene in block:
            j=self.jobs[gene]
            if pred and self.info[pred]['product_code']!=self.info[j]['product_code']:
                clear=center.guide['completion'][pred]
                clean+=max(0,clear-ready)
                ready=max(ready,clear)+self.data['setup_matrix'][self.info[pred]['product_code']][self.info[j]['product_code']]
            _,ready,visuals[j]=self.route(j,ready,prefix)
            pred=j
        gaps=[]
        for j,t in visuals.items():
            for partner in center.guide['partners'].get(j,[]):
                pt=visuals.get(partner,center.guide['visual'][partner])
                gaps.append(abs(t-pt) if math.isfinite(t) and math.isfinite(pt) else math.inf)
        gap=sum(gaps)
        # Group proximity NEVER outranks rescue/loss/lateness/partner wait/clean
        # estimates. It cannot justify a larger predicted partner gap on a tie.
        neighbors=rest[max(0,position-1):position+1]
        proximity=sum(abs(self.groups.membership[self.jobs[v]]-self.groups.membership[self.jobs[block[0]]]) for v in neighbors)
        detail.update(group_proximity=proximity,estimated_partner_gap_min=gap,estimated_clean_gate_min=clean)
        return (score[0],score[1],score[2],gap,clean,score[3],proximity,score[4]),detail


def _guided_reinsert():
    # Preserve original block construction and reinsertion, replacing only the
    # compatible-partner ranking expression with the conditional timing proxy.
    tree=ast.parse(textwrap.dedent(inspect.getsource(Base.reinsert)))
    matches=0
    for node in ast.walk(tree):
        if isinstance(node,ast.Assign) and len(node.targets)==1 and isinstance(node.targets[0],ast.Name) and node.targets[0].id=='v' and isinstance(node.value,ast.Call) and isinstance(node.value.func,ast.Name) and node.value.func.id=='min':
            node.value=ast.parse('self.partner(gene, partner, center, dec)',mode='eval').body
            matches+=1
    assert matches==1
    ast.fix_missing_locations(tree)
    namespace=dict(Base.reinsert.__globals__)
    exec(compile(tree,'<group-guided original reinsertion>','exec'),namespace)
    return namespace['reinsert']


GroupGuidedRepair.reinsert=_guided_reinsert()


def make_move(repair,grouped):
    base=repaired_move(repair)
    def move(center,dec,rng,operator,restarting=False):
        child=base(center,dec,rng,operator,restarting)
        if grouped and operator in ('insertion','block','pair') and rng.random()<.35:
            seq=list(child)
            focus=search.focused_genes(center,dec,rng)
            gene=rng.choice(focus)
            block=[gene]
            if operator=='pair':
                partners=center.guide['partners'].get(dec.jobs[gene],[])
                if partners:block.append(dec.job_index[partners[0]])
            elif operator=='block':
                at=seq.index(gene)
                block=seq[at:min(len(seq),at+3)]
            rest=[v for v in seq if v not in block]
            child=pack(repair.reinsert(center,dec,rng,seq,block,rest))
            from backend.solver_v5.solve_improved_ga_instance import repair_product_change_remainders
            child=repair_product_change_remainders(child,dec)
        assert dec.valid_chromosome_indices(child)
        return child
    return move


def search_class(data,days):
    repair=GroupGuidedRepair(data,days) if days else Base(data)
    move=make_move(repair,bool(days))
    class GuidedSearch(search.Search):
        _run_search=clone_run(move)
    return GuidedSearch,repair
