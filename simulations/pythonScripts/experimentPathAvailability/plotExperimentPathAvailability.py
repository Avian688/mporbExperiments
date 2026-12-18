"""Summarise the path and attachment samples without replaying the network."""

import csv
import gzip
import json
import math
from pathlib import Path
import sys

import numpy as np

from runExperimentPathAvailability import BANDS, write_csv

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plotStyle import RTT_SIZE, errorbar, plot_style, save_figure, top_legend


RTT_BUDGET_MS = 20
COMPLETE_PATH_COUNT = 10
# Light in fibre travels at about two thirds of its speed in vacuum.
FIBRE_KM_PER_MS = 299.792458 * 2 / 3
INTERNET_RTT = Path(__file__).resolve().parent / 'internetRtt' / 'internet_rtt.csv'
EXAMPLE_INTERNET_RTT = INTERNET_RTT.parent / 'examples' / 'internet_rtt.csv'
REFERENCE_LINES = {'fibre': ('mean_fibre_rtt_ms', 'Great-circle fibre'),
                   'internet': ('mean_internet_rtt_ms', 'Internet')}
CDF_RANKS = {2: '2nd path', 3: '3rd path', 4: '4th path', 5: '5th path'}
EXTRA_RTT_LIMIT_PCT = 200
# Boston–London is a LEO workload pair and the sampled pair nearest OrbCC's New York–London.
EXAMPLE_PAIRS = (('Boston', 'London'),)
EXAMPLE_WINDOWS_S = (600, 6000)
STATES = {'offline': 0, 'unreachable': 1, 'direct': 2, 'core': 3}
STYLES = (('#0C5DA5', 'x'), ('#00B945', 's'), ('#FF9500', 'h'))
REGION_BY_SITE_REGION = {
    'North America': 'Americas',
    'Latin America': 'Americas',
    'Europe': 'Europe',
    'East Asia and Pacific': 'Asia',
    'West and South Asia': 'Asia',
    'Africa': 'Africa',
}
SELECTED_REGIONS = ('Within Americas', 'Within Europe', 'Within Asia',
                    'Americas ↔ Europe', 'Asia ↔ Europe')
PAPER_STYLES = dict(zip(SELECTED_REGIONS, (('#0C5DA5', 'x'), ('#EB0909', '_'), ('#00B945', 's'),
                                           ('#7E2F8E', 'D'), ('#FF9500', 'h'))))
OTHER_STYLES = (('#8C7300', 'o'), ('#E83E8C', 'P'), ('#474747', '^'), ('#00876C', 'v'), ('#9E9E9E', '<'))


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


def load_internet_rtts(pairs, path=INTERNET_RTT):
    """Measured Internet RTT for each pair, NaN where a pair was not measured."""
    if not path.exists():
        return None
    with path.open(encoding='utf-8', newline='') as source:
        measured = {(row['source'], row['destination']): float(row['internet_rtt_ms'])
                    for row in csv.DictReader(source) if row['internet_rtt_ms']}
    return np.array([measured.get((row['source'], row['destination']), np.nan) for row in pairs])


