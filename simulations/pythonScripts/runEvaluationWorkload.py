#!/usr/bin/env python3
"""Run Experiments 1–5 with finite downloads from SpaceGEN Web by default."""

import argparse
import csv
from collections import Counter
from functools import partial
import hashlib
import json
import math
from pathlib import Path
import random
import signal

import evaluation
from experiments import SIM_DIR
from plotEvaluation import max_min_allocation
from runEvaluation import build_matrix, interrupted, library_inputs, selected_modes, simulate
from runExperiments import parallel
from workloadStallDiagnostics import start_diagnostics


ROOT = SIM_DIR / 'experiments' / 'evaluationWorkload'
NED = evaluation.NED.with_name('EvaluationWorkload.ned')
PROFILE_DIR = Path(__file__).with_name('evaluationWorkload')
PROFILES = {
    'web': PROFILE_DIR / 'spacegen_web_sizes.csv',
    'downloads': PROFILE_DIR / 'spacegen_download_sizes.csv',
}
DEFAULT_WORKLOAD = 'web'
SPACEGEN_COMMIT = '158cd35785ab1e2236d830f4eeef8a7f944c1790'
EXPERIMENTS = ('1', '2', '3', '4', '5')
DEFAULT_LOAD = .85
REFERENCE_MBPS = 100
POISSON_PROFILE = 'poisson-uniform'
CAPACITY_PROFILE = 'poisson-capacity85'
WORKLOAD_PROTOCOLS = evaluation.MAIN
BOOST_CAPACITIES = (20, 60, 100)
BOOST_ABLATION = ('OrbUncoupled', 'Delta', 'Omega', 'OmegaPlus', 'OmegaSlope04', 'OmegaFlat90')
DEFAULT_SIGMA = 1.
PORT_BASE = 1024


def spacegen_model(workload):
    return Path('data') / workload / 'correlation.txt'


def object_size_profile(spacegen, workload=DEFAULT_WORKLOAD):
    """Marginalize the published joint object distribution over requests."""
    weights = Counter()
    with (spacegen / spacegen_model(workload)).open(newline='', encoding='utf-8') as source:
        for row in csv.reader(source):
            # Nine location popularities followed by decimal KB and object probability.
            *popularity, size_kb, probability = row
            if len(popularity) != 9:
                raise ValueError(f'Expected the nine-location SpaceGEN {workload} model')
            size = 1000 * int(size_kb)
            weights[size] += sum(map(int, popularity)) * float(probability)
    count = sum(weights.values())
    return [(size, weight / count) for size, weight in sorted(weights.items()) if size > 0 and weight > 0]


def read_profile(workload=DEFAULT_WORKLOAD):
    with PROFILES[workload].open(newline='', encoding='utf-8') as source:
        return [(int(row['size_bytes']), float(row['probability'])) for row in csv.DictReader(source)]


def offered_rates(spec, load):
    """Expected rates under uniform assignment, independent of topology."""
    return [REFERENCE_MBPS * load / spec['foreground']] * spec['foreground']


def capacity_demand(spec, load):
    """Arrival fields that offer a share of each setting's capacity as expected payload."""
    pairs = spec['foreground']
    if spec['experiment'] == '5':
        # A follows its uplink while B stays fixed.
        rates = [load * spec['access_mbps'][0], load * REFERENCE_MBPS]
        return dict(pair_selection='weighted', aggregate_offered_mbps=sum(rates), offered_mbps_by_pair=rates)
    # Demand in Experiment 2 stays fixed while K adds capacity.
    total = load * (REFERENCE_MBPS if spec['experiment'] == '2' else sum(spec['capacities']))
    fields = {}
    if spec['variant'] == 'dynamic':
        # The rate steps as each new capacity takes effect. The totals below are averages over the window.
        start, stop = spec['arrival_window_s']
        steps = [[start, total], *([event['up'], load * sum(event['capacities'])]
                                   for event in spec['events'] if event['up'] < stop)]
        ends = [*(begin for begin, _ in steps[1:]), stop]
        total = sum(mbps * (end - begin) for (begin, mbps), end in zip(steps, ends)) / (stop - start)
        fields['offered_steps'] = steps
    return dict(fields, pair_selection='uniform', aggregate_offered_mbps=total,
                offered_mbps_by_pair=[total / pairs] * pairs)


