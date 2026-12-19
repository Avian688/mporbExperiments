"""Plot finite-download results without loading simulator vectors."""

import csv
import json
from collections import defaultdict
from filecmp import cmp

import numpy as np

from evaluation import PROTOCOLS, SWEEP_LABELS, plotted
from plotEvaluation import R_FAIR_LABEL, cases_for, finite_mean, save_pdf, write_csv
from plotStyle import MARKERS, RTT_SIZE, errorbar, finish_figure, plot_style, top_legend
from workloadFairness import FairnessStudy, available_core_mbits


LONG_FLOW_MIN_BYTES = 10_000_000
SIZE_BANDS = ((0, 100_000, 'up_to_100kB'), (100_000, 1_000_000, '100kB_to_1MB'),
              (1_000_000, LONG_FLOW_MIN_BYTES, '1MB_to_10MB'), (LONG_FLOW_MIN_BYTES, None, 'over_10MB'))
SIZE_LABELS = ('≤100 kB', '100 kB–1 MB', '1–10 MB', '>10 MB')


def flow_metrics(root, spec, starts, ends):
    name = spec['config']
    size_and_fct = []
    delivered = 0
    failed = 0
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
            if spec.get('drain_downloads') and (complete >= arrival) == (failure >= arrival):
                raise ValueError(f'{name}: drained flow {flow["flow_id"]} needs exactly one terminal outcome')
            failed += int(complete < arrival <= failure)
            end = complete if complete >= arrival else failure if failure >= arrival else ends[-1]
            intervals[pair].append((arrival, end))
            size_and_fct.append((size, complete - arrival if complete >= arrival else np.nan, pair))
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
    return np.asarray(size_and_fct, dtype=float).reshape((-1, 3)), delivered, demand, failed


def sample_moments(values):
    return np.array([values.size, values.sum(), np.dot(values, values)])


def connection_metrics(spec, starts, ends, fields, links):
    if 'competing_downloads' not in fields:
        return {}

    counts = fields['competing_downloads']
    total = fields['connection_bytes']
    squares = fields['connection_bytes_squared']
    p10, p90 = fields['connection_p10_bytes'], fields['connection_p90_bytes']
    competing = (counts >= 2) & np.isclose(ends - starts, 1)
    valid = competing & (total > 0)
    n, sums, sum_sq = counts[valid], total[valid], squares[valid]
    jain = sums**2 / (n * sum_sq)
    variance = np.maximum(sum_sq / n - (sums / n)**2, 0)
    r_fair = np.sqrt(variance) / sums
    finite_ratio = competing & (p10 > 0)
    available = sum(available_core_mbits(spec, start, end) for start, end in zip(starts[valid], ends[valid]))
    return dict(
        connection_competition_seconds=int(competing.sum()),
        connection_fairness_seconds=int(valid.sum()),
        connection_all_zero_seconds=int((competing & (total == 0)).sum()),
        connection_p90_p10_finite_seconds=int(finite_ratio.sum()),
        connection_p90_p10_infinite_seconds=int((competing & (p10 == 0) & (p90 > 0)).sum()),
        mean_competing_downloads=finite_mean(counts[competing]),
        mean_second_connection_jain=finite_mean(jain),
        mean_second_connection_r_fair=finite_mean(r_fair),
        mean_second_connection_p10_mbps=finite_mean(p10[competing] * 8e-6),
        mean_second_connection_p90_p10=finite_mean(p90[finite_ratio] / p10[finite_ratio]),
        connection_fairness_core_utilization_pct=100 * links[valid].sum() * 8e-6 / available if available else np.nan,
    )