def reference_rtt_rows(regions, ranks, overhead, shortest_rtts, reference, column):
    """Mean Kth path and shortest path RTT against a per-pair reference RTT, over the pairs that have one."""
    rows = []
    for label, mask in regions.items():
        mask = mask & np.isfinite(reference)
        if not mask.any():
            continue
        group_reference = np.broadcast_to(reference[mask], shortest_rtts[:, mask].shape)
        for rank in ranks:
            values = overhead[:, mask, rank - 1]
            available = np.isfinite(values)
            shortest = shortest_rtts[:, mask][available]
            rank_rtt = shortest + values[available]
            rows.append({'group': label, 'rank': rank, 'pairs': int(mask.sum()), 'samples': rank_rtt.size,
                         'mean_shortest_rtt_ms': shortest.mean() if shortest.size else np.nan,
                         'mean_rank_rtt_ms': rank_rtt.mean() if rank_rtt.size else np.nan,
                         'rank_rtt_sd_ms': rank_rtt.std() if rank_rtt.size else np.nan,
                         column: group_reference[available].mean() if shortest.size else np.nan})
    return rows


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
    fibre_rtts = np.array([2 * float(row['distance_km']) / FIBRE_KM_PER_MS for row in pairs])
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
        group_fibre = np.broadcast_to(fibre_rtts[mask], group_shortest.shape) if label in regions else None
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
                fibre = group_fibre[available]
                row['mean_fibre_rtt_ms'] = fibre.mean() if fibre.size else np.nan
                row['rank_rtt_sd_ms'] = rank_rtt.std() if rank_rtt.size else np.nan
                row['overhead_variance_ms2'] = values.var(dtype=np.float64) if values.size else np.nan
            rows.append(row)
    write_csv(output / 'rank_rtt.csv', rtt_rows)
    write_csv(output / 'regional_rank_rtt.csv', regional_rtt)
    internet_rtts = load_internet_rtts(pairs)
    internet_rtt = []
    if internet_rtts is not None:
        internet_rtt = reference_rtt_rows(regions, ranks, overhead, shortest_rtts, internet_rtts,
                                          'mean_internet_rtt_ms')
        write_csv(output / 'regional_rank_rtt_internet.csv', internet_rtt)
    # Shortest-path RTT in ms, and each path's extra RTT as a percentage of the same pair's shortest path at the
    # same instant, over pair-seconds with the two ends on different satellites. Seconds without the Kth path stay
    # in the denominator.
    rtt_cdfs = {}
    for label in SELECTED_REGIONS:
        if label not in regions:
            continue
        core = states[:, regions[label]] == STATES['core']
        shortest = shortest_rtts[:, regions[label]][core]
        rtt_cdfs[label, 'shortest'] = np.sort(shortest), int(core.sum())
        for rank in CDF_RANKS:
            values = 100 * overhead[:, regions[label], rank - 1][core] / shortest
            rtt_cdfs[label, rank] = np.sort(values[np.isfinite(values)]), int(core.sum())
    write_csv(output / 'regional_rtt_cdf_quantiles.csv', [
        dict(group=label, path=path, available_pct=100 * values.size / total if total else np.nan,
             quantile_pct=quantile, value=np.percentile(values, quantile) if values.size else np.nan,
             unit='ms' if path == 'shortest' else '% of shortest')
        for (label, path), (values, total) in rtt_cdfs.items() for quantile in range(101)])
    examples = []
    example_internet = load_internet_rtts(pairs, EXAMPLE_INTERNET_RTT)
    for index, row in enumerate(pairs):
        ends = row['source_site'], row['destination_site']
        if ends in EXAMPLE_PAIRS or ends[::-1] in EXAMPLE_PAIRS:
            label = f'{row["source_site"]}–{row["destination_site"]}'
            rtts = shortest_rtts[:, index, None] + overhead[:, index, :]
            examples.append((label, sample_times, rtts,
                             np.nan if example_internet is None else example_internet[index]))
            write_csv(output / f'path_rtt_{label.replace(" ", "").replace("–", "_")}.csv', [
                dict(time_s=round(time, 3), path_count=int(count), **{f'rank{rank}_rtt_ms': rtt
                                                                        for rank, rtt in zip(ranks, rank_rtts)})
                for time, count, rank_rtts in zip(sample_times, counts[:, index], rtts)])
    complete_rtt = summarize_complete_rtt(counts, overhead)
    write_csv(output / 'rank_rtt_all_10_paths.csv', complete_rtt)
    full_availability = [row for row in availability if row['start_s'] == 0 and row['end_s'] == duration]
    return (ranks, full_availability, rtt_rows, complete_rtt, regional_availability, regional_rtt, internet_rtt,
            rtt_cdfs, examples)


def format_rank_axis(ax, ranks, ylabel, xlabel='Path rank (K)'):
    ax.set(xlabel=xlabel, ylabel=ylabel, xticks=ranks, xlim=(.6, ranks[-1] + .4))
    ax.xaxis.minorticks_off()


def save(plt, fig, path):
    save_figure(fig, path, formats=('pdf',))
    plt.close(fig)


def plot_regions(plt, output, ranks, availability, rtt, internet_rtt=()):
    groups = sorted({row['group'] for row in availability}, key=lambda group: (not group.startswith('Within '), group))
    selected = [group for group in SELECTED_REGIONS if group in groups]
    series = {group: [row for row in availability if row['group'] == group] for group in groups}
    styles = {**PAPER_STYLES, **dict(zip((group for group in groups if group not in selected), OTHER_STYLES))}

    for plotted, filename, different_only in ((groups, 'regional_path_availability', False),
                                              (selected, 'regional_path_availability_selected', True)):
        if not plotted:
            continue
        fig, ax = plt.subplots(figsize=RTT_SIZE)
        shifts = np.linspace(-.23, .23, len(plotted)) if len(plotted) > 1 else [0]
        for group, shift in zip(plotted, shifts):
            prefix = 'different_satellite_' if different_only else ''
            mean = np.array([row[f'{prefix}path_available_pct'] for row in series[group]])
            sd = np.array([row[f'{prefix}between_pair_sd_pct'] for row in series[group]])
            errors = [np.minimum(mean, sd), np.minimum(100 - mean, sd)]
            colour, marker = styles[group]
            errorbar(ax, ranks + shift, mean, errors, color=colour, marker=marker, label=region_label(group))
        format_rank_axis(ax, ranks, 'K path availability (%)')
        ax.set_ylim(-5, 105)
        top_legend(ax, columns=3)
        save(plt, fig, output / filename)

    if selected:
        plot_regional_rtt(plt, output, ranks, selected, rtt)
        plot_regional_rtt(plt, output, ranks, selected, rtt, reference='fibre')
        if internet_rtt:
            plot_regional_rtt(plt, output, ranks, selected, internet_rtt, reference='internet')