def legacy_offered_rates(spec, load):
    """Retain the original capacity-weighted schedules for diagnostic replays."""
    if spec['ideal'] is not None:
        reference = spec['ideal']
    else:
        reference = max_min_allocation(spec['paths'], spec['capacities'])
    return [float(rate) * load for rate in reference]


def arrival_window(duration):
    return 2., duration - min(15., duration / 10)


def make_arrivals(spec, profile):
    sizes, weights = zip(*profile)
    mean_bytes = sum(size * weight for size, weight in profile) / sum(weights)
    start, stop = spec['arrival_window_s']
    stride = max(map(len, spec['paths'])) + 1
    arrivals = []
    # Older saved sweeps identify their log-normal model by sigma alone.
    model = spec.get('arrival_model', 'lognormal' if 'arrival_sigma' in spec else 'poisson')
    if model == 'poisson':
        # Draw times, pair IDs and sizes independently. Changing the number of
        # eligible pairs cannot perturb arrival times or object sizes.
        trial = spec['trial']
        time_rng = random.Random(f'{trial}:poisson:time')
        pair_rng = random.Random(f'{trial}:poisson:pair')
        size_rng = random.Random(f'{trial}:poisson:size')
        pairs = spec['foreground']
        counts = [0] * pairs
        steps = [(begin, mbps * 1e6 / (8 * mean_bytes))
                 for begin, mbps in spec.get('offered_steps', [(start, spec['aggregate_offered_mbps'])])]
        if any(not math.isfinite(rate) or rate <= 0 for _, rate in steps):
            raise ValueError('Expected a positive finite aggregate arrival rate')
        (time, rate), *changes = steps
        while True:
            time += time_rng.expovariate(rate)
            while changes and time > changes[0][0]:
                # Rescale the rest of the gap to the new rate, so arrivals stay Poisson across the change.
                begin, new_rate = changes.pop(0)
                time = begin + (time - begin) * rate / new_rate
                rate = new_rate
            if time >= stop:
                return arrivals
            if spec.get('pair_selection') == 'weighted':
                pair = pair_rng.choices(range(pairs), spec['offered_mbps_by_pair'])[0]
            else:
                pair = pair_rng.randrange(pairs)
            slot = counts[pair]
            if PORT_BASE + (slot + 1) * stride - 1 > 65535:
                raise ValueError(f'Pair {pair} exceeds TCP port space. Reduce --load or --duration.')
            arrivals.append((time, pair, size_rng.choices(sizes, weights, k=1)[0], slot))
            counts[pair] += 1

    if model != 'lognormal':
        raise ValueError(f'Unknown arrival model {model}')
    sigma = spec['arrival_sigma']
    for pair, rate in enumerate(spec['offered_mbps_by_pair']):
        time_rng = random.Random(f'{spec["trial"]}:{pair}:time')
        size_rng = random.Random(f'{spec["trial"]}:{pair}:size')
        mean_gap = 8 * mean_bytes / (rate * 1e6)
        log_mean = math.log(mean_gap) - sigma * sigma / 2
        time = start
        count = 0
        while True:
            time += time_rng.lognormvariate(log_mean, sigma)
            if time >= stop:
                break
            if PORT_BASE + (count + 1) * stride - 1 > 65535:
                raise ValueError(f'Pair {pair} exceeds TCP port space. Reduce --load or --duration.')
            size = size_rng.choices(sizes, weights, k=1)[0]
            arrivals.append((time, pair, size, count))
            count += 1
    return sorted(arrivals)


