# App-owned copy of experiments/min_tardy_lns_improvement_v5/feasibility_aware_repair.py; research source remains unchanged.
"""Research-only reinsertion. Estimates are neither schedules nor feasibility proofs.

The AST adapter changes ONLY the original LNS reinsertion tail. The original
destroy statements and final remainder repair execute verbatim in both arms.
"""
import ast
import bisect
from collections import defaultdict
import gzip
import inspect
import json
import math
import types
from backend.services.algorithms import grouped_lns_search as original
from experiments.tardiness_root_cause_92 import helpers


class FeasibilityAwareLNSRepair:
    """Bounded insertion using input readiness, calendar routes and soft losses.

    Frozen anchor reservations only approximate the changed prefix. We do not
    reserve a new multi-job schedule, rebuild 2C, or call any full decoder here.
    Every estimate must subsequently face the unchanged screening and decoder.
    """
    SLOT_CAP = 8

    def __init__(self, data):
        self.data = data
        self.jobs = [q['job_id'] for q in data['jobs']]
        self.info = {q['job_id']: q for q in data['jobs']}
        self.windows = {r: helpers.merge((w['start_min'], w['end_min']) for w in ws)
                        for r, ws in data['resource_windows'].items()}
        self.lb = helpers.isolated_lower_bounds(data, self.windows)
        self.proc = {(q['job_id'], q['operation_code']): q['processing_min'] for q in data['job_operations']}
        self.lag = {(q['job_id'], q['pred'], q['succ']): q['lag_min'] for q in data['precedence']}
        self.cycles = defaultdict(list)
        for q in data['oil_cycles']:
            self.cycles[q['job_id']].append(q)
        for vv in self.cycles.values():
            vv.sort(key=lambda q: q['cycle_no'])
        self.domains = {}
        self.calls = 0
        self.logs = []
        self.last_destroy = None
        self.anchor_sha = None

    def domain(self, req):
        key = tuple(req)
        if key not in self.domains:
            vv = helpers.feasible_starts(self.windows, req)
            self.domains[key] = (vv, [b for a, b in vv])
        return self.domains[key]

    def calendar_start(self, req, ready):
        if not math.isfinite(ready):
            return math.inf
        vv, ends = self.domain(req)
        k = bisect.bisect_left(ends, ready - 1e-9)
        return max(ready, vv[k][0]) if k < len(vv) else math.inf

    def anchor(self, center, dec):
        sha = original.digest(center.genes)
        if sha == self.anchor_sha:
            return
        self.anchor_sha = sha
        self.pre_end = {}
        events = defaultdict(list)
        for row in json.loads(gzip.decompress(center.raw_gzip)):
            if row.get('Operation_Code') == 'PRE':
                self.pre_end[row['Job_ID']] = row['Completion_Min']
            # Setup/batch owner sets must all remain in the prefix to be used.
            owners = frozenset(dec.job_index[j] for j in row['Job_ID'].split(';') if j in dec.job_index)
            for rid, offset, duration in helpers.spans(row, self.data):
                if duration > 0:
                    events[rid].append((row['Start_Min'] + offset, row['Start_Min'] + offset + duration, owners))
        self.busy = {}
        for r, vv in events.items():
            vv.sort()
            self.busy[r] = (vv, [a for a, b, owners in vv])

    def projected_start(self, req, ready, prefix):
        """Input calendar plus retained anchor-prefix reservations; no mutation."""
        candidate = self.calendar_start(req, ready)
        for _ in range(256):
            if not math.isfinite(candidate):
                return math.inf
            bump = candidate
            for rid, offset, duration in req:
                vv, starts = self.busy.get(rid, ([], []))
                k = max(0, bisect.bisect_right(starts, candidate + offset) - 1)
                while k < len(vv) and vv[k][0] < candidate + offset + duration - 1e-9:
                    a, b, owners = vv[k]
                    if b > candidate + offset + 1e-9 and owners and owners <= prefix:
                        bump = max(bump, b - offset)
                    k += 1
            if bump <= candidate + 1e-9:
                return candidate
            candidate = self.calendar_start(req, bump)
        return math.inf  # bounded proxy exhaustion, NOT a decoder failure

    def route(self, j, pre_ready, prefix):
        """Project ONE job's route with original durations/lags/OIL phases.

        Frozen prefix effects are conditional estimates; changed successors and
        newly inserted jobs are not scheduled into the anchor resource tables.
        """
        def place(op, ready):
            duration = self.proc[j, op]
            req = [(r, 0., duration) for r in self.data['resource_by_operation'][op]]
            start = self.projected_start(req, ready, prefix)
            return start, start + duration
        ps, pe = place('PRE', max(pre_ready, self.lb[j]['starts']['PRE']))
        fs, fe = place('FINAL', max(ps + self.lag[j, 'PRE', 'FINAL'], pe - self.proc[j, 'FINAL']))
        _, le = place('LASER', fe + self.lag[j, 'FINAL', 'LASER'])
        _, se = place('SCALE', le + self.lag[j, 'LASER', 'SCALE'])
        t = se + self.lag[j, 'SCALE', 'OIL']
        for q in self.cycles[j]:
            load, auto, unload = q['w4_load_min'], q['auto_dip_min'], q['w5_unload_min']
            duration = load + auto + unload
            req = [('WS_OIL', 0., duration), ('OP_2A', 0., load), ('OP_PACK', duration - unload, unload)]
            t = self.projected_start(req, t, prefix) + duration
        _, seal = place('SEAL', t + self.lag[j, 'OIL', 'SEAL'])
        _, visual = place('VISUAL', seal + self.lag[j, 'SEAL', 'VISUAL'])
        return ps, pe, visual

    def product(self, gene):
        return self.info[self.jobs[gene]]['product_code']

    def slots(self, rest, block, seq):
        """Bounded original/due/readiness/compatible/product-boundary positions."""
        j = self.jobs[block[0]]
        q = self.info[j]
        old = min(seq.index(v) for v in block)
        original_slot = sum(seq.index(v) < old for v in rest)
        due_slot = next((k for k, v in enumerate(rest) if self.info[self.jobs[v]]['due_min'] > q['due_min']), len(rest))
        # This readiness is input-only; never the incumbent's observed PRE.
        ready_slot = next((k for k, v in enumerate(rest)
                           if self.lb[self.jobs[v]]['starts']['PRE'] >= self.lb[j]['starts']['PRE']), len(rest))
        slots = [original_slot, due_slot, ready_slot]
        compatible = [k + 1 for k, v in enumerate(rest)
                      if self.info[self.jobs[v]]['batch_key'] == q['batch_key']]
        slots += sorted(compatible, key=lambda k: abs(k - due_slot))[:2]
        boundaries = [k for k in range(len(rest) + 1)
                      if (k and self.product(rest[k-1]) == q['product_code'])
                      or (k < len(rest) and self.product(rest[k]) == q['product_code'])]
        slots += sorted(boundaries, key=lambda k: (abs(k-due_slot), abs(k-original_slot)))[:5]
        slots += [max(0, original_slot-2), min(len(rest), original_slot+2), len(rest), 0]
        return list(dict.fromkeys(slots))[:self.SLOT_CAP]

    @staticmethod
    def displacement_risk(slack, delay, duration):
        # Continuous SOFT loss, <=1/job; no on-time job is prohibited from moving.
        return min(1., max(0., delay) / max(1., slack + duration))

    def score(self, center, dec, rest, block, position, inserted):
        prefix = frozenset(rest[:position])
        g = center.guide
        pred = self.jobs[rest[position-1]] if position else None
        ready = self.pre_end[pred] if pred else 0.
        previous_product = self.info[pred]['product_code'] if pred else None
        rescue = 0
        loss = 0.
        lateness = 0.
        projected = {}
        for gene in block:
            j = self.jobs[gene]
            product = self.product(gene)
            if pred and previous_product != product:
                setup = self.data['setup_matrix'][previous_product][product]
                ready = max(ready, projected.get(pred, g['completion'][pred]))
                if setup:
                    req = [(r, 0., setup) for r in self.data['setup_resources']]
                    ready = self.projected_start(req, ready, prefix) + setup
            ps, pe, visual = self.route(j, ready, prefix)
            q = self.info[j]
            if q['batch_qty'] % 10 == 5:
                partners = [v for v in rest if v != gene and self.info[self.jobs[v]]['batch_key'] == q['batch_key']
                            and self.info[self.jobs[v]]['batch_qty'] % 10 == 5]
                partners += [v for v in block if v != gene and self.info[self.jobs[v]]['batch_key'] == q['batch_key']
                             and self.info[self.jobs[v]]['batch_qty'] % 10 == 5]
                partner_visual = min((projected.get(self.jobs[v],
                    max(self.lb[self.jobs[v]]['visual_lb'], g['visual'][self.jobs[v]] + ps-g['pre'][j])
                    if v in block else g['visual'][self.jobs[v]]) for v in partners), default=math.inf)
                visual = max(visual, partner_visual)
            t = visual
            duration = self.data['batching']['processing_min_per_batch']
            req = [(r, 0., duration) for r in self.data['resource_by_operation']['2C_BATCH']]
            for _ in range((q['batch_qty'] + 9)//10):
                t = self.calendar_start(req, t) + duration
            projected[j] = t
            old_late = g['completion'][j] > q['due_min'] + 1e-6
            rescue += old_late and t <= q['due_min'] + 1e-6
            loss += (not old_late) and t > q['due_min'] + 1e-6
            lateness += max(0., t-q['due_min'])
            ready = pe
            previous_product = product
            pred = j
        # Estimate downstream displacement through the retained PRE suffix.
        if position < len(rest):
            nxt = self.jobs[rest[position]]
            next_ready = ready
            if self.info[nxt]['product_code'] != previous_product:
                next_ready = max(next_ready, projected[pred]) + self.data['setup_matrix'][previous_product][self.info[nxt]['product_code']]
            delay = max(0., next_ready - g['pre'][nxt])
            for k in range(position, len(rest)):
                j = self.jobs[rest[k]]
                if k > position:
                    pj = self.jobs[rest[k-1]]
                    delay = max(0., delay - max(0., g['pre'][j]-self.pre_end[pj]))
                slack = dec.due[j] - g['completion'][j]
                if slack >= -1e-6:
                    loss += self.displacement_risk(max(0., slack), delay, self.proc[j, 'PRE'])
                if delay <= 1e-9:
                    break
        product_edges_before = sum(self.product(a) != self.product(b) for a, b in zip(rest, rest[1:]))
        trial = rest[:position]+block+rest[position:]
        added_edges = sum(self.product(a) != self.product(b) for a, b in zip(trial, trial[1:]))-product_edges_before
        finite = all(math.isfinite(x) for x in projected.values())
        # A repair ordering only, NEVER the search objective or a reported KPI.
        score = (not finite, loss-rescue, lateness, added_edges, abs(position-inserted))
        return score, dict(position=position, estimated_rescues=rescue, soft_displacement=loss,
                           estimated_lateness_min=lateness, added_product_edges=added_edges,
                           finite_projection=finite, estimated_completion=projected)

    def reinsert(self, center, dec, rng, seq, removed, rest):
        if hasattr(self,'check_stop'):self.check_stop()
        before = dec.full_calls
        self.anchor(center, dec)
        self.calls += 1
        self.last_destroy = tuple(removed)
        pending = set(removed)
        blocks = []
        # Match removed compatible remainders, without destroying extra genes.
        while pending:
            gene = min(pending, key=lambda v: (dec.due[self.jobs[v]] -
                (self.lb[self.jobs[v]]['final_2c_lb']-self.lb[self.jobs[v]]['starts']['PRE']), seq.index(v)))
            pending.remove(gene)
            q = self.info[self.jobs[gene]]
            partner = [v for v in pending if self.info[self.jobs[v]]['batch_key'] == q['batch_key']
                       and self.info[self.jobs[v]]['batch_qty'] % 10 == 5]
            block = [gene]
            if q['batch_qty'] % 10 == 5 and partner:
                v = min(partner, key=lambda v: (abs(self.lb[self.jobs[v]]['starts']['PRE']-self.lb[self.jobs[gene]]['starts']['PRE']), v))
                block.append(v)
                pending.remove(v)
            blocks.append(block)
        details = []
        for block in blocks:
            positions = self.slots(rest, block, seq)
            ranked = [(self.score(center, dec, rest, block, k, seq.index(block[0])), k) for k in positions]
            # Random tie choice permits diversity without changing the objective.
            best = min(v[0][0] for v in ranked)
            chosen = rng.choice([v for v in ranked if v[0][0] == best])
            (_, detail), pos = chosen
            detail['jobs'] = [self.jobs[v] for v in block]
            detail['tested_positions'] = positions
            details.append(detail)
            rest[pos:pos] = block
        assert len(rest) == len(seq) and set(rest) == set(seq)
        assert dec.full_calls == before, 'Repair scoring called the full decoder'
        self.logs.append(dict(invocation=self.calls, anchor_sha256=self.anchor_sha, removed=list(removed), details=details))
        return rest


def repaired_move(repair):
    """Clone the function, replacing exactly LNS strategy..seq=rest, privately."""
    tree = ast.parse(inspect.getsource(original.move))
    matches = []
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and ast.unparse(node.test) == "operator == 'lns'":
            matches.append(node)
    assert len(matches) == 1
    node = matches[0]
    start = next(k for k, stmt in enumerate(node.body) if isinstance(stmt, ast.Assign)
                 and any(isinstance(v, ast.Name) and v.id == 'strategy' for v in stmt.targets))
    assert ast.unparse(node.body[-1]) == 'seq = rest'
    node.body[start:] = ast.parse('seq = _experimental_repair.reinsert(center, dec, rng, seq, removed, rest)').body
    ast.fix_missing_locations(tree)
    namespace = dict(original.__dict__, _experimental_repair=repair)
    exec(compile(tree, '<isolated LNS repair adapter>', 'exec'), namespace)
    return namespace['move']


def clone_run(move):
    fun = original.Search._run_search
    namespace = dict(fun.__globals__, move=move)
    return types.FunctionType(fun.__code__, namespace, fun.__name__, fun.__defaults__, fun.__closure__)


def observed_original_move(observer):
    """Read-only hook immediately before original repair; consumes no RNG."""
    tree = ast.parse(inspect.getsource(original.move))
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.If)
                and ast.unparse(n.test) == "operator == 'lns'")
    k = next(k for k, n in enumerate(node.body) if isinstance(n, ast.Assign)
             and any(isinstance(v, ast.Name) and v.id == 'strategy' for v in n.targets))
    node.body[k:k] = ast.parse('_observe_destroy(tuple(removed))').body
    ast.fix_missing_locations(tree)
    namespace = dict(original.__dict__, _observe_destroy=observer)
    exec(compile(tree, '<original LNS observation only>', 'exec'), namespace)
    return namespace['move']
