#!/usr/bin/env python3
"""Plot completion time and goodput from aggregate workload JSON."""

import argparse
import json
import math
from pathlib import Path

from runExperimentWorkload import (
    CASE_PREFIXES, DURATION, DEFAULT_PROFILE, DEFAULT_WORKLOAD_SEED, DIAGNOSTIC_ONLY_PROTOCOLS, PROFILES, PROTOCOLS,
    SUBFLOW_COUNTS, case_name, plots_root, results_root, scenario_folder,
)
from plotStyle import COLOURS, MARKERS, RTT_SIZE, errorbar, panel_figure, plot_style, save_figure, top_legend
from workloadTopology import DEFAULT_LAYOUT, LAYOUT_NAMES, get_layout


SHORT_MAX = 100_000
LONG_MIN = 1_000_000
LARGE_MIN = 10_000_000
GOODPUT_BANDS = ((LONG_MIN, 'Over 1 MB to 10 MB'), (LARGE_MIN, 'Over 10 MB'))
GOODPUT_PERCENTILES = ((50, 'Median', '-'), (10, 'P10', ':'))
OMEGA_COMPARISON = ('OmegaPlus', 'OrbUncoupled')
PLOT_PROTOCOLS = {**PROTOCOLS, **DIAGNOSTIC_ONLY_PROTOCOLS}
CASES = tuple((controller, k) for controller in PROTOCOLS
              for k in ((1,) if controller == 'OrbSingle' else SUBFLOW_COUNTS))
DIAGNOSTIC_CASES = CASES + tuple((controller, k) for controller in DIAGNOSTIC_ONLY_PROTOCOLS
                                 for k in SUBFLOW_COUNTS)


def read_cases(folder, seed, layout, *, diagnostic=False, profile=DEFAULT_PROFILE):
    results = {}
    schedule_hashes = set()
    scenario_values = {'offered_mbps': set(), 'duration_s': set()}
    for controller, k in DIAGNOSTIC_CASES if diagnostic else CASES:
        name = case_name(controller, k, seed, profile)
        path = (folder / name if diagnostic else folder) / f'{name}.json'
        if not path.is_file():
            continue
        with path.open(encoding='utf-8') as handle:
            data = json.load(handle)
        if data.get('schema_version') != 1:
            raise ValueError(f'Unsupported workload result schema in {path}')
        case = data['case']
        workload = case['workload']
        if (case['controller'], case['requested_subflows'], workload.get('seed', seed)) != (controller, k, seed):
            raise ValueError(f'Workload case does not match the file name in {path}')
        saved_layout = workload.get('layout', 'legacy')
        if saved_layout != layout:
            raise ValueError(f'Workload layout {saved_layout!r} in {path} does not match {layout!r}')
        if workload.get('profile', 'web-search') != profile:
            raise ValueError(f'Workload profile {workload.get("profile")!r} in {path} does not match {profile!r}')
        if schedule_hash := workload.get('schedule_sha256'):
            schedule_hashes.add(schedule_hash)
        for key, values in scenario_values.items():
            if workload.get(key) is not None:
                values.add(workload[key])
        results[controller, k] = (data, path.parent)
    if not results:
        raise ValueError(f'No workload results for seed {seed} in {folder}. Run runExperimentWorkload.py first.')
    if len(schedule_hashes) > 1:
        raise ValueError(f'The selected results use different arrival schedules in {folder}')
    if any(len(values) > 1 for values in scenario_values.values()):
        raise ValueError(f'Seed {seed} uses different offered loads or durations in {folder}')
    return results, {key: next(iter(values), None) for key, values in scenario_values.items()}


def read_results(folder, seed, layout, profile=DEFAULT_PROFILE):
    results, metadata = read_cases(folder, seed, layout, profile=profile)
    if len(results) < len(CASES):
        print(f'Seed {seed}: missing {len(CASES) - len(results)} of {len(CASES)} cases.')
    return {case: data['size_classes'] for case, (data, _) in results.items()}, metadata


