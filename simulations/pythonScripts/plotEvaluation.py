"""Connection-level plots and CSV summaries for the MPOrb evaluation."""

import csv
from collections import defaultdict
from statistics import mean

import numpy as np

from evaluation import PROTOCOLS, SWEEP_LABELS
from experiments import SIM_DIR
from plotStyle import MARKERS, RTT_SIZE, TRACE_SIZE, plot_style, save_figure


def jain(rates):
    squares = np.sum(rates ** 2, axis=-1)
    return np.divide(np.sum(rates, axis=-1) ** 2, rates.shape[-1] * squares,
                     out=np.full(np.shape(squares), np.nan), where=squares > 0)


def fairness_terms(rates):
    maximum = rates.max(axis=1)
    total = rates.sum(axis=1)
    ratio = np.divide(rates.min(axis=1), maximum, out=np.full(maximum.shape, np.nan), where=maximum > 0)
    r_fair = np.divide(rates.std(axis=1), total, out=np.full(total.shape, np.nan), where=total > 0)
    return ratio, r_fair


def integral(start, end, rates, left, right):
    width = np.maximum(0, np.minimum(end, right) - np.maximum(start, left))
    return np.sum(rates * width[:, None], axis=0) / (right - left)


def read_run(root, spec):
    path = root / 'results' / f'{spec["config"]}.csv'
    if not path.is_file():
        raise FileNotFoundError(f'Missing {path}; run that case before plotting')
    counters = np.loadtxt(path, delimiter=',', skiprows=1, ndmin=2)
    columns = 2 + spec['foreground'] + (len(spec['paths'][0]) if spec['subflow_metrics'] else 0)
    if not len(counters) or counters.shape[1] != columns or not np.all(np.isfinite(counters)):
        raise ValueError(f'Invalid endpoint counter fields in {path}')
    start, end = counters[:, 0], counters[:, 1]
    if (start[0] != 0 or not np.isclose(end[-1], spec['duration']) or np.any(end <= start)
            or not np.allclose(end[:-1], start[1:])):
        raise ValueError(f'Incomplete or invalid endpoint bins in {path}')
    rates = counters[:, 2:] * 8e-6 / (end - start)[:, None]
    apps = rates[:, :spec['foreground']]
    ranks = rates[:, spec['foreground']:]
    return start, end, apps, ranks


def one_second_rates(start, end, apps):
    # Recorder bins start at 0 and divide a whole second. Keep complete seconds.
    per_second = np.zeros((int(end[-1]), apps.shape[1]))
    seconds = np.floor(start).astype(int)
    valid = seconds < len(per_second)
    np.add.at(per_second, seconds[valid], apps[valid] * (end[valid] - start[valid])[:, None])
    return per_second


def summarize(spec, trace):
    start, end, apps, ranks = trace
    number = spec['experiment']
    left, right = 10, spec['duration'] - 1
    if number == '6':
        left, right = spec['join'] + 10, spec['leave']
    if right <= left:
        raise ValueError('Plotting requires a measurement interval after the warm-up')
    rates = integral(start, end, apps, left, right)
    seconds = one_second_rates(start, end, apps)[int(np.ceil(left)):int(right)]
    fairness = jain(seconds)
    ratio, r_fair = fairness_terms(seconds)
    row = dict(experiment=number, controller=spec['controller'], value=spec['value'], trial=spec['trial'],
               aggregate_mbps=float(rates.sum()), a_mbps=float(rates[0]),
               others_mbps=float(np.mean(rates[1:])) if len(rates) > 1 else np.nan,
               b_mbps=float(rates[1]) if len(rates) > 1 else np.nan,
               c_mbps=float(rates[2]) if len(rates) > 2 else np.nan,
               mean_second_jain=finite_mean(fairness), allocation_jain=np.nan,
               mean_second_ratio=finite_mean(ratio), mean_second_r_fair=finite_mean(r_fair),
               min_max_ratio=float(rates.min() / rates.max()) if rates.max() > 0 else np.nan,
               a_rank1_mbps=np.nan, a_rank2_mbps=np.nan, before_release_mbps=np.nan,
               after_release_mbps=np.nan, recovery_s=np.nan, a_before_join_mbps=np.nan,
               a_after_leave_mbps=np.nan)
    if spec['ideal']:
        normalized = seconds / np.asarray(spec['ideal'])
        row['allocation_jain'] = finite_mean(jain(normalized))
    if ranks.shape[1] >= 2:
        row['a_rank1_mbps'], row['a_rank2_mbps'] = integral(start, end, ranks, left, right)[:2]
    if number == '6':
        row['a_before_join_mbps'] = integral(start, end, apps, 10, spec['join'])[0]
        row['a_after_leave_mbps'] = integral(start, end, apps, spec['leave'] + 10, spec['duration'])[0]
    if number == 'A':
        release = spec['release']
        if release + 5 <= spec['duration']:
            row['before_release_mbps'] = integral(start, end, ranks, release - 10, release)[0]
            row['after_release_mbps'] = integral(start, end, ranks, release, release + 5)[0]
            recovered = np.convolve(ranks[:, 0], np.ones(10) / 10, mode='valid')
            hits = np.flatnonzero((start[:len(recovered)] >= release) & (recovered >= 90))
            if len(hits):
                row['recovery_s'] = end[hits[0] + 9] - release
    return row


