"""Summarise the path and attachment samples without replaying the network."""

import csv
import gzip
import json
import math

import numpy as np

from runExperimentPathAvailability import BANDS, write_csv


RTT_BUDGET_MS = 20
COMPLETE_PATH_COUNT = 10
STATES = {'offline': 0, 'unreachable': 1, 'direct': 2, 'core': 3}
STYLES = (('#176498', 'o'), ('#008060', 's'), ('#BA581F', '^'))
REGION_BY_SITE_REGION = {
    'North America': 'Americas',
    'Latin America': 'Americas',
    'Europe': 'Europe',
    'East Asia and Pacific': 'Asia–Pacific',
    'West and South Asia': 'Asia–Pacific',
    'Africa': 'Africa',
}
SELECTED_REGIONS = ('Within Americas', 'Within Europe', 'Within Asia–Pacific',
                    'Americas ↔ Europe', 'Asia–Pacific ↔ Europe')


def load_samples(root, study):
    duration, pairs, k = (study[key] for key in ('duration_s', 'pair_count', 'k'))
    counts = np.zeros((duration, pairs), dtype=np.uint8)
    states = np.zeros_like(counts)
    overhead = np.full((duration, pairs, k), np.nan, dtype=np.float32)
    shortest_rtts = np.full((duration, pairs), np.nan)
    sample_times = np.empty(duration)
    expected = ['time_s', 'pair_id', 'state', 'path_count', 'shortest_rtt_ms',
                *(f'rank{rank}_rtt_ms' for rank in range(1, k + 1))]
    with gzip.open(root / 'samples.csv.gz', 'rt', encoding='utf-8', newline='') as source:
        reader = csv.reader(source)
        if next(reader, None) != expected:
            raise ValueError('Unexpected path availability sample columns')
        rows = 0
        for row in reader:
            second, pair_id = divmod(rows, pairs)
            if second >= duration or len(row) != len(expected) or int(row[1]) != pair_id:
                raise ValueError(f'Missing or out-of-order path sample at second {second}, pair {pair_id}')
            time = float(row[0])
            if (not math.isfinite(time) or abs(time - (second + study['sample_offset_s'])) > 1e-5 or
                    (pair_id and time != sample_times[second])):
                raise ValueError(f'Missing or out-of-order path sample at second {second}, pair {pair_id}')
            if pair_id == 0:
                sample_times[second] = time
            count = int(row[3])
            state = STATES[row[2]]
            if (not 0 <= count <= k or bool(count) != (state >= STATES['direct']) or
                    (state == STATES['direct'] and count != 1) or any(row[5 + count:])):
                raise ValueError(f'Invalid rank count at second {second}, pair {pair_id}')
            counts[second, pair_id] = count
            states[second, pair_id] = state
            if count:
                shortest = float(row[4])
                ranked = [float(value) for value in row[5:5 + count]]
                if (not math.isfinite(shortest) or shortest < 0 or
                        any(not math.isfinite(value) or value + 1e-6 < shortest for value in ranked) or
                        any(first > second for first, second in zip(ranked, ranked[1:]))):
                    raise ValueError(f'Invalid RTTs at second {second}, pair {pair_id}')
                overhead[second, pair_id, :count] = np.maximum(0, np.asarray(ranked) - shortest)
                shortest_rtts[second, pair_id] = shortest
            elif row[4]:
                raise ValueError(f'Unexpected RTT at second {second}, pair {pair_id}')
            rows += 1
        if rows != duration * pairs:
            raise ValueError(f'Incomplete run. Expected {duration * pairs:,} path samples, read {rows:,}')
    return counts, states, overhead, shortest_rtts, sample_times


