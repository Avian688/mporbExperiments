"""Process compact MPOrb counters into comparison figures and analysis tables."""

import csv
import math
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from evaluation import PROTOCOLS, ROOT, SWEEP_LABELS
from experiments import SIM_DIR
from plotStyle import MARKERS, RTT_SIZE, TRACE_SIZE, plot_style, save_figure

EVALUATION_MARKERS = {**MARKERS, 'LeoCCUncoupled': 'x', 'SaTCPUncoupled': 'v', 'OLIA': 's', 'BALIA': '^'}


@dataclass
class Trace:
    start: np.ndarray
    end: np.ndarray
    apps: np.ndarray
    links: np.ndarray
    access: np.ndarray
    ranks: dict
    counters: dict


@dataclass
class Report:
    spec: dict
    trace: Trace | None
    summary: dict
    connections: list
    subflows: list
    links: list
    events: list
    event_subflows: list
    aligned: dict


def read_run(root, spec):
    path = root / 'results' / f'{spec["config"]}.csv'
    with path.open() as source:
        header = next(csv.reader(source), [])
        data = np.loadtxt(source, delimiter=',', ndmin=2)
    if (header[:2] != ['start_s', 'end_s'] or len(set(header)) != len(header)
            or not len(data) or data.shape[1] != len(header) or np.isinf(data).any()):
        raise ValueError(f'Invalid evaluation counter fields in {path}')
    start, end = data[:, 0], data[:, 1]
    widths = end - start
    if (start[0] != 0 or not np.isclose(end[-1], spec['duration']) or np.any(widths <= 0)
            or not np.isfinite(widths).all() or not np.allclose(end[:-1], start[1:])):
        raise ValueError(f'Incomplete or invalid evaluation bins in {path}')
    counters = dict(zip(header[2:], data[:, 2:].T))

    def throughput(field):
        if field not in counters or not np.isfinite(counters[field]).all() or np.any(counters[field] < 0):
            raise ValueError(f'Missing or invalid {field} in {path}. Regenerate the redesigned evaluation results.')
        return counters[field] * 8e-6 / widths

    apps = np.column_stack([throughput(f'connection_{c}_bytes') for c in range(spec['foreground'])])
    links = np.column_stack([throughput(f'link_{link}_tx_bytes') for link in range(1, len(spec['capacities']) + 1)])
    access = np.empty((len(start), 0))
    if spec.get('access_mbps'):
        access = np.column_stack([throughput(f'access_{c}_tx_bytes') for c in range(len(spec['access_mbps']))])
    experiment = spec['experiment']
    required = {'rtt_s'}
    if experiment == 'A':
        required.update(('cwnd_bytes', 'u_min', 'omega_ai_bytes', 'omega_boost_updates',
                         'omega_applied_bytes', 'omega_applied_updates'))
    if experiment == 'B':
        required.update(('delta_added_bps', 'delta_removed_bps'))
    ranks = {}
    for connection, lanes in enumerate(spec['paths'][:spec['foreground']]):
        for rank in range(1, len(lanes) + 1):
            prefix = f'connection_{connection}_rank_{rank}'
            ranks[connection, rank] = {field[len(prefix) + 1:]: samples for field, samples in counters.items()
                                       if field.startswith(prefix + '_')}
            ranks[connection, rank]['rx_mbps'] = throughput(f'{prefix}_rx_bytes')
            missing = required - ranks[connection, rank].keys()
            if missing:
                raise ValueError(f'Missing {prefix} fields {sorted(missing)} in {path}. '
                                 'Regenerate the redesigned evaluation results.')
        if experiment == 'B' and f'connection_{connection}_nominal_tx_bps' not in counters:
            raise ValueError(f'Missing connection_{connection}_nominal_tx_bps in {path}. '
                             'Regenerate the redesigned evaluation results.')
    return Trace(start, end, apps, links, access, ranks, counters)


def finite_mean(values, axis=0):
    values = np.asarray(values, dtype=float)
    valid = np.isfinite(values)
    count = valid.sum(axis=axis)
    total = np.where(valid, values, 0).sum(axis=axis)
    return np.divide(total, count, out=np.full(np.shape(total), np.nan), where=count > 0)


def fairness(rates):
    total = rates.sum(axis=-1)
    squares = np.square(rates).sum(axis=-1)
    maximum = rates.max(axis=-1)
    jain = np.divide(np.square(total), rates.shape[-1] * squares, out=np.full(total.shape, np.nan), where=squares > 0)
    ratio = np.divide(rates.min(axis=-1), maximum, out=np.full(total.shape, np.nan), where=maximum > 0)
    r_fair = np.divide(rates.std(axis=-1), total, out=np.full(total.shape, np.nan), where=total > 0)
    return jain, ratio, r_fair


def window(trace, left, right):
    first = np.searchsorted(trace.end, left, side='right')
    last = np.searchsorted(trace.start, right)
    bins = slice(first, last)
    widths = np.maximum(0, np.minimum(trace.end[bins], right) - np.maximum(trace.start[bins], left))
    return bins, widths


def window_average(trace, values, left, right):
    bins, weights = window(trace, left, right)
    values = values[bins]
    if values.ndim > 1:
        weights = weights[:, None]
    valid = np.isfinite(values)
    total = (np.where(valid, values, 0) * weights).sum(axis=0)
    observed = (valid * weights).sum(axis=0)
    return np.divide(total, observed, out=np.full(np.shape(total), np.nan), where=observed > 0)


def one_second_rates(trace):
    last = int(trace.end[-1])
    seconds = np.arange(last)
    starts = np.searchsorted(trace.start, seconds)
    # One-second boundaries line up with the recorder's 100 ms bins.
    bin_rates = trace.apps[:np.searchsorted(trace.start, last)]
    integral = bin_rates * (trace.end - trace.start)[:len(bin_rates), None]
    return np.add.reduceat(integral, starts, axis=0)