def read_bins(root, spec):
    name = spec['config']
    with (root / 'results' / f'{name}.csv').open(newline='', encoding='utf-8') as stream:
        reader = csv.reader(stream)
        columns = next(reader)
        data = np.loadtxt(stream, delimiter=',', ndmin=2)
    fields = dict(zip(columns, data.T, strict=True))
    starts, ends = fields['start_s'], fields['end_s']
    widths = ends - starts
    ended_on_time = len(ends) and (ends[-1] >= spec['duration'] if spec.get('drain_downloads')
                                  else np.isclose(ends[-1], spec['duration']))
    if (not ended_on_time or starts[0] != 0 or
            not np.allclose(ends[:-1], starts[1:]) or np.any(widths <= 0)):
        raise ValueError(f'{name}: incomplete workload bins')
    links = np.column_stack([fields[f'link_{link + 1}_wire_bytes'] for link in range(len(spec['capacities']))])
    return starts, ends, fields, links


def summarize(root, spec, *, table_trials=None, fairness=None):
    name = spec['config']
    starts, ends, fields, links = read_bins(root, spec)
    if fairness is not None:
        fairness.add(spec, starts, ends, fields, links)
    widths = ends - starts
    apps = np.column_stack([fields[f'pair_{pair}_app_bytes'] for pair in range(spec['foreground'])])
    flows, delivered, demand, failed = flow_metrics(root, spec, starts, ends)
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
    long_rates = long_flows[:, 0] * 8e-6 / long_flows[:, 1]
    summary = dict(config=name, value=spec['value'], trial=spec['trial'], controller=spec['controller'],
                   simulation_end_s=ends[-1],
                   offered_mbps=spec.get('aggregate_offered_mbps', sum(spec['offered_mbps_by_pair'])),
                   realised_offered_mbps=flows[:, 0].sum() * 8e-6 / (min(arrival_end, spec['duration']) - arrival_start),
                   goodput_mbps=apps[measuring].sum() * 8e-6 / measured_seconds,
                   forward_core_wire_mbps=links[measuring].sum() * 8e-6 / measured_seconds,
                   mean_second_demand_jain=finite_mean(jain[measuring]),
                   mean_second_demand_r_fair=finite_mean(r_fair[measuring]),
                   long_flow_mean_goodput_mbps=finite_mean(long_rates),
                   fairness_bins=int((valid_fairness & measuring).sum()), flows=len(flows),
                   completed=int(completed.sum()), failed=failed)
    summary.update(connection_metrics(spec, starts, ends, fields, links))
    fct = []
    fct_moments = []
    for lower, upper, band in SIZE_BANDS:
        mask = flows[:, 0] > lower
        if upper is not None:
            mask &= flows[:, 0] <= upper
        complete = flows[mask & completed, 1]
        median, p95 = np.percentile(1000 * complete, [50, 95]) if len(complete) else (np.nan, np.nan)
        if table_trials is not None:
            fct_moments.append(sample_moments(complete))
        fct.append(dict(config=name, controller=spec['controller'], value=spec['value'], trial=spec['trial'],
                        size_band=band, offered=int(mask.sum()), completed=len(complete), median_ms=median, p95_ms=p95))
    if table_trials is not None:
        capacity = available_core_mbits(spec, starts[measuring][0], ends[measuring][-1])
        table_trials[spec['value'], spec['controller']].append(dict(
            fct=fct_moments, goodput=sample_moments(long_rates),
            pair_goodput=[sample_moments(long_rates[long_flows[:, 2] == pair]) for pair in range(spec['foreground'])],
            utilisation=100 * (links[measuring].sum() * 8e-6) / capacity if capacity > 0 else np.nan,
            offered=summary['flows'], completed=summary['completed'],
        ))
    traces = {}
    if spec['experiment'] == '6':
        blue = spec['value']
        red_added = sum(fields[f'pair_{pair}_rank_2_rx_bytes'] for pair in range(blue, spec['foreground']))
        traces = {'blue_goodput': apps[:, :blue].sum(axis=1), 'red_goodput': apps[:, blue:].sum(axis=1),
                  'red_added_path': red_added}
    # The comparative Experiment 6 time series use a common horizon across trials.
    plotted = ends <= spec['duration'] if spec.get('drain_downloads') else np.ones(len(ends), dtype=bool)
    edges = np.r_[starts[plotted], ends[plotted][-1]]
    return summary, fct, edges, {key: values[plotted] * 8e-6 / widths[plotted] for key, values in traces.items()}


