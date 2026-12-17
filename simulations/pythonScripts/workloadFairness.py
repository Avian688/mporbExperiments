"""Supplementary competing-download fairness from saved one-second bins."""
from collections import defaultdict
from itertools import product

import numpy as np

from evaluation import PROTOCOLS
from plotEvaluation import R_FAIR_LABEL, save_pdf, top_legend, write_csv


def available_core_mbits(spec, start, end):
    capacity = sum(spec['capacities'])
    available = 0.
    for event in spec['events']:
        available += capacity * max(0., min(end, event['down']) - start)
        start = max(start, event['up'])
        if 'capacities' in event:
            capacity = sum(event['capacities'])
    return available + capacity * max(0., end - start)


METRICS = ('r_fair', 'one_minus_r_fair', 'cv', 'relative_p10_pct', 'concurrency', 'core_utilization_pct')
COUNTS = ('eligible_seconds', 'all_zero_seconds', 'zero_p10_seconds')
CV_LABEL = 'Goodput coefficient of variation (lower is better)'


def trial_rows(spec, starts, ends, fields, links):
    """One row per trial and window, plus rows for each exact observed n."""
    counts = fields['competing_downloads']
    total = fields['connection_bytes']
    competing = (counts >= 2) & np.isclose(ends - starts, 1)
    valid = competing & (total > 0)
    n = counts[valid]
    mean = total[valid] / n
    variance = np.maximum(fields['connection_bytes_squared'][valid] / n - mean**2, 0)
    sd = np.sqrt(variance)
    r_fair = sd / total[valid]
    cv = sd / mean
    relative = 100 * fields['connection_p10_bytes'][valid] / mean
    capacity = np.array([available_core_mbits(spec, a, b) for a, b in zip(starts[valid], ends[valid])])
    mbits = links[valid].sum(axis=1) * 8e-6
    identity = {key: spec[key] for key in ('config', 'controller', 'trial')}
    # Dynamic changes follow short outages at integer-second boundaries.
    # Tag bins by the last active capacity before their end, including drain.
    values = np.full(len(starts), spec['value'])
    if spec['variant'] == 'dynamic':
        for event in spec['events']:
            if 'capacities' in event:
                values[ends > event['up']] = event['capacities'][0]
    left, right = spec['arrival_window_s']
    windows = {'drain_inclusive': np.ones(len(starts), dtype=bool),
               'arrival_window': (starts >= max(2, left)) & (ends <= min(300, right))}
    for value, window in product(np.unique(values), windows):
        mask = windows[window] & (values == value)
        identity['value'] = int(value)
        selected = mask[valid]
        zero = counts[mask & competing & (total == 0)]
        available = capacity[selected].sum()
        row = dict(identity, window=window, eligible_seconds=int(selected.sum()), all_zero_seconds=len(zero),
                   zero_p10_seconds=int(np.count_nonzero(relative[selected] == 0)))
        for metric, series in zip(METRICS[:-1], (r_fair, 1 - r_fair, cv, relative, n), strict=True):
            row[metric] = series[selected].mean() if row['eligible_seconds'] else np.nan
        row['core_utilization_pct'] = 100 * mbits[selected].sum() / available if available else np.nan
        yield row

        # Retain all-zero-only counts for the audit, without assigning them a score.
        levels, inverse = np.unique(np.concatenate((n[selected], zero)), return_inverse=True)
        indices = inverse[:row['eligible_seconds']]
        samples = np.bincount(indices, minlength=len(levels))
        zeros = np.bincount(inverse[row['eligible_seconds']:], minlength=len(levels))
        sums = np.bincount(indices, weights=r_fair[selected], minlength=len(levels))
        for count, size, excluded, score in zip(levels, samples, zeros, sums):
            raw = score / size if size else np.nan
            yield dict(identity, window=window, competing_downloads=int(count), eligible_seconds=int(size),
                       all_zero_seconds=int(excluded), r_fair=raw, one_minus_r_fair=1 - raw)