def finite_mean(values):
    valid = [value for value in values if np.isfinite(value)]
    return float(mean(valid)) if valid else np.nan


GOODPUT_LABEL = 'Goodput (Mbps)'
JAIN_LABEL = "Jain's Fairness Index"
R_FAIR_LABEL = r'$1 - R_{\mathrm{fair}}$'
CURVES = {
    'A': (('before_release_mbps', 'Affected subflow before release', 'TCP receive rate (Mbps)'),
          ('after_release_mbps', 'First 5 s after release', 'TCP receive rate (Mbps)'),
          ('recovery_s', 'Time to sustain 90 Mb/s for 1 s', 'Recovery time (s)')),
    '1': (('a_mbps', 'Connection A', GOODPUT_LABEL),
          ('a_rank2_mbps', 'A on the shared link', 'TCP receive rate (Mbps)'),
          ('mean_second_jain', 'Connection fairness', JAIN_LABEL),
          ('mean_second_r_fair', 'Connection fairness', R_FAIR_LABEL)),
    '2': (('a_mbps', 'Connection A (K=1)', GOODPUT_LABEL),
          ('b_mbps', 'Connection B', GOODPUT_LABEL),
          ('c_mbps', 'Connection C', GOODPUT_LABEL),
          ('allocation_jain', 'Fairness relative to feasible allocation', 'Normalized Jain Index')),
    '3': (('min_max_ratio', '', 'Goodput Ratio'),
          ('aggregate_mbps', 'Aggregate goodput', GOODPUT_LABEL)),
    '4': (('min_max_ratio', '', 'Goodput Ratio'),
          ('mean_second_jain', 'Connection fairness', JAIN_LABEL)),
    '5': (('mean_second_jain', 'Connection fairness', JAIN_LABEL),
          ('aggregate_mbps', 'Aggregate goodput', GOODPUT_LABEL)),
    '6': (('mean_second_jain', 'Fairness with added connections', JAIN_LABEL),
          ('a_mbps', 'Connection A with added connections', GOODPUT_LABEL)),
}


def save_pdf(plt, fig, path, *, aggregate=True):
    save_figure(fig, path, aggregate=aggregate, formats=('pdf',))
    plt.close(fig)


def top_legend(ax, title=''):
    handles, labels = ax.get_legend_handles_labels()
    if handles:
        ax.legend([handle.lines[0] if hasattr(handle, 'lines') else handle for handle in handles], labels,
                  loc='lower center', bbox_to_anchor=(.5, 1.2 if title else 1.02),
                  ncol=min(3, len(handles)), fontsize='small', columnspacing=.8, handletextpad=.4)


