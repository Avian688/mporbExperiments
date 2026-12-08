#!/usr/bin/env python3
"""Prepare and replay the two Experiment 2, K=3, trial 2 diagnostic cases."""

import argparse
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import shutil
import signal
import tempfile
from xml.etree import ElementTree

from runEvaluation import command, interrupted, library_inputs
from runExperiments import SIM_DIR, logged, parallel
from summarizeEvaluationWorkloadDiagnostic import summarize


CASES = ('Omega_V3_Run2', 'OrbUncoupled_V3_Run2')
ARRIVALS = Path('arrivals/V3_Run2.csv')
SCENARIO = Path('scenarios/V3_Run2.xml')
SOURCE = SIM_DIR / 'experiments/evaluationWorkload/experiment2/handover/300s/load0.85-sigma1'
OUTPUT = Path('diagnostics/handshake-mechanisms')
INPUTS = (Path('evaluation.ini'), ARRIVALS, SCENARIO)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_handover(path):
    events = {Decimal(at.attrib['t'].removesuffix('s')): at for at in ElementTree.parse(path).findall('at')}
    for time, action in ((Decimal('255'), 'crash'), (Decimal('255.053'), 'start')):
        at = events.get(time)
        expected = {f'{side}[{link}].ppp[0]' for side in ('left', 'right') for link in range(3)}
        if at is None or {item.attrib['module'] for item in at.findall(action)} != expected:
            raise ValueError(f'{path} does not schedule the expected {action} at {time} s')


def configuration(ini, name):
    sections = re.split(r'(?m)^\[([^\]\n]+)\][ \t]*\r?\n', ini)
    sections_by_name = dict(zip(sections[1::2], sections[2::2]))
    general = sections_by_name.get('General')
    original = sections_by_name.get(f'Config {name}')
    if general is None or original is None:
        raise ValueError(f'Saved evaluation.ini is missing General or {name}')
    if not re.search(r'(?m)^sim-time-limit\s*=\s*300s\s*$', original):
        raise ValueError(f'{name} must use the original 300 s duration')
    traced, replacements = re.subn(r'(?m)^(network\s*=\s*mporbexperiments\.evaluation\.)EvaluationWorkloadDumbbell[ \t]*$',
                                   r'\1EvaluationWorkloadHandshake', original)
    if replacements != 1:
        raise ValueError(f'{name} must use EvaluationWorkloadDumbbell')
    return (f'{sections[0]}[General]\n{general}[Config {name}]\n{traced.rstrip()}\n'
            '*.diagnosticRecorder.outputDirectory = "trace"\n'
            f'*.diagnosticRecorder.omega = {str(name == CASES[0]).lower()}\n')


def prepare(source, output):
    if output.exists():
        raise FileExistsError(f'Diagnostic output already exists: {output}. Choose a fresh --output to prepare again.')
    matrix = {case['config']: case for case in json.loads((source / 'matrix.json').read_text())}
    saved = (source / 'evaluation.ini').read_text()
    check_handover(source / SCENARIO)
    source_hashes = {str(relative): sha256(source / relative) for relative in INPUTS}
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.prepare-', dir=output.parent) as temporary:
        staging = Path(temporary) / 'replay'
        for name in CASES:
            case = matrix.get(name, {})
            expected = dict(experiment='2', value=3, trial=2, duration=300, handover=True,
                            paths=[[0], [0, 1, 2], [0, 1, 2]], controller=name.split('_', 1)[0],
                            arrivals=str(ARRIVALS), scenario=str(SCENARIO))
            if any(case.get(key) != value for key, value in expected.items()):
                raise ValueError(f'{source / "matrix.json"} has no matching specification for {name}')
            directory = staging / name
            (directory / 'results').mkdir(parents=True)
            for relative in (ARRIVALS, SCENARIO):
                destination = directory / relative
                destination.parent.mkdir()
                shutil.copyfile(source / relative, destination)
                if sha256(destination) != source_hashes[str(relative)]:
                    raise ValueError(f'Saved input changed while copying {relative}')
            (directory / 'evaluation.ini').write_text(configuration(saved, name))
            prepared = {str(relative): sha256(directory / relative) for relative in INPUTS}
            (directory / 'inputs.json').write_text(json.dumps(dict(
                source=str(source), source_sha256=source_hashes, prepared_sha256=prepared), indent=2) + '\n')
        staging.rename(output)
    print(f'Prepared {len(CASES)} replays in {output}')


def run_case(job):
    directory, name, binaries, timeout = job
    with (directory / 'started').open('x'):
        pass
    config = {'config': name, 'controller': name.split('_', 1)[0]}
    if not logged(command(config, binaries), directory, directory / 'simulation.log', timeout):
        raise RuntimeError(f'{name} failed. See {directory / "simulation.log"}')
    expected = ['handshake.csv', 'sender_bins.csv', 'queue_bins.csv', 'delivery_bins.csv']
    if name == CASES[0]:
        expected.append('window_updates.csv')
    for file in [*(directory / 'trace' / filename for filename in expected),
                 directory / 'results' / f'{name}.staged.flows.csv']:
        if not file.is_file() or file.stat().st_size == 0:
            raise RuntimeError(f'{name} did not write {file}')
    (directory / 'completed').touch(exist_ok=False)
    return name


def run(output, cores, timeout):
    jobs = []
    for name in CASES:
        directory = output / name
        manifest = json.loads((directory / 'inputs.json').read_text())
        if any(sha256(directory / relative) != manifest['prepared_sha256'][str(relative)] for relative in INPUTS):
            raise ValueError(f'Prepared input changed for {name}. Prepare a fresh --output.')
        if (directory / 'completed').exists():
            continue
        if (directory / 'started').exists():
            raise FileExistsError(f'{name} already started. Prepare a fresh --output to retain its diagnostics.')
        binaries, _ = library_inputs(name.split('_', 1)[0])
        jobs.append((directory, name, binaries, timeout))
    if jobs:
        parallel(run_case, jobs, cores)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--step', choices=('prepare', 'run', 'summarize'), default='prepare')
    parser.add_argument('--source', type=Path, default=SOURCE, help='Saved workload matrix directory')
    parser.add_argument('--output', type=Path, help='Diagnostic directory, defaults to diagnostics/handshake-mechanisms under --source')
    parser.add_argument('--cores', type=int, choices=(1, 2), default=2)
    parser.add_argument('--sim-timeout-seconds', type=int, default=7200)
    args = parser.parse_args()
    if args.sim_timeout_seconds <= 0:
        parser.error('--sim-timeout-seconds must be positive')
    source = args.source.resolve()
    output = args.output.resolve() if args.output else source / OUTPUT
    try:
        if args.step == 'prepare':
            prepare(source, output)
        elif args.step == 'run':
            signal.signal(signal.SIGTERM, interrupted)
            run(output, args.cores, args.sim_timeout_seconds)
            summarize(output, CASES)
        else:
            summarize(output, CASES)
    except (OSError, RuntimeError, ValueError, ElementTree.ParseError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
