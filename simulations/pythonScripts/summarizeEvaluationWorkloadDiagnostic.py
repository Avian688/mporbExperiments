"""Summarize the handshake and bypass diagnostics for Experiment 2."""

from collections import Counter, defaultdict
import csv
from decimal import Decimal


PAIRS = ('A', 'B', 'C')
RANKS = ((0, 1), (1, 1), (1, 2), (1, 3), (2, 1), (2, 2), (2, 3))
HANDOVER = 255.
RESUME = 255.053


def rows(path):
    with path.open(newline='') as stream:
        yield from csv.DictReader(stream)


def write_csv(path, columns, values):
    with path.open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        writer.writerows(values)


def inspect_handshakes(trace):
    packets = defaultdict(list)
    counters = defaultdict(Counter)
    timer_firings, transmitted = [], set()
    for row in trace:
        group = (row['pair'], row['rank'], row['direction'])
        if row['event'] == 'syn_timer':
            counters[group]['timers'] += 1
            timer_firings.append(row)
        if row['packet_tree_id'] and row['phase'] in ('SYN', 'SYN-ACK', 'ACK'):
            packets[(row['flow_id'], row['rank'], row['direction'], row['phase'], row['packet_tree_id'])].append(row)
        if row['event'] == 'sent' and row['phase'] in ('SYN', 'SYN-ACK'):
            transmitted.add((row['flow_id'], row['rank'], row['direction'], row['time_s']))

    for row in timer_firings:
        key = tuple(row[field] for field in ('flow_id', 'rank', 'direction', 'time_s'))
        if key not in transmitted:
            counters[(row['pair'], row['rank'], row['direction'])]['timer_without_send'] += 1

    failures = []
    for attempts in packets.values():
        sent = next((row for row in attempts if row['event'] == 'sent'), None)
        if not sent:
            continue
        group = (sent['pair'], sent['rank'], sent['direction'])
        counters[group]['sent'] += 1
        if any(row['event'] == 'received' for row in attempts):
            counters[group]['received'] += 1
            continue
        terminal = next((row for row in reversed(attempts) if row['event'] in ('dropped', 'removed')), None)
        counters[group]['explicit' if terminal else 'unconfirmed'] += 1
        failures.append((sent, terminal or attempts[-1], terminal is not None))
    return counters, failures


def flow_stats(case_dir):
    return {row['flow_id']: row for row in rows(case_dir / 'results' / f'{case_dir.name}.staged.flows.csv')}


def setup_time(row):
    established = float(row['established_s'])
    return established - float(row['arrival_s']) if established >= 0 else None


def focus_flow(omega_stats, uncoupled_stats, omega_failures, omega_trace):
    candidates = {sent['flow_id'] for sent, _, _ in omega_failures if sent['rank'] == '1'}
    candidates.update(row['flow_id'] for row in omega_trace if row['rank'] == '1' and row['event'] == 'syn_timer')
    candidates &= omega_stats.keys() & uncoupled_stats.keys()
    if not candidates:
        return None

    def sort_key(flow):
        row = omega_stats[flow]
        arrival = float(row['arrival_s'])
        setup = setup_time(row)
        return HANDOVER <= arrival < HANDOVER + 15, setup is None, setup or 0, -int(flow)

    return max(candidates, key=sort_key)


def align_handover(output, case_names):
    def aligned_rows():
        for name in case_names:
            trace = output / name / 'trace'
            queues = {(row['start_s'], int(row['link']), row['direction']): row
                      for row in rows(trace / 'queue_bins.csv')}
            deliveries = {row['start_s']: row['delivered_bytes'] for row in rows(trace / 'delivery_bins.csv')
                          if row['pair'] == '0'}
            senders = defaultdict(Counter)
            for row in rows(trace / 'sender_bins.csv'):
                start = row['start_s']
                if 250 <= float(start) < 270:
                    totals = senders[(start, int(row['pair']), int(row['rank']))]
                    for field in ('sent_bytes', 'retransmitted_bytes', 'active', 'cwnd_limited', 'rank_unsent_bytes'):
                        totals[field] += int(row[field])
            for start in sorted(deliveries, key=float):
                if not 250 <= float(start) < 270:
                    continue
                for pair, rank in RANKS:
                    fwd = queues[(start, rank, 'forward')]
                    rev = queues[(start, rank, 'reverse')]
                    totals = senders[(start, pair, rank)]
                    yield (name, start, fwd['end_s'], PAIRS[pair], rank, rank, totals['sent_bytes'],
                           totals['retransmitted_bytes'], totals['active'], totals['cwnd_limited'], totals['rank_unsent_bytes'],
                           deliveries[start], fwd['peak_packets'], fwd['drops'], rev['peak_packets'], rev['drops'])

    write_csv(output / 'handover_bins.csv', ('case', 'start_s', 'end_s', 'pair', 'rank', 'link', 'sent_bytes',
              'retransmitted_bytes', 'active_subflows', 'cwnd_limited_subflows', 'rank_unsent_bytes_at_end',
              'a_app_delivered_bytes', 'forward_peak_packets', 'forward_drops', 'reverse_peak_packets', 'reverse_drops'),
              aligned_rows())