def sweep_panel(ax, number, panel, groups, values, ideal):
    metric, title, ylabel = panel
    for controller, (_, _, name, colour) in PROTOCOLS.items():
        runs = [[row[metric] for row in groups.get((controller, value), ()) if np.isfinite(row[metric])]
                for value in values]
        if not any(runs):
            continue
        if metric == 'mean_second_r_fair':
            runs = [[1 - score for score in series] for series in runs]
        average = [finite_mean(series) for series in runs]
        spread = [(avg - min(series), max(series) - avg) if series else (0, 0)
                  for avg, series in zip(average, runs)]
        ax.errorbar(values, average, yerr=np.maximum(0, np.asarray(spread).T), color=colour,
                    marker=MARKERS.get(controller, 'o'), markersize=3.5, linewidth=.5,
                    elinewidth=.65, capsize=2, label=name)
    if ideal and metric in ('a_mbps', 'b_mbps', 'c_mbps'):
        index = ('a_mbps', 'b_mbps', 'c_mbps').index(metric)
        ax.plot(values, [ideal[value][index] for value in values], '--', color='0.3', label='Feasible max-min')
    if number == '1' and metric in ('mean_second_jain', 'mean_second_r_fair'):
        # Include the lowest trial (the error-bar endpoint) and leave room above 1 for markers.
        bottom = min(.9, np.floor(ax.dataLim.ymin * 10) / 10)
        ax.set_ylim(bottom, 1.005)
    elif metric in ('min_max_ratio', 'mean_second_jain', 'allocation_jain'):
        ax.set_ylim(0, 1.1)
    elif metric == 'recovery_s':
        ax.set_ylim(bottom=0)
    ax.set(xlabel=SWEEP_LABELS[number], ylabel=ylabel, title=title, xticks=values)
    ax.grid(alpha=.2)
    if ax.lines:
        top_legend(ax, title)
    else:
        ax.text(.5, .5, 'No runs reached the target', ha='center', transform=ax.transAxes, fontsize='small')


def sweep_plot(plt, output, number, groups, specs):
    panels = CURVES[number]
    values = sorted({value for _, value in groups})
    ideal = {spec['value']: spec['ideal'] for spec in specs if spec['ideal'] is not None}
    rows, columns = (2, 2) if len(panels) == 4 else (1, len(panels))
    size = (RTT_SIZE[0] * columns, (RTT_SIZE[1] + 1.25) * rows)
    fig, axes = plt.subplots(rows, columns, figsize=size, layout='constrained', squeeze=False)
    for ax, panel in zip(axes.flat, panels):
        sweep_panel(ax, number, panel, groups, values, ideal)
        single, single_ax = plt.subplots(figsize=RTT_SIZE)
        sweep_panel(single_ax, number, panel, groups, values, ideal)
        save_pdf(plt, single, output / f'summary_{panel[0]}')
    save_pdf(plt, fig, output / 'summary')


def fairness_goodput_plots(plt, output, groups):
    from matplotlib.ticker import MaxNLocator

    for metric, xlabel, filename in (
            ('mean_second_jain', JAIN_LABEL, 'goodput_jain'),
            ('mean_second_r_fair', R_FAIR_LABEL, 'goodput_r_fair'),
            ('mean_second_ratio', 'Goodput Ratio', 'goodput_ratio')):
        fig, ax = plt.subplots(figsize=RTT_SIZE)
        for controller, (_, _, name, colour) in PROTOCOLS.items():
            points = []
            for (candidate, _), trials in sorted(groups.items()):
                if candidate != controller:
                    continue
                pairs = [(row[metric], row['aggregate_mbps']) for row in trials if np.isfinite(row[metric])]
                if pairs:
                    x, y = map(mean, zip(*pairs))
                    points.append((1 - x if metric == 'mean_second_r_fair' else x, y))
            if points:
                x, y = zip(*points)
                ax.plot(x, y, marker='o', markersize=3.5, linestyle='none', color=colour, label=name)
        ax.set(xlabel=xlabel, ylabel=GOODPUT_LABEL)
        ax.xaxis.set_major_locator(MaxNLocator(nbins=5))
        ax.yaxis.set_major_locator(MaxNLocator(nbins=4))
        ax.grid(alpha=.2)
        top_legend(ax)
        save_pdf(plt, fig, output / filename)


