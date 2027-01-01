#!/usr/bin/env python3
"""Plot the MPOrb mechanism experiments and write their metrics.

Lines use a 0.5 s trailing mean of the recorder's 100 ms bins. Variant comparisons average the trials; the M1
timeline shows the first trial. Times to a threshold use the same trailing mean, so they do not look ahead.
Each M1 event panel compares MPOrb with the one ablation that event tests.
"""

import argparse
import csv
import json
import math
import sys
import warnings

import numpy as np

import mechanisms
from mechanisms import EXPERIMENTS, PLOT_ROOT, VARIANTS, directory, fair_share

sys.path.insert(0, str(mechanisms.SCRIPT_DIR.parent))
from plotStyle import RTT_SIZE, panel_figure, plot_style, save_figure, top_legend  # noqa: E402

SMOOTH_BINS = 5
FAIR_STYLE = dict(color='black', linestyle='--', linewidth=.75)
# Connection lines are black and grey so they never read as a variant colour.
CONNECTION_COLOURS = {'S1': 'black', 'S2': '#8C8C8C', 'S': 'black', 'M': '#8C8C8C'}
JOINER_COLOUR = '#C8C8C8'


def load_run(root, spec):
    path = root / 'results' / f'{spec["config"]}.csv'
    if not path.is_file():
        return None
    with path.open(newline='') as stream:
        reader = csv.reader(stream)
        header = next(reader, None)
        rows = [[float(value) for value in row] for row in reader]
    if not header or not rows:
        return None
    data = np.array(rows)
    column = {name: data[:, index] for index, name in enumerate(header)}
    megabits = 8 / (column['end_s'] - column['start_s']) / 1e6
    run = dict(spec=spec, time=column['end_s'], goodput={}, ranks={}, cwnd={}, rtt={}, links=[], drops=[])
    for index, name in enumerate(spec['names']):
        prefix = f'connection_{index}'
        run['goodput'][name] = column[f'{prefix}_bytes'] * megabits
        ranks = range(1, len(spec['paths'][index]) + 1)
        run['ranks'][name] = [column[f'{prefix}_rank_{rank}_rx_bytes'] * megabits for rank in ranks]
        run['cwnd'][name] = [column.get(f'{prefix}_rank_{rank}_cwnd_bytes') for rank in ranks]
        run['rtt'][name] = [column.get(f'{prefix}_rank_{rank}_rtt_s') for rank in ranks]
    for link in range(1, len(spec['capacities']) + 1):
        run['links'].append(column[f'link_{link}_tx_bytes'] * megabits)
        run['drops'].append(column.get(f'link_{link}_drop_packets', np.zeros(len(data))))
    return run


def smooth(values):
    """Trailing mean over SMOOTH_BINS bins, shorter at the start."""
    total = np.concatenate(([0.], np.cumsum(np.nan_to_num(np.asarray(values, dtype=float)))))
    end = np.arange(1, len(total))
    start = np.maximum(end - SMOOTH_BINS, 0)
    return (total[end] - total[start]) / (end - start)


def first_time(time, values, threshold, after):
    """Seconds after `after` until the smoothed series first reaches the threshold, or NaN."""
    reached = np.flatnonzero((time > after) & (smooth(values) >= threshold))
    return float(time[reached[0]] - after) if len(reached) else math.nan


def window_mean(time, values, start, end):
    selected = (time > start) & (time <= end)
    return float(np.mean(values[selected])) if selected.any() else math.nan


def jain(values):
    values = np.asarray(values, dtype=float)
    return float(values.sum() ** 2 / (len(values) * (values ** 2).sum())) if (values > 0).any() else math.nan


def m0_metrics(run):
    time, spec = run['time'], run['spec']
    used = sum(run['links']) / sum(spec['capacities'])
    start = spec['starts'][0]
    return {
        'Links 50% full (s)': first_time(time, used, .5, start),
        'Links 90% full (s)': first_time(time, used, .9, start),
        'Drops in first 10 s': float(sum(run['drops'])[(time > start) & (time <= start + 10)].sum()),
    }


