#!/usr/bin/env python3
"""Prepare Experiment 2 diagnostic replays from saved workload inputs."""

import argparse
from dataclasses import dataclass, replace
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
from summarizeEvaluationWorkloadDiagnostic import read_scheduler_trace, summarize, summarize_bypass


SOURCE = SIM_DIR / 'experiments/evaluationWorkload/experiment2/handover/300s/load0.85-sigma1'
INI = Path('evaluation.ini')


@dataclass(frozen=True)
class Replay:
    k: int
    trial: int
    stop: int
    capture_start: int
    capture_end: int
    output: Path
    timeout: int
    record_handshake: bool
    omega_boost_threshold: float | None = None
    scheduler_mode: str | None = None
    omega_label: str = 'Omega'

    @property
    def stem(self):
        return f'V{self.k}_Run{self.trial}'

    @property
    def cases(self):
        omega = f'{self.omega_label}_{self.stem}'
        return (omega, f'OrbUncoupled_{self.stem}') if self.omega_boost_threshold is None else (omega,)

    def source_case(self, name):
        return f'Omega_{self.stem}' if name == self.cases[0] else name

    @property
    def inputs(self):
        return INI, Path(f'arrivals/{self.stem}.csv'), Path(f'scenarios/{self.stem}.xml')


HANDSHAKE = Replay(3, 2, 300, 235, 295, Path('diagnostics/handshake-mechanisms'), 7200, True)
BYPASS = Replay(5, 3, 38, 30, 38, Path('diagnostics/bypass-V5-Run3-38s'), 600, False)
BYPASS_BOOST = replace(BYPASS, output=Path('diagnostics/bypass-V5-Run3-38s-boost095'), omega_boost_threshold=0.95)
BYPASS_BOOST_SCHEDULER = replace(BYPASS_BOOST, output=Path('diagnostics/bypass-V5-Run3-38s-boost095-scheduler-verified'),
                                 scheduler_mode='utilizationAware', omega_label='OmegaBoost095UtilizationScheduler')
REPLAYS = {'handshake': HANDSHAKE, 'bypass': BYPASS, 'bypass-boost': BYPASS_BOOST,
           'bypass-boost-scheduler': BYPASS_BOOST_SCHEDULER}


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_handover(path, replay):
    events = {Decimal(at.attrib['t'].removesuffix('s')): at for at in ElementTree.parse(path).findall('at')}
    expected = {f'{side}[{link}].ppp[0]' for side in ('left', 'right') for link in range(replay.k)}

    def has_action(time, action):
        at = events.get(time)
        return at is not None and {item.attrib['module'] for item in at.findall(action)} == expected

    if replay.record_handshake:
        if has_action(Decimal('255'), 'crash') and has_action(Decimal('255.053'), 'start'):
            return
        raise ValueError(f'{path} does not schedule the expected 255–255.053 s handover')
    if not has_action(Decimal('30'), 'crash') or not any(30 < time < 32 and has_action(time, 'start') for time in events):
        raise ValueError(f'{path} does not schedule the expected 30 s handover and reconnection before 32 s')


def configuration(ini, name, replay, *, trace_directory='trace', record_all_pairs=False):
    sections = re.split(r'(?m)^\[([^\]\n]+)\][ \t]*\r?\n', ini)
    sections_by_name = dict(zip(sections[1::2], sections[2::2]))
    general = sections_by_name.get('General')
    source_name = replay.source_case(name)
    original = sections_by_name.get(f'Config {source_name}')
    if general is None or original is None:
        raise ValueError(f'Saved evaluation.ini is missing General or {source_name}')
    duration = r'(?m)^(sim-time-limit[ \t]*=[ \t]*)300s([ \t]*)$'
    if len(re.findall(duration, original)) != 1:
        raise ValueError(f'{name} must use the original 300 s duration')
    traced, replacements = re.subn(r'(?m)^(network\s*=\s*mporbexperiments\.evaluation\.)EvaluationWorkloadDumbbell[ \t]*$',
                                   r'\1EvaluationWorkloadHandshake', original)
    if replacements != 1:
        raise ValueError(f'{name} must use EvaluationWorkloadDumbbell')
    if replay.stop != 300:
        traced = re.sub(duration, rf'\g<1>{replay.stop}s\2', traced)
    if name != source_name:
        traced = traced.replace(f'"results/{source_name}.staged.', f'"results/{name}.staged.')
    if name == replay.cases[0]:
        threshold = replay.omega_boost_threshold if replay.omega_boost_threshold is not None else 0.75
        traced = re.sub(r'(?m)^\*\*\.tcp\.omegaBoostThreshold[ \t]*=.*\n', '', traced)
        traced = f'**.tcp.omegaBoostThreshold = {threshold:g}\n{traced}'
    scheduler_check = ''
    if replay.scheduler_mode is not None:
        # First matching parameter assignment wins, including any saved settings in this section.
        traced = f'**.schedulerMode = "{replay.scheduler_mode}"\n{traced}'
        scheduler_check = f'*.diagnosticRecorder.expectedSchedulerMode = "{replay.scheduler_mode}"\n'
    pair_capture = '*.diagnosticRecorder.recordAllPairs = true\n' if record_all_pairs else ''
    return (f'{sections[0]}[General]\n{general}[Config {name}]\n{traced.rstrip()}\n'
            f'*.diagnosticRecorder.outputDirectory = "{trace_directory}"\n'
            f'*.diagnosticRecorder.omega = {str(name == replay.cases[0]).lower()}\n'
            f'*.diagnosticRecorder.captureStart = {replay.capture_start}s\n'
            f'*.diagnosticRecorder.captureEnd = {replay.capture_end}s\n'
            f'*.diagnosticRecorder.recordHandshake = {str(replay.record_handshake).lower()}\n'
            f'{scheduler_check}{pair_capture}')


