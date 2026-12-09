#!/usr/bin/env python3
"""Run one matched workload trial per Omega setting on Experiment 1 or 2."""

import argparse
from collections import Counter
import csv
from dataclasses import replace
import hashlib
import json
import math
from pathlib import Path
import shutil
import signal
from tempfile import TemporaryDirectory

import evaluation
from plotEvaluation import allocation_error, fairness, finite_mean, one_second_rates, read_run, window_average, write_csv
from plotEvaluationWorkload import summarize as summarize_workload
from runEvaluation import interrupted, library_inputs, simulate
from runEvaluationWorkload import NED, PROFILE, arrival_window, generate, offered_rates, read_profile
from runEvaluationWorkloadDiagnostic import BYPASS, SOURCE, check_handover, configuration, saved_case, sha256
from runExperiments import SIM_DIR, parallel
from summarizeEvaluationWorkloadDiagnostic import PAIRS, rows


DURATION = 38
CAPTURE = (8, 38)
COMPARISON = (10, 34)
REPLAY_COMPARISON = (32, 38)
ROOT = SIM_DIR / 'experiments' / 'evaluationMechanismSweep'
OUTPUTS = {'1': ROOT / 'experiment1-V40-38s', '2': ROOT / 'experiment2-V5-Run3-38s'}
DEFAULT_SUITE = 'one-at-a-time'
BOOST_SHUFFLE10 = 'boost-shuffle10'
LONG_FLOWS = 'long-flows'
SWEEPS = (
    ('delta_shuffle_fraction', 'ShuffleFraction', (0.05, 0.10, 0.15, 0.20)),
    ('omega_boost_threshold', 'BoostThreshold', (0.75, 0.80, 0.85, 0.90, 0.95)),
    ('delta_shuffle_threshold', 'ShuffleThreshold', (0.75, 0.80, 0.85, 0.90, 0.95)),
)
TRACE_FILES = ('sender_bins.csv', 'delivery_bins.csv', 'queue_bins.csv', 'window_updates.csv')
SETTINGS = ('varied_parameter', 'parameter_value', *(parameter for parameter, _, _ in SWEEPS))


def cases():
    spec = evaluation.scenario('1', 40, 1, DURATION, variant='static', handover=False)
    spec.update(controller='Omega', arrivals='arrivals/V40_Run1.csv', scenario='scenarios/V40_Run1.xml',
                profile_sha256=hashlib.sha256(PROFILE.read_bytes()).hexdigest(),
                arrival_window_s=list(arrival_window(DURATION)), arrival_sigma=1,
                load=1.0, offered_mbps_by_pair=offered_rates(spec, 1.0), mechanism_capture_s=CAPTURE)
    return sweep_cases(spec)


def sweep_cases(spec, suffix=''):
    baseline = dict(spec, config=f'Omega_Baseline{suffix}', varied_parameter='baseline', parameter_value=None,
                    **{parameter: values[0] for parameter, _, values in SWEEPS})
    return [baseline, *(dict(baseline, config=f'Omega_{label}{round(value * 100):02d}{suffix}',
                             varied_parameter=parameter, parameter_value=value, **{parameter: value})
                        for parameter, label, values in SWEEPS for value in values[1:])]


def long_flow_cases():
    spec = evaluation.scenario('1', 40, 1, DURATION, variant='static', handover=True)
    spec.update(controller='Omega', scenario='scenarios/V40_Run1.xml', suite=LONG_FLOWS, mechanism_window_updates=True)
    sweep = sweep_cases(spec)
    sweep.append(dict(sweep[0], config='Omega_Boost095_Shuffle10', varied_parameter='combined',
                      omega_boost_threshold=0.95, delta_shuffle_fraction=0.10))
    return sweep