def m1_metrics(run):
    time, goodput, spec = run['time'], run['goodput'], run['spec']
    starts = dict(zip(spec['names'], spec['starts']))
    stop = next(value for value in spec['stops'] if value is not None)
    capacity = sum(spec['capacities'])
    used = sum(run['links']) / capacity
    drops = sum(run['drops'])
    joiners = [name for name in spec['names'] if name.startswith('J')]
    joined = max(starts[name] for name in joiners)
    stayers = np.minimum(goodput['S1'], goodput['S2'])
    return {
        'S1 fill to 90% (s)': first_time(time, used, .9, starts['S1']),
        'S2 to 80% of share (s)': first_time(time, goodput['S2'], .8 * capacity / 2, starts['S2']),
        'S2 join drops': float(drops[(time > starts['S2']) & (time <= starts['S2'] + 2)].sum()),
        'Joiners to 80% of share (s)': first_time(time, np.min([goodput[name] for name in joiners], axis=0),
                                                  .8 * capacity / len(spec['names']), joined),
        'Joiner drops': float(drops[(time > joined) & (time <= joined + 2)].sum()),
        'Jain during joins': jain([window_mean(time, goodput[name], joined + 5, stop) for name in spec['names']]),
        'Refill to 90% after leave (s)': first_time(time, used, .9, stop),
        'Stayers to 80% of share (s)': first_time(time, stayers, .8 * capacity / 2, stop),
        'Jain after leave': jain([window_mean(time, goodput[name], stop + 5, stop + 15) for name in ('S1', 'S2')]),
    }


def m2_metrics(run):
    time, goodput, spec = run['time'], run['goodput'], run['spec']
    joined = spec['starts'][spec['names'].index('B')]
    end = spec['duration']
    return {
        'B at +5 s (Mb/s)': window_mean(time, goodput['B'], joined + 4, joined + 6),
        'B at +30 s (Mb/s)': window_mean(time, goodput['B'], joined + 29, joined + 31),
        'B to 90 Mb/s (s)': first_time(time, goodput['B'], 90, joined),
        'A on link 2 at +30 s (Mb/s)': window_mean(time, run['ranks']['A'][1], joined + 29, joined + 31),
        'Jain in last 20 s': jain([window_mean(time, goodput[name], end - 20, end) for name in ('A', 'B')]),
    }


def m3_metrics(run):
    time, goodput, spec = run['time'], run['goodput'], run['spec']
    joined = spec['starts'][spec['names'].index('M')]
    selected = (time > joined + .5) & (time <= joined + 3)
    end = spec['duration']
    single, multi = (window_mean(time, goodput[name], end - 30, end) for name in ('S', 'M'))
    return {
        'S lowest after join (Mb/s)': float(smooth(goodput['S'])[selected].min()) if selected.any() else math.nan,
        'S share in last 30 s': single / (single + multi) if single + multi > 0 else math.nan,
        'Jain in last 30 s': jain([single, multi]),
    }


METRICS = {'M0': m0_metrics, 'M1': m1_metrics, 'M2': m2_metrics, 'M2rtt': m2_metrics, 'M3': m3_metrics}


def write_metrics(experiment, runs, output):
    rows = [dict(variant=run['spec']['mechanism_variant'], trial=run['spec']['trial'], **METRICS[experiment](run))
            for run in runs]
    if not rows:
        return
    fields = list(rows[0])
    with (output / 'metrics.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows({key: f'{value:.6g}' if isinstance(value, float) else value for key, value in row.items()}
                         for row in rows)
    with (output / 'summary.csv').open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['variant', 'trials', *(f'{name} {kind}' for name in fields[2:] for kind in ('mean', 'sd'))])
        for variant in dict.fromkeys(row['variant'] for row in rows):
            selected = [row for row in rows if row['variant'] == variant]
            cells = []
            for name in fields[2:]:
                values = np.array([row[name] for row in selected], dtype=float)
                finite = values[np.isfinite(values)]
                cells += [f'{finite.mean():.6g}' if len(finite) else 'nan',
                          f'{finite.std(ddof=1):.6g}' if len(finite) > 1 else 'nan']
            writer.writerow([variant, len(selected), *cells])