def settled_windows(spec, left, right):
    previous = left
    for event in spec['events']:
        if previous < min(event['down'], right):
            yield previous, min(event['down'], right)
        previous = max(left, event['up'] + 5)
    if previous < right:
        yield previous, right


def allocation_error(rates, target):
    return 100 * np.abs(rates - target).sum(axis=-1) / np.sum(target)


def correction(trace, connection, direction):
    samples = [fields[f'delta_{direction}_bps'] for (index, _), fields in trace.ranks.items()
               if index == connection]
    return np.sum(samples, axis=0) * 1e-6


def summarize(spec, trace):
    left, right = 10, spec['duration'] - 1
    if right <= left:
        raise ValueError('Plotting requires a measurement interval after the warm-up')
    steady = list(settled_windows(spec, left, right))
    periods = [end - start for start, end in steady]
    steady_rates = (np.average([window_average(trace, trace.apps, start, end) for start, end in steady],
                              weights=periods, axis=0) if periods else np.full(spec['foreground'], np.nan))
    rates = window_average(trace, trace.apps, left, right)
    startup = max(spec['starts'])
    early = window_average(trace, trace.apps, startup, min(startup + 10, right))
    second_rates = one_second_rates(trace)[left:int(right)]
    jain, ratio, r_fair = fairness(second_rates)
    target = np.asarray(spec['ideal']) if spec['ideal'] is not None else None
    row = dict(experiment=spec['experiment'], variant=spec.get('variant') or '', handover=spec['handover'],
               config=spec['config'], controller=spec['controller'], value=spec['value'], trial=spec['trial'],
               aggregate_mbps=rates.sum(), core_util_pct=100 * window_average(trace, trace.links, left, right).sum()
               / sum(spec['capacities']), mean_second_jain=finite_mean(jain),
               mean_second_ratio=finite_mean(ratio), mean_second_r_fair=finite_mean(r_fair),
               min_max_ratio=rates.min() / rates.max() if rates.max() > 0 else np.nan)
    if target is not None:
        normalised_jain, _, normalised_r_fair = fairness(second_rates / target)
        row['allocation_jain'] = finite_mean(normalised_jain)
        row['allocation_r_fair'] = finite_mean(normalised_r_fair)
        row['allocation_error_pct'] = allocation_error(rates, target)
        row['settled_allocation_error_pct'] = allocation_error(steady_rates, target)

    connections = []
    for c, rate in enumerate(rates):
        connection = dict(connection=c, goodput_mbps=rate, early_goodput_mbps=early[c],
                          settled_goodput_mbps=steady_rates[c], reference_mbps=target[c] if target is not None else np.nan)
        if spec['experiment'] == 'B':
            added = window_average(trace, correction(trace, c, 'added'), left, right)
            removed = window_average(trace, correction(trace, c, 'removed'), left, right)
            nominal = trace.counters[f'connection_{c}_nominal_tx_bps']
            connection.update(delta_added_mbps=added, delta_removed_mbps=removed, delta_net_mbps=added - removed,
                              nominal_tx_mbps=window_average(trace, nominal, left, right) * 1e-6)
            row[f'connection_{c}_delta_net_mbps'] = added - removed
        connections.append(connection)
        if c < 3:
            row[f'{"abc"[c]}_mbps'] = rate

    subflows = []
    for (c, rank), fields in trace.ranks.items():
        payload_mbps = window_average(trace, fields['rx_mbps'], left, right)
        rtt_ms = 1000 * window_average(trace, fields['rtt_s'], left, right)
        subflows.append(dict(connection=c, rank=rank, initial_link=spec['paths'][c][rank - 1] + 1,
                             tcp_payload_rx_mbps=payload_mbps, sender_rtt_ms=rtt_ms))
        if c == 0 and rank == 2:
            row['a_rank2_mbps'] = payload_mbps
        if spec['experiment'] == '3':
            row[f'connection_{c}_rank_{rank}_mbps'] = payload_mbps
            row[f'connection_{c}_rank_{rank}_rtt_ms'] = rtt_ms

    link_rows = []
    for kind, capacities, transmitted in (('core', spec['capacities'], trace.links),
                                           ('access', spec.get('access_mbps', ()), trace.access)):
        for link, capacity in enumerate(capacities):
            wire_mbps = window_average(trace, transmitted[:, link], left, right)
            link_rows.append(dict(kind=kind, link=link + 1, capacity_mbps=capacity,
                                  wire_mbps=wire_mbps, utilization_pct=100 * wire_mbps / capacity))
            if kind == 'access' and link == 0:
                row['a_access_util_pct'] = 100 * wire_mbps / capacity
    return row, connections, subflows, link_rows


def mechanism_a(spec, trace):
    release = spec['release']
    recovery_right = min(release + 5, trace.end[-1])
    rank = trace.ranks[0, 1]
    rate = rank['rx_mbps']
    lane = spec['paths'][0][0]
    capacity = spec['capacities'][lane]
    # Credit recovery only after a full second of affected subflow traffic.
    samples = round(1 / trace.end[0])
    recovered_at = np.nan
    if len(rate) >= samples:
        signed = rate * (trace.end - trace.start)
        rolling = np.convolve(signed, np.ones(samples), 'valid')
        starts = trace.start[:len(rolling)]
        ends = trace.end[samples - 1:]
        hits = np.flatnonzero((starts >= release) & np.isclose(ends - starts, 1) & (rolling >= .9 * capacity))
        if len(hits):
            recovered_at = ends[hits[0]]
    def unused_capacity(until):
        wire_mbps = window_average(trace, trace.links[:, lane], release, until)
        return max(0.0, capacity - wire_mbps) * (until - release)

    bins, _ = window(trace, release, recovery_right)
    before_bins, _ = window(trace, release - 10, release)
    reported_u = rank['u_min']
    before_u = reported_u[before_bins]
    before_u = before_u[np.isfinite(before_u)]
    after_u = reported_u[bins]
    after_u = after_u[np.isfinite(after_u)]
    row = dict(before_release_mbps=window_average(trace, rate, release - 10, release),
               after_release_mbps=window_average(trace, rate, release, recovery_right),
               recovery_s=recovered_at - release, recovered=int(np.isfinite(recovered_at)),
               unused_mbit_first5=unused_capacity(recovery_right),
               unused_mbit_to_recovery=unused_capacity(recovered_at) if np.isfinite(recovered_at) else np.nan,
               min_reported_u_before=before_u.min() if before_u.size else np.nan,
               min_reported_u_first5=after_u.min() if after_u.size else np.nan,
               bins_u_below_gate_first5=np.count_nonzero(after_u < .75))
    for name in ('omega_boost_updates', 'omega_ai_bytes', 'omega_applied_updates', 'omega_applied_bytes'):
        row[f'{name}_first5'] = rank[name][bins].sum()
    return row


