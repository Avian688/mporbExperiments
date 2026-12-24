#!/usr/bin/env python3
"""Model how Americas–Europe pairs share LEO links on shortest and edge-disjoint paths.

The run records the satellites and gateways on each pair's shortest path and edge-disjoint paths every second.
Every link has the same capacity, as in the simulations, and every pair carries an equal, saturating demand. The
model compares each pair's max-min fair rate when it uses only its shortest path with the rate when it can split its
traffic across up to K edge-disjoint paths.
"""

import argparse
from collections import defaultdict
import csv
import gzip
from pathlib import Path
import sys

import numpy as np
from scipy.optimize import linprog

from runExperimentPathAvailability import (ISL_COUNTS, SIM_DIR, run_name, shared_ground_stations, simulate,
                                           write_csv)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plotStyle import RTT_SIZE, plot_style, save_figure, top_legend

DURATION = 600
REGIONS = {'North America': 'Americas', 'Latin America': 'Americas', 'Europe': 'Europe'}
GROUP = ('Americas', 'Europe')
PATH_COUNTS = (2, 3, 4, 5)
# Each pair's terminals reach the constellation over one link with the same capacity as every other link.
ACCESS_CAPACITY = 1
TOLERANCE = 1e-7


def americas_europe(source, destination):
    """Keep pairs with one site in the Americas and the other in Europe."""
    return {REGIONS.get(source['region']), REGIONS.get(destination['region'])} == set(GROUP)


def results_root(duration, isls=4):
    return SIM_DIR / 'experiments/experimentPathAvailability/results' / run_name(f'load-{duration}s', isls)


def plots_root(duration, isls=4):
    return SIM_DIR / 'plots/experimentPathAvailability' / run_name(f'load-{duration}s', isls)


def load_paths(root):
    """Directed links of each pair's shortest path and ranked edge-disjoint paths, every second, from the Americas
    end to the Europe end."""
    with (root / 'pairs.csv').open(encoding='utf-8', newline='') as source:
        pairs = list(csv.DictReader(source))
    with (root / 'sites.csv').open(encoding='utf-8', newline='') as source:
        regions = {row['site_id']: REGIONS.get(row['region']) for row in csv.DictReader(source)}
    flip = [regions[pair['source']] == 'Europe' for pair in pairs]
    seconds = defaultdict(lambda: defaultdict(dict))
    with gzip.open(root / 'paths.csv.gz', 'rt', encoding='utf-8', newline='') as source:
        for row in csv.DictReader(source):
            pair = int(row['pair_id'])
            nodes = row['nodes'].split()
            if flip[pair]:
                nodes.reverse()
            seconds[round(float(row['time_s']))][pair][int(row['rank'])] = tuple(zip(nodes, nodes[1:]))
    return pairs, dict(sorted(seconds.items()))


def water_fill(flows, cap_groups=()):
    """Max-min fair rates of unsplittable flows, each a set of unit-capacity links.

    cap_groups lists (flow indices, capacity) for an extra shared limit, such as a pair's access link.
    """
    users = defaultdict(list)
    capacity = {}
    for index, links in enumerate(flows):
        for link in links:
            users[link].append(index)
            capacity[link] = 1.0
    for group, (indices, limit) in enumerate(cap_groups):
        users['access', group] = list(indices)
        capacity['access', group] = limit
    rates = np.zeros(len(flows))
    active = np.ones(len(flows), bool)
    while active.any():
        shares = {link: capacity[link] / count for link, members in users.items()
                  if (count := sum(active[member] for member in members))}
        if not shares:
            break
        step = min(shares.values())
        rates[active] += step
        for link, members in users.items():
            capacity[link] -= step * sum(active[member] for member in members)
        for link, members in users.items():
            if link in shares and capacity[link] <= TOLERANCE:
                active[members] = False
    return rates


def balanced_rates(pair_paths, cap=ACCESS_CAPACITY):
    """Max-min fair pair rates when each pair can split its traffic freely across its paths."""
    columns = [(pair, links) for pair, paths in enumerate(pair_paths) for links in paths]
    link_rows = defaultdict(list)
    for column, (_, links) in enumerate(columns):
        for link in links:
            link_rows[link].append(column)
    size = len(columns)
    link_matrix = np.zeros((len(link_rows), size))
    for row, members in enumerate(link_rows.values()):
        link_matrix[row, members] = 1
    pair_matrix = np.zeros((len(pair_paths), size))
    for column, (pair, _) in enumerate(columns):
        pair_matrix[pair, column] = 1
    upper = [(0, None)] * size

    def solve(objective, floors, extra=None):
        # Rows: links <= 1, each pair's total >= its floor and <= the access capacity.
        rows = [link_matrix, -pair_matrix, pair_matrix]
        bounds = [np.ones(len(link_rows)), -floors, np.full(len(pair_paths), cap)]
        if extra is not None:
            rows[1] = np.hstack([-pair_matrix, extra])
            rows = [np.hstack([link_matrix, np.zeros((len(link_rows), 1))]), rows[1],
                    np.hstack([pair_matrix, np.zeros((len(pair_paths), 1))])]
        return linprog(objective, A_ub=np.vstack(rows), b_ub=np.concatenate(bounds),
                       bounds=upper + ([(0, None)] if extra is not None else []), method='highs')

    rates = np.zeros(len(pair_paths))
    active = np.ones(len(pair_paths), bool)
    while active.any():
        # Raise every active pair together as far as the links allow.
        result = solve(np.r_[np.zeros(size), -1], np.where(active, 0, rates), active[:, None].astype(float))
        level = result.x[-1]
        rates[active] = level
        frozen = False
        for pair in np.flatnonzero(active):
            objective = -pair_matrix[pair]
            best = solve(objective, rates)
            if -best.fun <= level + 1e-6:
                active[pair] = False
                frozen = True
        if not frozen:
            raise RuntimeError('Max-min fair allocation made no progress')
    return rates