def sweep_plot(plt, output, rows, metric, xlabel, ylabel, *, show_trial_spread=False):
    values = sorted({row['value'] for row in rows})
    groups = defaultdict(list)
    for row in rows:
        groups[row['controller'], row['value']].append(row)
    fig, ax = plt.subplots(figsize=RTT_SIZE)
    for controller in dict.fromkeys(row['controller'] for row in rows):
        trials = [cases_for(groups, controller, value, metric) for value in values]
        if not any(sample.size for sample in trials):
            continue
        averages = np.asarray([finite_mean(sample) for sample in trials])
        if metric.endswith('_r_fair'):
            averages = 1 - averages
        name, colour = PROTOCOLS[controller][2:]
        style = dict(color=colour, marker=MARKERS[controller], label=name)
        spread = np.asarray([sample.std(ddof=1) if sample.size > 1 else np.nan for sample in trials])
        if show_trial_spread and np.isfinite(spread).any():
            errorbar(ax, values, averages, spread, **style)
        else:
            ax.plot(values, averages, linewidth=.3, **style)
    ax.set(xlabel=xlabel, ylabel=ylabel, xticks=values)
    ax.xaxis.minorticks_off()
    if metric.endswith(('jain', 'r_fair')):
        ax.set_ylim(top=1.01)
    if show_trial_spread and not ax.lines:
        ax.text(.5, .5, 'No completed downloads over 10 MB', transform=ax.transAxes, ha='center', va='center')
    top_legend(ax)
    save_pdf(plt, fig, output)


def saved_cases(root, configs, baseline_root=None, *, bins_only=False):
    suffixes = ('.csv',) if bins_only else ('.csv', '.flows.csv')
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
            if all((source / 'results' / f'{name}{suffix}').is_file() for suffix in suffixes):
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
                                           for key in (() if bins_only else ('arrivals', 'scenario')))):
            raise ValueError(f'{spec["config"]} and {other["config"]} have different saved workloads or scenarios')
    return cases


def mean_spread(moments, *, decimals=1):
    count, total, squares = np.sum(moments, axis=0)
    if count == 0:
        return '—'
    mean = total / count
    if count == 1:
        return f'{mean:.{decimals}f}'
    spread = np.sqrt(max(0., (squares - total * mean) / (count - 1)))
    return f'{mean:.{decimals}f} ± {spread:.{decimals}f}'