def mean_series(runs, values):
    """Mean of a per-run series over the trials, truncated to the shortest run."""
    series = [values(run) for run in runs]
    length = min(map(len, series))
    with warnings.catch_warnings():
        # Bins before a connection starts have no cwnd in any trial.
        warnings.simplefilter('ignore', RuntimeWarning)
        return runs[0]['time'][:length], np.nanmean([s[:length] for s in series], axis=0)


def fair_line(ax, experiment, name, start, end, legend=True):
    time = np.linspace(start, end, 400)
    rates = np.array([fair_share(experiment, name, t) or np.nan for t in time], dtype=float)
    ax.plot(time, rates, label='Max-min share' if legend else '_nolegend_', **FAIR_STYLE)


def variant_lines(ax, experiment, by_variant, values, start, end, variants=None):
    for variant, runs in by_variant.items():
        if variants is not None and variant not in variants:
            continue
        time, mean = mean_series(runs, values)
        selected = (time >= start) & (time <= end)
        _, label, colour, _ = VARIANTS[variant]
        ax.plot(time[selected], smooth(mean)[selected], color=colour, label=label)
    ax.set_xlim(start, end)


def plot_m0(plt, experiment, by_variant, output):
    spec = next(iter(by_variant.values()))[0]['spec']
    start, end = 0, spec['duration'] - 2
    fig, ax = plt.subplots(figsize=RTT_SIZE)
    variant_lines(ax, experiment, by_variant, lambda run: run['goodput']['S'], start, end)
    fair_line(ax, experiment, 'S', start, end)
    ax.set(ylim=(0, None), xlabel='Time (s)', ylabel='Goodput (Mb/s)')
    top_legend(ax)
    save_figure(fig, output / 'goodput')
    plt.close(fig)


def plot_m1(plt, experiment, by_variant, output):
    reference = next(iter(by_variant.get('OmegaPlus', next(iter(by_variant.values())))))
    fig, ax = plt.subplots(figsize=(2 * RTT_SIZE[0], RTT_SIZE[1]))
    time = reference['time']
    for name, values in reference['goodput'].items():
        joiner = name.startswith('J')
        ax.plot(time, smooth(values), color=JOINER_COLOUR if joiner else CONNECTION_COLOURS[name],
                linewidth=.6 if joiner else 1, label='J1–J4' if name == 'J1' else (None if joiner else name))
    fair_line(ax, experiment, 'S1', time[0], time[-1])
    ax.set(xlim=(0, reference['spec']['duration']), ylim=(0, None), xlabel='Time (s)', ylabel='Goodput (Mb/s)')
    top_legend(ax)
    save_figure(fig, output / f'timeline_{reference["spec"]["mechanism_variant"]}')
    plt.close(fig)

    spec = reference['spec']
    starts = dict(zip(spec['names'], spec['starts']))
    stop = next(value for value in spec['stops'] if value is not None)
    # Each event shows MPOrb against the ablation of the mechanism that acts there.
    panels = [
        ('S1 starts', 'S1', lambda run: run['goodput']['S1'], round(starts['S1']) - 1, 'NoStartup'),
        ('J1–J4 leave', 'S1', lambda run: (run['goodput']['S1'] + run['goodput']['S2']) / 2, stop - 1, 'NoReclaim'),
    ]
    fig, axes = panel_figure(plt, 1, len(panels))
    for ax, (title, fair_name, values, start, ablation) in zip(axes.flat, panels):
        variant_lines(ax, experiment, by_variant, values, start, start + 12, ('OmegaPlus', ablation))
        # Label the reference once, on the last panel, so it comes after the variants in the legend.
        fair_line(ax, experiment, fair_name, start, start + 12, legend=ax is axes.flat[-1])
        ax.set(title=title, ylim=(0, None), xlabel='Time (s)')
    axes[0, 0].set_ylabel('Goodput (Mb/s)')
    top_legend(axes)
    save_figure(fig, output / 'events')
    plt.close(fig)

    fig, axes = panel_figure(plt, 1, 2)
    for ax, (title, start, ablation) in zip(axes.flat, (('S1 starts', round(starts['S1']) - 1, 'NoStartup'),
                                                         ('J1–J4 leave', stop - 1, 'NoReclaim'))):
        variant_lines(ax, experiment, by_variant, lambda run: run['cwnd']['S1'][0] / 1e3, start, start + 12,
                      ('OmegaPlus', ablation))
        ax.set(title=title, ylim=(0, None), xlabel='Time (s)')
    axes[0, 0].set_ylabel('S1 rank 1 cwnd (kB)')
    top_legend(axes)
    save_figure(fig, output / 'cwnd')
    plt.close(fig)


