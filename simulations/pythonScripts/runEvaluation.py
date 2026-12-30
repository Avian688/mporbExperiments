#!/usr/bin/env python3
"""Generate, run and plot MPOrb mechanism microbenchmarks and main benchmarks."""

import argparse
import hashlib
import json
import math
import os
import signal

from evaluation import (
    DURATION, DYNAMIC_TRIALS, EARLIER_PROTOCOLS, LINK_RATES, MAIN, MECHANISMS, NED, PARETO_JOIN, PARETO_NED, PARETO_PROTOCOLS,
    PARETO_ROUTES, PROTOCOLS, ROOT, SWEEPS, TRIALS, VARIANTS,
    base_config, case_name, config_lines, directory, generate, scenario, uses_handover,
)
from runExperiments import PROJECTS, SAMPLES_DIR, SIM_DIR, libraries, logged, parallel, tool

CONTROLLER_PROJECTS = {'LeoCCUncoupled': ('leocc',), 'SaTCPUncoupled': ('os3', 'leosatellites', 'satcp')}


def build_matrix(args, experiment, variant, handover, *, protocols=None, workload=False):
    if protocols is None:
        protocols = PARETO_PROTOCOLS if experiment == '6' else MECHANISMS.get(experiment, MAIN)
        if args.protocols:
            protocols = (*protocols, *(name for name in EARLIER_PROTOCOLS if name in args.protocols))
    trials = args.trials or TRIALS
    if variant == 'dynamic' and not workload:
        values = ('Random',)
        trials = args.trials or DYNAMIC_TRIALS
    elif variant == 'dynamic':
        values = LINK_RATES[:1]
    else:
        values = (3,) if variant == 'deterministic' else SWEEPS[experiment]
    matrix = []
    for value in values:
        if args.values and value not in args.values and variant != 'dynamic':
            continue
        for trial in range(1, trials + 1):
            spec = scenario(experiment, value, trial, args.duration, variant=variant, handover=handover,
                            workload=workload)
            for controller in protocols:
                if args.protocols and controller not in args.protocols:
                    continue
                matrix.append(dict(spec, controller=controller, config=case_name(spec, controller),
                                   scenario=f'scenarios/V{value}_Run{trial}.xml'))
    return matrix


def selected_modes(args):
    for experiment in dict.fromkeys(args.experiments):
        for variant in VARIANTS.get(experiment, (None,)):
            if args.variants and variant not in args.variants:
                continue
            if experiment == '4':
                modes = {'on': (True,), 'off': (False,), 'both': (True, False)}[args.experiment4_handover]
            else:
                modes = (uses_handover(experiment),)
            for handover in modes:
                yield experiment, variant, handover


def command(config, binaries):
    projects = (*PROJECTS, *CONTROLLER_PROJECTS.get(config['controller'], ()))
    ned = (SIM_DIR, SIM_DIR.parent / 'src', *(SAMPLES_DIR / p / 'src' for p in projects))
    return [tool('opp_run'), '-u', 'Cmdenv', '-r', '0', '-m', '-f', 'evaluation.ini',
            '-c', config['config'], '-n', os.pathsep.join(map(str, ned)),
            '-x', 'mporbexperiments.visualizer;mporbexperiments.workload;mporbexperiments.pathavailability',
            *[argument for library in binaries for argument in ('-l', str(library))]]


def library_inputs(controller):
    extra = [SAMPLES_DIR / project / 'src' / project for project in CONTROLLER_PROJECTS.get(controller, ())]
    binaries = (*libraries(), *extra, SIM_DIR.parent / 'src/mporbExperiments')
    signatures = {}
    for library in binaries:
        path = next((path for extension in ('.so', '.dylib')
                     if (path := library.with_name(f'lib{library.name}{extension}')).is_file()), None)
        if path is None:
            raise FileNotFoundError(f'Build the release library for {library}')
        stat = path.stat()
        signatures[str(path)] = (stat.st_size, stat.st_mtime_ns)
    return binaries, signatures