def workload_tables(plt, output, table_trials, spec):
    from matplotlib.backends.backend_pdf import PdfPages

    core_header = 'Forward core\nutilisation (%)'
    pair_labels = tuple('ABC'[:spec['foreground']])
    compact_headers = ['Protocol', 'Short-flow FCT\n≤100 kB (s)', 'Long-flow goodput\n>10 MB (Mb/s)', core_header]
    detail_headers = ['Protocol', *(f'{size}\nFCT (s)' for size in SIZE_LABELS), 'Downloads\ncompleted (%)',
                      *(f'{pair} goodput\n>10 MB (Mb/s)' for pair in pair_labels), core_header]

    with (PdfPages(output / 'workload_summary_table.pdf') as compact,
          PdfPages(output / 'workload_breakdown_table.pdf') as detail):
        for value in sorted({value for value, _ in table_trials}):
            compact_rows, detail_rows = [], []
            for (point, controller), trials in table_trials.items():
                if point != value:
                    continue
                name = PROTOCOLS[controller][2]
                fct = [mean_spread([trial['fct'][index] for trial in trials], decimals=3)
                       for index in range(len(SIZE_BANDS))]
                goodput = mean_spread([trial['goodput'] for trial in trials])
                pairs = [mean_spread([trial['pair_goodput'][pair] for trial in trials]) for pair in range(len(pair_labels))]
                utilisation = finite_mean([trial['utilisation'] for trial in trials])
                core = f'{utilisation:.1f}' if np.isfinite(utilisation) else '—'
                offered = sum(trial['offered'] for trial in trials)
                completed = sum(trial['completed'] for trial in trials)
                completion = f'{100 * completed / offered:.3f}' if offered else '—'
                compact_rows.append([name, fct[0], goodput, core])
                detail_rows.append([name, *fct, completion, *pairs, core])

            if spec['experiment'] == '2':
                label = f'K = {value}'
            elif spec['variant'] == 'dynamic':
                label = f'Initial link 1 capacity {value} Mb/s (dynamic sweep)'
            else:
                label = f'Link 1 capacity {value} Mb/s'
            for pdf, headers, rows, width, first_column in (
                (compact, compact_headers, compact_rows, 7.2, .20),
                (detail, detail_headers, detail_rows, 13.5, .13),
            ):
                fig, ax = plt.subplots(figsize=(width, 1.25 + .29 * len(rows)))
                ax.set_position([.02, .24, .96, .58])
                ax.set_axis_off()
                widths = [first_column] + [(1 - first_column) / (len(headers) - 1)] * (len(headers) - 1)
                table = ax.table(cellText=rows, colLabels=headers, colWidths=widths, cellLoc='center',
                                 bbox=[0, 0, 1, 1])
                table.auto_set_font_size(False)
                table.set_fontsize(9)
                for (row, column), cell in table.get_celld().items():
                    cell.set_linewidth(.35)
                    cell.set_edgecolor('#aab6c3')
                    if row == 0:
                        cell.set_facecolor('#d7e7f6')
                        cell.set_text_props(weight='bold')
                        cell.set_height(1.65 * cell.get_height())
                    elif row % 2 == 0:
                        cell.set_facecolor('#f4f7fa')
                    if column == 0:
                        cell.set_text_props(ha='left')
                fig.text(.02, .88, label, weight='bold', fontsize=10)
                fig.text(.02, .13, 'Flow metrics are mean ± sample SD across completed downloads pooled over trials.', fontsize=8)
                fig.text(.02, .07, 'Core utilisation uses available forward capacity in the arrival window.', fontsize=8)
                finish_figure(fig)
                pdf.savefig(fig)
                plt.close(fig)


def connection_fairness_plots(plt, output, summaries, xlabel):
    recorded = [row for row in summaries if 'connection_fairness_seconds' in row]
    if not recorded:
        return
    for metric, ylabel in (
        ('mean_second_connection_jain', "Jain's fairness (competing downloads)"),
        ('mean_second_connection_r_fair', f'{R_FAIR_LABEL} (competing downloads)'),
        ('mean_second_connection_p10_mbps', 'Mean per-second P10 goodput (Mb/s)'),
    ):
        points = [row for row in recorded if np.isfinite(row[metric])]
        if not points:
            continue
        sweep_plot(plt, output / metric.removeprefix('mean_second_'), points, metric, xlabel, ylabel)
        if not metric.endswith(('jain', 'r_fair')):
            continue
        fig, ax = plt.subplots(figsize=RTT_SIZE)
        for controller in dict.fromkeys(row['controller'] for row in points):
            trials = [row for row in points if row['controller'] == controller]
            name, colour = PROTOCOLS[controller][2:]
            scores = np.asarray([row[metric] for row in trials])
            if metric.endswith('_r_fair'):
                scores = 1 - scores
            ax.plot([row['connection_fairness_core_utilization_pct'] for row in trials], scores,
                    color=colour, marker=MARKERS[controller], linestyle='none', label=name, alpha=.75)
        ax.set(xlabel='Forward core utilisation (%)', ylabel=ylabel)
        top_legend(ax)
        save_pdf(plt, fig, output / f'{metric.removeprefix("mean_second_")}_vs_utilization')