def max_min_allocation(paths, capacities):
    """Progressive filling for connections that may split across their allowed links."""
    route_sets = [sum(1 << link for link in ranked_links) for ranked_links in paths]
    constraints = []
    for subset in range(1, 1 << len(capacities)):
        members = np.array([route & subset == route for route in route_sets])
        capacity = sum(rate for link, rate in enumerate(capacities) if subset & (1 << link))
        if members.any():
            constraints.append((members, capacity))
    rates = np.zeros(len(paths))
    active = np.ones(len(paths), dtype=bool)
    while active.any():
        level, index = min(((cap - rates[members & ~active].sum()) / np.count_nonzero(members & active), i)
                           for i, (members, cap) in enumerate(constraints) if (members & active).any())
        bottleneck = constraints[index][0] & active
        rates[bottleneck] = level
        active[bottleneck] = False
    return rates


DETERMINISTIC_ROLES = ('gains_link1', 'loses_link1', 'unchanged')


def route_events(spec, trace):
    events, paths_out, aligned = [], [], []
    previous = spec['paths']
    capacity = sum(spec['capacities'])
    times = np.arange(-5, 10)
    metrics = ('goodput', 'jain', 'allocation_error', 'core_util')
    deterministic = spec['variant'] == 'deterministic'
    if deterministic:
        metrics += ('gains_link1', 'loses_link1')
    for i, event in enumerate(spec['events']):
        down, up = event['down'], event['up']
        next_change = spec['events'][i + 1]['down'] if i + 1 < len(spec['events']) else trace.end[-1]
        if up > next_change:
            break
        target = max_min_allocation(event['paths'], spec['capacities'])
        previous_target = max_min_allocation(previous, spec['capacities'])
        role_rates = []
        if deterministic:
            # Follow the same rank in each role across the switch from or to Link 1.
            role_connections = []
            for routes in (event['paths'], previous):
                connection, lanes = next((c, lanes) for c, lanes in enumerate(routes) if 0 in lanes)
                role_connections.append(connection)
                role_rates.append(trace.ranks[connection, lanes.index(0) + 1]['rx_mbps'])
            unchanged, = set(range(trace.apps.shape[1])) - set(role_connections)
            role_connections.append(unchanged)
        windows = ((down - 5, down), (up, min(next_change, up + 3)),
                   (up + 5, min(next_change, up + 10)))
        labels = ('before', 'early', 'settled')
        row = dict(event=i + 1, change_s=down, forward_s=up, outage_s=up - down,
                   rtt_ms=spec['rtts'][0][0], convergence_s=np.nan)
        for label, (start, end) in zip(labels, windows):
            rates = window_average(trace, trace.apps, start, end)
            ideal = previous_target if label == 'before' else target
            second_rates = [window_average(trace, trace.apps, start + k, start + k + 1)
                            for k in range(int(np.floor(end - start + 1e-9)))]
            jain, _, r_fair = fairness(np.asarray(second_rates).reshape(-1, trace.apps.shape[1]))
            row.update({f'{label}_goodput_mbps': rates.sum(), f'{label}_jain': finite_mean(jain),
                        f'{label}_allocation_error_pct': allocation_error(rates, ideal),
                        f'{label}_core_util_pct': 100 * window_average(trace, trace.links, start, end).sum() / capacity})
            if label == 'settled':
                row['settled_mean_second_r_fair'] = finite_mean(r_fair)
                if deterministic:
                    for role, connection in zip(DETERMINISTIC_ROLES, role_connections):
                        row[f'settled_{role}_goodput_mbps'] = rates[connection]
        full_seconds = [window_average(trace, trace.apps, up + k, up + k + 1)
                        for k in range(int(np.floor(next_change - up + 1e-9)))]
        row['convergence_observable'] = len(full_seconds) >= 3
        if row['convergence_observable']:
            close = np.all(np.abs(np.asarray(full_seconds) - target) <= .1 * target, axis=1)
            sustained = np.flatnonzero(np.convolve(close, np.ones(3), 'valid') == 3)
            if len(sustained):
                row['convergence_s'] = sustained[0] + 3
        events.append(row)
        for (c, rank), fields in trace.ranks.items():
            raw = dict(event=i + 1, connection=c, rank=rank, previous_link=previous[c][rank - 1] + 1,
                       link=event['paths'][c][rank - 1] + 1, previous_fair_mbps=previous_target[c], fair_mbps=target[c])
            for label, (start, end) in zip(labels, windows):
                raw[f'{label}_subflow_mbps'] = window_average(trace, fields['rx_mbps'], start, end)
                raw[f'{label}_connection_mbps'] = window_average(trace, trace.apps[:, c], start, end)
                raw[f'{label}_link_mbps'] = window_average(trace, trace.links[:, raw['previous_link' if label == 'before' else 'link'] - 1], start, end)
            paths_out.append(raw)
        # Relative zero is forwarding resumption. Pre-event bins end before the outage.
        bins = []
        for k in times:
            start = (down if k < 0 else up) + k
            if (k >= 0 and start + 1 > next_change + 1e-9):
                bins.append((np.nan,) * len(metrics))
                continue
            rates = window_average(trace, trace.apps, start, start + 1)
            ideal = previous_target if k < 0 else target
            bins.append((rates.sum(), fairness(rates)[0], allocation_error(rates, ideal),
                         100 * window_average(trace, trace.links, start, start + 1).sum() / capacity,
                         *(window_average(trace, rank, start, start + 1) for rank in role_rates)))
        aligned.append(bins)
        previous = event['paths']
    if not aligned:
        return events, paths_out, {}
    series = finite_mean(aligned, axis=0)
    return events, paths_out, dict(zip(metrics, series.T))