def simulate(job, *, workload_root=None, workload_ned=None, diagnostics=None, log_dir=None):
    root, spec, binaries, signatures, timeout, rerun = job
    name = spec['config']
    output = root / 'results' / f'{name}.csv'
    staged = output.with_suffix('.staged.csv')
    marker = output.with_suffix('.complete.json')
    workload = workload_root is not None
    flow_output = output.with_suffix('.flows.csv')
    staged_flows = staged.with_suffix('.flows.csv')
    digest = hashlib.sha256(json.dumps([spec, signatures, base_config(),
                                        config_lines(spec, spec['controller'], workload=workload)], sort_keys=True).encode())
    input_paths = [root / spec['scenario']]
    if spec['experiment'] == '6':
        input_paths = [PARETO_NED, root / PARETO_ROUTES, *input_paths]
    else:
        input_paths.insert(0, NED)
    if spec['controller'] == 'SaTCPUncoupled':
        input_paths.append(NED.with_name('EvaluationSatcp.ned'))
    if workload:
        input_paths.extend((workload_ned, root / spec['arrivals']))
    for path in input_paths:
        digest.update(path.read_bytes())
    fingerprint = digest.hexdigest()
    def receipt(counters, flows):
        sizes = {'fingerprint': fingerprint, 'bytes': counters.stat().st_size}
        if workload:
            sizes['flow_bytes'] = flows.stat().st_size
        return sizes

    if not rerun and output.is_file() and marker.is_file() and (not workload or flow_output.is_file()):
        if json.loads(marker.read_text(encoding='utf-8')) == receipt(output, flow_output):
            return name
    staged.unlink(missing_ok=True)
    if workload:
        staged_flows.unlink(missing_ok=True)
    if log_dir is None:
        suite_root = workload_root if workload else ROOT
        log_dir = SIM_DIR / 'logs' / suite_root.name / root.relative_to(suite_root)
    log = log_dir / f'{name}.log'
    wait = None
    if diagnostics is not None:
        log, wait = diagnostics(root, spec, fingerprint, (staged, staged_flows))
    if (not logged(command(spec, binaries), root, log, timeout, wait=wait) or not staged.is_file() or
            (workload and not staged_flows.is_file())):
        raise RuntimeError(f'{name} failed; inspect {log}')
    for extension in ('.vec', '.vci', '.sca'):
        staged.with_suffix(extension).unlink(missing_ok=True)
    if workload:
        marker.unlink(missing_ok=True)
    staged.replace(output)
    if workload:
        staged_flows.replace(flow_output)
    temporary = marker.with_suffix('.tmp')
    temporary.write_text(json.dumps(receipt(output, flow_output)) + '\n')
    temporary.replace(marker)
    return name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--experiments', nargs='+', choices=tuple(SWEEPS), default=tuple(SWEEPS),
                        help='Select lettered mechanism tests or numbered main benchmarks (default: all)')
    parser.add_argument('--protocols', nargs='+', choices=tuple(PROTOCOLS))
    parser.add_argument('--variants', nargs='+', choices=tuple(v for variants in VARIANTS.values() for v in variants),
                        help='Select named configurations of Experiments 1, 3 or 4')
    parser.add_argument('--experiment4-handover', choices=('on', 'off', 'both'), default='on',
                        help='Run Experiment 4 with outages, with clean route changes, or both (default: on)')
    parser.add_argument('--values', nargs='+', type=int, help='Limit sweep points (dynamic Experiment 1 has none)')
    parser.add_argument('--trials', type=int,
                        help=f'Runs per point (default: {TRIALS}, or {DYNAMIC_TRIALS} for dynamic Experiment 1)')
    parser.add_argument('--cores', type=int, default=1)
    parser.add_argument('--duration', type=float, default=DURATION)
    parser.add_argument('--timeout', type=float, default=7200, help='Wall-clock seconds per simulation')
    parser.add_argument('--step', choices=('all', 'generate', 'simulate', 'plot'), default='all')
    parser.add_argument('--legacy-results', action='store_true', help='Plot results saved before the Omega defaults changed')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--rerun', action='store_true')
    args = parser.parse_args()
    if args.legacy_results and args.step != 'plot':
        parser.error('--legacy-results requires --step plot')
    if (args.trials is not None and args.trials < 1) or args.cores < 1 or not math.isfinite(args.duration) or args.duration <= 2:
        parser.error('Use positive trials and cores and a duration above 2 s')
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error('Use a finite positive timeout')
    matrices = {mode: build_matrix(args, *mode) for mode in selected_modes(args)}
    if not any(matrices.values()):
        parser.error('No matching experiment configurations')
    if args.step in ('all', 'plot') and not args.dry_run:
        if args.duration <= 11:
            parser.error('Use more than 11 s to plot results after warm-up')
        if args.duration < 65 and matrices.get(('A', None, False)):
            parser.error('Use at least 65 s to plot subflow recovery')
        if args.duration <= PARETO_JOIN + 6 and matrices.get(('6', None, False)):
            parser.error('Use more than 36 s to plot Experiment 6 before and after the new subflow joins')
    print(f'{sum(map(len, matrices.values()))} evaluation runs selected', flush=True)
    if args.step in ('all', 'simulate') and not args.dry_run:
        inputs = {controller: library_inputs(controller)
                  for controller in dict.fromkeys(spec['controller'] for matrix in matrices.values() for spec in matrix)}
    for (experiment, variant, handover), matrix in matrices.items():
        if not matrix:
            continue
        root = directory(experiment, variant, handover, args.duration, legacy_results=args.legacy_results)
        print(f'Experiment {experiment} ({root.parent.name}): {len(matrix)} runs, {root}', flush=True)
        if args.dry_run:
            for spec in matrix:
                print(spec['config'])
            continue
        if args.step != 'plot':
            generate(root, matrix)
        if args.step in ('all', 'simulate'):
            parallel(simulate, [(root, spec, *inputs[spec['controller']], args.timeout, args.rerun)
                                for spec in matrix], args.cores)
        if args.step in ('all', 'plot'):
            from plotEvaluation import plot
            plot(root, matrix)


def interrupted(*_):
    raise KeyboardInterrupt


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, interrupted)
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit('Evaluation cancelled')
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit(str(error))