def terminal_outages(root, duration, site_count):
    outages = [[] for _ in range(site_count)]
    down_since = [None] * site_count
    current = [-2] * site_count
    last_time = 0.
    with (root / 'attachments.csv').open(encoding='utf-8', newline='') as source:
        for row in csv.DictReader(source):
            site, old, new = (int(row[key]) for key in ('site_id', 'old_satellite', 'new_satellite'))
            time = float(row['time_s'])
            if (not 0 <= site < site_count or not last_time <= time <= duration or current[site] != old or
                    new < -1 or new == old or (old == -2 and time != 0)):
                raise ValueError(f'Invalid attachment transition {row}')
            current[site] = new
            last_time = time
            if new == -1:
                down_since[site] = time
            elif down_since[site] is not None:
                outages[site].append((down_since[site], time))
                down_since[site] = None
    if -2 in current:
        raise ValueError('Some terminals are missing their initial attachment state')
    for site, start in enumerate(down_since):
        if start is not None:
            outages[site].append((start, duration))
    return outages


def connected_seconds(duration, first_outages, second_outages):
    """Subtract the union of both endpoints' actual outages from each second."""
    merged = []
    for start, end in sorted([*first_outages, *second_outages]):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        elif start < end:
            merged.append((start, end))
    result = np.ones(duration)
    for start, end in merged:
        seconds = np.arange(int(start), math.ceil(end))
        result[seconds] -= np.minimum(end, seconds + 1) - np.maximum(start, seconds)
    return np.clip(result, 0, 1)


def handover_sample_mask(sample_times, states, outages, sources, destinations, duration, sample_interval):
    """Find offline observations followed by a saved check after a brief outage."""
    brief = np.zeros((len(sample_times), len(outages)), dtype=bool)
    other = np.zeros_like(brief)
    for site, site_outages in enumerate(outages):
        for start, end in site_outages:
            first, stop = sample_times.searchsorted([start, end])
            # Initial and unfinished outages have no observed break-and-reconnect cycle.
            during = brief if 0 < start < end < duration and end - start <= sample_interval else other
            during[first:stop, site] = True

    # Both endpoints must be attached at the following check. Longer coverage gaps stay offline.
    return ((states[:-1] == STATES['offline']) & (states[1:] != STATES['offline']) &
            (brief[:-1, sources] | brief[:-1, destinations]) &
            ~(other[:-1, sources] | other[:-1, destinations]))


def summarize_complete_rtt(counts, overhead):
    # Filter pair-seconds once so every rank uses the same observations.
    cohort = overhead[counts >= COMPLETE_PATH_COUNT, :COMPLETE_PATH_COUNT]
    if len(cohort):
        median, p95 = np.percentile(cohort, [50, 95], axis=0)
    else:
        median, p95 = np.full((2, COMPLETE_PATH_COUNT), np.nan)
    return [dict(rank=rank, samples=len(cohort), median_overhead_ms=middle, p95_overhead_ms=tail)
            for rank, (middle, tail) in enumerate(zip(median, p95), 1)]


def regional_groups(root, site_count, sources, destinations):
    with (root / 'sites.csv').open(encoding='utf-8', newline='') as source:
        sites = list(csv.DictReader(source))
    if sorted(int(site['site_id']) for site in sites) != list(range(site_count)):
        raise ValueError('Site list does not match the path availability run')
    regions = {int(site['site_id']): REGION_BY_SITE_REGION[site['region']] for site in sites}
    pair_regions = [tuple(sorted((regions[first], regions[second]))) for first, second in zip(sources, destinations)]
    groups = {}
    for first, second in sorted(set(pair_regions)):
        label = f'Within {first}' if first == second else f'{first} ↔ {second}'
        groups[label] = np.array([pair == (first, second) for pair in pair_regions])
    return groups