GOODPUT_LABEL = 'Goodput (Mbps)'
JAIN_LABEL = "Jain's Fairness Index"
R_FAIR_LABEL = r'$1 - R_{\mathrm{fair}}$'
CORE_UTIL_LABEL = r'Core utilisation ($\%$)'
ALLOCATION_ERROR_LABEL = r'Allocation deviation ($\%$)'
CONNECTION_CURVES = (('a_mbps', 'A goodput (Mbps)'), ('b_mbps', 'B goodput (Mbps)'),
                     ('c_mbps', 'C goodput (Mbps)'))
FAIRNESS_CURVES = (('mean_second_jain', JAIN_LABEL), ('mean_second_r_fair', R_FAIR_LABEL))
ALLOCATION_FAIRNESS_CURVES = (('allocation_jain', 'Normalised Jain Index'),
                             ('allocation_r_fair', f'Normalised {R_FAIR_LABEL}'))
RTT_CURVES = (('mean_second_ratio', 'Goodput Ratio'), ('aggregate_mbps', GOODPUT_LABEL),
              ('core_util_pct', CORE_UTIL_LABEL), *FAIRNESS_CURVES)
SHUFFLE_CURVES = tuple((f'connection_{c}_delta_net_mbps', f'{name} net correction (Mbps)')
                       for c, name in enumerate('ABC'))
CURVES = {
    'A': (('before_release_mbps', 'TCP receive rate (Mbps)'),
          ('after_release_mbps', 'TCP receive rate (Mbps)'),
          ('recovery_s', 'Recovery time (s)'),
          ('unused_mbit_first5', 'Unused capacity (Mbit)')),
    'B': (*CONNECTION_CURVES, ('core_util_pct', CORE_UTIL_LABEL),
          ('allocation_error_pct', ALLOCATION_ERROR_LABEL), *SHUFFLE_CURVES),
    '1': (*CONNECTION_CURVES, ('a_rank2_mbps', 'A shared-path receive rate (Mbps)'),
          ('core_util_pct', CORE_UTIL_LABEL), *FAIRNESS_CURVES),
    '2': (*CONNECTION_CURVES, *ALLOCATION_FAIRNESS_CURVES,
          ('allocation_error_pct', ALLOCATION_ERROR_LABEL)),
    '3': RTT_CURVES,
    '4': (('aggregate_mbps', GOODPUT_LABEL), ('core_util_pct', CORE_UTIL_LABEL),
          ('allocation_error_pct', ALLOCATION_ERROR_LABEL), *FAIRNESS_CURVES,
          ('convergence_s', 'Reconvergence time (s)'), ('convergence_pct', r'Events reconverged ($\%$)')),
    '5': (*CONNECTION_CURVES[:2], ('allocation_error_pct', ALLOCATION_ERROR_LABEL),
          ('a_access_util_pct', r'A access utilisation ($\%$)'), ('core_util_pct', CORE_UTIL_LABEL),
          *ALLOCATION_FAIRNESS_CURVES),
}


def save_pdf(plt, fig, path, *, aggregate=True):
    save_figure(fig, path, aggregate=aggregate, formats=('pdf',))
    plt.close(fig)


def top_legend(ax):
    handles, labels = ax.get_legend_handles_labels()
    if handles:
        ax.legend([handle.lines[0] if hasattr(handle, 'lines') else handle for handle in handles], labels,
                  loc='lower center', bbox_to_anchor=(.5, 1.02), ncol=min(3, len(handles)),
                  fontsize='small', columnspacing=.8, handletextpad=.4)


def focus_fairness_axis(ax):
    # Include every sample and error bar, with room above 1 for markers.
    bottom = min(.9, np.floor(ax.dataLim.ymin * 10) / 10)
    ax.set_ylim(bottom, 1.005)


def cases_for(groups, controller, value, metric):
    values = np.asarray([row[metric] for row in groups.get((controller, value), ())])
    values = values[np.isfinite(values)]
    return 1 - values if metric in ('mean_second_r_fair', 'allocation_r_fair') else values


def reference_line(ax, values, ideal, metric):
    if metric in ('a_mbps', 'b_mbps', 'c_mbps') and ideal:
        index = 'abc'.index(metric[0])
        ax.plot(values, [ideal[value][index] for value in values], '--', color='0.3', label='Feasible max-min')
    if metric == 'a_rank2_mbps' and ideal:
        reference = [(200 - 2 * value) / 3 for value in values]
        ax.plot(values, reference, '--', color='0.3', label='Full-use max-min')
    if metric == 'core_util_pct' or metric == 'a_access_util_pct':
        ax.axhline(100, color='0.3', linestyle='--', label='Nominal capacity')
    if metric.endswith('_delta_net_mbps'):
        ax.axhline(0, color='0.7', linewidth=.5)