def plot_m2(plt, experiment, by_variant, output):
    spec = next(iter(by_variant.values()))[0]['spec']
    joined = round(spec['starts'][spec['names'].index('B')])
    start, end = joined - 5, spec['duration']
    for name, values, ylabel in (('b_goodput', lambda run: run['goodput']['B'], 'B goodput (Mb/s)'),
                                 ('a_link2', lambda run: run['ranks']['A'][1], 'A on link 2 (Mb/s)')):
        fig, ax = plt.subplots(figsize=RTT_SIZE)
        variant_lines(ax, experiment, by_variant, values, start, end)
        if name == 'b_goodput':
            fair_line(ax, experiment, 'B', start, end)
            ax.axhline(50, color='black', linestyle=':', linewidth=.75, label='Per-subflow share')
        ax.set(ylim=(0, None), xlabel='Time (s)', ylabel=ylabel)
        top_legend(ax)
        save_figure(fig, output / name)
        plt.close(fig)


def plot_m3(plt, experiment, by_variant, output):
    fig, axes = panel_figure(plt, 1, len(by_variant))
    for ax, (variant, runs) in zip(axes.flat, by_variant.items()):
        spec = runs[0]['spec']
        for index, name in enumerate(spec['names']):
            time, mean = mean_series(runs, lambda run: run['goodput'][name])
            label = f'{name} (K = {len(spec["paths"][index])})'
            ax.plot(time, smooth(mean), color=CONNECTION_COLOURS[name], label=label)
        fair_line(ax, experiment, 'M', 0, spec['duration'])
        ax.set(title=VARIANTS[variant][1], xlim=(0, spec['duration']), ylim=(0, None), xlabel='Time (s)')
    axes[0, 0].set_ylabel('Goodput (Mb/s)')
    top_legend(axes)
    save_figure(fig, output / 'goodput')
    plt.close(fig)


PLOTS = {'M0': plot_m0, 'M1': plot_m1, 'M2': plot_m2, 'M2rtt': plot_m2, 'M3': plot_m3}


def plot(experiment, matrix, *, root=None, output=None):
    root = root or directory(experiment)
    output = output or PLOT_ROOT / experiment
    runs = [run for spec in matrix if (run := load_run(root, spec))]
    missing = len(matrix) - len(runs)
    if missing:
        print(f'{experiment}: {missing} of {len(matrix)} results are missing', flush=True)
    if not runs:
        return
    output.mkdir(parents=True, exist_ok=True)
    write_metrics(experiment, runs, output)
    by_variant = {}
    for variant in EXPERIMENTS[experiment]['variants']:
        selected = [run for run in runs if run['spec']['mechanism_variant'] == variant]
        if selected:
            by_variant[variant] = selected
    with plot_style():
        import matplotlib.pyplot as plt
        PLOTS[experiment](plt, experiment, by_variant, output)
    print(f'{experiment} plots and metrics: {output}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--experiments', nargs='+', choices=tuple(EXPERIMENTS), default=tuple(EXPERIMENTS))
    args = parser.parse_args()
    for experiment in args.experiments:
        manifest = directory(experiment) / 'matrix.json'
        if not manifest.is_file():
            print(f'{experiment}: no generated runs at {manifest.parent}', flush=True)
            continue
        plot(experiment, json.loads(manifest.read_text(encoding='utf-8')))


if __name__ == '__main__':
    main()
