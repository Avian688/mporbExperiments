#!/usr/bin/env python3
"""Run one matched SpaceGEN trial per Omega setting on the Experiment 1 topology."""

import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import signal
from tempfile import TemporaryDirectory

import evaluation
from plotEvaluationWorkload import summarize as summarize_workload
from runEvaluation import interrupted, library_inputs, simulate
from runEvaluationWorkload import NED, PROFILE, arrival_window, generate, offered_rates, read_profile
from runExperiments import SIM_DIR, parallel
from summarizeEvaluationWorkloadDiagnostic import PAIRS, rows


DURATION = 38
CAPTURE = (8, 38)
COMPARISON = (10, 34)
OUTPUT = SIM_DIR / 'experiments' / 'evaluationMechanismSweep' / 'experiment1-V40-38s'
SWEEPS = (
    ('delta_shuffle_fraction', 'ShuffleFraction', (0.05, 0.10, 0.15, 0.20)),
    ('omega_boost_threshold', 'BoostThreshold', (0.75, 0.80, 0.85, 0.90, 0.95)),
    ('delta_shuffle_threshold', 'ShuffleThreshold', (0.75, 0.80, 0.85, 0.90, 0.95)),
)
TRACE_FILES = ('sender_bins.csv', 'delivery_bins.csv', 'queue_bins.csv', 'window_updates.csv')


def cases():
    spec = evaluation.scenario('1', 40, 1, DURATION, variant='static', handover=False)
    spec.update(controller='Omega', arrivals='arrivals/V40_Run1.csv', scenario='scenarios/V40_Run1.xml',
                profile_sha256=hashlib.sha256(PROFILE.read_bytes()).hexdigest(),
                arrival_window_s=list(arrival_window(DURATION)), arrival_sigma=1,
                load=1.0, offered_mbps_by_pair=offered_rates(spec, 1.0), mechanism_capture_s=CAPTURE)
    baseline = dict(spec, config='Omega_Baseline', varied_parameter='baseline', parameter_value=None,
                    **{parameter: values[0] for parameter, _, values in SWEEPS})
    return [baseline, *(dict(baseline, config=f'Omega_{label}{round(value * 100):02d}',
                             varied_parameter=parameter, parameter_value=value, **{parameter: value})
                        for parameter, label, values in SWEEPS for value in values[1:])]


def prepare(output):
    if output.exists():
        raise FileExistsError(f'{output} already exists. Use --step run or choose a fresh --output.')
    output.parent.mkdir(parents=True, exist_ok=True)
    specs = cases()
    with TemporaryDirectory(prefix='.mechanism-sweep-', dir=output.parent) as temporary:
        staging = Path(temporary) / 'sweep'
        generate(staging, specs, read_profile())
        staging.rename(output)
    print(f'Prepared {len(specs)} configurations in {output}')


def run_case(job):
    output, spec, binaries, signatures, timeout = job
    trace = output / 'trace' / spec['config']
    missing_trace = any(not (trace / name).is_file() for name in TRACE_FILES)
    return simulate((output, spec, binaries, signatures, timeout, missing_trace), workload_root=output.parent,
                    workload_ned=NED)


def comparison_rows(path, time_key='start_s'):
    start, end = COMPARISON
    yield from (row for row in rows(path) if start <= float(row[time_key]) < end)