def sweep_panel(ax, xlabel, panel, groups, values, ideal):
    metric, ylabel = panel
    for controller, (_, _, name, colour) in PROTOCOLS.items():
        runs = [cases_for(groups, controller, value, metric) for value in values]
        if not any(len(series) for series in runs):
            continue
        averages = [finite_mean(series) for series in runs]
        spread = [(avg - series.min(), series.max() - avg) if len(series) else (0, 0)
                  for avg, series in zip(averages, runs)]
        ax.errorbar(values, averages, yerr=np.maximum(0, np.asarray(spread).T), color=colour,
                    marker=EVALUATION_MARKERS.get(controller, 'o'), markersize=3.5, linewidth=.5,
                    elinewidth=.65, capsize=2, label=name)
    if ax.containers:
        reference_line(ax, values, ideal, metric)
    if metric in ('mean_second_jain', 'mean_second_r_fair', 'allocation_jain', 'allocation_r_fair'):
        focus_fairness_axis(ax)
    elif metric == 'mean_second_ratio':
        ax.set_ylim(0, 1.1)
    elif metric in ('recovery_s', 'convergence_s', 'unused_mbit_first5', 'before_release_mbps', 'after_release_mbps'):
        ax.set_ylim(bottom=0)
    ax.set(xlabel=xlabel, ylabel=ylabel, xticks=values)
    ax.grid(alpha=.2)
    if ax.containers:
        top_legend(ax)
    else:
        ax.text(.5, .5, 'No observed values', ha='center', transform=ax.transAxes, fontsize='small')


def sweep_plot(plt, output, number, groups, specs, *, panels=None, filename='summary'):
    panels = CURVES[number] if panels is None else panels
    values = sorted({value for _, value in groups})
    ideal = {spec['value']: spec['ideal'] for spec in specs if spec['ideal'] is not None}
    xlabel = SWEEP_LABELS[number]
    columns = min(2, len(panels))
    rows = (len(panels) + columns - 1) // columns
    size = (RTT_SIZE[0] * columns, (RTT_SIZE[1] + 1.25) * rows)
    fig, axes = plt.subplots(rows, columns, figsize=size, layout='constrained', squeeze=False)
    for ax, panel in zip(axes.flat, panels):
        sweep_panel(ax, xlabel, panel, groups, values, ideal)
        single, single_ax = plt.subplots(figsize=RTT_SIZE)
        sweep_panel(single_ax, xlabel, panel, groups, values, ideal)
        save_pdf(plt, single, output / f'{filename}_{panel[0]}')
    for ax in list(axes.flat)[len(panels):]:
        ax.remove()
    save_pdf(plt, fig, output / filename)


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
                    x, y = np.mean(pairs, axis=0)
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


def add_trial_ellipse(ax, points, centre, colour):
    from matplotlib.patches import Ellipse

    if len(points) > 1 and np.any(np.ptp(points, axis=0) > 0):
        variances, axes = np.linalg.eigh(np.cov(points, rowvar=False))
        height, width = 2 * np.sqrt(np.maximum(variances, 0))
        angle = np.degrees(np.arctan2(axes[1, 1], axes[0, 1]))
        ax.add_patch(Ellipse(centre, width, height, angle=angle, facecolor=colour,
                             edgecolor=colour, alpha=.25, linewidth=.7))


def route_fairness_goodput_plots(plt, output, groups, variant):
    from matplotlib.ticker import MaxNLocator

    markers = {'Omega': 'h', 'OmegaStartup': 'P', 'OmegaPlus': 'P', 'OrbUncoupled': 'D', 'LeoCCUncoupled': 'x', 'SaTCPUncoupled': 'v',
               'OLIA': 's', 'BALIA': '^'}
    populations = defaultdict(dict)
    for (controller, value), trials in groups.items():
        points = [(1 - row['settled_mean_second_r_fair'], row['settled_goodput_mbps']) for row in trials]
        points = np.asarray(points).reshape(-1, 2)
        valid = points[np.isfinite(points).all(axis=1)]
        if len(valid):
            populations[value][controller] = valid

    def draw(ax, population):
        for controller, points in population.items():
            _, _, name, colour = PROTOCOLS[controller]
            centre = points.mean(axis=0)
            add_trial_ellipse(ax, points, centre, colour)
            ax.plot(*centre, marker=markers[controller], markersize=6, linestyle='none',
                    color=colour, label=name)
        ax.xaxis.set_major_locator(MaxNLocator(nbins=5))
        ax.yaxis.set_major_locator(MaxNLocator(nbins=4))
        ax.grid(alpha=.2)

    def legend(fig, axes):
        handles = {handle.get_label(): handle for ax in axes for handle in ax.lines}
        fig.legend(handles.values(), handles.keys(), loc='upper center', ncol=len(handles),
                   fontsize='small', columnspacing=1.1, handletextpad=.4)

    ylabel = 'Aggregate goodput (Mb/s)'
    for value, population in sorted(populations.items()):
        fig, ax = plt.subplots(figsize=(6.5, 2.7))
        fig.subplots_adjust(top=.8, bottom=.21)
        draw(ax, population)
        ax.set(xlabel=R_FAIR_LABEL, ylabel=ylabel, xlim=(min(.98, ax.get_xlim()[0]), 1.005))
        legend(fig, [ax])
        filename = f'goodput_r_fair_{value}' if variant == 'random' else 'goodput_r_fair'
        save_pdf(plt, fig, output / filename)

    if len(populations) > 1:
        columns = min(3, len(populations))
        rows = (len(populations) + columns - 1) // columns
        fig, axes = plt.subplots(rows, columns, figsize=(3.2 * columns, 2.05 * rows + .55),
                                 sharex=True, sharey=True, squeeze=False)
        fig.subplots_adjust(left=.09, right=.98, bottom=.15, top=.86, wspace=.22, hspace=.45)
        for ax, (value, population) in zip(axes.flat, sorted(populations.items())):
            draw(ax, population)
            ax.set_title(f'{value} connections')
            ax.tick_params(labelbottom=True)
        for ax in list(axes.flat)[len(populations):]:
            ax.remove()
        axes[0, 0].set_xlim(min(.98, axes[0, 0].get_xlim()[0]), 1.005)
        fig.supxlabel(R_FAIR_LABEL, y=.035)
        fig.supylabel(ylabel, x=.015)
        legend(fig, fig.axes)
        save_pdf(plt, fig, output / 'goodput_r_fair')