def generate(root, specs, profile):
    root.mkdir(parents=True, exist_ok=True)
    manifest = root / 'matrix.json'
    previous = json.loads(manifest.read_text(encoding='utf-8')) if manifest.is_file() else []
    generated = set()
    for spec in specs:
        relative = spec['arrivals']
        if relative in generated:
            continue
        arrivals = make_arrivals(spec, profile)
        if not arrivals:
            raise ValueError(f'{relative}: no downloads scheduled. Increase --load or --duration.')
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        with (root / relative).open('w', newline='', encoding='utf-8') as target:
            writer = csv.writer(target, lineterminator='\n')
            writer.writerow(('id', 'start_s', 'server', 'client', 'bytes', 'port_slot'))
            writer.writerows((i, f'{time:.12f}', pair, pair, size, slot)
                             for i, (time, pair, size, slot) in enumerate(arrivals))
        generated.add(relative)
    evaluation.generate(root, specs, workload=True)
    # Keep plot metadata for earlier selections whose saved schedule still matches.
    by_arrival = {spec['arrivals']: spec for spec in specs}
    schedule_fields = ('profile_sha256', 'arrival_window_s', 'arrival_model', 'arrival_sigma',
                       'aggregate_offered_mbps', 'offered_steps', 'pair_selection', 'offered_mbps_by_pair')
    cases = {spec['config']: spec for spec in specs}
    for older in previous:
        current = by_arrival.get(older['arrivals'])
        if current is None or all(older.get(field) == current.get(field) for field in schedule_fields):
            cases.setdefault(older['config'], older)
    if len(cases) > len(specs):
        manifest.write_text(json.dumps(list(cases.values()), indent=2) + '\n', encoding='utf-8')