def mechanism_summary(trace, first_drop):
    carrying_bypass = {(row['flow_id'], row['rank'], round(float(row['start_s']) * 10))
                       for row in rows(trace / 'sender_bins.csv') if row['pair'] in ('1', '2') and
                       int(row['rank']) > 1 and int(row['sent_bytes']) > int(row['retransmitted_bytes'])}
    totals = Counter()
    for row in rows(trace / 'window_updates.csv'):
        time = float(row['time_s'])
        if not 250 <= time < 270:
            continue
        before_drop = first_drop is not None and time < first_drop
        bypass = row['pair'] in ('1', '2') and row['rank'] in ('2', '3')
        shared = row['pair'] in ('1', '2') and row['rank'] == '1' and row['link'] == '1'
        alpha = int(row['alpha_removed_bytes'])
        omega = int(row['omega_added_bytes'])
        delta = int(row['delta_applied_bytes'])
        bin_key = (row['flow_id'], row['rank'], int(time * 10 + 1e-8))
        if (bypass and bin_key in carrying_bypass and not HANDOVER <= time < RESUME and
                row['cwnd_limited'] == '1' and float(row['fair_share_mbps']) > 0):
            totals['bypass_alpha'] += alpha
            totals['bypass_updates'] += alpha > 0
        if shared and delta < 0:
            totals['shared_delta'] += delta
            totals['shared_delta_updates'] += 1
        if shared and before_drop:
            totals['shared_boost_before_drop'] += omega
            totals['shared_boost_growths'] += omega > 0 and int(row['cwnd_after_bytes']) > int(row['cwnd_before_bytes'])
        totals['alpha'] += alpha
        totals['omega'] += omega
        totals['delta_added'] += max(0, delta)
        totals['delta_removed'] += min(0, delta)
        totals['delta_no_grant_echoes'] += int(row['delta_no_grant_echoes'])
        totals['delta_budget_clipped_grants'] += int(row['delta_budget_clipped_grants'])
        totals['delta_window_clipped_commits'] += float(row['delta_pending_bytes']) != delta
    result = [f'- In 250–270 s, Alpha removed {totals["alpha"]:,} bytes of window growth against the same-feedback PINT '
              f'baseline. Omega restored {totals["omega"]:,} bytes before the shuffle.',
              f'- Delta added {totals["delta_added"]:,} bytes and removed {-totals["delta_removed"]:,} bytes. B and C '
              f'rank 1 lost {-totals["shared_delta"]:,} bytes across {totals["shared_delta_updates"]:,} negative commits.',
              f'- Alpha removed {totals["bypass_alpha"]:,} bytes of growth in {totals["bypass_updates"]:,} '
              'window-limited B/C bypass commits with capacity feedback and new bytes sent in the same bin outside the outage.',
              f'- There were {totals["delta_no_grant_echoes"]:,} echoes without a grant, '
              f'{totals["delta_budget_clipped_grants"]:,} budget-clipped grants and '
              f'{totals["delta_window_clipped_commits"]:,} commits clipped by the window bounds.']
    if first_drop is not None:
        result.append(f'- Before the first explicit Omega rank-1 SYN or SYN-ACK drop or removal at {first_drop:.9f} s, '
                      f'the boost added {totals["shared_boost_before_drop"]:,} bytes on B/C rank 1. The final cwnd grew '
                      f'in {totals["shared_boost_growths"]:,} of those boosted commits.')
    else:
        result.append('- The trace did not identify an explicit Omega rank-1 SYN or SYN-ACK drop or removal to time against.')
    return result


