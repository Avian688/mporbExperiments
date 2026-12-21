"""Definitions for the MPOrb mechanism experiments.

Each experiment isolates one group of OmegaPlus mechanisms on the evaluation dumbbell, without outages or route
changes:

* M0, startup on empty links at 100 ms RTT: startup alone.
* M1, join and leave: startup and reclaim.
* M2, shift off a shared link: Delta shuffling. M2rtt repeats it with unequal RTTs.
* M3, shared bottleneck: Alpha and starter counting.

Ablations switch one OmegaPlus mechanism off with an ini setting. The settings go straight after the
configuration header because the first matching ini line wins.
"""

import json
import random
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent))
import evaluation  # noqa: E402
from experiments import SIM_DIR  # noqa: E402

ROOT = SIM_DIR / 'experiments' / 'experimentMechanisms'
PLOT_ROOT = SIM_DIR / 'plots' / 'experimentMechanisms'
LOG_ROOT = SIM_DIR / 'logs' / 'experimentMechanisms'
SCENARIO = 'scenario.xml'
TRIALS = 5
# Each start is delayed by up to this many seconds per trial so connections do not move in lockstep.
JITTER = .1
# Every variant uses the tuned Delta queue settings of OmegaPlus, so only the named mechanism differs.
SHUFFLE_FRACTION = .10
SHUFFLE_THRESHOLD = evaluation.OMEGA_SHUFFLE_THRESHOLD

# Variant: (controller, label, colour, ini settings that switch a mechanism off). Each variant keeps one bold
# colour in every mechanism figure. MPOrb and Alpha keep their colours from the other figures.
VARIANTS = {
    'OmegaPlus': ('OmegaPlus', 'MPOrb', evaluation.COLOURS['OmegaPlus'], ()),
    'NoStartup': ('OmegaPlus', 'MPOrb without startup', '#0055D4', ('**.tcp.omegaJumpStart = 0',)),
    'NoReclaim': ('OmegaPlus', 'MPOrb without reclaim', '#E3001B', ('**.tcp.omegaReclaimGain = 0',)),
    'NoCounting': ('OmegaPlus', 'MPOrb without starter counting', '#F2C200',
                   ('*.left[*].ppp[0].queue.pintCountStartingSubflows = false',)),
    'Delta': ('Delta', 'Delta', '#8E24AA', ()),
    'Alpha': ('Alpha', 'Alpha', evaluation.COLOURS['Alpha'], ()),
    'OrbUncoupled': ('OrbUncoupled', 'OrbCC uncoupled', '#4D4D4D', ()),
}


def connection(name, lanes, start, *, rtts=None, stop=None):
    return dict(name=name, lanes=lanes, rtts=rtts or [50] * len(lanes), start=start, stop=stop)