def jain(rates):
    return rates.sum() ** 2 / (len(rates) * (rates ** 2).sum()) if len(rates) else np.nan


def model(root, output):
    pairs, seconds = load_paths(root)
    output.mkdir(parents=True, exist_ok=True)
    per_second, per_pair = [], []
    for time, paths in seconds.items():
        active = sorted(paths)
        shortest = [paths[pair][0] for pair in active]
        uses = defaultdict(int)
        for links in shortest:
            for link in set(links):
                uses[link] += 1
        cap_groups = [([index], ACCESS_CAPACITY) for index in range(len(active))]
        results = {'shortest': water_fill(shortest, cap_groups)}
        for count in PATH_COUNTS:
            subflows = [(index, paths[pair][rank]) for index, pair in enumerate(active)
                        for rank in range(1, count + 1) if rank in paths[pair]]
            subflow_rates = water_fill([links for _, links in subflows],
                                       [([column for column, (owner, _) in enumerate(subflows) if owner == index],
                                         ACCESS_CAPACITY) for index in range(len(active))])
            results[f'uncoupled_k{count}'] = np.bincount([owner for owner, _ in subflows], subflow_rates,
                                                         len(active))
            results[f'balanced_k{count}'] = balanced_rates(
                [[paths[pair][rank] for rank in range(1, count + 1) if rank in paths[pair]] for pair in active])
        per_second.append(dict(time_s=time, pairs=len(active), max_pairs_per_link=max(uses.values()),
                               pairs_sharing_a_link=sum(any(uses[link] > 1 for link in links) for links in shortest),
                               **{f'jain_{name}': jain(values) for name, values in results.items()},
                               **{f'min_{name}': values.min() for name, values in results.items()},
                               **{f'total_{name}': values.sum() for name, values in results.items()}))
        per_pair.extend(dict(time_s=time, pair_id=pairs[pair]['pair_id'],
                             pair=f"{pairs[pair]['source_site']}–{pairs[pair]['destination_site']}",
                             **{name: values[index] for name, values in results.items()})
                        for index, pair in enumerate(active))
    write_csv(output / 'load_model_seconds.csv', per_second)
    write_csv(output / 'load_model_pairs.csv', per_pair)
    plot(per_pair, output)
    print(f'Model results at {output}')
    return per_second, per_pair


CURVES = (('shortest', 'Shortest', '#474747', '-'),
          ('uncoupled_k5', 'Uncoupled $K{=}5$', '#0C5DA5', '--'),
          ('balanced_k2', 'Balanced $K{=}2$', '#FF9500', '-'),
          ('balanced_k5', 'Balanced $K{=}5$', '#00B945', '-'))


def plot(per_pair, output):
    """CDF over pair-seconds of each pair's max-min fair rate, as a fraction of its access capacity."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    with plot_style():
        fig, ax = plt.subplots(figsize=RTT_SIZE)
        for key, label, colour, style in CURVES:
            values = np.sort([row[key] / ACCESS_CAPACITY for row in per_pair])
            ax.step([0, *values, 1.1], np.r_[0, np.arange(1, values.size + 1) / values.size, 1], where='post',
                    color=colour, linestyle=style, linewidth=.9, label=label)
        # Leave room past 1 so the jump of pairs at their full access rate shows.
        ax.set(xlabel='Max-min fair rate (fraction of access link)', ylabel='CDF', xlim=(0, 1.03), ylim=(0, 1),
               xticks=np.linspace(0, 1, 6), yticks=(0, .5, 1))
        for axis in (ax.xaxis, ax.yaxis):
            axis.set_major_formatter(plt.FuncFormatter(lambda value, _: f'{value:g}'))
        top_legend(ax, columns=len(CURVES))
        save_figure(fig, output / 'load_model_rate_cdf', formats=('pdf',))
        plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--duration', type=int, default=DURATION, help=f'Simulated seconds, default {DURATION}')
    parser.add_argument('--isls', type=int, choices=ISL_COUNTS, default=4,
                        help='Inter-satellite links per satellite, default 4')
    parser.add_argument('--step', choices=('all', 'simulate', 'model'), default='all')
    parser.add_argument('--rerun', action='store_true', help='Replace an existing completed run')
    args = parser.parse_args()
    root = results_root(args.duration, args.isls)
    if args.step in ('all', 'simulate'):
        if args.rerun or not (root / 'paths.csv.gz').is_file():
            root.mkdir(parents=True, exist_ok=True)
            # The packet simulation of these pairs uses the shared stations too.
            simulate(root, args.duration, shared_ground_stations(), americas_europe, record_paths=True,
                     isls=args.isls)
        else:
            print(f'Reusing the completed run at {root}')
    if args.step in ('all', 'model'):
        model(root, plots_root(args.duration, args.isls))


if __name__ == '__main__':
    main()
