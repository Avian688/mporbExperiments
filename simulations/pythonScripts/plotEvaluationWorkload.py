"""Plot finite-download results without loading simulator vectors."""

import csv
import json
from collections import defaultdict
from filecmp import cmp

import numpy as np

from evaluation import PROTOCOLS, SWEEP_LABELS
from plotEvaluation import R_FAIR_LABEL, cases_for, finite_mean, write_csv, save_pdf, top_legend
from plotStyle import plot_style


LONG_FLOW_MIN_BYTES = 10_000_000
SIZE_BANDS = ((0, 100_000, 'up_to_100kB'), (100_000, 1_000_000, '100kB_to_1MB'),
              (1_000_000, LONG_FLOW_MIN_BYTES, '1MB_to_10MB'), (LONG_FLOW_MIN_BYTES, None, 'over_10MB'))


def flow_metrics(root, spec, starts, ends):
    name = spec['config']
    size_and_fct = []
    delivered = 0
    intervals = [[] for _ in spec['paths']]
    with ((root / spec['arrivals']).open(newline='', encoding='utf-8') as schedule,
          (root / 'results' / f'{name}.flows.csv').open(newline='', encoding='utf-8') as results):
        for expected, flow in zip(csv.DictReader(schedule), csv.DictReader(results), strict=True):
            pair, size = int(flow['pair']), int(flow['offered_bytes'])
            arrival, complete, failure = (float(flow[key]) for key in ('arrival_s', 'completion_s', 'failure_s'))
            actual_bytes = int(flow['delivered_bytes'])
            if (flow['flow_id'] != expected['id'] or pair != int(expected['client']) or
                    size != int(expected['bytes']) or abs(arrival - float(expected['start_s'])) > 1e-9 or
                    not 0 <= actual_bytes <= size or (complete >= arrival) != (actual_bytes == size)):
                raise ValueError(f'{name}: flow row does not match its saved arrival or completion')
            # A short replay retains the complete arrival file. Its future
            # downloads were registered but had no opportunity to start.
            if arrival >= spec['duration']:
                if actual_bytes:
                    raise ValueError(f'{name}: delivery recorded for a download beyond the replay stop')
                continue
            end = complete if complete >= arrival else failure if failure >= arrival else spec['duration']
            intervals[pair].append((arrival, end))
            size_and_fct.append((size, complete - arrival if complete >= arrival else np.nan))
            delivered += actual_bytes

    demand = np.zeros((len(starts), len(intervals)))
    for pair, periods in enumerate(intervals):
        # Flow IDs are in arrival order. Merge demand across parallel transfers of a pair.
        merged = []
        for left, right in periods:
            if merged and left <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(right, merged[-1][1]))
            elif right > left:
                merged.append((left, right))
        for left, right in merged:
            first = np.searchsorted(ends, left, side='right')
            last = np.searchsorted(starts, right)
            demand[first:last, pair] += np.minimum(ends[first:last], right) - np.maximum(starts[first:last], left)
    return np.asarray(size_and_fct, dtype=float).reshape((-1, 2)), delivered, demand