def run_workload(job):
    *simulation, diagnostics = job
    return simulate(simulation, workload_root=ROOT, workload_ned=NED, diagnostics=diagnostics)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--boost-ablation', action='store_true',
                        help='Compare six matched controllers in static Experiment 1 (20/60/100 Mbps) at 170 Mbps with Web arrivals and drain')
    parser.add_argument('--experiments', nargs='+', choices=EXPERIMENTS,
                        help='Defaults to 1–5')
    parser.add_argument('--protocols', nargs='+', choices=tuple(evaluation.PROTOCOLS),
                        help='Poisson suite defaults to ' + ', '.join(WORKLOAD_PROTOCOLS))
    parser.add_argument('--variants', nargs='+', choices=tuple(v for variants in evaluation.VARIANTS.values() for v in variants))
    parser.add_argument('--experiment4-handover', choices=('on', 'off', 'both'), default='on')
    parser.add_argument('--values', nargs='+', type=int, help='Limit sweep points (dynamic Experiment 1 has none)')
    parser.add_argument('--trials', type=int,
                        help=f'Runs per setting (default: {evaluation.TRIALS}, or {evaluation.DYNAMIC_TRIALS} for dynamic Experiment 1)')
    parser.add_argument('--cores', type=int, default=1)
    parser.add_argument('--duration', type=float, default=evaluation.DURATION,
                        help='Arrival cutoff in simulated seconds (default 300)')
    parser.add_argument('--timeout', type=float, default=7200, help='Wall-clock timeout per run, in seconds')
    load = parser.add_mutually_exclusive_group()
    load.add_argument('--load', type=float,
                      help='Aggregate load relative to 100 Mbps (default 0.85 = 85 Mbps total)')
    load.add_argument('--offered-mbps', type=float,
                      help='Aggregate offered payload in Mbps (e.g. 170)')
    load.add_argument('--capacity-load', action='store_true',
                      help='Scale the load to 85%% of capacity in each setting (Experiment 2 stays at 85 Mbps)')
    parser.add_argument('--arrival-model', choices=('poisson', 'lognormal'),
                        help='Uniform Poisson arrivals (default) or historical capacity-weighted lognormal traffic')
    parser.add_argument('--arrival-sigma', type=float, help='Lognormal gap shape. Selects the historical model.')
    parser.add_argument('--workload', choices=tuple(PROFILES),
                        help='SpaceGEN size distribution (default web, historical replays use downloads)')
    parser.add_argument('--spacegen-dir', type=Path, help='Read the selected model from a SpaceGEN checkout')
    parser.add_argument('--step', choices=('all', 'generate', 'simulate', 'plot', 'fairness'), default='all',
                        help='fairness reads saved per-second bins only for Experiments 1 and 2')
    parser.add_argument('--legacy-results', action='store_true', help='Plot results saved before the Omega defaults changed')
    parser.add_argument('--fixed-stop', action='store_true', help='Use the original fixed-stop arrival schedule and results')
    parser.add_argument('--stall-diagnostics', type=Path, metavar='DIR',
                        help='Save simulator log and stall evidence in DIR on internal storage')
    parser.add_argument('--stall-after', type=float, default=30,
                        help='Seconds without simulated time advancing before sampling (default: 30)')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--rerun', action='store_true')
    args = parser.parse_args()
    if args.offered_mbps is not None:
        if not math.isfinite(args.offered_mbps) or args.offered_mbps <= 0:
            parser.error('--offered-mbps must be finite and greater than 0')
        args.load = args.offered_mbps / REFERENCE_MBPS
    if args.boost_ablation:
        if ((args.experiments and args.experiments != ['1']) or args.variants not in (None, ['static'])
                or args.fixed_stop or args.capacity_load
                or args.legacy_results or args.arrival_sigma is not None or args.arrival_model == 'lognormal'
                or args.workload == 'downloads' or args.load not in (None, 170 / REFERENCE_MBPS)):
            parser.error('--boost-ablation uses static Experiment 1, 170 Mbps, Poisson Web and drain')
        if args.values and set(args.values) - set(BOOST_CAPACITIES):
            parser.error('--boost-ablation accepts Link 1 capacities of 20, 60 or 100 Mbps')
        args.experiments = ('1',)
        args.variants = ('static',)
        args.values = args.values or BOOST_CAPACITIES
        args.load = 170 / REFERENCE_MBPS
    if args.capacity_load and (args.fixed_stop or args.legacy_results or args.arrival_sigma is not None
                               or args.arrival_model == 'lognormal' or args.workload == 'downloads'):
        parser.error('--capacity-load uses Poisson Web arrivals and drain')
    saved_only = args.step in ('plot', 'fairness')
    if args.step == 'fairness':
        args.experiments = args.experiments or ('1', '2')
        if set(args.experiments) - {'1', '2'}:
            parser.error('--step fairness supports Experiments 1 and 2')
    args.experiments = args.experiments or EXPERIMENTS
    if args.load is None:
        args.load = DEFAULT_LOAD
    if args.legacy_results and not saved_only:
        parser.error('--legacy-results requires --step plot or fairness')
    if args.arrival_model == 'poisson' and (args.arrival_sigma is not None or args.legacy_results):
        parser.error('--arrival-sigma and --legacy-results apply only to the historical lognormal model')
    historical = args.arrival_model == 'lognormal' or args.arrival_sigma is not None or args.legacy_results
    if historical and args.workload == 'web':
        parser.error('Historical lognormal runs use SpaceGEN Downloads. Use Poisson arrivals for Web.')
    workload = args.workload or ('downloads' if historical else DEFAULT_WORKLOAD)
    if args.arrival_sigma is None:
        args.arrival_sigma = DEFAULT_SIGMA
    if not historical:
        default = BOOST_ABLATION if args.boost_ablation else WORKLOAD_PROTOCOLS
        # The earlier Omega models stay available on request, for example to compare them with OmegaPlus.
        allowed = default if args.boost_ablation else (*default, *evaluation.EARLIER_PROTOCOLS)
        if args.protocols and set(args.protocols) - set(allowed):
            parser.error('Selected suite protocols are ' + ', '.join(allowed))
        args.protocols = args.protocols or default
    for value, lower, name in ((args.duration, 3, 'duration'), (args.timeout, 0, 'timeout'),
                               (args.load, 0, 'load'), (args.arrival_sigma, 0, 'arrival-sigma'),
                               (args.stall_after, 0, 'stall-after')):
        if not math.isfinite(value) or value <= lower:
            parser.error(f'--{name} must be finite and greater than {lower}')
    if args.cores < 1 or (args.trials is not None and args.trials < 1):
        parser.error('--cores and --trials must be positive')
    if args.spacegen_dir and saved_only:
        parser.error('Saved results do not need --spacegen-dir')
    if args.stall_diagnostics is not None and args.step not in ('all', 'simulate'):
        parser.error('--stall-diagnostics requires a simulation step')
    diagnostics = (partial(start_diagnostics, args.stall_diagnostics.resolve(), args.stall_after)
                   if args.stall_diagnostics is not None else None)

    protocols = BOOST_ABLATION if args.boost_ablation else None
    matrix = {mode: build_matrix(args, *mode, protocols=protocols) for mode in selected_modes(args)}
    matrix = {mode: specs for mode, specs in matrix.items() if specs}
    if not matrix:
        parser.error('No matching experiment configurations')
    count = sum(map(len, matrix.values()))
    print(f'{count} workload evaluation runs selected (SpaceGEN {workload.title()})', flush=True)
    if not args.dry_run and not saved_only:
        profile = object_size_profile(args.spacegen_dir, workload) if args.spacegen_dir else read_profile(workload)
        profile_hash = hashlib.sha256(repr(profile).encode()).hexdigest()
        model = spacegen_model(workload)
        profile_origin = str(model) if args.spacegen_dir else f'ConnectedSystemsLab/SpaceGEN@{SPACEGEN_COMMIT}/{model}'
    if not args.dry_run and args.step in ('all', 'simulate'):
        inputs = {controller: library_inputs(controller)
                  for controller in dict.fromkeys(spec['controller'] for specs in matrix.values() for spec in specs)}
    for (experiment, variant, handover), specs in matrix.items():
        mode = evaluation.directory(experiment, variant, handover, args.duration,
                                    legacy_results=True).relative_to(evaluation.ROOT)
        if historical:
            relative = mode / f'load{args.load:g}-sigma{args.arrival_sigma:g}'
            saved_root = ROOT / relative
            root = saved_root if args.legacy_results else ROOT / evaluation.OMEGA_PROFILE / relative
        else:
            # Keep previously generated Downloads runs at their original paths.
            base = ROOT / (CAPACITY_PROFILE if args.capacity_load else POISSON_PROFILE)
            if args.boost_ablation:
                base /= 'boost-ablation'
                for spec in specs:
                    spec['boost_ablation'] = True
                    if spec['controller'] != 'OrbUncoupled':
                        # Delta normally uses 5% above .75. Match the tuned Omega queue.
                        spec.update(delta_shuffle_fraction=0.10, delta_shuffle_threshold=0.90)
                    if spec['controller'] in ('Omega', 'OmegaSlope04', 'OmegaFlat90'):
                        spec.update(omega_boost_threshold=0.90, omega_boost_target=0.90,
                                    omega_boost_slope=0.4 if spec['controller'] == 'OmegaSlope04' else 0.2,
                                    omega_boost_flat=spec['controller'] == 'OmegaFlat90')
            if workload != 'downloads':
                base /= workload
            root = base / mode
            if not args.capacity_load:
                root /= f'{REFERENCE_MBPS * args.load:g}Mbps'
        drain_root = ROOT / 'drain' / root.relative_to(ROOT)
        if not (args.legacy_results or args.fixed_stop) and (
                args.step != 'plot' or args.capacity_load or drain_root.exists()):
            root = drain_root
        print(f'Experiment {experiment}: {len(specs)} runs, {root}', flush=True)
        if args.dry_run:
            for spec in specs:
                print(spec['config'])
            continue
        if not saved_only:
            start, end = arrival_window(args.duration)
            drain = root == drain_root
            for spec in specs:
                spec.update(arrivals=f'arrivals/V{spec["value"]}_Run{spec["trial"]}.csv',
                            profile=f'SpaceGEN {workload}', profile_origin=profile_origin, profile_sha256=profile_hash,
                            arrival_window_s=[start, args.duration if drain else end], load=args.load)
                if drain:
                    spec['drain_downloads'] = True
                if historical:
                    spec.update(arrival_sigma=args.arrival_sigma, offered_mbps_by_pair=legacy_offered_rates(spec, args.load))
                elif args.capacity_load:
                    spec.update(arrival_model='poisson', **capacity_demand(spec, args.load))
                else:
                    spec.update(arrival_model='poisson', pair_selection='uniform',
                                aggregate_offered_mbps=REFERENCE_MBPS * args.load,
                                offered_mbps_by_pair=offered_rates(spec, args.load))
            generate(root, specs, profile)
        if args.step in ('all', 'simulate'):
            jobs = [(root, spec, *inputs[spec['controller']], args.timeout, args.rerun, diagnostics)
                    for spec in specs]
            parallel(run_workload, jobs, args.cores)
        if args.step == 'all' or saved_only:
            from plotEvaluationWorkload import plot
            plots = SIM_DIR / 'plots' / ROOT.name
            baseline_root = None
            if historical and experiment in ('1', '2') and root != drain_root:
                if args.legacy_results:
                    plots /= 'oldResults'
                else:
                    baseline_root = saved_root
                output = plots / relative
            else:
                output = plots / root.relative_to(ROOT)
            options = {'fairness_only': True} if args.step == 'fairness' else {}
            plot(root, output, [spec['config'] for spec in specs], baseline_root=baseline_root, **options)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, interrupted)
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit('Workload evaluation cancelled')
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit(str(error))