def study_summary(root, output):
    study = json.loads((root / 'study.json').read_text(encoding='utf-8'))
    with (root / 'pairs.csv').open(encoding='utf-8', newline='') as source:
        pairs = list(csv.DictReader(source))
    if len(pairs) != study['pair_count'] or [int(row['pair_id']) for row in pairs] != list(range(len(pairs))):
        raise ValueError('Pair list does not match the path samples')
    duration = study['duration_s']
    ranks = np.arange(1, study['k'] + 1)
    counts, states, overhead, shortest_rtts, sample_times = load_samples(root, study)
    outages = terminal_outages(root, duration, study['site_count'])
    sources, destinations = (np.array([int(row[key]) for row in pairs]) for key in ('source', 'destination'))
    connected = np.column_stack([connected_seconds(duration, outages[first], outages[second])
                                 for first, second in zip(sources, destinations)])
    replacements = handover_sample_mask(sample_times, states, outages, sources, destinations, duration,
                                        study['sample_interval_s'])
    seconds, pair_ids = replacements.nonzero()
    available_counts = counts.copy()
    available_counts[seconds, pair_ids] = counts[seconds + 1, pair_ids]
    qualified = (overhead <= RTT_BUDGET_MS).sum(axis=-1)
    qualified[seconds, pair_ids] = qualified[seconds + 1, pair_ids]
    direct = states == STATES['direct']
    direct[seconds, pair_ids] = direct[seconds + 1, pair_ids]
    different_satellites = (states == STATES['core']) | (states == STATES['unreachable'])
    different_satellites[seconds, pair_ids] = different_satellites[seconds + 1, pair_ids]
    bands = {band: np.array([row['band'] == band for row in pairs]) for band in BANDS}
    atlantic = np.array([row['atlantic'] == '1' for row in pairs])
    groups = {'All sampled': np.ones(len(pairs), dtype=bool), **bands, 'North America–Europe': atlantic}
    regions = regional_groups(root, study['site_count'], sources, destinations)

    periods = [(0, duration)]
    if duration > 1500:
        periods.extend((start, min(duration, start + 1500)) for start in range(0, duration, 1500))
    availability = []
    regional_availability = []
    for start, end in periods:
        period_groups = groups | regions if (start, end) == (0, duration) else groups
        for label, mask in period_groups.items():
            if not mask.any():
                continue
            connected_time = connected[start:end, mask]
            n = connected_time.size  # All pair-seconds, including unavailable time.
            attachment_pct = 100 * connected_time.sum() / n
            direct_pct = 100 * direct[start:end, mask].sum() / n
            group_counts = available_counts[start:end, mask]
            group_qualified = qualified[start:end, mask]
            rows = regional_availability if label in regions else availability
            if label in regions:
                eligible = different_satellites[start:end, mask]
                totals_by_pair = eligible.sum(axis=0)
                eligible_pairs = totals_by_pair > 0
                eligible_seconds = int(totals_by_pair.sum())
            for rank in ranks:
                has_paths = group_counts >= rank
                budget = (group_qualified >= rank).sum()
                row = dict(group=label, start_s=start, end_s=end, k=rank, pairs=int(mask.sum()),
                           pair_seconds=n, attachment_available_pct=attachment_pct,
                           direct_same_satellite_pct=direct_pct,
                           path_available_pct=100 * has_paths.mean(),
                           within_rtt_budget_pct=100 * budget / n)
                if label in regions:
                    row['between_pair_sd_pct'] = 100 * has_paths.mean(axis=0).std()
                    available_by_pair = (has_paths & eligible).sum(axis=0)
                    rates = available_by_pair[eligible_pairs] / totals_by_pair[eligible_pairs]
                    row.update(different_satellite_pairs=int(eligible_pairs.sum()),
                               different_satellite_pair_seconds=eligible_seconds,
                               different_satellite_path_available_pct=(
                                   100 * available_by_pair.sum() / eligible_seconds if eligible_seconds else np.nan),
                               different_satellite_between_pair_sd_pct=100 * rates.std() if rates.size else np.nan)
                rows.append(row)
    write_csv(output / 'availability.csv', availability)
    write_csv(output / 'regional_availability.csv', regional_availability)

    rtt_rows, regional_rtt = [], []
    for label, mask in (groups | regions).items():
        if not mask.any():
            continue
        rows = regional_rtt if label in regions else rtt_rows
        group_shortest = shortest_rtts[:, mask] if label in regions else None
        for rank in ranks:
            values = overhead[:, mask, rank - 1]
            available = np.isfinite(values)
            values = values[available]
            median, p95 = np.percentile(values, [50, 95]) if values.size else (np.nan, np.nan)
            row = dict(group=label, rank=rank, samples=values.size,
                       median_overhead_ms=median, p95_overhead_ms=p95)
            if group_shortest is not None:
                shortest = group_shortest[available]
                rank_rtt = shortest + values
                row['median_shortest_rtt_ms'] = np.median(shortest) if shortest.size else np.nan
                row['median_rank_rtt_ms'] = np.median(rank_rtt) if rank_rtt.size else np.nan
                row['mean_shortest_rtt_ms'] = shortest.mean() if shortest.size else np.nan
                row['mean_rank_rtt_ms'] = rank_rtt.mean() if rank_rtt.size else np.nan
                row['rank_rtt_sd_ms'] = rank_rtt.std() if rank_rtt.size else np.nan
                row['overhead_variance_ms2'] = values.var(dtype=np.float64) if values.size else np.nan
            rows.append(row)
    write_csv(output / 'rank_rtt.csv', rtt_rows)
    write_csv(output / 'regional_rank_rtt.csv', regional_rtt)
    complete_rtt = summarize_complete_rtt(counts, overhead)
    write_csv(output / 'rank_rtt_all_10_paths.csv', complete_rtt)
    full_availability = [row for row in availability if row['start_s'] == 0 and row['end_s'] == duration]
    return ranks, full_availability, rtt_rows, complete_rtt, regional_availability, regional_rtt


