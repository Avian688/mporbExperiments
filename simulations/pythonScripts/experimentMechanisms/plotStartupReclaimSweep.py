#!/usr/bin/env python3
"""Plot the startup and reclaim sweep and write its metrics.

Points show the mean over the trials and bars show their range. The dotted line marks the value MPOrb uses.
The cap results and the drops are only in the CSV files.
"""

import csv
import json
import sys

import numpy as np

import startupReclaimSweep as sweep
from plotExperimentMechanisms import jain, load_run, window_mean
from startupReclaimSweep import BUFFER, CAPACITY, DEFAULTS, PLOT_ROOT, ROOT, SETTINGS, TESTS

sys.path.insert(0, str(sweep.mechanisms.SCRIPT_DIR.parent))
from plotEvaluation import focus_fairness_axis, max_min_allocation  # noqa: E402
from plotStyle import errorbar, panel_figure, plot_style, save_figure, top_legend  # noqa: E402

SETTLE = 2  # Seconds that count as the reaction to a start, a doubling or a handover.
OUTAGE = .2  # Seconds after the links return in which RTT samples can still include the outage.
PACKET = 1259  # Bytes of a data packet on the link.
UNUSED, QUEUE = 'Unused link time in first 2 s (ms)', 'Peak queue (% of buffer)'
GOODPUT, JAIN, LOWEST = 'Goodput after handover (% of capacity)', 'Jain index', 'Lowest connection (% of ideal)'
DROPS = 'Queue drops'
METRICS = (UNUSED, GOODPUT, JAIN, LOWEST, QUEUE, DROPS)
STARTUP, RECLAIM = '#0055D4', '#E3001B'
# Figure: (panels as (metric, label), lines as (test, setting, label, colour, marker, line style)).
FIGURES = {
    'no_handovers': (
        ((UNUSED, 'Unused link\ntime (ms)'), (QUEUE, 'Peak queue\n(% of buffer)')),
        (('Start', 'Startup', 'Startup, 1 connection', STARTUP, 'o', '-'),
         ('Burst', 'Startup', 'Startup, 20 connections', STARTUP, 's', '--'),
         ('Double3', 'Reclaim', 'Reclaim, 3 connections', RECLAIM, '^', '-'),
         ('Double50', 'Reclaim', 'Reclaim, 50 connections', RECLAIM, 'D', '--')),
    ),
    'handovers': (
        ((GOODPUT, 'Goodput after\nhandover (%)'), (JAIN, 'Normalised\nJain Index'),
         (QUEUE, 'Peak queue\n(% of buffer)')),
        (('Joins', 'Startup', 'Startup, new connections', STARTUP, 'o', '-'),
         ('Joins', 'Reclaim', 'Reclaim, new connections', RECLAIM, '^', '-'),
         ('Capacity', 'Reclaim', 'Reclaim, new capacities', RECLAIM, 's', '--'),
         ('Routes', 'Reclaim', 'Reclaim, new routes', RECLAIM, 'D', ':')),
    ),
}


def queue_statistics(path):
    """Longest queue on any shared link and the packets dropped on all of them, from spec['since'] onwards."""
    lengths, drops = [], []
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            if line.startswith('scalar '):
                statistic, value = line.split()[2:]
                (lengths if statistic.startswith('queueLength') else drops).append(float(value))
    return max(lengths), sum(drops)


def peak_queues(run, event, capacities):
    """Peak queue on each link after one handover, in % of the buffer, from the RTT of the subflows that use it."""
    time = run['time']
    after = (time > event['up'] + OUTAGE) & (time <= event['up'] + SETTLE)
    delays = {}
    for links, rtts, bases in zip(event['paths'], run['rtt'].values(), run['spec']['rtts']):
        for link, rtt, base in zip(links, rtts, bases):
            delays.setdefault(link, []).extend(rtt[after] - base / 1000)
    return [100 * np.nanmax(delay) * capacities[link] * 1e6 / (8 * PACKET) / BUFFER for link, delay in delays.items()]


def handover_metrics(run):
    spec, time, rates = run['spec'], run['time'], run['goodput'].values()
    stops = [event['down'] for event in spec['events'][1:]] + [spec['duration']]
    goodput, fairness, lowest, queues = [], [], [], []
    for event, stop in zip(spec['events'], stops):
        capacities = event.get('capacities', spec['capacities'])
        settled = event['up'] + SETTLE
        total = sum(window_mean(time, values, event['up'], settled) for values in rates)
        shares = np.array([window_mean(time, values, settled, stop) for values in rates])
        shares /= max_min_allocation(event['paths'], capacities)
        goodput.append(100 * total / sum(capacities))
        fairness.append(jain(shares))
        lowest.append(100 * shares.min())
        queues += peak_queues(run, event, capacities)
    return {GOODPUT: float(np.mean(goodput)), JAIN: float(np.mean(fairness)), LOWEST: float(min(lowest)),
            QUEUE: float(np.mean(queues))}