def flow_means(results, metric, select_class, name, seed):
    values = {}
    for case, size_classes in results.items():
        groups = [size_class for size_class in size_classes if select_class(size_class)]
        # Combine disjoint size classes by flow count, not by class count.
        distributions = [group[metric] for group in groups if group[metric]['count']]
        count = sum(distribution['count'] for distribution in distributions)
        if count:
            values[case] = math.fsum(d['mean'] * d['count'] for d in distributions) / count
        offered = sum(group['offered'] for group in groups)
        unfinished = sum(group['unfinished'] for group in groups)
        if unfinished:
            controller, k = case
            print(f'Seed {seed}, {controller} K={k}: {unfinished}/{offered} {name} flows unfinished at cutoff')
    return values


def fct_percentile(results, boundary, size, percentile):
    values = {}
    for case, size_classes in results.items():
        for size_class in size_classes:
            if size_class[boundary] == size:
                quantiles = size_class['fct_seconds']['quantiles']
                if percentile < len(quantiles):
                    values[case] = quantiles[percentile]
                break
    return values


def goodput_percentiles(results, seed):
    values = {(lower, percentile): {} for lower, _ in GOODPUT_BANDS for percentile, _, _ in GOODPUT_PERCENTILES}
    bands = dict(GOODPUT_BANDS)
    for case, size_classes in results.items():
        for size_class in size_classes:
            lower = size_class['min_exclusive_bytes']
            if lower not in bands:
                continue
            if size_class['unfinished']:
                controller, k = case
                print(f'Seed {seed}, {controller} K={k}: {size_class["unfinished"]}/{size_class["offered"]} '
                      f'downloads ({bands[lower]}) unfinished at cutoff')
            quantiles = size_class['goodput_mbps']['quantiles']
            for percentile, _, _ in GOODPUT_PERCENTILES:
                if percentile < len(quantiles):
                    values[lower, percentile][case] = quantiles[percentile]
    return {f'goodput_{lower}_p{percentile}': series for (lower, percentile), series in values.items()}


def run_metrics(results, seed):
    return {
        'short_mean': flow_means(results, 'fct_seconds', lambda row: row['max_inclusive_bytes'] == SHORT_MAX,
                                 'short', seed),
        **goodput_percentiles(results, seed),
        'short_p95': fct_percentile(results, 'max_inclusive_bytes', SHORT_MAX, 95),
        'short_p99': fct_percentile(results, 'max_inclusive_bytes', SHORT_MAX, 99),
        'large_p95': fct_percentile(results, 'min_exclusive_bytes', LARGE_MIN, 95),
    }


def saved_seeds(folder, *, diagnostic=False, profile=DEFAULT_PROFILE):
    cases = DIAGNOSTIC_CASES if diagnostic else CASES
    prefixes = {case_name(controller, k, 0, profile).removesuffix('_Seed0') for controller, k in cases}
    seeds = set()
    pattern = f'{CASE_PREFIXES[profile]}_*_Seed*' + ('' if diagnostic else '.json')
    for path in folder.glob(pattern):
        prefix, _, seed = path.stem.rpartition('_Seed')
        if prefix in prefixes and seed.isascii() and seed.isdecimal() and (
                not diagnostic or (path / f'{path.name}.json').is_file()):
            seeds.add(int(seed))
    return sorted(seeds)


def average_metrics(by_seed):
    averages, ranges = {}, {}
    for metric in by_seed[0]:
        samples = [run[metric] for run in by_seed]
        common = set.intersection(*(set(sample) for sample in samples))
        averages[metric], ranges[metric] = {}, {}
        for case in common:
            values = [sample[case] for sample in samples]
            low, high = min(values), max(values)
            averages[metric][case] = min(high, max(low, math.fsum(values) / len(values)))
            ranges[metric][case] = (low, high)
        missing = set.union(*(set(sample) for sample in samples)) - common
        if missing:
            print(f'{metric}: omitted {len(missing)} cases with missing values in the selected seeds.')
    return averages, ranges