def saved_case(source, matrix, name, replay):
    _, arrivals, scenario = replay.inputs
    source_name = replay.source_case(name)
    case = matrix.get(source_name, {})
    expected = dict(experiment='2', value=replay.k, trial=replay.trial, duration=300, handover=True,
                    paths=[[0], list(range(replay.k)), list(range(replay.k))], controller=source_name.split('_', 1)[0],
                    arrivals=str(arrivals), scenario=str(scenario))
    if any(case.get(key) != value for key, value in expected.items()):
        raise ValueError(f'{source / "matrix.json"} has no matching specification for {source_name}')
    return case


def prepare(source, output, replay=HANDSHAKE):
    if output.exists():
        raise FileExistsError(f'Diagnostic output already exists: {output}. Choose a fresh --output to prepare again.')
    matrix = {case['config']: case for case in json.loads((source / 'matrix.json').read_text())}
    _, arrivals, scenario = replay.inputs
    saved = (source / INI).read_text()
    check_handover(source / scenario, replay)
    source_hashes = {str(relative): sha256(source / relative) for relative in replay.inputs}
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.prepare-', dir=output.parent) as temporary:
        staging = Path(temporary) / 'replay'
        for name in replay.cases:
            saved_case(source, matrix, name, replay)
            directory = staging / name
            (directory / 'results').mkdir(parents=True)
            for relative in (arrivals, scenario):
                destination = directory / relative
                destination.parent.mkdir()
                shutil.copyfile(source / relative, destination)
                if sha256(destination) != source_hashes[str(relative)]:
                    raise ValueError(f'Saved input changed while copying {relative}')
            (directory / INI).write_text(configuration(saved, name, replay))
            prepared = {str(relative): sha256(directory / relative) for relative in replay.inputs}
            (directory / 'inputs.json').write_text(json.dumps(dict(
                source=str(source), source_sha256=source_hashes, prepared_sha256=prepared), indent=2) + '\n')
        staging.rename(output)
    print(f'Prepared {len(replay.cases)} replays in {output}')


def run_case(job):
    directory, name, binaries, timeout, replay = job
    with (directory / 'started').open('x'):
        pass
    config = {'config': name, 'controller': replay.source_case(name).split('_', 1)[0]}
    if not logged(command(config, binaries), directory, directory / 'simulation.log', timeout):
        raise RuntimeError(f'{name} failed. See {directory / "simulation.log"}')
    expected = ['sender_bins.csv', 'queue_bins.csv', 'delivery_bins.csv']
    if replay.record_handshake:
        expected.append('handshake.csv')
    if name == replay.cases[0]:
        expected.append('window_updates.csv')
    for file in [*(directory / 'trace' / filename for filename in expected),
                 directory / 'results' / f'{name}.staged.flows.csv']:
        if not file.is_file() or file.stat().st_size == 0:
            raise RuntimeError(f'{name} did not write {file}')
    if replay.scheduler_mode is not None:
        read_scheduler_trace(directory / 'trace', replay.scheduler_mode, replay.capture_start, replay.capture_end)
    (directory / 'completed').touch(exist_ok=False)
    return name


def run(output, cores, timeout, replay):
    jobs = []
    for name in replay.cases:
        directory = output / name
        manifest = json.loads((directory / 'inputs.json').read_text())
        if any(sha256(directory / relative) != manifest['prepared_sha256'][str(relative)] for relative in replay.inputs):
            raise ValueError(f'Prepared input changed for {name}. Prepare a fresh --output.')
        if (directory / 'completed').exists():
            continue
        if (directory / 'started').exists():
            raise FileExistsError(f'{name} already started. Prepare a fresh --output to retain its diagnostics.')
        binaries, _ = library_inputs(replay.source_case(name).split('_', 1)[0])
        jobs.append((directory, name, binaries, timeout, replay))
    if jobs:
        parallel(run_case, jobs, cores)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--step', choices=('prepare', 'run', 'summarize'), default='prepare')
    parser.add_argument('--case', choices=REPLAYS, default='handshake',
                        help='Use bypass-boost or bypass-boost-scheduler for the Omega-only replay with U < 0.95')
    parser.add_argument('--source', type=Path, default=SOURCE, help='Saved workload matrix directory')
    parser.add_argument('--output', type=Path, help='Diagnostic directory, defaults to a case-specific directory under --source/diagnostics')
    parser.add_argument('--cores', type=int, choices=(1, 2), default=2)
    parser.add_argument('--sim-timeout-seconds', type=int, help='Wall-clock timeout per run, 600 s for bypass and 7200 s for handshake by default')
    args = parser.parse_args()
    replay = REPLAYS[args.case]
    timeout = replay.timeout if args.sim_timeout_seconds is None else args.sim_timeout_seconds
    if timeout <= 0:
        parser.error('--sim-timeout-seconds must be positive')
    source = args.source.resolve()
    output = args.output.resolve() if args.output else source / replay.output
    try:
        if args.step == 'prepare':
            prepare(source, output, replay)
        else:
            if args.step == 'run':
                signal.signal(signal.SIGTERM, interrupted)
                run(output, args.cores, timeout, replay)
            if replay.record_handshake:
                summarize(output, replay.cases)
            else:
                threshold = 0.75 if replay.omega_boost_threshold is None else replay.omega_boost_threshold
                summarize_bypass(output, replay.cases, threshold, scheduler_mode=replay.scheduler_mode)
    except (OSError, RuntimeError, ValueError, ElementTree.ParseError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