def summarize(root, spec):
    name = spec['config']
    with (root / 'results' / f'{name}.csv').open(newline='', encoding='utf-8') as stream:
        reader = csv.reader(stream)
        columns = next(reader)
        data = np.loadtxt(stream, delimiter=',', ndmin=2)
    fields = dict(zip(columns, data.T, strict=True))
    starts, ends = fields['start_s'], fields['end_s']
    widths = ends - starts
    if (not len(starts) or starts[0] != 0 or not np.isclose(ends[-1], spec['duration']) or
            not np.allclose(ends[:-1], starts[1:]) or np.any(widths <= 0)):
        raise ValueError(f'{name}: incomplete workload bins')
    apps = np.column_stack([fields[f'pair_{pair}_app_bytes'] for pair in range(spec['foreground'])])
    links = np.column_stack([fields[f'link_{link + 1}_wire_bytes'] for link in range(len(spec['capacities']))])
    flows, delivered, demand = flow_metrics(root, spec, starts, ends)
    if apps.sum() != delivered:
        raise ValueError(f'{name}: application byte counters and flow totals disagree')

    arrival_start, arrival_end = spec['arrival_window_s']
    measuring = (starts >= arrival_start) & (ends <= arrival_end)
    eligible = demand >= widths[:, None] / 2
    rates = np.divide(apps * 8e-6, demand, out=np.zeros_like(demand), where=eligible)
    counts = eligible.sum(axis=1)
    totals = rates.sum(axis=1)
    norm = np.square(rates).sum(axis=1) * counts
    valid_fairness = (counts > 1) & (norm > 0)
    jain = np.divide(np.square(totals), norm, out=np.full(len(widths), np.nan), where=valid_fairness)
    r_fair = np.full(len(widths), np.nan)
    r_fair[valid_fairness] = (rates[valid_fairness].std(axis=1, where=eligible[valid_fairness]) /
                              totals[valid_fairness])
    measured_seconds = widths[measuring].sum()
    if measured_seconds <= 0:
        raise ValueError(f'{name}: arrival window contains no whole one-second bins')
    completed = np.isfinite(flows[:, 1])
    long_flows = flows[(flows[:, 0] > LONG_FLOW_MIN_BYTES) & completed & (flows[:, 1] > 0)]
    summary = dict(config=name, value=spec['value'], trial=spec['trial'], controller=spec['controller'],
                   offered_mbps=sum(spec['offered_mbps_by_pair']),
                   goodput_mbps=apps[measuring].sum() * 8e-6 / measured_seconds,
                   forward_core_wire_mbps=links[measuring].sum() * 8e-6 / measured_seconds,
                   mean_second_demand_jain=finite_mean(jain[measuring]),
                   mean_second_demand_r_fair=finite_mean(r_fair[measuring]),
                   long_flow_mean_goodput_mbps=finite_mean(long_flows[:, 0] * 8e-6 / long_flows[:, 1]),
                   fairness_bins=int((valid_fairness & measuring).sum()), flows=len(flows),
                   completed=int(completed.sum()))
    fct = []
    for lower, upper, band in SIZE_BANDS:
        mask = flows[:, 0] > lower
        if upper is not None:
            mask &= flows[:, 0] <= upper
        complete = flows[mask & completed, 1]
        median, p95 = np.percentile(1000 * complete, [50, 95]) if len(complete) else (np.nan, np.nan)
        fct.append(dict(config=name, controller=spec['controller'], value=spec['value'], trial=spec['trial'],
                        size_band=band, offered=int(mask.sum()), completed=len(complete), median_ms=median, p95_ms=p95))
    traces = {}
    if spec['experiment'] == '6':
        blue = spec['value']
        red_added = sum(fields[f'pair_{pair}_rank_2_rx_bytes'] for pair in range(blue, spec['foreground']))
        traces = {'blue_goodput': apps[:, :blue].sum(axis=1), 'red_goodput': apps[:, blue:].sum(axis=1),
                  'red_added_path': red_added}
    return summary, fct, np.r_[starts, ends[-1]], {key: values * 8e-6 / widths for key, values in traces.items()}


def sweep_plot(plt, output, rows, metric, xlabel, ylabel, *, show_trial_spread=False):
    values = sorted({row['value'] for row in rows})
    groups = defaultdict(list)
    for row in rows:
        groups[row['controller'], row['value']].append(row)
    fig, ax = plt.subplots(figsize=(6, 3), layout='constrained')
    for controller in dict.fromkeys(row['controller'] for row in rows):
        trials = [cases_for(groups, controller, value, metric) for value in values]
        if not any(sample.size for sample in trials):
            continue
        averages = np.asarray([finite_mean(sample) for sample in trials])
        if metric == 'mean_second_demand_r_fair':
            averages = 1 - averages
        name, colour = PROTOCOLS[controller][2:]
        ax.plot(values, averages, marker='o', color=colour, label=name)
        if show_trial_spread:
            spread = np.asarray([sample.std(ddof=1) if sample.size > 1 else np.nan for sample in trials])
            has_spread = np.isfinite(spread)
            if has_spread.any():
                ax.errorbar(np.asarray(values)[has_spread], averages[has_spread], yerr=spread[has_spread],
                            fmt='none', ecolor=colour, capsize=3)
    ax.set(xlabel=xlabel, ylabel=ylabel, xticks=values)
    if metric.endswith(('jain', 'r_fair')):
        ax.set_ylim(top=1.01)
    if show_trial_spread and not ax.lines:
        ax.text(.5, .5, 'No completed downloads over 10 MB', transform=ax.transAxes, ha='center', va='center')
    ax.grid(alpha=.2)
    top_legend(ax)
    save_pdf(plt, fig, output)