def plot_k_series(ax, values, scale=1, spread=None, *, linestyle='-', single_linestyle='--'):
    handles = {}
    for controller, (_, _, label) in PROTOCOLS.items():
        if controller == 'OrbSingle':
            if (controller, 1) in values:
                if spread is not None:
                    low, high = spread[controller, 1]
                    ax.axhspan(low * scale, high * scale, color=COLOURS[controller], alpha=.12, linewidth=0)
                handles[controller] = ax.axhline(values[controller, 1] * scale, color=COLOURS[controller],
                                                 linewidth=.75, linestyle=single_linestyle, label=label)
            continue
        points = [values.get((controller, k), math.nan) * scale for k in SUBFLOW_COUNTS]
        if any(math.isfinite(point) for point in points):
            limits = [spread.get((controller, k), (math.nan, math.nan)) if spread is not None else (point, point)
                      for k, point in zip(SUBFLOW_COUNTS, points)]
            if spread is not None:
                limits = [(low * scale, high * scale) for low, high in limits]
            errors = ([point - low for point, (low, _) in zip(points, limits)],
                      [high - point for point, (_, high) in zip(points, limits)])
            style = dict(color=COLOURS[controller], marker=MARKERS[controller], label=label, linestyle=linestyle)
            if spread is None:
                handles[controller], = ax.plot(SUBFLOW_COUNTS, points, linewidth=.3, **style)
            else:
                handles[controller] = errorbar(ax, SUBFLOW_COUNTS, points, errors, **style).lines[0]
    return handles


def draw_curves(ax, values, ylabel, scale=1, spread=None):
    ax.set(xlabel='Requested subflows (K)', ylabel=ylabel, xticks=SUBFLOW_COUNTS)
    ax.xaxis.minorticks_off()
    plot_k_series(ax, values, scale, spread)
    if values:
        ax.set_ylim(bottom=0)
    else:
        message = ('No data for all selected seeds' if spread is not None
                   else 'No completed flows in this size range')
        ax.text(0.5, 0.5, message, ha='center', transform=ax.transAxes)
        ax.set_yticks([])


def save(plt, fig, path):
    save_figure(fig, path, formats=('pdf',))
    plt.close(fig)
    print(f'Saved {path}')


def draw(plt, path, values, ylabel, scale=1, spread=None):
    fig, ax = plt.subplots(figsize=RTT_SIZE)
    draw_curves(ax, values, ylabel, scale, spread)
    top_legend(ax)
    save(plt, fig, path)


def draw_short_tail(plt, path, metrics, spreads):
    fig, axes = panel_figure(plt, 1, 2)
    for ax, percentile in zip(axes.flat, (95, 99)):
        metric = f'short_p{percentile}'
        draw_curves(ax, metrics[metric], f'P{percentile} FCT (ms)', 1000, spreads.get(metric))
    top_legend(axes)
    save(plt, fig, path)


def draw_goodput_bands(plt, path, metrics, spreads):
    from matplotlib.lines import Line2D

    fig, axes = panel_figure(plt, 1, 2)
    controllers = {}
    for ax, (lower, title) in zip(axes.flat, GOODPUT_BANDS):
        ax.set(title=title, xlabel='Requested subflows (K)', ylabel='Goodput (Mb/s)', xticks=SUBFLOW_COUNTS)
        ax.xaxis.minorticks_off()
        panel = {}
        for percentile, _, style in GOODPUT_PERCENTILES:
            key = f'goodput_{lower}_p{percentile}'
            panel.update(plot_k_series(ax, metrics[key], spread=spreads.get(key), linestyle=style,
                                       single_linestyle='--' if percentile == 50 else style))
        if panel:
            ax.set_ylim(bottom=0)
        else:
            ax.text(.5, .5, 'No completed downloads with saved percentiles',
                    ha='center', transform=ax.transAxes, fontsize='small')
            ax.set_yticks([])
        controllers.update(panel)

    if controllers:
        handles = [Line2D([], [], color=COLOURS[name], marker=MARKERS[name], linestyle='none', label=PROTOCOLS[name][2])
                   if name != 'OrbSingle' else
                   Line2D([], [], color=COLOURS[name], linestyle='--', linewidth=.75, label=PROTOCOLS[name][2])
                   for name in PROTOCOLS if name in controllers]
        handles += [Line2D([], [], color='0.2', linestyle=style, linewidth=.75, label=label)
                    for _, label, style in GOODPUT_PERCENTILES]
        top_legend(axes, handles)
    save(plt, fig, path)