def region_label(group):
    return group.removeprefix('Within ').replace(' ↔ ', '–')


def plot_regional_rtt(plt, output, ranks, selected, rtt, reference=None):
    """Plot the mean Kth path RTT, optionally against a reference RTT over the same samples."""
    from matplotlib.lines import Line2D

    fig, ax = plt.subplots(figsize=RTT_SIZE)
    handles = []
    shifts = np.linspace(-.16, .16, len(selected)) if len(selected) > 1 else [0]
    for group, shift in zip(selected, shifts):
        colour, marker = PAPER_STYLES[group]
        rows = [row for row in rtt if row['group'] == group]
        if not rows:
            continue
        mean = np.array([row['mean_rank_rtt_ms'] for row in rows])
        sd = np.array([row['rank_rtt_sd_ms'] for row in rows])
        ax.plot(ranks, [row['mean_shortest_rtt_ms'] for row in rows],
                color=colour, linestyle='--', linewidth=.75, alpha=.8)
        if reference:
            ax.plot(ranks, [row[REFERENCE_LINES[reference][0]] for row in rows],
                    color=colour, linestyle=':', linewidth=1, alpha=.8)
        errorbar(ax, ranks + shift, mean, [np.minimum(mean, sd), sd], color=colour, marker=marker)
        handles.append(Line2D([], [], color=colour, marker=marker, linewidth=.75, label=region_label(group)))
    format_rank_axis(ax, ranks, 'Mean RTT (ms)')
    ax.set_ylim(bottom=0)
    ax.yaxis.set_major_locator(plt.MultipleLocator(50))
    handles.append(Line2D([], [], color='.35', linestyle='--', linewidth=.75, label='Shortest path'))
    if reference:
        handles.append(Line2D([], [], color='.35', linestyle=':', linewidth=1, label=REFERENCE_LINES[reference][1]))
    top_legend(ax, handles)
    save(plt, fig, output / ('regional_rtt_overhead' + (f'_{reference}' if reference else '')))


def plot_rtt_cdfs(plt, output, rtt_cdfs):
    """CDF per region of each path's extra RTT as a percentage of the same pair's shortest path.

    A curve levels off below one when the path exists in only that share of the pair-seconds with the two ends
    on different satellites.
    """
    if not rtt_cdfs:
        return
    fig, axes = plt.subplots(1, len(CDF_RANKS), figsize=(2 * RTT_SIZE[0], RTT_SIZE[1]), sharey=True, squeeze=False)
    fig.subplots_adjust(wspace=.1)
    quantiles = np.linspace(0, 1, 201)
    for ax, (rank, title) in zip(axes.flat, CDF_RANKS.items()):
        for group in SELECTED_REGIONS:
            values, total = rtt_cdfs.get((group, rank), (np.empty(0), 0))
            if not values.size:
                continue
            share = values.size / total
            colour, marker = PAPER_STYLES[group]
            ax.plot([*np.quantile(values, quantiles), max(EXTRA_RTT_LIMIT_PCT, values[-1])],
                    [*quantiles * share, share], color=colour, marker=marker, markevery=40, linewidth=.75,
                    label=region_label(group))
        # The path name sits inside the empty lower right, so the figure is as tall as the single-column plots.
        ax.text(.96, .12, title, transform=ax.transAxes, ha='right', va='bottom')
        ax.set(xlabel='Extra RTT (%)', xlim=(0, EXTRA_RTT_LIMIT_PCT), ylim=(0, 1), yticks=(0, .5, 1))
        # Drop the rightmost tick label except on the last panel so neighbouring labels do not touch.
        ax.xaxis.set_major_locator(plt.MultipleLocator(50))
        if ax is not axes.flat[-1]:
            ax.xaxis.set_major_formatter(plt.FuncFormatter(
                lambda value, _: '' if value >= EXTRA_RTT_LIMIT_PCT else f'{value:g}'))
    axes.flat[0].set_ylabel('CDF')
    top_legend(axes)
    save(plt, fig, output / 'regional_rtt_cdf')