def saved_cases(root, configs, baseline_root=None):
    matrices = {}
    for source in (root, baseline_root):
        if source is None:
            continue
        manifest = source / 'matrix.json'
        if manifest.is_file():
            matrices[source] = {spec['config']: spec for spec in json.loads(manifest.read_text(encoding='utf-8'))}

    cases, missing = [], []
    for name in configs:
        for source, matrix in matrices.items():
            spec = matrix.get(name)
            if spec is None or (source == baseline_root and spec['controller'] == 'Omega'):
                continue
            if all((source / 'results' / f'{name}{suffix}').is_file() for suffix in ('.csv', '.flows.csv')):
                cases.append((source, spec))
                break
        else:
            missing.append(name)
    if missing:
        raise ValueError(f'{root}: missing saved results for {", ".join(missing)}')

    matched = {}
    fields = ('capacities', 'paths', 'rtts', 'duration', 'arrival_window_s', 'offered_mbps_by_pair')
    for source, spec in cases:
        other_source, other = matched.setdefault((spec['value'], spec['trial']), (source, spec))
        if source != other_source and (any(spec[field] != other[field] for field in fields) or
                                       any(not cmp(source / spec[key], other_source / other[key], shallow=False)
                                           for key in ('arrivals', 'scenario'))):
            raise ValueError(f'{spec["config"]} and {other["config"]} have different saved workloads or scenarios')
    return cases


def plot(root, output, configs, *, baseline_root=None):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    cases = saved_cases(root, configs, baseline_root)
    output.mkdir(parents=True, exist_ok=True)
    summaries, fcts = [], []
    series = defaultdict(list)
    for source, spec in cases:
        summary, fct, edges, traces = summarize(source, spec)
        summaries.append(summary)
        fcts.extend(fct)
        for metric, values in traces.items():
            series[metric, spec['controller']].append(values)
    write_csv(output / 'runs.csv', summaries)
    write_csv(output / 'fct_by_size.csv', fcts)
    _, first = cases[0]
    experiment = first['experiment']
    xlabel = SWEEP_LABELS.get(experiment, 'Connections per group')
    if first['variant'] == 'dynamic':
        xlabel = 'Initial link 1 capacity (Mbps)'
    with plot_style(aggregate=True):
        sweep_plot(plt, output / 'goodput', summaries, 'goodput_mbps', xlabel, 'Aggregate goodput (Mbps)')
        sweep_plot(plt, output / 'demand_fairness', summaries, 'mean_second_demand_jain', xlabel,
                   "Jain's fairness (pairs with demand)")
        sweep_plot(plt, output / 'demand_fairness_r_fair', summaries, 'mean_second_demand_r_fair', xlabel,
                   f'{R_FAIR_LABEL} (pairs with demand)')
        sweep_plot(plt, output / 'long_flow_goodput', summaries, 'long_flow_mean_goodput_mbps', xlabel,
                   'Mean long-flow goodput (Mbps)', show_trial_spread=True)
        for _, _, band in SIZE_BANDS:
            rows = [row for row in fcts if row['size_band'] == band and row['completed']]
            if rows:
                sweep_plot(plt, output / f'fct_median_{band}', rows, 'median_ms', xlabel, 'Median FCT (ms)')
                sweep_plot(plt, output / f'fct_p95_{band}', rows, 'p95_ms', xlabel, 'P95 FCT (ms)')
        for metric, ylabel in (('blue_goodput', 'Blue goodput (Mbps)'), ('red_goodput', 'Red goodput (Mbps)'),
                               ('red_added_path', r'Red $X \to T$ TCP payload (Mbps)')):
            if not any(key == metric for key, _ in series):
                continue
            fig, ax = plt.subplots(figsize=(6, 3.1), layout='constrained')
            for (key, controller), samples in series.items():
                if key == metric:
                    label, color = PROTOCOLS[controller][2:]
                    ax.stairs(finite_mean(samples), edges, baseline=None, color=color, label=label)
            ax.axvline(first['join'], color='0.4', linestyle=':', label='Red adds second path')
            ax.set(xlabel='Time (s)', ylabel=ylabel, xlim=(0, edges[-1]), ylim=(0, None))
            ax.grid(alpha=.2)
            top_legend(ax)
            save_pdf(plt, fig, output / metric)
    print(f'Workload plots and summaries: {output}', flush=True)