def boost_comparisons(summaries, fcts):
    """Same Link 1 capacity and seed, signed treatment minus reference differences."""
    runs = {(row['value'], row['trial'], row['controller']): row for row in summaries}
    short = {row['config']: row['p95_ms'] for row in fcts if row['size_band'] == SIZE_BANDS[0][2]}
    references = {'Delta': 'OrbUncoupled', 'Omega': 'Delta', 'OmegaPlus': 'Omega', 'OmegaStartup': 'Omega',
                  'OmegaSlope04': 'Omega', 'OmegaFlat90': 'Omega'}
    for (capacity, trial, controller), row in runs.items():
        baseline = runs.get((capacity, trial, references.get(controller)))
        if baseline is None:
            continue
        yield dict(value=capacity, trial=trial, reference=baseline['controller'], controller=controller,
                   reference_completed=baseline['completed'], completed=row['completed'],
                   reference_failed=baseline['failed'], failed=row['failed'],
                   change_short_p95_ms=short[row['config']] - short[baseline['config']],
                   **{f'change_{metric}': row[metric] - baseline[metric] for metric in
                      ('goodput_mbps', 'long_flow_mean_goodput_mbps', 'mean_second_demand_jain', 'simulation_end_s')})


def plot(root, output, configs, *, baseline_root=None, fairness_only=False):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    cases = saved_cases(root, configs, baseline_root, bins_only=fairness_only)
    output.mkdir(parents=True, exist_ok=True)
    # Every controller reaches the CSVs and paired comparisons; only plotted controllers reach figures and tables.
    shown = set(plotted((spec['controller'] for _, spec in cases), output))
    summaries, fcts = [], []
    series = defaultdict(list)
    _, first = cases[0]
    experiment = first['experiment']
    table_trials = defaultdict(list) if experiment in ('1', '2') else None
    study = FairnessStudy() if table_trials is not None else None
    xlabel = SWEEP_LABELS.get(experiment, 'Connections per group')
    if first['variant'] == 'dynamic':
        xlabel = 'Initial link 1 capacity (Mbps)'
    for source, spec in cases:
        visible = spec['controller'] in shown
        if fairness_only:
            if visible:
                study.add(spec, *read_bins(source, spec))
            continue
        summary, fct, edges, traces = summarize(source, spec, table_trials=table_trials if visible else None,
                                                fairness=study if visible else None)
        summaries.append(summary)
        fcts.extend(fct)
        for metric, values in traces.items():
            if visible:
                series[metric, spec['controller']].append(values)
    if study is not None and shown:
        with plot_style():
            study.export(plt, output, first, xlabel, required=fairness_only)
    if fairness_only:
        return
    write_csv(output / 'runs.csv', summaries)
    write_csv(output / 'fct_by_size.csv', fcts)
    if first.get('boost_ablation'):
        comparisons = list(boost_comparisons(summaries, fcts))
        path = output / 'boost_comparisons.csv'
        if comparisons:
            write_csv(path, comparisons)
        else:
            path.unlink(missing_ok=True)  # A single-controller plot has no paired comparisons.
    if not shown:
        print(f'Workload summaries without plots: {output}', flush=True)
        return
    summaries = [row for row in summaries if row['controller'] in shown]
    fcts = [row for row in fcts if row['controller'] in shown]
    with plot_style():
        if table_trials:
            workload_tables(plt, output, table_trials, first)
        sweep_plot(plt, output / 'goodput', summaries, 'goodput_mbps', xlabel, 'Aggregate goodput (Mbps)')
        sweep_plot(plt, output / 'demand_fairness', summaries, 'mean_second_demand_jain', xlabel,
                   "Jain's fairness (pairs with demand)")
        sweep_plot(plt, output / 'demand_fairness_r_fair', summaries, 'mean_second_demand_r_fair', xlabel,
                   f'{R_FAIR_LABEL} (pairs with demand)')
        connection_fairness_plots(plt, output, summaries, xlabel)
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
            fig, ax = plt.subplots(figsize=RTT_SIZE)
            for (key, controller), samples in series.items():
                if key == metric:
                    label, color = PROTOCOLS[controller][2:]
                    ax.stairs(finite_mean(samples), edges, baseline=None, color=color, linewidth=.75, label=label)
            ax.axvline(first['join'], color='0.4', linestyle=':', linewidth=.75, label='Red adds second path')
            ax.set(xlabel='Time (s)', ylabel=ylabel, xlim=(0, edges[-1]), ylim=(0, None))
            top_legend(ax)
            save_pdf(plt, fig, output / metric)
    print(f'Workload plots and summaries: {output}', flush=True)
