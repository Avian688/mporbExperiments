#!/usr/bin/env python3
"""Generate, run and plot the startup and reclaim sweep."""

import argparse
import signal
import sys

import startupReclaimSweep as sweep
from startupReclaimSweep import LOG_ROOT, TESTS, TRIALS, build_matrix, directory, generate

sys.path.insert(0, str(sweep.mechanisms.SCRIPT_DIR.parent))
import runEvaluation  # noqa: E402
from runExperiments import STOP, parallel  # noqa: E402


def starting(root, spec, *_):
    """Called just before a run starts, but not for a run that is already finished."""
    if not STOP.is_set():
        # A run overwrites its queue statistics as it starts, so its old results must not count as finished.
        (root / 'results' / f'{spec["config"]}.csv').unlink(missing_ok=True)
    return LOG_ROOT / root.name / f'{spec["config"]}.log', None


def simulate(job):
    return runEvaluation.simulate(job, log_dir=LOG_ROOT / job[0].name, diagnostics=starting)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tests', nargs='+', choices=tuple(TESTS), default=tuple(TESTS))
    parser.add_argument('--trials', type=int, default=TRIALS)
    parser.add_argument('--cores', type=int, default=1)
    parser.add_argument('--timeout', type=float, default=3600, help='Wall-clock seconds per simulation')
    parser.add_argument('--step', choices=('all', 'generate', 'simulate', 'plot'), default='all')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--rerun', action='store_true')
    args = parser.parse_args(argv)
    if args.trials < 1 or args.cores < 1 or args.timeout <= 0:
        parser.error('Use positive trials, cores and timeout')
    matrices = {test: build_matrix(test, args.trials) for test in args.tests}
    print(f'{sum(map(len, matrices.values()))} sweep runs selected', flush=True)
    inputs = ()
    if args.step in ('all', 'simulate') and not args.dry_run:
        inputs = runEvaluation.library_inputs('OmegaPlus')
    for test, matrix in matrices.items():
        print(f'{test} ({TESTS[test][0]}): {len(matrix)} runs, {directory(test)}', flush=True)
        if args.dry_run:
            for spec in matrix:
                print(spec['config'])
        elif args.step != 'plot':
            generate(directory(test), matrix)
    if args.dry_run:
        return
    if args.step in ('all', 'simulate'):
        parallel(simulate, [(directory(test), spec, *inputs, args.timeout, args.rerun)
                            for test, matrix in matrices.items() for spec in matrix], args.cores)
    if args.step in ('all', 'plot'):
        from plotStartupReclaimSweep import plot
        plot()


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, runEvaluation.interrupted)
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit('Startup and reclaim sweep cancelled')
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit(str(error))