def trial_statistics(rows, by_concurrency=False):
    """Weight each contributing trial once, regardless of its eligible duration."""
    keys = ('window', 'value', 'controller') + (('competing_downloads',) if by_concurrency else ())
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[k] for k in keys)].append(row)
    points = []
    for key, group in groups.items():
        point = dict(zip(keys, key))
        contributing = [r for r in group if r['eligible_seconds']]
        point['contributing_trials'] = len(contributing)
        for field in COUNTS:
            if field in group[0]:
                point[field] = sum(r[field] for r in group)
        if by_concurrency:
            point['sparse'] = len(contributing) < 2 or point['eligible_seconds'] < 5
        for metric in METRICS[:2] if by_concurrency else METRICS:
            sample = np.array([r[metric] for r in contributing])
            point[metric] = sample.mean() if sample.size else np.nan
            point[metric + '_trial_sd'] = sample.std(ddof=1) if sample.size > 1 else np.nan
        points.append(point)
    return points


class FairnessStudy:
    def __init__(self):
        self.trials = []
        self.strata = []
        self.missing = []

    def add(self, spec, starts, ends, fields, links):
        required = {'competing_downloads', 'connection_bytes', 'connection_bytes_squared', 'connection_p10_bytes'}
        if not required.issubset(fields):
            self.missing.append(spec['config'])
            return
        for row in trial_rows(spec, starts, ends, fields, links):
            target = self.strata if 'competing_downloads' in row else self.trials
            target.append(row)

    def export(self, plt, output, spec, xlabel, *, required):
        if spec['variant'] == 'dynamic':
            xlabel = 'Link 1 capacity (Mbps)'
        if self.missing:
            message = 'Missing competing-download counters in ' + ', '.join(self.missing)
            if required:
                raise ValueError(message)
            print('Skipping supplementary fairness. ' + message)
            return
        for window in ('drain_inclusive', 'arrival_window'):
            folder = output if window == 'drain_inclusive' else output / window
            folder.mkdir(parents=True, exist_ok=True)
            runs = [r for r in self.trials if r['window'] == window]
            strata = [r for r in self.strata if r['window'] == window]
            points = trial_statistics(runs)
            exact = trial_statistics(strata, by_concurrency=True)
            write_csv(folder / 'connection_fairness_trials.csv', runs)
            write_csv(folder / 'connection_fairness_summary.csv', points)
            write_csv(folder / 'connection_r_fair_by_concurrency_trials.csv', strata)
            write_csv(folder / 'connection_r_fair_by_concurrency.csv', exact)
            values = sorted({r['value'] for r in runs})
            controllers = list(dict.fromkeys(r['controller'] for r in runs))
            for metric, filename, label in (
                    ('cv', 'connection_cv', CV_LABEL),
                    ('relative_p10_pct', 'connection_relative_p10', 'P10 goodput as % of mean (higher is better)'),
                    ('concurrency', 'connection_concurrency', 'Mean simultaneously competing downloads')):
                sweep(plt, folder / filename, points, controllers, values, metric, xlabel, label)
            panels(plt, folder, spec, controllers, values, exact, runs, points, concurrency=True)
            panels(plt, folder, spec, controllers, values, exact, runs, points, concurrency=False)


def sweep(plt, path, points, controllers, values, metric, xlabel, ylabel):
    fig, ax = plt.subplots(figsize=(7, 4), layout='constrained')
    for controller in controllers:
        name, colour = PROTOCOLS[controller][2:]
        lookup = {p['value']: p for p in points if p['controller'] == controller}
        means = [lookup.get(v, {}).get(metric, np.nan) for v in values]
        ax.plot(values, means, 'o-', color=colour, label=name, markersize=4)
        errors = [(v, p[metric], p[metric + '_trial_sd']) for v, p in lookup.items()
                  if np.isfinite(p[metric + '_trial_sd'])]
        if errors:
            x, y, sd = zip(*errors)
            ax.errorbar(x, y, yerr=sd, fmt='none', ecolor=colour, capsize=2)
    ax.set(xlabel=xlabel, ylabel=ylabel, xticks=values)
    ax.grid(alpha=.2)
    top_legend(ax)
    save_pdf(plt, fig, path)