def draw_workload(plt, output, metrics, spreads=None):
    output.mkdir(parents=True, exist_ok=True)
    spreads = spreads or {}
    with plot_style():
        draw(plt, output / 'short_flow_fct.pdf', metrics['short_mean'], 'Mean FCT (ms)', 1000, spreads.get('short_mean'))
        draw_goodput_bands(plt, output / 'long_flow_goodput.pdf', metrics, spreads)
        draw_short_tail(plt, output / 'short_flow_fct_tail.pdf', metrics, spreads)
        draw(plt, output / 'large_flow_fct_p95.pdf', metrics['large_p95'], 'P95 FCT (s)', spread=spreads.get('large_p95'))


def draw_workload_comparisons(plt, output, metrics, spreads=None):
    draw_workload(plt, output, metrics, spreads)

    def comparison_only(series):
        return {
            metric: {case: value for case, value in values.items() if case[0] in OMEGA_COMPARISON}
            for metric, values in series.items()
        }

    draw_workload(plt, output / 'omega_vs_uncoupled', comparison_only(metrics),
                  comparison_only(spreads or {}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--layout', choices=LAYOUT_NAMES, default=DEFAULT_LAYOUT,
                        help='Workload terminal layout (default: %(default)s)')
    parser.add_argument('--sim-time', type=float, default=DURATION)
    parser.add_argument('--offered-mbps', type=float,
                        help='Expected offered payload in Mbps (default: 520 for eastbound76, 670 for eastbound24, otherwise 640)')
    parser.add_argument('--profile', choices=PROFILES, default=DEFAULT_PROFILE,
                        help='Download sizes of the runs to plot (default: %(default)s)')
    parser.add_argument('--workload-seed', type=int,
                        help='Seed for the individual plots (default: seed 1 if available)')
    parser.add_argument('--average-seeds', type=int, nargs='+',
                        help='Seeds to average (default: all saved seeds for this scenario)')
    parser.add_argument('--results-dir', type=Path, help='Override the directory containing the aggregate JSON')
    parser.add_argument('--output-dir', type=Path, help='Override the PDF output directory')
    args = parser.parse_args()

    layout = get_layout(args.layout)
    offered_mbps = layout.default_offered_mbps if args.offered_mbps is None else args.offered_mbps
    scenario = scenario_folder(args.sim_time, offered_mbps)
    folder = args.results_dir or results_root(layout, args.profile) / scenario
    available = saved_seeds(folder, profile=args.profile)
    seeds = sorted(set(args.average_seeds)) if args.average_seeds is not None else available
    if args.average_seeds is not None and (len(seeds) < 2 or seeds[0] < 0):
        parser.error('--average-seeds requires at least two distinct nonnegative seed IDs')
    individual_seed = args.workload_seed
    if individual_seed is None:
        individual_seed = DEFAULT_WORKLOAD_SEED
        if available and individual_seed not in available:
            individual_seed = available[0]
    individual_results, individual_scenario = read_results(folder, individual_seed, layout.name, args.profile)
    individual_metrics = run_metrics(individual_results, individual_seed)

    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    plots = plots_root(layout, args.profile) / scenario
    output = args.output_dir or plots / f'seed{individual_seed}'
    draw_workload_comparisons(plt, output, individual_metrics)

    if len(seeds) < 2:
        print('Averaged plots require at least two saved workload seeds.')
        return
    scenarios = {'offered_mbps': set(), 'duration_s': set()}
    by_seed = []
    for seed in seeds:
        if seed == individual_seed:
            metrics, seed_scenario = individual_metrics, individual_scenario
        else:
            results, seed_scenario = read_results(folder, seed, layout.name, args.profile)
            metrics = run_metrics(results, seed)
        by_seed.append(metrics)
        for key, value in seed_scenario.items():
            if value is not None:
                scenarios[key].add(value)
    if any(len(values) > 1 for values in scenarios.values()):
        raise ValueError('Averaged plots require the same offered load and duration across seeds')

    averages, spreads = average_metrics(by_seed)
    mean_output = args.output_dir / 'averaged' if args.output_dir else plots / 'averaged'
    draw_workload_comparisons(plt, mean_output, averages, spreads)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        raise SystemExit(str(error))
