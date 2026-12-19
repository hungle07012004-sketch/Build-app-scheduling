#!/usr/bin/env python3
"""Deterministic AL13 V5 job-priority baseline experiment (no optimization).
Place beside solve_mlpso_v3_instance.py. Uses its existing repair and fast decoder.
Python standard library only. Frozen inputs are never changed.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import inspect
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

DEFAULT_SIZES = [20, 40, 60, 80, 100, 120, 150, 180]
METRICS = ('makespan_min', 'total_tardiness_min', 'tardy_jobs', 'total_flow_time_min')


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def write_csv(path, rows):
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with path.open('w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False), encoding='utf-8')


def raw_rules(d):
    # Exact ordering keys of the first six rules in MLPSO _deterministic_seeds.
    # The workload proxy sums mandatory operations, OIL occupancy and 2C time;
    # it is NOT elapsed job duration or an online dispatching policy.
    j = d.jobs
    return {
        'FIFO': lambda i: (d.release[j[i]], d.priority[j[i]], j[i]),
        'SPT': lambda i: (d.min_workload[j[i]], d.release[j[i]], j[i]),
        'EDD': lambda i: (d.due[j[i]], d.release[j[i]], j[i]),
        'LPT': lambda i: (-d.min_workload[j[i]], d.release[j[i]], j[i]),
        'ProductFamily': lambda i: (d.product[j[i]], d.release[j[i]], j[i]),
        'BatchKey': lambda i: (d.batch_key[j[i]], d.release[j[i]], j[i]),
    }


def failure_kind(message):
    if 'unmatched 5-belt 2C remainder' in message:
        return 'decoder_structural_block'
    if any(s in message for s in ('no joint slot', 'no feasible OIL cycle slot', '2C horizon exhausted')):
        return 'decoder_no_available_slot'
    if 'odd number of 5-belt remainders' in message:
        return 'decoder_batching_block'
    # Unknown RuntimeErrors are not evidence of infeasibility.
    return None


def decode_case(d, sequence):
    try:
        metrics, _ = d.decode(sequence, keep_schedule=False, validate_chromosome=True)
    except RuntimeError as exc:
        kind = failure_kind(str(exc))
        if kind is None:
            raise
        return None, kind, str(exc)
    if not all(math.isfinite(float(metrics[k])) for k in METRICS):
        return None, 'decoder_nonfinite_metrics', 'Non-finite metrics returned by decoder'
    return metrics, 'feasible', ''


def validate_output(d, metrics, rows):
    # Output-level checks only, not an independent physical feasibility validator.
    batches = [r for r in rows if r['Event_Type'] == '2C_BATCH']
    if len(batches) != sum(d.qty.values()) // d.batch_size:
        raise AssertionError('Unexpected number of 2C batches')
    if not math.isclose(max(float(r['Completion_Min']) for r in batches),
                        metrics['makespan_min'], rel_tol=0, abs_tol=1e-6):
        raise AssertionError('Final 2C completion differs from makespan')
    for r in rows:
        if float(r['Start_Min']) < float(r['Ready_Min']) - 1e-6:
            raise AssertionError('Start earlier than recorded readiness')
        if not math.isclose(float(r['Completion_Min']) - float(r['Start_Min']),
                            float(r['Processing_Min']), rel_tol=0, abs_tol=1e-6):
            raise AssertionError('Event duration mismatch')
    setups = [r for r in rows if r['Event_Type'] == 'SETUP']
    return len(rows), len(batches), len(setups), sum(float(r['Processing_Min']) for r in setups)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--instances', type=Path, default=Path('benchmark_instances_v5_h60'))
    p.add_argument('--sizes', type=int, nargs='+', default=DEFAULT_SIZES)
    p.add_argument('--output', type=Path, default=None, help='New output directory; must not exist')
    p.add_argument('--verify-reference', action='store_true', help='Extra reference metric decode for each case')
    args = p.parse_args()
    if len(set(args.sizes)) != len(args.sizes) or any(n <= 0 for n in args.sizes):
        p.error('Sizes must be distinct positive integers')
    from solve_mlpso_v3_instance import _decoder_api, repair_product_change_remainders
    Fast, load_instance = _decoder_api(True)
    Ref, _ = _decoder_api(False)
    paths = {n: args.instances / f'AL13_n{n:03d}_i01.json' for n in args.sizes}
    for path in paths.values():
        if not path.is_file():
            raise FileNotFoundError(f'Missing frozen instance: {path.resolve()}')
    out = (args.output or Path('AL13_Dispatch_Baselines_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f'))).resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / 'schedules').mkdir()
    sources = [Path(__file__).resolve(), Path(inspect.getfile(Fast)).resolve(),
               Path(inspect.getfile(Ref)).resolve(), Path(inspect.getfile(repair_product_change_remainders)).resolve()]
    manifest = {
        'status': 'running', 'python': sys.version, 'sizes': args.sizes,
        'objective': 'MIN_CMAX_FINAL_2C', 'reference_check_enabled': args.verify_reference,
        'design': 'Static job-priority permutations, raw and structurally repaired. One timed metric decode per case; feasible cases decoded again for schedule export. No random seeds. No iterative optimization.',
        'spt_lpt_workload': 'sum of seven mandatory job-operation durations + OIL machine occupancy + quantity/10 * 2C batch duration; excludes setups and waits',
        'source_files': [{'file': str(s), 'sha256': sha256(s)} for s in sources],
        'instances': [{'jobs': n, 'path': str(path.resolve()), 'sha256': sha256(path)} for n, path in paths.items()],
        'expected_cases': len(paths) * 12,
    }
    write_json(out / 'manifest.json', manifest)
    summary, sequences = [], []
    print(f'OUTPUT: {out}', flush=True)
    for n, path in paths.items():
        data = load_instance(path)
        d = Fast(data)
        if len(d.jobs) != n:
            raise ValueError(f'{path}: expected {n} jobs')
        ref = Ref(data) if args.verify_reference else None
        for rule, key in raw_rules(d).items():
            t = time.perf_counter()
            raw = sorted(range(n), key=key)
            sort_s = time.perf_counter() - t
            for variant in ('raw', 'repaired'):
                t = time.perf_counter()
                indices = raw[:] if variant == 'raw' else list(repair_product_change_remainders(tuple(raw), d))
                repair_s = time.perf_counter() - t
                if sorted(indices) != list(range(n)):
                    raise AssertionError('Invalid permutation after ordering/repair')
                seq = [d.jobs[i] for i in indices]
                case = f'n{n:03d}_{rule}_{variant}'
                t = time.perf_counter()
                metrics, status, reason = decode_case(d, seq)
                decode_s = time.perf_counter() - t
                row = {'case': case, 'instance': d.name, 'jobs': n, 'rule': rule, 'variant': variant,
                       'status': status, 'reason': reason, 'repair_changed_sequence': int(raw != indices),
                       'positions_changed': sum(a != b for a, b in zip(raw, indices)),
                       'sequence_sha256': hashlib.sha256(json.dumps(seq, ensure_ascii=False).encode('utf-8')).hexdigest(),
                       'rule_sort_s': sort_s, 'copy_or_repair_s': repair_s, 'metric_decode_s': decode_s,
                       'rule_plus_decode_s': sort_s + repair_s + decode_s,
                       'timed_decoder_calls': 1, 'schedule_export_decoder_calls': 0, 'reference_decoder_calls': 0,
                       **{k: metrics[k] if metrics is not None else None for k in METRICS},
                       'event_count': None, 'batch_count': None, 'setup_count': None, 'setup_duration_min': None,
                       'schedule_file': None, 'reference_check': 'not_requested'}
                if ref is not None:
                    m2, status2, reason2 = decode_case(ref, seq)
                    if status != status2 or (metrics is not None and any(not math.isclose(float(metrics[k]), float(m2[k]), rel_tol=0, abs_tol=1e-6) for k in METRICS)):
                        raise AssertionError(f'Fast/reference disagreement: {case}: {status}, {status2}')
                    row.update(reference_check='matched_status_and_metrics' if metrics is not None else 'matched_failure_category', reference_decoder_calls=1)
                if metrics is not None:
                    detailed, rows = d.decode(seq, keep_schedule=True, validate_chromosome=True)
                    if any(not math.isclose(float(metrics[k]), float(detailed[k]), rel_tol=0, abs_tol=1e-6) for k in METRICS):
                        raise AssertionError(f'Metric-only / detailed disagreement: {case}')
                    events, batches, setups, setup_min = validate_output(d, detailed, rows)
                    relative = f'schedules/{case}.csv'
                    write_csv(out / relative, rows)
                    row.update(schedule_export_decoder_calls=1, event_count=events, batch_count=batches,
                               setup_count=setups, setup_duration_min=setup_min, schedule_file=relative)
                summary.append(row)
                sequences.append({'case': case, 'raw_order': [d.jobs[i] for i in raw], 'evaluated_order': seq})
                write_csv(out / 'baseline_summary.csv', summary)
                write_json(out / 'sequences.json', sequences)
                result = f"Cmax={metrics['makespan_min']:.3f}" if metrics is not None else status
                print(f"[{len(summary)}/{manifest['expected_cases']}] {case}: {result}", flush=True)
    manifest.update(status='complete', completed_cases=len(summary), feasible_cases=sum(r['status']=='feasible' for r in summary),
                    timed_decoder_calls=sum(r['timed_decoder_calls'] for r in summary),
                    schedule_export_decoder_calls=sum(r['schedule_export_decoder_calls'] for r in summary),
                    reference_decoder_calls=sum(r['reference_decoder_calls'] for r in summary))
    write_json(out / 'manifest.json', manifest)
    zip_path = out.with_name(out.name + '.zip')
    with ZipFile(zip_path, 'x', compression=ZIP_DEFLATED) as z:
        for f in sorted(out.rglob('*')):
            if f.is_file():
                z.write(f, f.relative_to(out))
    print('ALL DISPATCH BASELINE TESTS COMPLETED', flush=True)
    print(f"Feasible cases: {manifest['feasible_cases']}/{manifest['expected_cases']}", flush=True)
    print(f'RESULTS ZIP: {zip_path}', flush=True)


if __name__ == '__main__':
    main()