def plot_exact(ax, rows, colour):
    # Never interpolate over a gap or imply trial spread for a singleton.
    for sparse in (False, True):
        subset = [r for r in rows if r['contributing_trials'] and r['sparse'] == sparse]
        if not subset:
            continue
        x = [r['competing_downloads'] for r in subset]
        y = [r['one_minus_r_fair'] for r in subset]
        sd = np.asarray([r['one_minus_r_fair_trial_sd'] for r in subset])
        ok = np.isfinite(sd)
        if ok.any():
            ax.errorbar(np.asarray(x)[ok], np.asarray(y)[ok], yerr=sd[ok], fmt='none',
                        ecolor=colour, alpha=.45, elinewidth=.65)
        ax.scatter(x, y, s=11, edgecolors=colour, facecolors='none' if sparse else colour,
                   linewidths=.65, alpha=.8)


def panels(plt, folder, spec, controllers, values, exact, runs, points, *, concurrency):
    from matplotlib.backends.backend_pdf import PdfPages
    from matplotlib.lines import Line2D
    from matplotlib.ticker import MaxNLocator

    by_k = spec['experiment'] == '2'
    pages = [values]
    if concurrency and by_k and 1 in values and len(values) > 1:
        pages = [[1], [v for v in values if v != 1]]
    filename = 'connection_r_fair_by_concurrency' if concurrency else 'connection_cv_vs_utilization'
    handles = [Line2D([], [], marker='o', linestyle='none', color=PROTOCOLS[c][3],
                      label=PROTOCOLS[c][2]) for c in controllers]
    data = defaultdict(list)
    for row in exact if concurrency else runs:
        data[row['value'], row['controller']].append(row)
    means = {(p['value'], p['controller']): p for p in points}
    with PdfPages(folder / (filename + '.pdf')) as pdf:
        for page in pages:
            cols = min(2, len(page))
            height = (len(page) + cols - 1) // cols
            fig, axes = plt.subplots(height, cols, figsize=(10, 3 * height + 1.6), squeeze=False,
                                     sharey=True, layout='constrained')
            for ax, value in zip(axes.flat, page):
                for controller in controllers:
                    rows = data[value, controller]
                    colour = PROTOCOLS[controller][3]
                    if concurrency:
                        plot_exact(ax, rows, colour)
                    elif any(r['eligible_seconds'] for r in rows):
                        ax.scatter([r['core_utilization_pct'] for r in rows], [r['cv'] for r in rows],
                                   s=15, color=colour, alpha=.45)
                        point = means[value, controller]
                        ax.scatter(point['core_utilization_pct'], point['cv'], marker='D', s=48,
                                   color=colour, edgecolors='black', linewidths=.5)
                if concurrency:
                    ax.xaxis.set_major_locator(MaxNLocator(integer=True))
                title = f'K = {value}' if by_k else f'Link 1 = {value} Mb/s'
                ax.set_title(title)
                ax.grid(alpha=.2)
                if not ax.has_data():
                    ax.text(.5, .5, 'No eligible seconds', transform=ax.transAxes, ha='center')
            for ax in list(axes.flat)[len(page):]:
                ax.remove()
            fig.supxlabel('Simultaneously competing downloads' if concurrency else 'Forward core utilisation (%)')
            fig.supylabel('Mean per-second ' + R_FAIR_LABEL if concurrency else CV_LABEL)
            note = ('Open markers indicate fewer than 5 seconds or fewer than 2 trials. Bars show trial SD.'
                    if concurrency else 'Circles show individual trials. Diamonds show equally weighted protocol means.')
            fig.suptitle(note, fontsize=10)
            fig.legend(handles=handles, loc='lower center', bbox_to_anchor=(.5, 1.01), ncol=4, fontsize=9)
            pdf.savefig(fig, bbox_inches='tight')
            plt.close(fig)