def prepare_replay(staging, source, suite):
    ini, arrivals, scenario = BYPASS.inputs
    source_hashes = {str(path): sha256(source / path) for path in BYPASS.inputs}
    saved = (source / ini).read_text()
    matrix = {case['config']: case for case in json.loads((source / 'matrix.json').read_text())}
    original = saved_case(source, matrix, BYPASS.cases[0], BYPASS)
    check_handover(source / scenario, BYPASS)
    suffix = f'_{BYPASS.stem}'
    spec = dict(original, duration=BYPASS.stop, mechanism_comparison_s=REPLAY_COMPARISON)
    if suite == BOOST_SHUFFLE10:
        specs = [dict(spec, config=f'Omega_BoostThreshold{round(threshold * 100):02d}_Shuffle10{suffix}',
                      suite=suite, varied_parameter='omega_boost_threshold', parameter_value=threshold,
                      omega_boost_threshold=threshold, delta_shuffle_fraction=0.10,
                      delta_shuffle_threshold=0.75, scheduler_mode='defaultCwnd') for threshold in (0.75, 0.95)]
    else:
        specs = sweep_cases(spec, suffix)
    (staging / 'results').mkdir(parents=True)
    for path in (arrivals, scenario):
        target = staging / path
        target.parent.mkdir()
        shutil.copyfile(source / path, target)
        if sha256(target) != source_hashes[str(path)]:
            raise ValueError(f'Saved input changed while copying {path}')
    sections = []
    for spec in specs:
        name = spec['config']
        replay = replace(BYPASS, omega_boost_threshold=spec['omega_boost_threshold'], omega_label=name.removesuffix(suffix))
        config = configuration(saved, name, replay, trace_directory=f'trace/{name}', record_all_pairs=True)
        header = f'[Config {name}]\n'
        general, body = config.split(header, 1)
        # OMNeT++ uses the first matching assignment, even if a later match
        # names the individual queue.
        prefix = '*.left[*].ppp[0].queue.'
        scheduler = f'**.schedulerMode = "{spec["scheduler_mode"]}"\n' if 'scheduler_mode' in spec else ''
        sections.append(f'{header}{prefix}deltaShuffleFraction = {spec["delta_shuffle_fraction"]:g}\n'
                        f'{prefix}deltaShuffleThreshold = {spec["delta_shuffle_threshold"]:g}\n{scheduler}{body}')
    (staging / ini).write_text(general + '\n'.join(sections))
    (staging / 'matrix.json').write_text(json.dumps(specs, indent=2) + '\n')
    prepared = {str(path): sha256(staging / path) for path in BYPASS.inputs}
    (staging / 'inputs.json').write_text(json.dumps(dict(source=str(source), source_sha256=source_hashes,
                                                       prepared_sha256=prepared), indent=2) + '\n')
    return specs


def prepare(output, source=None, *, suite=DEFAULT_SUITE):
    if output.exists():
        raise FileExistsError(f'{output} already exists. Use --step run or choose a fresh --output.')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.mechanism-sweep-', dir=output.parent) as temporary:
        staging = Path(temporary) / 'sweep'
        if suite == LONG_FLOWS:
            specs = long_flow_cases()
            evaluation.generate(staging, specs)
        elif source is None:
            specs = cases()
            generate(staging, specs, read_profile())
        else:
            specs = prepare_replay(staging, source, suite)
        staging.rename(output)
    print(f'Prepared {len(specs)} configurations in {output}')


def run_case(job):
    output, spec, binaries, signatures, timeout = job
    if spec.get('suite') == LONG_FLOWS:
        return simulate((output, spec, binaries, signatures, timeout, False), log_dir=output / 'logs')
    trace = output / 'trace' / spec['config']
    missing_trace = any(not (trace / name).is_file() for name in TRACE_FILES)
    return simulate((output, spec, binaries, signatures, timeout, missing_trace), workload_root=output.parent,
                    workload_ned=NED)


def comparison_rows(path, window, time_key='start_s'):
    start, end = window
    yield from (row for row in rows(path) if start <= float(row[time_key]) < end)