def plot_regions(plt, output, ranks, availability, rtt):
    groups = sorted({row['group'] for row in availability}, key=lambda group: (not group.startswith('Within '), group))
    selected = [group for group in SELECTED_REGIONS if group in groups]
    markers = ('o', 's', '^', 'D', 'v', 'P', 'X', 'h', '<', '>')
    series = {group: [row for row in availability if row['group'] == group] for group in groups}
    styles = {
        group: dict(color=plt.get_cmap('tab10')(index), marker=markers[index],
                    linestyle='-' if group.startswith('Within ') else '--', linewidth=1.3,
                    markersize=4, label=f"{group} ({series[group][0]['pairs']} pairs)")
        for index, group in enumerate([*selected, *(group for group in groups if group not in selected)])
    }

    def format_axis(axis):
        axis.set(xticks=ranks, xlim=(.65, ranks[-1] + .35))
        axis.grid(axis='y', alpha=.24)
        axis.spines[['top', 'right']].set_visible(False)

    for plotted, filename, different_only in ((groups, 'regional_path_availability', False),
                                              (selected, 'regional_path_availability_selected', True)):
        if not plotted:
            continue
        fig, ax = plt.subplots(figsize=(7.5, 4.5), layout='constrained')
        shifts = np.linspace(-.23, .23, len(plotted)) if len(plotted) > 1 else [0]
        for group, shift in zip(plotted, shifts):
            prefix = 'different_satellite_' if different_only else ''
            mean = np.array([row[f'{prefix}path_available_pct'] for row in series[group]])
            sd = np.array([row[f'{prefix}between_pair_sd_pct'] for row in series[group]])
            errors = [np.minimum(mean, sd), np.minimum(100 - mean, sd)]
            style = styles[group]
            if different_only:
                pairs = series[group][0]['different_satellite_pairs']
                style = {**style, 'label': f'{group} ({pairs} pairs)'}
            ax.errorbar(ranks + shift, mean, yerr=errors, elinewidth=.7, capsize=2, **style)
        ax.set(xlabel=r'Required paths ($K$)', ylabel='K path availability (%)', ylim=(-2, 102))
        format_axis(ax)
        ax.legend(loc='lower center', bbox_to_anchor=(.5, 1), ncols=2, fontsize='small', frameon=False,
                  title='Terminals attached to different satellites' if different_only else None)
        fig.savefig(output / f'{filename}.pdf')
        plt.close(fig)

    if selected:
        from matplotlib.lines import Line2D

        fig, ax = plt.subplots(figsize=(4.5, 1.2), layout='constrained')
        for group in selected:
            rows = [row for row in rtt if row['group'] == group]
            mean = np.array([row['mean_rank_rtt_ms'] for row in rows])
            sd = np.array([row['rank_rtt_sd_ms'] for row in rows])
            style = {**styles[group], 'linestyle': '-', 'markersize': 2.4, 'linewidth': 1,
                     'label': group.removeprefix('Within ').replace(' ↔ ', '–')}
            ax.fill_between(ranks, np.maximum(0, mean - sd), mean + sd,
                            color=style['color'], alpha=.12, linewidth=0)
            ax.plot(ranks, [row['mean_shortest_rtt_ms'] for row in rows],
                    color=style['color'], linestyle='--', linewidth=.8, alpha=.7)
            ax.plot(ranks, mean, **style)
        ax.set(xlabel=r'Required paths ($K$)', ylabel='Mean RTT (ms)')
        ax.xaxis.label.set_size(8)
        ax.yaxis.label.set_size(8)
        ax.tick_params(labelsize=7, length=2, pad=1)
        format_axis(ax)
        handles, labels = ax.get_legend_handles_labels()
        handles.append(Line2D([], [], color='.35', linestyle='--', linewidth=.8))
        ax.legend(handles, [*labels, 'Shortest path'], loc='lower center', bbox_to_anchor=(.5, 1),
                  ncols=3, fontsize=6.5, frameon=False, handlelength=1.4, columnspacing=1, borderpad=.15)
        fig.savefig(output / 'regional_rtt_overhead.pdf')
        plt.close(fig)


