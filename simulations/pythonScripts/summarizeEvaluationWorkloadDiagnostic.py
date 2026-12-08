"""Summarize the handshake and congestion-control traces for the fixed replay."""

from collections import Counter, defaultdict
import csv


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