def summarize(output, specs):
    settings = ('varied_parameter', 'parameter_value', *(parameter for parameter, _, _ in SWEEPS))
    seconds = COMPARISON[1] - COMPARISON[0]
    results, size_bands, path_rates, links = [], [], [], []
    for spec in specs:
        name = spec['config']
        trace = output / 'trace' / name
        if not (output / 'results' / f'{name}.complete.json').is_file():
            raise ValueError(f'{name} has no completed run')
        stats, fct, _, _ = summarize_workload(output, dict(spec, arrival_window_s=COMPARISON))
        size_bands.extend(fct)
        delivered = Counter()
        for row in comparison_rows(trace / 'delivery_bins.csv'):
            delivered[int(row['pair'])] += int(row['delivered_bytes'])

        ranks = Counter()
        for row in comparison_rows(trace / 'sender_bins.csv'):
            ranks[int(row['pair']), int(row['rank']), int(row['link'])] += int(row['new_payload_bytes'])
        if not sum(ranks.values()):
            raise ValueError(f'{name} recorded no new sender payload in the comparison window')
        for (pair, rank, link), count in sorted(ranks.items()):
            path_rates.append(dict(config=name, pair=PAIRS[pair], rank=rank, link=link,
                                   new_payload_mbps=count * 8e-6 / seconds))

        link_measures = {link: Counter() for link in range(1, 4)}
        for row in comparison_rows(trace / 'queue_bins.csv'):
            if row['direction'] == 'forward':
                link_measures[int(row['link'])].update({key: int(row[key])
                                                      for key in ('wire_bytes', 'drops', 'end_packets')})
        for link, metrics in link_measures.items():
            rate = metrics['wire_bytes'] * 8e-6 / seconds
            links.append(dict(config=name, link=link, wire_mbps=rate, utilization=rate / spec['capacities'][link - 1],
                              drops=metrics['drops'], mean_end_of_bin_queue_packets=metrics['end_packets'] / (seconds * 10)))

        totals = Counter()
        for row in comparison_rows(trace / 'window_updates.csv', 'time_s'):
            pending, applied = float(row['delta_pending_bytes']), int(row['delta_applied_bytes'])
            totals.update(window_commits=1, boost_proposals=float(row['omega_candidate_bytes']) > 0,
                          boost_applied_commits=int(row['omega_added_bytes']) > 0,
                          boost_added_bytes=int(row['omega_added_bytes']), alpha_removed_bytes=int(row['alpha_removed_bytes']),
                          delta_grants=int(row['delta_grants']), delta_budget_clipped_grants=int(row['delta_budget_clipped_grants']),
                          delta_requested_positive_bytes=max(pending, 0), delta_requested_negative_bytes=max(-pending, 0),
                          delta_applied_positive_bytes=max(applied, 0), delta_applied_negative_bytes=max(-applied, 0))
        if not totals['window_commits']:
            raise ValueError(f'{name} recorded no committed window updates in the comparison window')
        results.append(dict(config=name, **{key: spec[key] for key in settings},
                            **{f'{label}_goodput_mbps': delivered[pair] * 8e-6 / seconds for pair, label in enumerate(PAIRS)},
                            total_goodput_mbps=stats['goodput_mbps'], demand_jain=stats['mean_second_demand_jain'],
                            demand_r_fair=1 - stats['mean_second_demand_r_fair'], fairness_bins=stats['fairness_bins'],
                            completed=stats['completed'], unfinished=stats['flows'] - stats['completed'], **totals))
    for name, table in (('summary', results), ('fct_by_size', size_bands), ('per_rank', path_rates), ('per_link', links)):
        with (output / f'{name}.csv').open('w', newline='', encoding='utf-8') as stream:
            writer = csv.DictWriter(stream, fieldnames=table[0].keys())
            writer.writeheader()
            writer.writerows(table)
    print(f'Wrote mechanism sweep comparisons to {output}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--step', choices=('prepare', 'run', 'summarize', 'all'), default='prepare')
    parser.add_argument('--output', type=Path, default=OUTPUT)
    parser.add_argument('--cores', type=int, default=1)
    parser.add_argument('--timeout', type=int, default=600, help='Wall-clock seconds per run')
    args = parser.parse_args()
    if args.cores < 1 or args.timeout < 1:
        parser.error('--cores and --timeout must be positive')
    output = args.output.resolve()
    try:
        if args.step in ('prepare', 'all'):
            prepare(output)
        if args.step == 'prepare':
            return
        specs = json.loads((output / 'matrix.json').read_text())
        if args.step in ('run', 'all'):
            binaries, signatures = library_inputs('Omega')
            jobs = [(output, spec, binaries, signatures, args.timeout) for spec in specs]
            parallel(run_case, jobs, args.cores)
        summarize(output, specs)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, interrupted)
    main()