# fair lists (time, {connection: max-min rate in Mb/s}) from that time on.
EXPERIMENTS = {
    'M0': dict(
        title='Startup on empty links', duration=12, capacities=[100, 100],
        connections=[connection('S', [0, 1], 1, rtts=[100, 100])],
        variants=('OmegaPlus', 'NoStartup', 'OrbUncoupled'),
        fair=[(1, {'S': 200})]),
    'M1': dict(
        title='Join and leave', duration=90, capacities=[100, 100],
        connections=[connection('S1', [0, 1], 1), connection('S2', [0, 1], 15),
                     *(connection(f'J{i}', [0, 1], 30, stop=60) for i in range(1, 5))],
        variants=('OmegaPlus', 'NoStartup', 'NoReclaim', 'Delta', 'OrbUncoupled'),
        fair=[(1, {'S1': 200}), (15, {'S1': 100, 'S2': 100}),
              (30, {name: 200 / 6 for name in ('S1', 'S2', 'J1', 'J2', 'J3', 'J4')}),
              (60, {'S1': 100, 'S2': 100})]),
    'M2': dict(
        title='Shift off a shared link', duration=80, capacities=[100, 100],
        connections=[connection('A', [0, 1], 1), connection('B', [1], 20)],
        variants=('OrbUncoupled', 'Alpha', 'Delta', 'OmegaPlus'),
        fair=[(1, {'A': 200}), (20, {'A': 100, 'B': 100})]),
    'M2rtt': dict(
        title='Shift off a shared link with unequal RTTs', duration=80, capacities=[100, 100],
        connections=[connection('A', [0, 1], 1, rtts=[20, 20]), connection('B', [1], 20, rtts=[200])],
        variants=('OrbUncoupled', 'Alpha', 'Delta', 'OmegaPlus'),
        fair=[(1, {'A': 200}), (20, {'A': 100, 'B': 100})]),
    'M3': dict(
        title='Shared bottleneck', duration=60, capacities=[100],
        connections=[connection('S', [0], 1), connection('M', [0, 0, 0, 0], 20)],
        variants=('OrbUncoupled', 'Alpha', 'OmegaPlus', 'NoCounting'),
        fair=[(1, {'S': 100}), (20, {'S': 50, 'M': 50})]),
}


def fair_share(experiment, name, time):
    """Max-min rate of a connection at a time, or None before it starts or after it leaves."""
    rate = None
    for start, rates in EXPERIMENTS[experiment]['fair']:
        if time >= start:
            rate = rates.get(name)
    return rate


def scenario(experiment, trial):
    definition = EXPERIMENTS[experiment]
    rng = random.Random(f'{experiment}-{trial}')
    connections = definition['connections']
    starts = [round(c['start'] + rng.uniform(0, JITTER), 6) for c in connections]
    return dict(
        experiment=experiment, variant=None, handover=False, value=0, trial=trial,
        duration=definition['duration'], capacities=list(definition['capacities']), access_mbps=[],
        paths=[list(c['lanes']) for c in connections], rtts=[list(c['rtts']) for c in connections],
        starts=starts, stops=[c['stop'] for c in connections], names=[c['name'] for c in connections],
        events=[], foreground=len(connections), ideal=None, background=0, release=None,
        mechanism_window_updates=True, delta_shuffle_fraction=SHUFFLE_FRACTION,
        delta_shuffle_threshold=SHUFFLE_THRESHOLD, scenario=SCENARIO)


def build_matrix(experiment, trials=TRIALS, variants=None):
    matrix = []
    for trial in range(1, trials + 1):
        spec = scenario(experiment, trial)
        for variant in EXPERIMENTS[experiment]['variants']:
            if variants and variant not in variants:
                continue
            controller, _, _, settings = VARIANTS[variant]
            matrix.append(dict(spec, controller=controller, mechanism_variant=variant, settings=list(settings),
                               config=f'{variant}_Run{trial}'))
    return matrix


def config_lines(spec):
    """The evaluation configuration with this experiment's settings placed first, so they take precedence."""
    lines = evaluation.config_lines(spec, spec['controller'])
    header = lines.index(f'[Config {spec["config"]}]') + 1
    first = [*spec['settings'], '*.recorder.recordMechanismB = true']
    for index, stop in enumerate(spec['stops']):
        if stop is not None:
            app = f'*.client[{index}].app[0]'
            first += [f'{app}.tClose = {stop:g}s', f'{app}.abortAtClose = true']
    return [*lines[:header], *first, *lines[header:]]


def directory(experiment):
    return ROOT / experiment


def generate(root, specs):
    root.mkdir(parents=True, exist_ok=True)
    (root / 'results').mkdir(exist_ok=True)
    evaluation.write_routes(root / SCENARIO, specs[0])
    lines = evaluation.base_config()
    for spec in specs:
        lines.extend(config_lines(spec))
    (root / 'evaluation.ini').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    (root / 'matrix.json').write_text(json.dumps(specs, indent=2) + '\n', encoding='utf-8')