def trial_trace(spec, trace):
    start, end, apps, _ = trace
    number = spec['experiment']
    if number == 'A':
        return end, (apps[:, 0],)
    seconds = one_second_rates(start, end, apps)
    time = np.arange(len(seconds)) + .5
    if number == '6':
        time -= spec['join']
        active = (time >= 0) & (time < spec['leave'] - spec['join'])
        fairness = np.where(active, jain(seconds), jain(seconds[:, :2]))
        return time, (seconds[:, :2].mean(axis=1), fairness)
    return time, (seconds.sum(axis=1), jain(seconds))


def average_traces(runs):
    traces = [trial_trace(spec, trace) for spec, trace in runs]
    grid = traces[0][0]
    series = []
    for index in range(len(traces[0][1])):
        aligned = [np.interp(grid, time, values[index], left=np.nan, right=np.nan) for time, values in traces]
        series.append([finite_mean(column) for column in np.asarray(aligned).T])
    return grid, series


def trace_panel(ax, series, index, number, spec):
    for controller, (time, values) in series.items():
        _, _, label, colour = PROTOCOLS[controller]
        ax.plot(time, values[index], color=colour, label=label)
    ax.set(xlabel='Time (s)', ylabel=JAIN_LABEL if index else GOODPUT_LABEL)
    if index:
        ax.set_ylim(0, 1.1)
    if number == 'A':
        release = spec['release']
        ax.set_title(f'Background load {spec["background"]:g} Mbps')
        ax.set_xlim(release - 20, min(release + 60, spec['duration']))
        if spec['background']:
            ax.axvline(release, color='0.5', linestyle=':', label='Background removal')
    if number == '6':
        ax.set_xlabel('Time since arrivals (s)')
        ax.axvspan(0, spec['leave'] - spec['join'], color='0.5', alpha=.12)
        if not index:
            ax.set_title('Mean incumbent goodput')
    elif number in ('4', '5') and not index:
        ax.set_title('Aggregate goodput')
    ax.legend(ncol=3, fontsize='small')
    ax.grid(alpha=.2)


def trace_plots(plt, output, number, traces):
    if number not in ('A', '4', '5', '6'):
        return
    for value, cases in sorted(traces.items()):
        spec = next(iter(cases.values()))[0][0]
        series = {controller: average_traces(runs) for controller, runs in cases.items()}
        rows = 1 if number == 'A' else 2
        fig, axes = plt.subplots(rows, 1, figsize=(TRACE_SIZE[0], TRACE_SIZE[1] * rows),
                                 sharex=True, layout='constrained', squeeze=False)
        for index, ax in enumerate(axes.flat):
            trace_panel(ax, series, index, number, spec)
            if rows > 1:
                single, single_ax = plt.subplots(figsize=TRACE_SIZE, layout='constrained')
                trace_panel(single_ax, series, index, number, spec)
                name = 'jain' if index else 'goodput'
                save_pdf(plt, single, output / f'trace_{value}_{name}', aggregate=False)
        save_pdf(plt, fig, output / f'trace_{value}', aggregate=False)


def plot(root, specs):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    number = specs[0]['experiment']
    output = SIM_DIR / 'plots' / 'evaluation' / root.parent.name / root.name
    output.mkdir(parents=True, exist_ok=True)
    groups = defaultdict(list)
    traces = defaultdict(lambda: defaultdict(list))
    rows = []
    for spec in specs:
        trace = read_run(root, spec)
        row = summarize(spec, trace)
        rows.append(row)
        groups[spec['controller'], spec['value']].append(row)
        if number in ('A', '4', '5', '6'):
            traces[spec['value']][spec['controller']].append((spec, trace))
    with (output / 'runs.csv').open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    with plot_style(aggregate=True):
        if number == 'B':
            fairness_goodput_plots(plt, output, groups)
        else:
            sweep_plot(plt, output, number, groups, specs)
        trace_plots(plt, output, number, traces)
    print(f'Plots and summaries: {output}', flush=True)