def deterministic_connection_goodput_plot(plt, output, groups):
    from matplotlib.lines import Line2D
    from matplotlib.ticker import MaxNLocator

    markers = ('^', 'o', '+')
    role_labels = ('Gains private link', 'Loses private link', 'Routes stay the same')
    fields = ('settled_mean_second_r_fair', *(f'settled_{role}_goodput_mbps' for role in DETERMINISTIC_ROLES))
    fig, ax = plt.subplots(figsize=(6.5, 3.05))
    fig.subplots_adjust(top=.74, bottom=.19)
    controller_handles = []
    for (controller, _), trials in groups.items():
        samples = np.asarray([[row[field] for field in fields] for row in trials]).reshape(-1, len(fields))
        samples = samples[np.isfinite(samples).all(axis=1)]
        if not len(samples):
            continue
        _, _, name, colour = PROTOCOLS[controller]
        controller_handles.append(Line2D([], [], color=colour, linewidth=2, label=name))
        for column, marker in enumerate(markers, start=1):
            points = np.column_stack((1 - samples[:, 0], samples[:, column]))
            centre = points.mean(axis=0)
            add_trial_ellipse(ax, points, centre, colour)
            ax.plot(*centre, color=colour, marker=marker, markerfacecolor='none',
                    markersize=6, markeredgewidth=1.1, linestyle='none')

    if not controller_handles:
        plt.close(fig)
        return
    ax.set(xlabel=R_FAIR_LABEL, ylabel='Connection goodput (Mb/s)', xlim=(min(.98, ax.get_xlim()[0]), 1.005))
    ax.xaxis.set_major_locator(MaxNLocator(nbins=5))
    ax.yaxis.set_major_locator(MaxNLocator(nbins=4))
    ax.grid(alpha=.2)
    fig.legend(handles=controller_handles, loc='upper center', ncol=len(controller_handles),
               fontsize='small', columnspacing=1.1, handletextpad=.4)
    role_handles = [Line2D([], [], color='0.25', marker=marker, markerfacecolor='none',
                           linestyle='none', label=label) for marker, label in zip(markers, role_labels)]
    fig.legend(handles=role_handles, loc='upper center', bbox_to_anchor=(.5, .9),
               ncol=len(role_handles), fontsize='small', columnspacing=1.1, handletextpad=.4)
    save_pdf(plt, fig, output / 'connection_goodput_r_fair')


def trace_panels(plt, output, panels, series, prefix, bounds, xlabel, reference):
    def draw(ax, metric, ylabel):
        for controller, (time, fields) in series.items():
            _, _, label, colour = PROTOCOLS[controller]
            if metric in fields and np.isfinite(fields[metric]).any():
                ax.plot(time, fields[metric], color=colour, label=label)
        for axis, value, label in reference.get(metric, ()):
            line = ax.axvline if axis == 'x' else ax.axhline
            line(value, color='0.4', linestyle=':', label=label)
        ax.set(xlabel=xlabel, ylabel=ylabel, xlim=bounds)
        ax.grid(alpha=.2)
        if metric == 'jain':
            focus_fairness_axis(ax)
        if ax.get_legend_handles_labels()[0]:
            ax.legend(ncol=3, fontsize='small')

    rows = len(panels)
    fig, axes = plt.subplots(rows, 1, figsize=(TRACE_SIZE[0], TRACE_SIZE[1] * rows),
                             sharex=True, layout='constrained', squeeze=False)
    for ax, (metric, label) in zip(axes.flat, panels):
        draw(ax, metric, label)
        single, single_ax = plt.subplots(figsize=TRACE_SIZE, layout='constrained')
        draw(single_ax, metric, label)
        save_pdf(plt, single, output / f'{prefix}_{metric}', aggregate=False)
    save_pdf(plt, fig, output / prefix, aggregate=False)


def mechanism_a_traces(plt, output, value, reports):
    panels = (('goodput', GOODPUT_LABEL), ('affected_rx', 'Affected subflow receive rate (Mbps)'),
              ('unused', 'Unused link capacity (Mbps)'), ('u', 'Minimum reported U'),
              ('boost', 'Committed Omega increase (bytes per bin)'), ('cwnd', 'Congestion window (kB)'))
    release = reports[0].spec['release']
    series = {}
    for controller in dict.fromkeys(report.spec['controller'] for report in reports):
        samples = defaultdict(list)
        for report in reports:
            if report.spec['controller'] != controller:
                continue
            trace = report.trace
            rank = trace.ranks[0, 1]
            time = .5 * (trace.start + trace.end)
            lane = report.spec['paths'][0][0]
            capacity = report.spec['capacities'][lane]
            samples['goodput'].append(trace.apps[:, 0])
            samples['affected_rx'].append(rank['rx_mbps'])
            samples['unused'].append(np.maximum(0, capacity - trace.links[:, lane]))
            for metric, field in (('u', 'u_min'), ('boost', 'omega_applied_bytes'), ('cwnd', 'cwnd_bytes')):
                samples[metric].append(rank[field] / 1000 if metric == 'cwnd' else rank[field])
        series[controller] = time, {metric: finite_mean(data) for metric, data in samples.items()}
    reference = {metric: [('x', release, 'Background ends')] for metric, _ in panels}
    reference['u'].append(('y', .75, 'Omega gate'))
    bounds = release - 10, min(release + 15, reports[0].spec['duration'])
    trace_panels(plt, output, panels, series, f'trace_{value}', bounds, 'Time (s)', reference)


def event_traces(plt, output, value, reports):
    panels = (('goodput', GOODPUT_LABEL), ('jain', JAIN_LABEL), ('core_util', CORE_UTIL_LABEL),
              ('allocation_error', ALLOCATION_ERROR_LABEL))
    roles = ()
    if reports[0].spec['variant'] == 'deterministic':
        roles = (('gains_link1', 'Receive rate, rank moving onto Link 1 (Mbps)'),
                 ('loses_link1', 'Receive rate, rank moving off Link 1 (Mbps)'))
    traces = {}
    for controller in dict.fromkeys(report.spec['controller'] for report in reports):
        common = [report.aligned for report in reports if report.spec['controller'] == controller and report.aligned]
        if common:
            traces[controller] = np.arange(-5, 10) + .5, {
                metric: finite_mean([series[metric] for series in common]) for metric, _ in panels + roles}
    if traces:
        reference = {metric: [('x', 0, 'Forwarding resumes')] for metric, _ in panels + roles}
        trace_panels(plt, output, panels, traces, f'event_trace_{value}', (-5, 10),
                     'Time relative to forwarding resumption (s)', reference)
        if roles:
            trace_panels(plt, output, roles, traces, f'event_redistribution_{value}', (-5, 10),
                         'Time relative to forwarding resumption (s)', reference)


