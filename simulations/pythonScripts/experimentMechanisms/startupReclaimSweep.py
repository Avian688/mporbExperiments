"""Definitions for the startup and reclaim sweep.

Every run uses MPOrb (OmegaPlus). One setting changes at a time and the others keep MPOrb's values.

Tests without handovers, on one link with a 50 ms RTT:

* Start: one connection starts on an empty 100 Mb/s link.
* Burst: 20 connections start within 50 ms on an empty 100 Mb/s link.
* Double3 and Double50: the link doubles from 50 to 100 Mb/s under 3 or 50 connections.

Tests with hard handovers:

* Capacity: dynamic Experiment 1. Every link gets a new random capacity every 5 s.
* Routes: random Experiment 4 with 10 connections, which change routes every 15 s.
* Joins: 20 connections start within 50 ms after a handover, next to 3 that were already running.
"""

import json
import random
import sys
import xml.etree.ElementTree as ET

import mechanisms

sys.path.insert(0, str(mechanisms.SCRIPT_DIR.parent))
import evaluation  # noqa: E402
from experiments import set_channel, write_scenario  # noqa: E402

ROOT = mechanisms.ROOT / 'startupReclaimSweep'
PLOT_ROOT = mechanisms.PLOT_ROOT / 'startupReclaimSweep'
LOG_ROOT = mechanisms.LOG_ROOT / 'startupReclaimSweep'
TRIALS = 5
VALUES = (.1, .2, .3, .4, .5, .7, 1)
# Setting: (ini parameter, values to test, value used by MPOrb).
SETTINGS = {
    'Startup': ('omegaJumpStart', VALUES, .3),
    'Reclaim': ('omegaReclaimGain', VALUES, .3),
    'Cap': ('omegaReclaimCap', (.25, .5, .75, 1), .5),
}
DEFAULTS = {setting: default for setting, (_, _, default) in SETTINGS.items()}
# Test: (title, duration in seconds, settings to sweep).
TESTS = {
    'Start': ('One connection starts', 6, ('Startup',)),
    'Burst': ('20 connections start together', 6, ('Startup',)),
    'Double3': ('Capacity doubles under 3 connections', 14, ('Reclaim',)),
    'Double50': ('Capacity doubles under 50 connections', 14, ('Reclaim',)),
    'Capacity': ('Handovers change capacities', 60, ('Reclaim', 'Cap')),
    'Routes': ('Handovers change routes', 60, ('Reclaim', 'Cap')),
    'Joins': ('20 connections start after a handover', 25, ('Startup', 'Reclaim')),
}
CAPACITY = 100
BUFFER = 521  # Queue limit in packets, 1 BDP at 100 Mb/s and 50 ms.
EVENT_TIME = 10  # The link doubles, or goes down in Joins, at this time.
BURST = 20
BURST_SPREAD = .05
# The queues record their longest length and their overflow drops from the first event onwards.
RECORDING = []
for statistic, mode in (('queueLength', 'max'), ('droppedPacketsQueueOverflow', 'count')):
    queue_statistic = f'*.left[*].ppp[0].queue.{statistic}'
    RECORDING += [f'{queue_statistic}.statistic-recording = true',
                  f'{queue_statistic}.result-recording-modes = {mode}',
                  f'{queue_statistic}:{mode}.scalar-recording = true']


def scenario(test, trial):
    duration = TESTS[test][1]
    if test == 'Capacity':
        spec = evaluation.scenario('1', 'Random', trial, duration, variant='dynamic')
    elif test == 'Routes':
        spec = evaluation.scenario('4', 10, trial, duration, variant='random')
    else:
        rng = random.Random(f'{test}-{trial}')
        returns = round(EVENT_TIME + rng.randint(45, 120) / 1000, 6)
        # Groups of connections: (count, earliest start, spread).
        groups = {'Start': [(1, 1, mechanisms.JITTER)], 'Burst': [(BURST, 1, BURST_SPREAD)],
                  'Double3': [(3, 1, 1)], 'Double50': [(50, 1, 1)],
                  'Joins': [(3, 1, 1), (BURST, returns, BURST_SPREAD)]}[test]
        starts = [round(start + rng.uniform(0, spread), 6) for count, start, spread in groups for _ in range(count)]
        paths = [[0] for _ in starts]
        events = [dict(down=EVENT_TIME, up=returns, paths=paths)] if test == 'Joins' else []
        spec = dict(experiment=test, variant=None, handover=bool(events), value=0, trial=trial, duration=duration,
                    capacities=[CAPACITY], access_mbps=[], paths=paths, rtts=[[50] for _ in starts], starts=starts,
                    events=events, foreground=len(starts), ideal=None, background=0, release=None)
    if spec['events']:
        since = spec['events'][0]['down']
    else:
        since = EVENT_TIME if test.startswith('Double') else min(spec['starts'])
    return dict(spec, test=test, since=since, names=[f'C{index}' for index in range(1, len(spec['paths']) + 1)],
                scenario=f'scenarios/Run{trial}.xml')


def cases(test):
    """Settings of each configuration, by name. MPOrb's own values appear once."""
    result = {}
    for setting in TESTS[test][2]:
        _, values, default = SETTINGS[setting]
        for value in values:
            name = 'Default' if value == default else f'{setting}{round(100 * value)}'
            result[name] = {**DEFAULTS, setting: value}
    return result


def build_matrix(test, trials=TRIALS):
    matrix = []
    for trial in range(1, trials + 1):
        spec = scenario(test, trial)
        for name, values in cases(test).items():
            config = f'{name}_Run{trial}'
            settings = [*(f'**.tcp.{SETTINGS[setting][0]} = {value:g}' for setting, value in values.items()),
                        '*.recorder.interval = 10ms', f'warmup-period = {spec["since"]}s',
                        f'output-scalar-file = "results/{config}.sca"', *RECORDING]
            matrix.append(dict(spec, controller='OmegaPlus', values=values, settings=settings, config=config))
    return matrix


def config_lines(spec):
    """The evaluation configuration with the sweep's settings placed first, so they take precedence."""
    lines = evaluation.config_lines(spec, spec['controller'])
    header = lines.index(f'[Config {spec["config"]}]') + 1
    return [*lines[:header], *spec['settings'], *lines[header:]]


def write_doubling(path):
    script = ET.Element('scenario')
    for time, rate in ((0, CAPACITY // 2), (EVENT_TIME, CAPACITY)):
        event = ET.SubElement(script, 'at', t=f'{time}s')
        for router in ('left', 'right'):
            set_channel(event, f'{router}[0]', 0, 'datarate', f'{rate}Mbps')
    write_scenario(path, script)


def directory(test):
    return ROOT / test


def generate(root, specs):
    (root / 'results').mkdir(parents=True, exist_ok=True)
    for path, spec in {spec['scenario']: spec for spec in specs}.items():
        if spec['test'].startswith('Double'):
            write_doubling(root / path)
        else:
            evaluation.write_routes(root / path, spec)
    lines = evaluation.base_config()
    for spec in specs:
        lines.extend(config_lines(spec))
    (root / 'evaluation.ini').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    (root / 'matrix.json').write_text(json.dumps(specs, indent=2) + '\n', encoding='utf-8')
