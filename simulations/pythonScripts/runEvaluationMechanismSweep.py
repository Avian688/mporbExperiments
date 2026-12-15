#!/usr/bin/env python3
"""Run matched mechanism comparisons on Experiment 1 or 2."""

import argparse
from bisect import bisect_right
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
from plotEvaluationWorkload import SIZE_BANDS, summarize as summarize_workload
from runEvaluation import interrupted, library_inputs, simulate
from runEvaluationWorkload import NED, POISSON_PROFILE, PROFILES, ROOT as WORKLOAD_ROOT
from runEvaluationWorkload import arrival_window, generate, legacy_offered_rates, offered_rates, read_profile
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
SHUFFLE_AFTER_1MB = 'shuffle-after-1mb'
ADMISSION_REPLAY = replace(BYPASS, stop=60, capture_start=20, capture_end=60)
ADMISSION_BYTES = 1_000_000
LONG_FLOWS = 'long-flows'
WORKLOAD_SHUFFLE = 'workload-shuffle'
SHUFFLE_SOURCE = WORKLOAD_ROOT / POISSON_PROFILE / 'web/experiment1/static-handover/300s/85Mbps'
# Trial, capture start, replay stop, and comparison window.
SHUFFLE_WINDOWS = ((1, 220, 270, (226, 270)), (2, 92, 115, (97, 104)))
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
                profile_sha256=hashlib.sha256(PROFILES['downloads'].read_bytes()).hexdigest(),
                arrival_window_s=list(arrival_window(DURATION)), arrival_sigma=1,
                load=1.0, offered_mbps_by_pair=legacy_offered_rates(spec, 1.0), mechanism_capture_s=CAPTURE)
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
    replay = ADMISSION_REPLAY if suite == SHUFFLE_AFTER_1MB else BYPASS
    ini, arrivals, scenario = replay.inputs
    source_hashes = {str(path): sha256(source / path) for path in replay.inputs}
    saved = (source / ini).read_text()
    matrix = {case['config']: case for case in json.loads((source / 'matrix.json').read_text())}
    original = saved_case(source, matrix, replay.cases[0], replay)
    check_handover(source / scenario, replay)
    suffix = f'_{replay.stem}'
    spec = dict(original, duration=replay.stop, mechanism_comparison_s=(REPLAY_COMPARISON[0], replay.stop))
    if suite == BOOST_SHUFFLE10:
        specs = [dict(spec, config=f'Omega_BoostThreshold{round(threshold * 100):02d}_Shuffle10{suffix}',
                      suite=suite, varied_parameter='omega_boost_threshold', parameter_value=threshold,
                      omega_boost_threshold=threshold, delta_shuffle_fraction=0.10,
                      delta_shuffle_threshold=0.75, scheduler_mode='defaultCwnd') for threshold in (0.75, 0.95)]
    elif suite == SHUFFLE_AFTER_1MB:
        specs = [dict(spec, config=f'Omega_{label}{suffix}', suite=suite, varied_parameter='delta_min_acked_bytes',
                      parameter_value=minimum, delta_min_acked_bytes=minimum,
                      omega_boost_threshold=0.95, delta_shuffle_fraction=0.10,
                      delta_shuffle_threshold=0.75, scheduler_mode='defaultCwnd')
                 for label, minimum in (('Current', 0), ('ShuffleAfter1MB', ADMISSION_BYTES))]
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
        case_replay = replace(replay, omega_boost_threshold=spec['omega_boost_threshold'], omega_label=name.removesuffix(suffix))
        config = configuration(saved, name, case_replay, trace_directory=f'trace/{name}', record_all_pairs=True)
        header = f'[Config {name}]\n'
        general, body = config.split(header, 1)
        # OMNeT++ uses the first matching assignment, even if a later match
        # names the individual queue.
        prefix = '*.left[*].ppp[0].queue.'
        scheduler = f'**.schedulerMode = "{spec["scheduler_mode"]}"\n' if 'scheduler_mode' in spec else ''
        admission = f'**.tcp.deltaMinAckedBytes = {spec["delta_min_acked_bytes"]}\n' if suite == SHUFFLE_AFTER_1MB else ''
        sections.append(f'{header}{prefix}deltaShuffleFraction = {spec["delta_shuffle_fraction"]:g}\n'
                        f'{prefix}deltaShuffleThreshold = {spec["delta_shuffle_threshold"]:g}\n{scheduler}{admission}{body}')
    (staging / ini).write_text(general + '\n'.join(sections))
    (staging / 'matrix.json').write_text(json.dumps(specs, indent=2) + '\n')
    prepared = {str(path): sha256(staging / path) for path in replay.inputs}
    (staging / 'inputs.json').write_text(json.dumps(dict(source=str(source), source_sha256=source_hashes,
                                                       prepared_sha256=prepared), indent=2) + '\n')
    return specs