def rtt_subflow_plots(plt, output, groups, specs):
    rx = []
    rtt = []
    for c, name in enumerate('AB'):
        for rank in (1, 2):
            key = f'connection_{c}_rank_{rank}'
            rx.append((f'{key}_mbps', f'{name} path {rank} receive rate (Mbps)'))
            rtt.append((f'{key}_rtt_ms', f'{name} path {rank} measured RTT (ms)'))
    sweep_plot(plt, output, '3', groups, specs, panels=rx, filename='subflow_rates')
    sweep_plot(plt, output, '3', groups, specs, panels=rtt, filename='subflow_rtt')


def tagged_rows(reports, attribute):
    for report in reports:
        for row in getattr(report, attribute):
            yield {**{key: report.summary[key] for key in ('config', 'controller', 'value', 'trial')}, **row}


def write_csv(path, rows):
    rows = list(rows)
    if not rows:
        return
    fields = dict.fromkeys(key for row in rows for key in row)
    with path.open('w', encoding='utf-8', newline='') as target:
        writer = csv.DictWriter(target, fieldnames=list(fields))
        writer.writeheader()
        writer.writerows(rows)


def load_report(root, spec):
    trace = read_run(root, spec)
    summary, connections, subflows, links = summarize(spec, trace)
    events, event_subflows, aligned = [], [], {}
    number = spec['experiment']
    if number == 'A':
        summary.update(mechanism_a(spec, trace))
    if number == '4':
        events, event_subflows, aligned = route_events(spec, trace)
        summary.update(convergence_s=finite_mean([row['convergence_s'] for row in events]),
                       convergence_pct=100 * finite_mean([np.isfinite(row['convergence_s']) for row in events
                                                         if row['convergence_observable']]),
                       allocation_error_pct=finite_mean([row['settled_allocation_error_pct'] for row in events]),
                       settled_goodput_mbps=finite_mean([row['settled_goodput_mbps'] for row in events]),
                       settled_mean_second_r_fair=finite_mean([row['settled_mean_second_r_fair'] for row in events]))
        if spec['variant'] == 'deterministic':
            for role in DETERMINISTIC_ROLES:
                field = f'settled_{role}_goodput_mbps'
                summary[field] = finite_mean([row[field] for row in events])
    return Report(spec, trace if number in ('A', '6') else None, summary, connections, subflows, links,
                  events, event_subflows, aligned)


def bandwidth_epochs(spec, trace):
    starts = [dict(up=0, down=0, capacities=spec['capacities']), *spec['events']]
    stops = [event['down'] for event in spec['events']] + [spec['duration']]
    for epoch, (event, stop) in enumerate(zip(starts, stops)):
        capacity = event['capacities'][0]
        left = event['up'] + 5 if epoch else 10
        right = min(stop, left + 5)
        row = dict(epoch=epoch, down_s=event['down'], up_s=event['up'], next_down_s=stop,
                   value=capacity, link_1_capacity_mbps=capacity, controller=spec['controller'], trial=spec['trial'],
                   config=spec['config'])
        if right - left >= 1:
            rates = window_average(trace, trace.apps, left, right)
            second_rates = [window_average(trace, trace.apps, left + offset, left + offset + 1)
                            for offset in range(math.floor(right - left + 1e-9))]
            jain, ratio, r_fair = fairness(np.asarray(second_rates))
            wire = window_average(trace, trace.links, left, right)
            row.update(measure_start_s=left, measure_end_s=right, a_mbps=rates[0], b_mbps=rates[1],
                       c_mbps=rates[2], aggregate_mbps=rates.sum(),
                       a_rank2_mbps=window_average(trace, trace.ranks[0, 2]['rx_mbps'], left, right),
                       core_util_pct=100 * wire.sum() / sum(event['capacities']),
                       mean_second_jain=finite_mean(jain), mean_second_ratio=finite_mean(ratio),
                       mean_second_r_fair=finite_mean(r_fair),
                       allocation_error_pct=allocation_error(rates, np.full(3, (capacity + 200) / 3)))
            for link, (rate, limit) in enumerate(zip(wire, event['capacities']), 1):
                row[f'link_{link}_wire_mbps'] = rate
                row[f'link_{link}_util_pct'] = 100 * rate / limit
            for (connection, rank), fields in trace.ranks.items():
                row[f'connection_{connection}_rank_{rank}_mbps'] = window_average(trace, fields['rx_mbps'], left, right)
        yield row