def metrics(root, spec):
    run, statistics = load_run(root, spec), root / 'results' / f'{spec["config"]}.sca'
    if run is None or not statistics.is_file():
        return None
    longest, drops = queue_statistics(statistics)
    if spec['events']:
        values = handover_metrics(run)
    else:
        used = window_mean(run['time'], run['links'][0], spec['since'], spec['since'] + SETTLE) / CAPACITY
        values = {UNUSED: 1000 * SETTLE * (1 - used), QUEUE: 100 * longest / BUFFER}
    return dict(test=spec['test'], **spec['values'], trial=spec['trial'], **values, **{DROPS: drops})


def select(rows, test, setting, value):
    """Runs of one test where only this setting may differ from MPOrb's values."""
    wanted = dict(DEFAULTS, **{setting: value}, test=test)
    return [row for row in rows if all(row[key] == wanted[key] for key in wanted)]


def write_metrics(rows, output):
    with (output / 'metrics.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=['test', *SETTINGS, 'trial', *METRICS])
        writer.writeheader()
        writer.writerows({key: f'{value:.6g}' if isinstance(value, float) else value for key, value in row.items()}
                         for row in rows)
    with (output / 'summary.csv').open('w', newline='') as stream:
        writer = csv.writer(stream)
        keys = ('test', *SETTINGS)
        writer.writerow([*keys, 'trials', *(f'{name} {kind}' for name in METRICS for kind in ('mean', 'sd'))])
        for case in dict.fromkeys(tuple(row[key] for key in keys) for row in rows):
            selected = [row for row in rows if tuple(row[key] for key in keys) == case]
            cells = []
            for name in METRICS:
                values = np.array([row[name] for row in selected if name in row], dtype=float)
                values = values[np.isfinite(values)]
                cells += [f'{values.mean():.6g}' if len(values) else '',
                          f'{values.std(ddof=1):.6g}' if len(values) > 1 else '']
            writer.writerow([*case, len(selected), *cells])


def draw(plt, name, rows, output):
    panels, lines = FIGURES[name]
    lines = [line for line in lines if any(row['test'] == line[0] for row in rows)]
    if not lines:
        return
    fig, axes = panel_figure(plt, len(panels), 1, row_gap=.2, sharex=True)
    for ax, (metric, ylabel) in zip(axes.flat, panels):
        for test, setting, label, colour, marker, linestyle in lines:
            points = []
            for value in SETTINGS[setting][1]:
                values = np.array([row[metric] for row in select(rows, test, setting, value)])
                values = values[np.isfinite(values)]
                if len(values):
                    mean = values.mean()
                    points.append((value, mean, mean - values.min(), values.max() - mean))
            if points:
                x, mean, *spread = np.array(points).T
                errorbar(ax, x, mean, np.maximum(0, spread), color=colour, marker=marker, label=label,
                         linestyle=linestyle, linewidth=.75, markerfacecolor='white')
        for value in {DEFAULTS[setting] for _, setting, *_ in lines}:
            ax.axvline(value, color='black', linestyle=':', linewidth=.75, zorder=0)
        ax.set(ylabel=ylabel, xlim=(.05, 1.05), xticks=(.1, .3, .5, .7, 1))
        ax.minorticks_off()
        if metric == JAIN:
            focus_fairness_axis(ax)
        elif metric == UNUSED:
            ax.margins(y=.1)
            ax.set_ylim(bottom=0)
            ax.locator_params(axis='y', nbins=4)
        else:
            ax.set_ylim(0, 105)
    axes[-1, 0].set_xlabel('Startup or reclaim value')
    top_legend(axes)
    save_figure(fig, output / name)
    plt.close(fig)


def plot(root=ROOT, output=PLOT_ROOT):
    """Plot every test that has been generated, so a run of one test keeps the others in the figures."""
    rows = []
    for test in TESTS:
        manifest = root / test / 'matrix.json'
        if not manifest.is_file():
            continue
        matrix = json.loads(manifest.read_text(encoding='utf-8'))
        found = [row for spec in matrix if (row := metrics(root / test, spec))]
        if len(found) < len(matrix):
            print(f'{test}: {len(matrix) - len(found)} of {len(matrix)} results are missing', flush=True)
        rows += found
    if not rows:
        print(f'No finished runs to plot in {root}', flush=True)
        return
    output.mkdir(parents=True, exist_ok=True)
    write_metrics(rows, output)
    with plot_style():
        import matplotlib.pyplot as plt
        for name in FIGURES:
            draw(plt, name, rows, output)
    print(f'Sweep plots and metrics: {output}', flush=True)


if __name__ == '__main__':
    plot()