def summarize(output, specs):
    results, size_bands, path_rates, links = [], [], [], []
    for spec in specs:
        name = spec['config']
        window = spec.get('mechanism_comparison_s', COMPARISON)
        seconds = window[1] - window[0]
        to_mbps = 8e-6 / seconds
        trace = output / 'trace' / name
        if not (output / 'results' / f'{name}.complete.json').is_file():
            raise ValueError(f'{name} has no completed run')
        stats, fct, _, _ = summarize_workload(output, dict(spec, arrival_window_s=window))
        size_bands.extend(fct)
        delivered = Counter()
        for row in comparison_rows(trace / 'delivery_bins.csv', window):
            delivered[int(row['pair'])] += int(row['delivered_bytes'])

        ranks = Counter()
        for row in comparison_rows(trace / 'sender_bins.csv', window):
            ranks[int(row['pair']), int(row['rank']), int(row['link'])] += int(row['new_payload_bytes'])
        if not sum(ranks.values()):
            raise ValueError(f'{name} recorded no new sender payload in the comparison window')
        for (pair, rank, link), count in sorted(ranks.items()):
            path_rates.append(dict(config=name, pair=PAIRS[pair], rank=rank, link=link,
                                   new_payload_mbps=count * to_mbps))

        link_measures = {link: Counter() for link in range(1, len(spec['capacities']) + 1)}
        for row in comparison_rows(trace / 'queue_bins.csv', window):
            if row['direction'] == 'forward':
                link_measures[int(row['link'])].update({key: int(row[key])
                                                      for key in ('wire_bytes', 'drops', 'end_packets')})
        for link, metrics in link_measures.items():
            rate = metrics['wire_bytes'] * to_mbps
            links.append(dict(config=name, link=link, wire_mbps=rate, utilization=rate / spec['capacities'][link - 1],
                              drops=metrics['drops'], mean_end_of_bin_queue_packets=metrics['end_packets'] / (seconds * 10)))

        totals = Counter()
        for row in comparison_rows(trace / 'window_updates.csv', window, 'time_s'):
            pending, applied = float(row['delta_pending_bytes']), int(row['delta_applied_bytes'])
            totals.update(window_commits=1, boost_proposals=float(row['omega_candidate_bytes']) > 0,
                          boost_applied_commits=int(row['omega_added_bytes']) > 0,
                          boost_added_bytes=int(row['omega_added_bytes']), alpha_removed_bytes=int(row['alpha_removed_bytes']),
                          delta_grants=int(row['delta_grants']), delta_budget_clipped_grants=int(row['delta_budget_clipped_grants']),
                          delta_requested_positive_bytes=max(pending, 0), delta_requested_negative_bytes=max(-pending, 0),
                          delta_applied_positive_bytes=max(applied, 0), delta_applied_negative_bytes=max(-applied, 0))
        if not totals['window_commits']:
            raise ValueError(f'{name} recorded no committed window updates in the comparison window')
        bypass = {}
        if spec['experiment'] == '2':
            shared = ranks[1, 1, 1] + ranks[2, 1, 1]
            other = sum(count for (pair, _, link), count in ranks.items() if pair > 0 and link > 1)
            bypass = dict(BC_link1_new_payload_mbps=shared * to_mbps, BC_bypass_new_payload_mbps=other * to_mbps,
                          least_loaded_bypass_wire_mbps=min(metrics['wire_bytes'] for link, metrics in link_measures.items()
                                                           if link > 1) * to_mbps)
        results.append(dict(config=name, **{key: spec[key] for key in SETTINGS},
                            **{f'{label}_goodput_mbps': delivered[pair] * to_mbps for pair, label in enumerate(PAIRS)},
                            total_goodput_mbps=stats['goodput_mbps'], demand_jain=stats['mean_second_demand_jain'],
                            demand_r_fair=1 - stats['mean_second_demand_r_fair'], fairness_bins=stats['fairness_bins'],
                            completed=stats['completed'], unfinished=stats['flows'] - stats['completed'], **bypass, **totals))
    for name, table in (('summary', results), ('fct_by_size', size_bands), ('per_rank', path_rates), ('per_link', links)):
        with (output / f'{name}.csv').open('w', newline='', encoding='utf-8') as stream:
            writer = csv.DictWriter(stream, fieldnames=table[0].keys())
            writer.writeheader()
            writer.writerows(table)
    print(f'Wrote mechanism sweep comparisons to {output}')


def long_flow_windows(spec):
    yield 'startup', 1, CAPTURE[0], None
    if not spec['events']:
        yield 'steady', *COMPARISON, None
        return

    start = COMPARISON[0]
    for index, event in enumerate(spec['events'], 1):
        down = event['down']
        if start < down:
            yield f'steady_{index}', start, down, None
        # Match the normal evaluation's five-second settling period and
        # round up so the next fairness window starts on a whole second.
        start = min(math.ceil(event['up'] + 5), spec['duration'])
        yield f'handover_{index}', down, start, event
    if start < spec['duration']:
        yield f'steady_{len(spec["events"]) + 1}', start, spec['duration'], None