def plot_path_rtt(plt, output, label, times, rtts, window, internet=np.nan):
    """RTT of each edge-disjoint path of one pair over the first window seconds, with its measured Internet RTT."""
    fig, ax = plt.subplots(figsize=RTT_SIZE)
    shown = times < window
    colours = plt.cm.viridis(np.linspace(0, .9, rtts.shape[1]))
    for rank, colour in enumerate(colours, 1):
        ax.plot(times[shown], rtts[shown, rank - 1], color=colour, linewidth=.75, label=str(rank))
    if math.isfinite(internet):
        ax.axhline(internet, color='k', linestyle='--', linewidth=.75, label='Internet')
    # Start at least 10 ms below the lowest path and end 10-30 ms above the top line, with 20 ms ticks.
    low, high = np.nanmin(rtts[shown]), np.nanmax([np.nanmax(rtts[shown]), internet])
    bottom = max(0, 10 * math.floor((low - 10) / 10))
    top = bottom + 20 * math.ceil((high + 10 - bottom) / 20)
    ax.set(xlabel='Time (s)', ylabel='RTT (ms)', xlim=(0, window), ylim=(bottom, top),
           yticks=np.arange(bottom, top + 1, 20))
    ax.yaxis.set_minor_locator(plt.MultipleLocator(10))
    top_legend(ax)
    save(plt, fig, output / f'path_rtt_{label.replace(" ", "").replace("–", "_")}_{window}s')


def plot(root, output):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D

    output.mkdir(parents=True, exist_ok=True)
    (ranks, availability, rtt, complete_rtt, regional_availability, regional_rtt, internet_rtt,
     rtt_cdfs, examples) = study_summary(root, output)
    with plot_style():
        for metric, filename, label in (
            ('path_available_pct', 'path_availability', 'K path availability (%)'),
            ('within_rtt_budget_pct', 'path_availability_within_20ms', 'K path availability within 20 ms (%)'),
        ):
            fig, ax = plt.subplots(figsize=RTT_SIZE)
            for band, (colour, marker) in zip(BANDS, STYLES):
                ax.plot(ranks, [row[metric] for row in availability if row['group'] == band],
                        color=colour, marker=marker, linewidth=.75, label=band)
            format_rank_axis(ax, ranks, label)
            ax.set_ylim(-5, 105)
            top_legend(ax)
            save(plt, fig, output / filename)

        plot_regions(plt, output, ranks, regional_availability, regional_rtt, internet_rtt)
        plot_rtt_cdfs(plt, output, rtt_cdfs)
        for label, times, rtts, internet in examples:
            for window in EXAMPLE_WINDOWS_S:
                if window <= times[-1] + 1:
                    plot_path_rtt(plt, output, label, times, rtts, window, internet)

        fig, ax = plt.subplots(figsize=RTT_SIZE)
        for band, (colour, marker) in zip(BANDS, STYLES):
            rows = [row for row in rtt if row['group'] == band]
            ax.plot(ranks, [row['median_overhead_ms'] for row in rows], color=colour, marker=marker,
                    linewidth=.75, label=band)
            ax.plot(ranks, [row['p95_overhead_ms'] for row in rows], color=colour, marker=marker,
                    linewidth=.75, linestyle='--')
        format_rank_axis(ax, ranks, 'Extra RTT (ms)', 'Edge-disjoint path rank')
        handles, _ = ax.get_legend_handles_labels()
        handles += [Line2D([], [], color='.25', linewidth=.75, label='Median'),
                    Line2D([], [], color='.25', linewidth=.75, linestyle='--', label='P95')]
        top_legend(ax, handles)
        save(plt, fig, output / 'rank_rtt_overhead')

        complete_ranks = [row['rank'] for row in complete_rtt]
        fig, ax = plt.subplots(figsize=RTT_SIZE)
        if complete_rtt[0]['samples']:
            ax.plot(complete_ranks, [row['median_overhead_ms'] for row in complete_rtt],
                    color=STYLES[0][0], marker=STYLES[0][1], linewidth=.75, label='Median')
            ax.plot(complete_ranks, [row['p95_overhead_ms'] for row in complete_rtt],
                    color=STYLES[1][0], marker=STYLES[1][1], linewidth=.75, linestyle='--', label='P95')
            top_legend(ax)
        else:
            ax.text(.5, .5, 'No pair-seconds with all 10 paths', transform=ax.transAxes, ha='center')
        format_rank_axis(ax, complete_ranks, 'Extra RTT (ms)', 'Edge-disjoint path rank')
        ax.set_ylim(bottom=0)
        save(plt, fig, output / 'rank_rtt_overhead_all_10_paths')
    print(f'Plots and summaries at {output}')