def plot_dynamic_bandwidth(plt, output, root, specs):
    rows = []
    per_trial = defaultdict(list)
    timelines = defaultdict(list)
    for spec in specs:
        trace = read_run(root, spec)
        for row in bandwidth_epochs(spec, trace):
            rows.append(row)
            if 'measure_start_s' in row:
                per_trial[row['controller'], row['value'], row['trial']].append(row)
        timelines[spec['controller']].append(one_second_rates(trace))
    write_csv(output / 'bandwidth_epochs.csv', rows)
    groups = defaultdict(list)
    panels = (*CURVES['1'], ('aggregate_mbps', GOODPUT_LABEL), ('allocation_error_pct', ALLOCATION_ERROR_LABEL))
    for (controller, capacity, trial), epochs in per_trial.items():
        summary = {metric: finite_mean([epoch[metric] for epoch in epochs]) for metric, _ in panels}
        groups[controller, capacity].append(dict(summary, controller=controller, value=capacity, trial=trial))
    write_csv(output / 'runs.csv', [row for trials in groups.values() for row in trials])
    references = [dict(value=capacity, ideal=[(capacity + 200) / 3] * 3)
                  for capacity in sorted({capacity for _, capacity in groups})]
    series = {}
    for controller, trials in timelines.items():
        rates = finite_mean(trials)
        series[controller] = np.arange(len(rates)) + .5, dict(a_mbps=rates[:, 0], aggregate_mbps=rates.sum(axis=1))
    duration = specs[0]['duration']
    changes = [('x', event['down'], None) for event in specs[0]['events']]
    with plot_style(aggregate=True):
        sweep_plot(plt, output, '1', groups, references, panels=panels)
        trace_panels(plt, output, (CONNECTION_CURVES[0], ('aggregate_mbps', GOODPUT_LABEL)),
                     series, 'bandwidth_change', (0, duration), 'Time (s)',
                     {'a_mbps': changes, 'aggregate_mbps': changes})


def plot_pareto(plt, output, reports):
    metrics = {
        'blue_goodput': 'Blue goodput (Mbps)',
        'red_goodput': 'Red goodput (Mbps)',
        'aggregate_goodput': 'Aggregate goodput (Mbps)',
        'red_added_path': r'Red $X \to T$ TCP payload (Mbps)',
        'link_x_utilisation': 'Link X utilisation (%)',
        'link_t_utilisation': 'Link T utilisation (%)',
    }
    traces = defaultdict(list)
    phases = []
    join = reports[0].spec['join']
    duration = reports[0].spec['duration']
    edges = np.r_[np.arange(0, duration, 1), duration]
    for report in reports:
        spec, trace = report.spec, report.trace
        blue_count = spec['value']
        red_added = np.sum([trace.ranks[c, 2]['rx_mbps'] for c in range(blue_count, spec['foreground'])], axis=0)
        values = np.column_stack([trace.apps[:, :blue_count].sum(axis=1), trace.apps[:, blue_count:].sum(axis=1),
                                  trace.apps.sum(axis=1), red_added, 100 * trace.links / spec['capacities']])
        traces[spec['controller']].append([window_average(trace, values, left, right)
                                          for left, right in zip(edges[:-1], edges[1:])])
        for phase, left, right in (('before', 10, join), ('after', join + 5, duration - 1)):
            row = dict(config=spec['config'], controller=spec['controller'], trial=spec['trial'],
                       phase=phase, start_s=left, end_s=right)
            row.update(zip(metrics, window_average(trace, values, left, right)))
            phases.append(row)
    write_csv(output / 'pareto_phases.csv', phases)
    for controller in traces:
        traces[controller] = finite_mean(traces[controller])
    line_styles = {'Alpha': '-.', 'Delta': ':', 'OmegaNonEdgeDisjoint': '--'}
    for index, (filename, ylabel) in enumerate(metrics.items()):
        fig, ax = plt.subplots(figsize=(6, 3.1), layout='constrained')
        for controller, averages in traces.items():
            _, _, label, colour = PROTOCOLS[controller]
            ax.stairs(averages[:, index], edges, baseline=None, color=colour,
                      linestyle=line_styles.get(controller, '-'), label=label)
        ax.axvline(join, color='0.4', linestyle=':', linewidth=.8, label='Red adds second path')
        if filename == 'aggregate_goodput':
            ax.axhline(sum(reports[0].spec['capacities']), color='0.4', linestyle='--', linewidth=.8,
                       label='Core capacity bound')
        ax.set(xlabel='Time (s)', ylabel=ylabel, xlim=(0, duration), ylim=(0, None))
        ax.grid(alpha=.2)
        top_legend(ax)
        save_pdf(plt, fig, output / filename)


def plot(root, specs):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    output = SIM_DIR / 'plots' / 'evaluation' / root.relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    if specs[0]['variant'] == 'dynamic':
        plot_dynamic_bandwidth(plt, output, root, specs)
        print(f'Plots and summaries: {output}', flush=True)
        return
    reports = [load_report(root, spec) for spec in specs]
    number = specs[0]['experiment']
    groups = defaultdict(list)
    by_value = defaultdict(list)
    for report in reports:
        groups[report.spec['controller'], report.spec['value']].append(report.summary)
        by_value[report.spec['value']].append(report)
    write_csv(output / 'runs.csv', [report.summary for report in reports])
    for table in ('connections', 'subflows', 'links', 'events', 'event_subflows'):
        write_csv(output / f'{table}.csv', tagged_rows(reports, table))
    with plot_style(aggregate=True):
        if number == '6':
            plot_pareto(plt, output, reports)
            print(f'Plots and summaries: {output}', flush=True)
            return
        sweep_plot(plt, output, number, groups, specs)
        if number == 'B':
            fairness_goodput_plots(plt, output, groups)
        if number == '3':
            rtt_subflow_plots(plt, output, groups, specs)
        if number == '4':
            variant = specs[0]['variant']
            route_fairness_goodput_plots(plt, output, groups, variant)
            if variant == 'deterministic':
                deterministic_connection_goodput_plot(plt, output, groups)
        for value, value_reports in sorted(by_value.items()):
            if number == 'A':
                mechanism_a_traces(plt, output, value, value_reports)
            if number == '4':
                event_traces(plt, output, value, value_reports)
    if number == 'A':
        omega = [report.summary for report in reports if report.spec['controller'] == 'Omega']
        if omega:
            below_gate = sum(row['bins_u_below_gate_first5'] > 0 for row in omega)
            boosted = sum(row['omega_applied_updates_first5'] > 0 for row in omega)
            print(f'Experiment A: in the first 5 s after background removal, affected subflow U was below '
                  f'the gate in {below_gate}/{len(omega)} trials and a boost was committed in '
                  f'{boosted}/{len(omega)} trials.', flush=True)
    print(f'Plots and summaries: {output}', flush=True)