def summarize_long_flows(output, specs):
    results, path_rates, links = [], [], []
    counters = ('window_commits', 'boost_proposals', 'omega_applied_updates', 'omega_applied_bytes',
                'alpha_removed_bytes', 'delta_grants', 'delta_budget_clipped_grants',
                'delta_requested_positive_bytes', 'delta_requested_negative_bytes',
                'delta_applied_positive_bytes', 'delta_applied_negative_bytes')
    for spec in specs:
        name = spec['config']
        if not (output / 'results' / f'{name}.complete.json').is_file():
            raise ValueError(f'{name} has no completed run')
        trace = read_run(output, spec)
        seconds = one_second_rates(trace)
        run_commits = 0
        for phase, start, end, event in long_flow_windows(spec):
            labels = dict(config=name, phase=phase, start_s=start, end_s=end)
            if event is not None:
                labels.update(forwarding_resumed_s=event['up'], outage_ms=round(1000 * (event['up'] - event['down']), 6))
            in_window = (trace.start >= start) & (trace.end <= end)
            rates = window_average(trace, trace.apps, start, end)
            jain, ratio, r_fair = fairness(seconds[start:end])
            wire = window_average(trace, trace.links, start, end)
            totals = Counter()
            for (pair, rank), fields in trace.ranks.items():
                commits = {key: fields[key][in_window].sum() for key in counters}
                totals.update(commits)
                path_rates.append(dict(**labels, pair=PAIRS[pair], rank=rank, link=spec['paths'][pair][rank - 1] + 1,
                                       tcp_payload_rx_mbps=window_average(trace, fields['rx_mbps'], start, end),
                                       mean_rtt_ms=1e3 * window_average(trace, fields['rtt_s'], start, end), **commits))
            run_commits += totals['window_commits']
            for link, (rate, capacity) in enumerate(zip(wire, spec['capacities']), 1):
                drops = trace.counters[f'link_{link}_drop_packets'][in_window].sum()
                links.append(dict(**labels, link=link, wire_mbps=rate, utilization=rate / capacity, drops=int(drops)))
            results.append(dict(**labels, **{key: spec[key] for key in SETTINGS},
                                **{f'{label}_goodput_mbps': rate for label, rate in zip(PAIRS, rates)},
                                total_goodput_mbps=rates.sum(), core_utilization=wire.sum() / sum(spec['capacities']),
                                jain=finite_mean(jain), r_fair=1 - finite_mean(r_fair), goodput_ratio=finite_mean(ratio),
                                allocation_error_pct=allocation_error(rates, spec['ideal']), **totals))
        if not run_commits:
            raise ValueError(f'{name} recorded no window commits')
    for name, table in (('summary', results), ('per_rank', path_rates), ('per_link', links)):
        write_csv(output / f'{name}.csv', table)
    print(f'Wrote long-flow mechanism sweep comparisons to {output}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--step', choices=('prepare', 'run', 'summarize', 'all'), default='prepare')
    parser.add_argument('--experiment', choices=OUTPUTS, default='1')
    parser.add_argument('--suite', choices=(DEFAULT_SUITE, BOOST_SHUFFLE10, LONG_FLOWS), default=DEFAULT_SUITE,
                        help='Use long-flows for bulk Experiment 1 or boost-shuffle10 for the matched Experiment 2 pair')
    parser.add_argument('--source', type=Path, default=SOURCE, help='Saved 300 s workload directory for Experiment 2')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--cores', type=int, default=1)
    parser.add_argument('--timeout', type=int, default=600, help='Wall-clock seconds per run')
    args = parser.parse_args()
    if args.cores < 1 or args.timeout < 1:
        parser.error('--cores and --timeout must be positive')
    if args.suite == BOOST_SHUFFLE10 and args.experiment != '2':
        parser.error('--suite boost-shuffle10 requires --experiment 2')
    if args.suite == LONG_FLOWS and args.experiment != '1':
        parser.error('--suite long-flows requires --experiment 1')
    default_output = OUTPUTS[args.experiment]
    if args.suite != DEFAULT_SUITE:
        suffix = f'{LONG_FLOWS}-handover' if args.suite == LONG_FLOWS else args.suite
        default_output = default_output.with_name(f'{default_output.name}-{suffix}')
    output = args.output.resolve() if args.output is not None else default_output
    source = args.source.resolve() if args.experiment == '2' else None
    try:
        if args.step in ('prepare', 'all'):
            prepare(output, source, suite=args.suite)
        if args.step == 'prepare':
            return
        specs = json.loads((output / 'matrix.json').read_text())
        if any(spec['experiment'] != args.experiment or spec.get('suite', DEFAULT_SUITE) != args.suite for spec in specs):
            raise ValueError(f'{output} was prepared for a different experiment or suite')
        if args.experiment == '2':
            inputs = json.loads((output / 'inputs.json').read_text())['prepared_sha256']
            if any(sha256(output / path) != digest for path, digest in inputs.items()):
                raise ValueError(f'{output} inputs changed after preparation. Use a fresh --output.')
        if args.step in ('run', 'all'):
            binaries, signatures = library_inputs('Omega')
            jobs = [(output, spec, binaries, signatures, args.timeout) for spec in specs]
            parallel(run_case, jobs, args.cores)
            if args.suite != DEFAULT_SUITE and library_inputs('Omega')[1] != signatures:
                raise ValueError('The simulator build changed during the comparison. Rerun with a single build.')
        if args.suite == LONG_FLOWS:
            summarize_long_flows(output, specs)
        else:
            summarize(output, specs)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, interrupted)
    main()