def prepare_workload_shuffle(staging, source):
    originals, specs = [], []
    profile = read_profile('web')
    profile_hash = hashlib.sha256(repr(profile).encode()).hexdigest()
    if source is not None:
        saved = {spec['config']: spec for spec in json.loads((source / 'matrix.json').read_text())}
    for trial, start, stop, comparison in SHUFFLE_WINDOWS:
        stem = f'V20_Run{trial}'
        omega = f'Omega_{stem}'
        original = evaluation.scenario('1', 20, trial, 300, variant='static', handover=True)
        original.update(config=omega, controller='Omega', arrivals=f'arrivals/{stem}.csv', scenario=f'scenarios/{stem}.xml',
                        profile='SpaceGEN web', profile_sha256=profile_hash, arrival_model='poisson',
                        pair_selection='uniform', arrival_window_s=list(arrival_window(300)), load=0.85,
                        aggregate_offered_mbps=85, offered_mbps_by_pair=offered_rates(original, 0.85))
        if source is not None:
            candidate = saved.get(omega) or saved.get(f'OrbUncoupled_{stem}', {})
            keys = original.keys() - {'config', 'controller'}
            if any(candidate.get(key) != original[key] for key in keys):
                raise ValueError(f'{source} does not match the current 300 s SpaceGEN Web workload for {stem}')
        originals.append(original)
        common = dict(original, duration=stop, suite=WORKLOAD_SHUFFLE,
                      mechanism_capture_s=(start, stop), mechanism_comparison_s=comparison)
        for label, parameter, fraction, threshold in (
                ('Omega', 'baseline', 0.10, 0.75), ('OmegaShuffle00', 'delta_shuffle_fraction', 0., 0.75),
                ('OmegaShuffle05', 'delta_shuffle_fraction', 0.05, 0.75),
                ('OmegaShuffleThreshold90', 'delta_shuffle_threshold', 0.10, 0.90)):
            value = {'delta_shuffle_fraction': fraction, 'delta_shuffle_threshold': threshold}.get(parameter)
            specs.append(dict(common, config=f'{label}_{stem}', varied_parameter=parameter, parameter_value=value,
                              delta_shuffle_fraction=fraction, delta_shuffle_threshold=threshold,
                              omega_boost_threshold=0.95, delta_min_acked_bytes=0))
        specs.append(dict(common, config=f'OrbUncoupled_{stem}', controller='OrbUncoupled',
                          varied_parameter='controller', parameter_value='OrbUncoupled'))

    inputs = [original[key] for original in originals for key in ('arrivals', 'scenario')]
    if source is None:
        generate(staging, originals, profile)
    evaluation.generate(staging, specs, workload=True)
    source_hashes = {}
    if source is not None:
        for path in inputs:
            source_hashes[path] = sha256(source / path)
            target = staging / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / path, target)
            if sha256(target) != source_hashes[path]:
                raise ValueError(f'Saved input changed while copying {path}')
    for spec in originals:
        if not focus_downloads(spec, downloads_by_id(staging, spec)):
            raise ValueError(f'{spec["arrivals"]} does not contain the expected hotspot downloads')
    prepared = {path: sha256(staging / path) for path in ['evaluation.ini', *inputs]}
    (staging / 'inputs.json').write_text(json.dumps(dict(source=str(source) if source else None,
                                                       source_sha256=source_hashes,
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
        elif suite == WORKLOAD_SHUFFLE:
            specs = prepare_workload_shuffle(staging, source)
        elif source is None:
            specs = cases()
            generate(staging, specs, read_profile('downloads'))
        else:
            specs = prepare_replay(staging, source, suite)
        staging.rename(output)
    print(f'Prepared {len(specs)} configurations in {output}')


def run_case(job):
    output, spec, binaries, signatures, timeout = job
    if spec.get('suite') == LONG_FLOWS:
        return simulate((output, spec, binaries, signatures, timeout, False), log_dir=output / 'logs')
    trace = output / 'trace' / spec['config']
    expected = TRACE_FILES[:-1] if spec['controller'] == 'OrbUncoupled' else TRACE_FILES
    missing_trace = any(not (trace / name).is_file() for name in expected)
    log_dir = output / 'logs' if spec.get('suite') == WORKLOAD_SHUFFLE else None
    return simulate((output, spec, binaries, signatures, timeout, missing_trace), workload_root=output.parent,
                    workload_ned=NED, log_dir=log_dir)


def comparison_rows(path, window, time_key='start_s'):
    start, end = window
    yield from (row for row in rows(path) if start <= float(row[time_key]) < end)


def window_totals(row):
    pending, applied = float(row['delta_pending_bytes']), int(row['delta_applied_bytes'])
    return dict(window_commits=1, boost_proposals=float(row['omega_candidate_bytes']) > 0,
                boost_applied_commits=int(row['omega_added_bytes']) > 0,
                boost_added_bytes=int(row['omega_added_bytes']), alpha_removed_bytes=int(row['alpha_removed_bytes']),
                delta_grants=int(row['delta_grants']), delta_budget_clipped_grants=int(row['delta_budget_clipped_grants']),
                delta_requested_positive_bytes=max(pending, 0), delta_requested_negative_bytes=max(-pending, 0),
                delta_applied_positive_bytes=max(applied, 0), delta_applied_negative_bytes=max(-applied, 0))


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
        if spec['controller'] != 'OrbUncoupled':
            for row in comparison_rows(trace / 'window_updates.csv', window, 'time_s'):
                totals.update(window_totals(row))
            if not totals['window_commits']:
                raise ValueError(f'{name} recorded no committed window updates in the comparison window')
        bypass = {}
        if spec['experiment'] == '2':
            shared = ranks[1, 1, 1] + ranks[2, 1, 1]
            other = sum(count for (pair, _, link), count in ranks.items() if pair > 0 and link > 1)
            bypass = dict(BC_link1_new_payload_mbps=shared * to_mbps, BC_bypass_new_payload_mbps=other * to_mbps,
                          least_loaded_bypass_wire_mbps=min(metrics['wire_bytes'] for link, metrics in link_measures.items()
                                                           if link > 1) * to_mbps)
        results.append(dict(config=name, controller=spec['controller'], trial=spec['trial'],
                            comparison_start_s=window[0], comparison_end_s=window[1],
                            **{key: spec.get(key) for key in SETTINGS},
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


def summarize_matched_downloads(output, specs):
    baseline, gated = specs
    fields = ('flow_id', 'pair', 'arrival_s', 'offered_bytes')
    result_files = [output / 'results' / f'{case["config"]}.flows.csv' for case in specs]
    with (output / 'matched_large_downloads.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow([*fields, 'current_delivered_bytes', 'after_1mb_delivered_bytes',
                         'current_fct_s', 'after_1mb_fct_s', 'current_goodput_mbps', 'after_1mb_goodput_mbps'])
        for left, right in zip(*(rows(path) for path in result_files), strict=True):
            if any(left[key] != right[key] for key in fields):
                raise ValueError(f'{baseline["config"]} and {gated["config"]} have different workloads at flow {left["flow_id"]}')
            arrival = float(left['arrival_s'])
            size = int(left['offered_bytes'])
            if arrival >= baseline['duration'] or size <= ADMISSION_BYTES:
                continue
            fcts = [float(flow['completion_s']) - arrival for flow in (left, right)]
            writer.writerow([left['flow_id'], PAIRS[int(left['pair'])], left['arrival_s'], size,
                             left['delivered_bytes'], right['delivered_bytes'],
                             *(fct if fct >= 0 else '' for fct in fcts),
                             *(size * 8e-6 / fct if fct > 0 else '' for fct in fcts)])


def downloads_by_id(output, spec):
    return {row['id']: (int(row['client']), float(row['start_s']), int(row['bytes']))
            for row in rows(output / spec['arrivals'])}


def focus_downloads(spec, downloads):
    if spec['trial'] == 1:
        return {flow: info for flow, info in downloads.items()
                if info[0] == 1 and abs(info[1] - 226.03) < 0.01 and info[2] == 100_000_000}
    return {flow: info for flow, info in downloads.items() if 92 <= info[1] < 97 and info[2] > 10_000_000}


def summarize_workload_shuffle(output, specs):
    groups, focused, paths = [], [], []
    age_edges = (0.5, 1.5, 5.)
    age_labels = ('under_0.5s', '0.5_to_1.5s', '1.5_to_5s', '5s_or_more')
    for spec in specs:
        name = spec['config']
        trace = output / 'trace' / name
        window = spec['mechanism_comparison_s']
        labels = dict(config=name, trial=spec['trial'], comparison_start_s=window[0], comparison_end_s=window[1])
        downloads = downloads_by_id(output, spec)
        focus = focus_downloads(spec, downloads)
        if spec['controller'] == 'Omega':
            grouped = {}
            for row in comparison_rows(trace / 'window_updates.csv', window, 'time_s'):
                pair, arrival, size = downloads[row['flow_id']]
                age = float(row['time_s']) - arrival
                band = next(label for low, high, label in SIZE_BANDS if low < size and (high is None or size <= high))
                key = (PAIRS[pair], int(row['rank']), int(row['link']), band,
                       age_labels[bisect_right(age_edges, age)], int(row['cwnd_limited']))
                counter = grouped.setdefault(key, Counter())
                counter.update(window_totals(row))
                counter['u_sum'] += float(row['u'])
            for (pair, rank, link, band, age, limited), counter in sorted(grouped.items()):
                mean_u = counter.pop('u_sum') / counter['window_commits']
                groups.append(dict(**labels, pair=pair, rank=rank, link=link, size_band=band, age_band=age,
                                   cwnd_limited=limited, mean_reported_u=mean_u, **counter))

        payload = Counter()
        for row in comparison_rows(trace / 'sender_bins.csv', window):
            if row['flow_id'] in focus:
                payload[row['flow_id'], int(row['rank'])] += int(row['new_payload_bytes'])
        for row in rows(output / 'results' / f'{name}.flows.csv'):
            flow = row['flow_id']
            if flow not in focus:
                continue
            pair, arrival, size = focus[flow]
            finish = float(row['completion_s'])
            fct = finish - arrival if finish >= arrival else None
            download = dict(**labels, flow_id=flow, pair=PAIRS[pair], arrival_s=arrival, offered_bytes=size)
            focused.append(dict(**download, observed_until_s=spec['duration'], completed=fct is not None,
                                delivered_bytes=int(row['delivered_bytes']), fct_s=fct,
                                goodput_mbps=size * 8e-6 / fct if fct else None))
            for rank, link in enumerate(spec['paths'][pair], 1):
                count = payload[flow, rank]
                paths.append(dict(**download, rank=rank, link=link + 1, new_payload_bytes=count,
                                  new_payload_mbps=count * 8e-6 / (window[1] - window[0])))
    for name, table in (('window_updates_by_size_age', groups), ('focused_downloads', focused),
                        ('focused_download_paths', paths)):
        write_csv(output / f'{name}.csv', table)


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
    parser.add_argument('--suite', choices=(DEFAULT_SUITE, BOOST_SHUFFLE10, SHUFFLE_AFTER_1MB, LONG_FLOWS, WORKLOAD_SHUFFLE),
                        default=DEFAULT_SUITE)
    parser.add_argument('--source', type=Path, help='Saved 300 s workload directory for replay suites')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--cores', type=int, default=1)
    parser.add_argument('--timeout', type=int, help='Wall-clock seconds per run (600, 1200 for shuffle-after-1mb, '
                        'or 7200 for workload-shuffle)')
    args = parser.parse_args()
    timeout = args.timeout if args.timeout is not None else {SHUFFLE_AFTER_1MB: 1200, WORKLOAD_SHUFFLE: 7200}.get(args.suite, 600)
    if args.cores < 1 or timeout < 1:
        parser.error('--cores and --timeout must be positive')
    if args.suite in (BOOST_SHUFFLE10, SHUFFLE_AFTER_1MB) and args.experiment != '2':
        parser.error(f'--suite {args.suite} requires --experiment 2')
    if args.suite in (LONG_FLOWS, WORKLOAD_SHUFFLE) and args.experiment != '1':
        parser.error(f'--suite {args.suite} requires --experiment 1')
    default_output = OUTPUTS[args.experiment]
    if args.suite == SHUFFLE_AFTER_1MB:
        default_output = ROOT / f'experiment2-{ADMISSION_REPLAY.stem}-{ADMISSION_REPLAY.stop}s-{SHUFFLE_AFTER_1MB}'
    elif args.suite == WORKLOAD_SHUFFLE:
        default_output = ROOT / 'experiment1-V20-Run1-Run2-workload-shuffle'
    elif args.suite != DEFAULT_SUITE:
        suffix = f'{LONG_FLOWS}-handover' if args.suite == LONG_FLOWS else args.suite
        default_output = default_output.with_name(f'{default_output.name}-{suffix}')
    output = args.output.resolve() if args.output is not None else default_output
    source = None
    if args.experiment == '2':
        source = (args.source or SOURCE).resolve()
    elif args.suite == WORKLOAD_SHUFFLE:
        source = args.source.resolve() if args.source is not None else None
        if source is None and SHUFFLE_SOURCE.exists():
            source = SHUFFLE_SOURCE
    try:
        if args.step in ('prepare', 'all'):
            prepare(output, source, suite=args.suite)
        if args.step == 'prepare':
            return
        specs = json.loads((output / 'matrix.json').read_text())
        if any(spec['experiment'] != args.experiment or spec.get('suite', DEFAULT_SUITE) != args.suite for spec in specs):
            raise ValueError(f'{output} was prepared for a different experiment or suite')
        if args.experiment == '2' or args.suite == WORKLOAD_SHUFFLE:
            inputs = json.loads((output / 'inputs.json').read_text())['prepared_sha256']
            if any(sha256(output / path) != digest for path, digest in inputs.items()):
                raise ValueError(f'{output} inputs changed after preparation. Use a fresh --output.')
        if args.step in ('run', 'all'):
            binaries, signatures = library_inputs('Omega')
            jobs = [(output, spec, binaries, signatures, timeout) for spec in specs]
            parallel(run_case, jobs, args.cores)
            if args.suite != DEFAULT_SUITE and library_inputs('Omega')[1] != signatures:
                raise ValueError('The simulator build changed during the comparison. Rerun with a single build.')
        if args.suite == LONG_FLOWS:
            summarize_long_flows(output, specs)
        else:
            summarize(output, specs)
            if args.suite == SHUFFLE_AFTER_1MB:
                summarize_matched_downloads(output, specs)
            elif args.suite == WORKLOAD_SHUFFLE:
                summarize_workload_shuffle(output, specs)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, interrupted)
    main()