def summarize(output, case_names):
    traces = {}
    stats = {}
    failures = {}
    report = ['# Experiment 2 workload diagnostic', '',
              'K=3, trial 2. The hard handover runs from 255 to 255.053 s. Ranks are one-based and raw pair IDs '
              '0, 1 and 2 denote A, B and C. Forward means the download sender to the receiver.', '',
              '| Case | Pair | Rank | Direction | Sent | Received | Drops or removals | Unconfirmed | SYN timers | Timer without send |',
              '| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |']
    for name in case_names:
        directory = output / name
        if not (directory / 'completed').is_file():
            raise RuntimeError(f'{name} has no completed diagnostic replay')
        traces[name] = list(rows(directory / 'trace' / 'handshake.csv'))
        stats[name] = flow_stats(directory)
        if not traces[name]:
            raise ValueError(f'{name} recorded no handshake events')
        counters, failures[name] = inspect_handshakes(traces[name])
        for (pair, rank, direction), counts in sorted(counters.items()):
            fields = ('sent', 'received', 'explicit', 'unconfirmed', 'timers', 'timer_without_send')
            report.append(f'| {name} | {PAIRS[int(pair)]} | {rank} | {direction} | '
                          + ' | '.join(str(counts[key]) for key in fields) + ' |')

    report += ['', '## Failure points', '', 'Unconfirmed rows show the last observed stage. Drops and queue removals '
               'use simulator events. A receive event is delivery to the transport layer, and endpoint state transitions '
               'show whether TCP acted on it.', '']
    failure_rows = []
    for name, misses in failures.items():
        locations = Counter()
        rank_one = Counter()
        for sent, last, explicit in misses:
            reason = last['drop_reason'] or last['event']
            observation = f'{last["component"]} ({reason})'
            locations[(sent['phase'], observation, explicit)] += 1
            if sent['rank'] == '1':
                rank_one[(sent['phase'], explicit)] += 1
            failure_rows.append((name, sent['flow_id'], PAIRS[int(sent['pair'])], sent['rank'], sent['direction'],
                                 sent['phase'], sent['time_s'], last['time_s'], last['event'], last['component'],
                                 last['drop_reason'], int(explicit)))
        if rank_one:
            counts = ', '.join(f'{rank_one[(phase, True)]} explicit and {rank_one[(phase, False)]} unconfirmed {phase}'
                               for phase in ('SYN', 'SYN-ACK', 'ACK'))
            report.append(f'- {name} rank 1 had {counts} attempts without an observed receive.')
        else:
            report.append(f'- {name} had no observed missing rank-1 receives among handshake packets with an observed send.')
        for (phase, observation, explicit), count in locations.most_common(8):
            label = 'explicit' if explicit else 'last seen'
            report.append(f'- {name} had {count} {phase} attempts at `{observation}` ({label}).')
    write_csv(output / 'handshake_failure_points.csv', ('case', 'flow_id', 'pair', 'rank', 'direction', 'phase',
              'sent_s', 'last_observed_s', 'last_event', 'component', 'drop_reason', 'explicit'), failure_rows)

    omega, uncoupled = case_names
    flow = focus_flow(stats[omega], stats[uncoupled], failures[omega], traces[omega])
    timeline = [(name, *row.values()) for name, trace in traces.items() for row in trace if row['flow_id'] == flow]
    write_csv(output / 'handshake_timeline.csv', ('case', *traces[omega][0]), timeline)
    report += ['', '## Matched download', '']
    if flow is None:
        report.append('There were no matched downloads with evidence of a rank-1 handshake failure or retry for Omega.')
    else:
        for name in case_names:
            row = stats[name][flow]
            delay = setup_time(row)
            setup = f'{delay:.6f} s to establish' if delay is not None else 'no establishment by the end of the run'
            report.append(f'- {name}, download {flow}, pair {PAIRS[int(row["pair"])]}, '
                          f'arrived at {row["arrival_s"]} s with {setup}.')

    first_drop = min((float(last['time_s']) for sent, last, explicit in failures[omega] if explicit and
                      sent['rank'] == '1' and sent['phase'] in ('SYN', 'SYN-ACK') and float(last['time_s']) >= HANDOVER),
                     default=None)
    report += ['', '## Congestion control around the handover', '',
               *mechanism_summary(output / omega / 'trace', first_drop), '',
               'See `handover_bins.csv` for the aligned B/C rank-1 and bypass sends, core queue drops and A’s '
               'application delivery in 100 ms bins. The A delivery value repeats across rows in the same bin.']
    align_handover(output, case_names)
    (output / 'summary.md').write_text('\n'.join(report) + '\n')
    print(f'Wrote diagnostics summary to {output / "summary.md"}')