def plot(root, output):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D

    output.mkdir(parents=True, exist_ok=True)
    ranks, availability, rtt, complete_rtt, regional_availability, regional_rtt = study_summary(root, output)

    def axes(xlabel, ylabel, ticks=ranks):
        figure, axis = plt.subplots(figsize=(5.2, 3.15), layout='constrained')
        axis.set(xlabel=xlabel, ylabel=ylabel, xticks=ticks, xlim=(.8, ticks[-1] + .2))
        axis.grid(axis='y', alpha=.24)
        axis.spines[['top', 'right']].set_visible(False)
        return figure, axis

    for metric, filename, label in (
        ('path_available_pct', 'path_availability', r'Pair-seconds with at least $K$ paths (%)'),
        ('within_rtt_budget_pct', 'path_availability_within_20ms',
         'Pair-seconds with at least $K$ paths\nwithin 20 ms of shortest (%)'),
    ):
        fig, ax = axes(r'Required paths ($K$)', label)
        for band, (colour, marker) in zip(BANDS, STYLES):
            ax.plot(ranks, [row[metric] for row in availability if row['group'] == band],
                    color=colour, marker=marker, label=band)
        ax.set_ylim(-2, 102)
        ax.legend(loc='best', fontsize='small')
        fig.savefig(output / f'{filename}.pdf')
        plt.close(fig)

    plot_regions(plt, output, ranks, regional_availability, regional_rtt)

    fig, ax = axes('Edge-disjoint path rank', 'Extra propagation RTT (ms)')
    for band, (colour, marker) in zip(BANDS, STYLES):
        rows = [row for row in rtt if row['group'] == band]
        ax.plot(ranks, [row['median_overhead_ms'] for row in rows], label=band, color=colour, marker=marker)
        ax.plot(ranks, [row['p95_overhead_ms'] for row in rows], color=colour, marker=marker, linestyle='--')
    handles, labels = ax.get_legend_handles_labels()
    handles.extend([Line2D([], [], color='.25'), Line2D([], [], color='.25', ls='--')])
    ax.legend(handles, [*labels, 'Median', 'P95'], loc='best', fontsize='small')
    fig.savefig(output / 'rank_rtt_overhead.pdf')
    plt.close(fig)

    complete_ranks = [row['rank'] for row in complete_rtt]
    fig, ax = axes('Edge-disjoint path rank', 'Extra propagation RTT (ms)', complete_ranks)
    if complete_rtt[0]['samples']:
        ax.plot(complete_ranks, [row['median_overhead_ms'] for row in complete_rtt],
                color=STYLES[0][0], marker='o', label='Median')
        ax.plot(complete_ranks, [row['p95_overhead_ms'] for row in complete_rtt],
                color=STYLES[2][0], marker='^', linestyle='--', label='P95')
        ax.legend(loc='best', fontsize='small')
    else:
        ax.text(.5, .5, 'No pair-seconds with all 10 paths', transform=ax.transAxes, ha='center')
    ax.set_ylim(bottom=0)
    fig.savefig(output / 'rank_rtt_overhead_all_10_paths.pdf')
    plt.close(fig)
    print(f'Plots and summaries at {output}')
