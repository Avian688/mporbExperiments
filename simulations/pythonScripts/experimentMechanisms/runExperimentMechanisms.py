#!/usr/bin/env python3
"""Generate, run and plot the MPOrb mechanism experiments (M0, M1, M2, M2rtt and M3)."""

import argparse
import signal
import sys

import mechanisms
from mechanisms import EXPERIMENTS, LOG_ROOT, TRIALS, VARIANTS, build_matrix, directory, generate

sys.path.insert(0, str(mechanisms.SCRIPT_DIR.parent))
import runEvaluation  # noqa: E402
from runExperiments import parallel  # noqa: E402


def simulate(job):
    root = job[0]
    return runEvaluation.simulate(job, log_dir=LOG_ROOT / root.name)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--experiments', nargs='+', choices=tuple(EXPERIMENTS), default=tuple(EXPERIMENTS))
    parser.add_argument('--variants', nargs='+', choices=tuple(VARIANTS),
                        help='Run only these variants where an experiment includes them')
    parser.add_argument('--trials', type=int, default=TRIALS)
    parser.add_argument('--cores', type=int, default=1)
    parser.add_argument('--timeout', type=float, default=3600, help='Wall-clock seconds per simulation')
    parser.add_argument('--step', choices=('all', 'generate', 'simulate', 'plot'), default='all')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--rerun', action='store_true')
    args = parser.parse_args(argv)
    if args.trials < 1 or args.cores < 1 or args.timeout <= 0:
        parser.error('Use positive trials, cores and timeout')
    matrices = {experiment: build_matrix(experiment, args.trials, args.variants) for experiment in args.experiments}
    matrices = {experiment: matrix for experiment, matrix in matrices.items() if matrix}
    if not matrices:
        parser.error('No selected experiment includes the selected variants')
    print(f'{sum(map(len, matrices.values()))} mechanism runs selected', flush=True)
    inputs = {}
    if args.step in ('all', 'simulate') and not args.dry_run:
        controllers = dict.fromkeys(spec['controller'] for matrix in matrices.values() for spec in matrix)
        inputs = {controller: runEvaluation.library_inputs(controller) for controller in controllers}
    for experiment, matrix in matrices.items():
        root = directory(experiment)
        print(f'{experiment} ({EXPERIMENTS[experiment]["title"]}): {len(matrix)} runs, {root}', flush=True)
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
            from plotExperimentMechanisms import plot
            plot(experiment, matrix)


def interrupted(*_):
    raise KeyboardInterrupt


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, interrupted)
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit('Mechanism experiments cancelled')
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit(str(error))