def read_scheduler_trace(trace, expected_mode, start=30, end=38):
    path = trace / 'scheduler.csv'
    if not path.is_file():
        raise ValueError(f'{path} is missing. The scheduler must be verified by the simulator. Rebuild and prepare a fresh replay.')
    bins = list(rows(path))
    expected_windows = [(Decimal(tick) / 10, Decimal(tick + 1) / 10) for tick in range(start * 10, end * 10)]
    if [(Decimal(row['start_s']), Decimal(row['end_s'])) for row in bins] != expected_windows:
        raise ValueError(f'{path} does not cover the full scheduler capture window')
    if any(row['selected_mode'] != expected_mode or int(row['verified_schedulers']) <= 0 for row in bins):
        raise ValueError(f'{path} did not verify the active {expected_mode} scheduler for every bin')
    return bins


def summarize_bypass(output, case_names, boost_threshold=0.75, *, scheduler_mode=None):
    """Compare the same downloads and ranks over [32, 38) seconds."""
    bins = range(320, 380)
    seconds = len(bins) / 10
    report = ['# Experiment 2 bypass diagnostic', '',
              f'K=5, trial 3. Omega boost gate: U < {boost_threshold:g}. Rates cover 32–38 s. '
              'New sender payload counts first transmissions. '
              'Earlier sends are tracked to exclude repeats.', '',
              '| Case | B+C new payload sent toward link 1 (Mb/s) | B+C new bypass payload (Mb/s) | A app goodput (Mb/s) | '
              'Link 1 wire rate (Mb/s) | Least-loaded bypass wire rate (Mb/s) |',
              '| --- | ---: | ---: | ---: | ---: | ---: |']
    candidates_table = []
    rank_table = []
    findings = []
    mechanisms = ('updates', 'u_at_least_0_75', 'u_at_or_above_boost_threshold', 'alpha_removed_bytes', 'omega_added_bytes',
                  'delta_pending_bytes', 'delta_applied_bytes', 'delta_clipped_commits')

    def bin_index(value):
        return int(Decimal(value) * 10)

    def mbps(byte_count):
        return 8e-6 * byte_count / seconds

    for name in case_names:
        directory = output / name
        if not (directory / 'completed').is_file():
            raise RuntimeError(f'{name} has no completed diagnostic replay')
        trace = directory / 'trace'
        if scheduler_mode is not None:
            scheduler_bins = read_scheduler_trace(trace, scheduler_mode)
            compared = [row for row in scheduler_bins if bin_index(row['start_s']) in bins]
            total_redirects = sum(int(row['redirects']) for row in scheduler_bins)
            redirects = sum(int(row['redirects']) for row in compared)
            bytes_redirected = sum(int(row['redirected_bytes']) for row in compared)
            rank1 = sum(int(row['bc_rank1_redirects']) for row in compared)
            findings.append(f'- {name} verified `{scheduler_bins[-1]["selected_mode"]}` at runtime for '
                            f'{int(scheduler_bins[-1]["verified_schedulers"]):,} scheduler instances. '
                            f'It redirected {total_redirects:,} segment assignments in 30–38 s. In 32–38 s it redirected '
                            f'{redirects:,} assignments ({bytes_redirected:,} bytes), including {rank1:,} from B/C rank 1.')
        forward = {(bin_index(row['start_s']), int(row['link'])): row
                   for row in rows(trace / 'queue_bins.csv') if row['direction'] == 'forward'}
        delivery = {bin_index(row['start_s']): int(row['delivered_bytes'])
                    for row in rows(trace / 'delivery_bins.csv') if row['pair'] == '0'}
        if any(tick not in delivery or any((tick, link) not in forward for link in range(1, 6)) for tick in bins):
            raise ValueError(f'{name} does not cover the full 32–38 s comparison window')
        wire = {link: sum(int(forward[tick, link]['wire_bytes']) for tick in bins) for link in range(1, 6)}

        ranks = Counter()
        by_download = defaultdict(dict)
        for row in rows(trace / 'sender_bins.csv'):
            tick = bin_index(row['start_s'])
            if tick not in bins:
                continue
            pair, rank, new = (int(row[key]) for key in ('pair', 'rank', 'new_payload_bytes'))
            ranks[pair, rank] += new
            by_download[tick, int(row['flow_id']), pair][rank] = row
        if not sum(ranks.values()):
            raise ValueError(f'{name} recorded no first-transmission payload from B or C in 32–38 s')

        for (pair, rank), size in sorted(ranks.items()):
            rank_table.append((name, PAIRS[pair], rank, size, mbps(size)))
        shared = sum(ranks[pair, 1] for pair in (1, 2))
        report.append(f'| {name} | {mbps(shared):.2f} | {mbps(sum(ranks.values()) - shared):.2f} | '
                      f'{mbps(sum(delivery[tick] for tick in bins)):.2f} | {mbps(wire[1]):.2f} | '
                      f'{min(mbps(wire[link]) for link in range(2, 6)):.2f} |')

        candidates = {}
        fields = ('rank_unsent_bytes', 'meta_available_bytes', 'cwnd_limited', 'cwnd_bytes', 'pacing_mbps')
        for (tick, flow, pair), paths in by_download.items():
            shared_bytes = int(paths.get(1, {}).get('new_payload_bytes', 0))
            if shared_bytes == 0:
                continue
            for rank, path in paths.items():
                if rank == 1 or path['active'] != '1' or path['stale'] != '0' or not any(int(path[key]) for key in fields[:2]):
                    continue
                queue = forward[tick, int(path['link'])]
                peak, limit, drops, wire_bytes = (int(queue[key]) for key in ('peak_packets', 'limit_packets', 'drops', 'wire_bytes'))
                wire_mbps = 8e-5 * wire_bytes
                if queue['carrier_at_end'] != '1' or drops or limit <= 0 or peak * 10 > limit or wire_mbps >= 90:
                    continue
                candidates[tick, flow, pair, rank] = (shared_bytes, path['new_payload_bytes'],
                                                     *(path[key] for key in fields), wire_mbps, peak)

        updates = defaultdict(Counter)
        update_file = trace / 'window_updates.csv'
        has_updates = update_file.is_file()
        if has_updates:
            for row in rows(update_file):
                key = (bin_index(row['time_s']), int(row['flow_id']), int(row['pair']), int(row['rank']))
                if key not in candidates:
                    continue
                total = updates[key]
                u = float(row['u'])
                total['updates'] += 1
                total['u_at_least_0_75'] += u >= 0.75
                total['u_at_or_above_boost_threshold'] += u >= boost_threshold
                for field in ('alpha_removed_bytes', 'omega_added_bytes', 'delta_pending_bytes', 'delta_applied_bytes'):
                    total[field] += int(Decimal(row[field]))
                total['delta_clipped_commits'] += Decimal(row['delta_pending_bytes']) != int(row['delta_applied_bytes'])

        totals = Counter()
        for (tick, flow, pair, rank), values in sorted(candidates.items()):
            total = updates[tick, flow, pair, rank]
            totals.update(total)
            candidates_table.append((name, tick / 10, flow, PAIRS[pair], rank, *values,
                                     *(total[field] if has_updates else '' for field in mechanisms)))
        window_limited = sum(values[4] == '1' for values in candidates.values())
        flow_count = len({flow for _, flow, _, _ in candidates})
        findings.append(f'- {name} matched {flow_count:,} unique downloads. The sender was window-limited at the bin end '
                        f'in {window_limited:,} of {len(candidates):,} matching bypass-rank bins.')
        if has_updates:
            at_threshold = totals['u_at_or_above_boost_threshold']
            findings.append(f'- In the matching Omega bypass bins, Alpha removed {totals["alpha_removed_bytes"]:,} window bytes '
                            f'and Omega added {totals["omega_added_bytes"]:,}. {at_threshold:,} of '
                            f'{totals["updates"]:,} committed updates reported U ≥ {boost_threshold:g}. Delta requested '
                            f'{totals["delta_pending_bytes"]:+,} net bytes and applied {totals["delta_applied_bytes"]:+,}, '
                            f'and clipped {totals["delta_clipped_commits"]:,} commits at the sender window bounds.')

    write_csv(output / 'rank_payload.csv', ('case', 'pair', 'rank', 'new_payload_bytes', 'new_payload_mbps'), rank_table)
    write_csv(output / 'bypass_opportunities.csv', ('case', 'start_s', 'flow_id', 'pair', 'bypass_rank',
              'rank1_new_payload_bytes', 'bypass_new_payload_bytes', 'rank_unsent_bytes_at_end', 'meta_available_bytes_at_end',
              'cwnd_limited_at_end', 'cwnd_bytes_at_end', 'pacing_mbps_at_end', 'bypass_wire_mbps', 'queue_peak_packets',
              *mechanisms), candidates_table)
    report += ['', '## Same-download opportunities', '',
               'Each row in `bypass_opportunities.csv` identifies a 100 ms bin where a download sent new payload on rank 1 '
               'and had an active, backlogged bypass at bin end. The bypass link must have carrier at bin end, under 90 Mb/s '
               'of forward wire traffic, zero recorded drops and a peak queue at most 10% of its packet limit. These are '
               'conditions for the whole bin or its ending snapshot. The trace supports a comparison at 100 ms resolution.',
               '', *findings]
    (output / 'summary.md').write_text('\n'.join(report) + '\n')
    print(f'Wrote bypass summary to {output / "summary.md"}')
