#!/usr/bin/env python3
"""Run the SpaceGEN Web workload, or the earlier web-search workload, on saved LEO routes."""

import argparse
from bisect import bisect_right
from collections import Counter, deque
from contextlib import ExitStack
import csv
from dataclasses import dataclass
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
from statistics import median
import subprocess
import sys
import tempfile
import time

import saveWorkloadRoutes as routes
from saveWorkloadRoutes import leo, runner
from runExperiments import STOP, terminate
from workloadFlows import DEFAULT_PROFILE, DEFAULT_WORKLOAD_SEED, PROFILES, assign_pairs, generate_flows, replay_pairs, size_profile
from workloadTopology import (
    DEFAULT_LAYOUT, DEFAULT_OFFERED_MBPS, DURATION, LAYOUT_NAMES, PAIRS, PATH_COUNT, get_layout, routing_definitions,
)


PROTOCOLS = {
    'OmegaPlus': leo.PROTOCOLS['OmegaPlus'],
    'CubicUncoupled': leo.PROTOCOLS['CubicUncoupled'],
    'OrbUncoupled': leo.PROTOCOLS['OrbUncoupled'],
    'OLIA': ('MpTcp', 'MpTcpOlia', 'OLIA'),
    'BALIA': ('MpTcp', 'MpTcpBalia', 'BALIA'),
    'OrbSingle': leo.PROTOCOLS['OrbSingle'],
}
SUBFLOW_COUNTS = tuple(range(1, PATH_COUNT + 1))
DEFAULT_WORKLOAD_SEEDS = tuple(range(DEFAULT_WORKLOAD_SEED, DEFAULT_WORKLOAD_SEED + 5))
# The diagnostics replay earlier Omega investigations, so they keep the earlier Omega.
DIAGNOSTIC_PROTOCOLS = ('Omega', 'OrbUncoupled')
DIAGNOSTIC_ONLY_PROTOCOLS = {name: leo.PROTOCOLS[name] for name in ('Alpha', 'Delta', 'Omega')}
WINDOW_TRACE_PROTOCOLS = ('Alpha', 'Delta', 'Omega')
WINDOW_TRACE_FLOWS_PER_INTERVAL = 2
WINDOW_TRACE_FOLDER = 'window_updates'
DIAGNOSTIC_KS = (3, 5)
DIAGNOSTIC_CSVS = ('tcp_vectors.csv', 'flow_outcomes.csv')
DIAGNOSTIC_START = 20
DIAGNOSTIC_END = 120
MATCHED_DIAGNOSTIC_START = 80
MATCHED_DIAGNOSTIC_END = 180
HOTSPOT_START = 151.5
HOTSPOT_END = 165
HOTSPOT_PAIRS = (('Ashburn', 'Birmingham'), ('Boston', 'London'))
MATCHED_DIAGNOSTIC_CUTS = (115, HOTSPOT_START, HOTSPOT_END)
ACTIVE_PORT = 33000
PASSIVE_PORT = 1000
PORT_STRIDE = PATH_COUNT + 1  # One meta port followed by the subflow ports.
# SpaceGEN Web's smaller downloads give about six times as many as web search, more than one port slot per
# download allows. Its runs reuse each slot once both ends have closed and the delay has passed. The delay
# covers TIME_WAIT (2 * TCP_MSL) and subflows that close after the connection. Web search keeps one slot per
# download, as in its earlier runs.
PORT_SLOTS = (ACTIVE_PORT - PASSIVE_PORT) // PORT_STRIDE
TCP_MSL = 5
PORT_REUSE_DELAY = 60
CASE_PREFIXES = {'spacegen-web': 'SpaceGenWeb', 'web-search': 'WebSearch'}
PROFILE_LABELS = {'spacegen-web': 'SpaceGEN Web', 'web-search': 'Web search'}
LIBRARY = leo.PROJECT_DIR / 'src/mporbExperiments'
INI = 'workload.ini'
MEMORY_RESERVE = 10_000_000_000
MEMORY_CHECK_SECONDS = 30
MEMORY_WORKER_STEP = 5


@dataclass
class RunningCase:
    job: tuple
    process: subprocess.Popen
    log: Path
    deadline: float


def arrival_window(duration):
    # Short pilot runs keep a proportionate interval for arrivals and drain.
    scale = duration / DURATION
    return 10 * scale, 490 * scale


def layout_flows(layout, start, end, offered_mbps, seed, profile=DEFAULT_PROFILE):
    flows = generate_flows(start, end, offered_mbps, seed, profile)
    if layout.replays_pairs:
        return replay_pairs(flows, layout.pairs)
    return flows if layout.pairs == PAIRS else assign_pairs(flows, layout.pairs, seed)


def port_slots(flows, terminal_count):
    occupied = [0] * terminal_count
    slots = []
    for flow in flows:
        in_use = occupied[flow.server] | occupied[flow.client]
        # Pick the lowest slot free at both endpoints. Each integer is a bitset.
        bit = (in_use + 1) & ~in_use
        slot = bit.bit_length() - 1
        slots.append(slot)
        occupied[flow.server] |= bit
        occupied[flow.client] |= bit
    max_offset = (max(slots, default=0) + 1) * PORT_STRIDE - 1
    if max_offset >= ACTIVE_PORT - PASSIVE_PORT or ACTIVE_PORT + max_offset > 65535:
        raise ValueError('The workload exceeds the TCP port space. Reduce the arrival rate or coverage duration.')
    return slots, max_offset


def write_schedule(path, flows, slots):
    with path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.writer(handle, lineterminator='\n')
        writer.writerow(('id', 'start_s', 'server', 'client', 'bytes', 'port_slot'))
        for flow, slot in zip(flows, slots, strict=True):
            writer.writerow((flow.id, f'{flow.start:.12f}', flow.server, flow.client, flow.bytes, slot))


def diagnostic_flow_ids(flows, start, end, cuts=None):
    # Sample across all servers and phases, with the same flow IDs in every run.
    if cuts is None:
        cuts = tuple(start + (end - start) * index / 4 for index in range(1, 4))
    boundaries = (start, *cuts, end)
    groups = {}
    for flow in flows:
        if not start <= flow.start < end:
            continue
        if flow.bytes <= 100_000:
            short = True
        elif flow.bytes > 10_000_000:
            short = False
        else:
            continue
        phase = bisect_right(cuts, flow.start)
        groups.setdefault((flow.server, phase, short), []).append(flow)

    selected = []
    for (_, phase, short), group in groups.items():
        midpoint = (boundaries[phase] + boundaries[phase + 1]) / 2
        representative_size = 0 if short else median(flow.bytes for flow in group)
        chosen = min(group, key=lambda flow: (
            0 if short else abs(flow.bytes - representative_size), abs(flow.start - midpoint), flow.id,
        ))
        selected.append(chosen.id)
    return sorted(selected)


def case_name(protocol, k, workload_seed, profile=DEFAULT_PROFILE):
    return f'{CASE_PREFIXES[profile]}_{protocol}_K{k}_Seed{workload_seed}'


def reuses_ports(profile):
    return profile != 'web-search'


# Web-search results and logs keep their earlier folders.
def results_root(layout, profile):
    return layout.results.with_name(profile)


def logs_root(layout, profile):
    return layout.logs / profile


def plots_root(layout, profile):
    return layout.plots if profile == 'web-search' else layout.plots / profile


def scenario_folder(duration, offered_mbps):
    return Path(f'{duration:.12g}s') / f'{offered_mbps:.12g}Mbps'


def case_scenario_folder(workload):
    return scenario_folder(workload.get('baseline_duration_s', workload['duration_s']), workload['offered_mbps'])


def verify_diagnostic_schedule(results, cases, workload_seed, schedule_hash):
    for protocol, k in cases:
        original = results / f'{case_name(protocol, k, workload_seed, "web-search")}.json'
        if original.is_file():
            baseline = json.loads(original.read_text(encoding='utf-8'))
            expected = baseline.get('case', {}).get('workload', {}).get('schedule_sha256')
            if expected is not None and expected != schedule_hash:
                raise ValueError(f'Diagnostic workload schedule differs from {original}')


def shared_config(store, duration, max_offset, layout, profile=DEFAULT_PROFILE):
    terminals = '*.userTerminal[*]'
    ip = f'{terminals}.ipv4.ip'
    ranks = ' '.join(str(max(1, offset % PORT_STRIDE)) for offset in range(1, max_offset + 1))
    lines = [
        'include topology.ini', '', '[Config Workload]',
        'network = mporbexperiments.workload.WorkloadLeoNetwork',
        f'sim-time-limit = {duration:.12g}s', 'seed-set = 1',
        'cmdenv-status-frequency = 60s', 'record-eventlog = false',
        '**.vector-recording = false', '**.scalar-recording = false',
        '**.bin-recording = false', '**.statistic-recording = false',
        '**.param-recording = false',
        '**.loadFiles = true', '*.configurator.kPathSnapshotMode = "load"',
        '*.configurator.kPathPingRouting = true', '*.configurator.allowRouteSnapshotOverwrite = false',
        f'*.configurator.configLocation = {json.dumps(str(store))}',
        f'{terminals}.numApps = 1', f'{terminals}.app[0].typename = "mporbexperiments.workload.WorkloadEndpoint"',
        f'{terminals}.app[0].workloadFile = "arrivals.csv"',
        f'{terminals}.app[0].activePortBase = {ACTIVE_PORT}',
        f'{terminals}.app[0].passivePortBase = {PASSIVE_PORT}',
        f'{terminals}.app[0].portStride = {PORT_STRIDE}',
        *((f'{terminals}.app[0].reusePorts = true', f'{terminals}.app[0].portSlots = {PORT_SLOTS}',
           f'{terminals}.app[0].portReuseDelay = {PORT_REUSE_DELAY}s', f'{terminals}.tcp.msl = {TCP_MSL}s')
          if reuses_ports(profile) else ()),
        f'{ip}.kPathTcpClientPort = {ACTIVE_PORT}',
        f'{ip}.kPathTcpServerPort = {PASSIVE_PORT}',
        f'{ip}.kPathTcpSubflows = {max_offset}',
        f'{ip}.kPathTcpRankMap = "{ranks}"',
        *[line for line in leo.transport_parameters() if '.kPathTcp' not in line],
    ]
    by_terminal = [[] for _ in layout.terminals]
    for group, (first, second) in enumerate(layout.route_pairs):
        by_terminal[first].append(str(group))
        by_terminal[second].append(str(group))
    lines.extend(f'*.userTerminal[{terminal}].ipv4.ip.kPathTcpPathGroups = "{" ".join(groups)}"'
                 for terminal, groups in enumerate(by_terminal))
    return lines


def case_config(protocol, k, workload_seed, profile=DEFAULT_PROFILE):
    tcp, algorithm, _ = (PROTOCOLS[protocol] if protocol in PROTOCOLS
                         else DIAGNOSTIC_ONLY_PROTOCOLS[protocol])
    config = case_name(protocol, k, workload_seed, profile)
    lines = ['', f'[Config {config}]', 'extends = Workload',
             f'*.workloadMetrics.outputFile = "{config}.json"',
             f'*.userTerminal[*].tcp.typename = "{tcp}"',
             f'*.userTerminal[*].tcp.tcpAlgorithmClass = "{algorithm}"']
    if protocol == 'OrbSingle':
        lines.append('*.userTerminal[*].app[0].fullMssPadding = true')
    else:
        lines += ['*.userTerminal[*].tcp.independentAppConnections = true',
                  f'*.userTerminal[*].tcp.**.numberOfSubflows = {k}']
    shuffle = leo.SHUFFLE_FRACTIONS.get(protocol)
    if shuffle:
        queue_type = 'MpOrbDeltaQueue'
    else:
        queue_type = 'DropTailQueue' if tcp == 'MpTcp' else 'PintQueue'
    for host in ('satellite', 'groundStation', 'userTerminal'):
        queue = f'*.{host}[*].ppp[*].queue'
        lines.append(f'{queue}.typename = "{queue_type}"')
        lines.extend(leo.delta_queue_lines(queue, protocol))
    return lines


def write_config(root, store, duration, max_offset, cases, workload_seed, layout, *,
                 diagnostic_ids, diagnostic_end, hotspot_pairs=(), detailed_sender=False,
                 trace_window_updates=False, profile=DEFAULT_PROFILE):
    (root / 'topology.ini').write_bytes((store / 'topology.ini').read_bytes())
    lines = shared_config(store, duration, max_offset, layout, profile)
    for protocol, k in cases:
        lines.extend(case_config(protocol, k, workload_seed, profile))
        if diagnostic_ids:
            config = case_name(protocol, k, workload_seed, profile)
            ids = ' '.join(map(str, diagnostic_ids))
            lines.extend((f'sim-time-limit = {diagnostic_end}s',
                          f'*.workloadMetrics.diagnosticDir = "{config}.diagnostics"',
                          f'*.workloadMetrics.diagnosticFlowIds = "{ids}"'))
            if detailed_sender:
                lines.append('*.workloadMetrics.diagnosticDetailedSender = true')
            if trace_window_updates:
                lines.append('*.workloadMetrics.diagnosticWindowUpdates = true')
            if hotspot_pairs:
                pairs = ' '.join(str(terminal) for pair in hotspot_pairs for terminal in pair)
                lines.extend((f'*.workloadMetrics.hotspotPairs = "{pairs}"',
                              f'*.workloadMetrics.hotspotStart = {HOTSPOT_START}s',
                              f'*.workloadMetrics.hotspotEnd = {HOTSPOT_END}s',
                              f'*.workloadMetrics.hotspotRanks = {k}'))
    (root / INI).write_text('\n'.join(lines) + '\n', encoding='utf-8')


def command(config):
    args = runner.command(dict(config=config, protocol='Workload'))
    args[args.index('-f') + 1] = INI
    args[args.index('-n') + 1] += ':' + str(LIBRARY.parent)
    return [*args, '-l', str(LIBRARY)]


def publish_diagnostic_inputs(inputs):
    for source, destination in inputs:
        if destination.exists() and source.read_bytes() != destination.read_bytes():
            raise ValueError(f'Diagnostic inputs differ from the previous run: {destination}')
    for source, destination in inputs:
        if not destination.exists():
            source.replace(destination)


def summarize_window_updates(trace, output, flow_ids):
    totals = Counter()
    by_rank = {}
    with trace.open(encoding='utf-8', newline='') as handle:
        for row in csv.DictReader(handle):
            flow_id, rank = int(row['flow_id']), int(row['rank'])
            if flow_id not in flow_ids:
                raise ValueError(f'Unexpected flow {flow_id} in {trace}')
            delta = int(row['delta_bytes'])
            amounts = dict(
                commits=1,
                cwnd_limited_commits=int(row['cwnd_limited']),
                alpha_ai_removed_bytes=int(row['pint_ai_bytes']) - int(row['alpha_ai_bytes']),
                alpha_removed_bytes=int(row['alpha_removed_bytes']),
                omega_boost_ai_bytes=int(row['omega_boost_ai_bytes']),
                omega_restored_bytes=int(row['omega_restored_bytes']),
                delta_added_bytes=max(0, delta),
                delta_removed_bytes=max(0, -delta),
                delta_net_bytes=delta,
            )
            totals.update(amounts)
            by_rank.setdefault((flow_id, rank), Counter()).update(amounts)
    if not totals:
        raise ValueError(f'No committed window updates in {trace}; check the release libraries')
    summary = dict(totals=dict(totals),
                   by_flow_rank=[dict(flow_id=flow_id, rank=rank, **counts)
                                 for (flow_id, rank), counts in sorted(by_rank.items())],
                   flows_without_updates=sorted(set(flow_ids) - {flow_id for flow_id, _ in by_rank}))
    output.write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    return totals


def available_memory():
    if sys.platform == 'darwin':
        stats = subprocess.check_output(['/usr/bin/vm_stat'], text=True, timeout=3)
        page_size = re.search(r'page size of (\d+) bytes', stats)
        counts = dict(re.findall(r'^(Pages free|Pages purgeable|File-backed pages):\s+(\d+)', stats, re.M))
        if page_size and len(counts) == 3:
            # Approximate XNU's readily reclaimable pages, excluding compressed memory.
            return int(page_size[1]) * sum(int(count) for count in counts.values())
    elif sys.platform.startswith('linux'):
        with open('/proc/meminfo', encoding='ascii') as stats:
            for line in stats:
                if line.startswith('MemAvailable:'):
                    return int(line.split()[1]) * 1024
    raise ValueError('Available RAM statistics are missing')


def start_case(job, layout, *, diagnostic=False):
    root, config, _, _, workload, timeout = job
    log_dir = logs_root(layout, workload['profile']) / case_scenario_folder(workload)
    if diagnostic:
        log_dir /= 'diagnostics'
        if 'window_update_flow_ids' in workload:
            log_dir /= WINDOW_TRACE_FOLDER
        diagnostics = root / f'{config}.diagnostics'
        if diagnostics.exists():
            shutil.rmtree(diagnostics)
        diagnostics.mkdir()
    log = log_dir / f'{config}.log'
    # A killed attempt may leave an unpublished result in the private staging directory.
    for suffix in ('.json', '.json.tmp'):
        (root / f'{config}{suffix}').unlink(missing_ok=True)
    argv = command(config)
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('w', encoding='utf-8') as output:
        output.write(json.dumps(argv) + '\n')
        output.flush()
        process = subprocess.Popen(argv, cwd=root, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
    return RunningCase(job, process, log, time.monotonic() + timeout)


def finish_case(case, layout, *, diagnostic=False):
    root, config, protocol, k, workload, _ = case.job
    log = case.log
    with log.open('a', encoding='utf-8') as output:
        output.write(f'\nExit code: {case.process.returncode}\n')
    if case.process.returncode != 0:
        raise RuntimeError(f'{config} failed; inspect {log}')
    staged = root / f'{config}.json'
    with staged.open(encoding='utf-8') as handle:
        result = json.load(handle)
    if result.get('schema_version') != 1:
        raise ValueError(f'{config} did not produce supported aggregate metrics; inspect {log}')
    if not {'endpoint_pairs', 'transport_recovery', 'link_pressure'}.issubset(result):
        raise ValueError(f'{config} produced outdated workload metrics; rebuild {LIBRARY.parent.parent}')
    if (result.get('offered_flows') != workload['scheduled_flows'] or
            result.get('offered_bytes') != workload['scheduled_bytes']):
        raise ValueError(f'{config} did not register every scheduled transfer; inspect {log}')
    if diagnostic and result.get('duration_s') != workload['duration_s']:
        raise ValueError(f'{config} did not use the diagnostic time limit; inspect {log}')
    result['case'] = {'controller': protocol, 'requested_subflows': k, 'workload': workload}
    staged.write_text(json.dumps(result, separators=(',', ':'), allow_nan=False) + '\n', encoding='utf-8')
    results = results_root(layout, workload['profile']) / case_scenario_folder(workload)
    if diagnostic:
        diagnostics = root / f'{config}.diagnostics'
        if 'hotspot' in workload:
            hotspot = diagnostics / 'hotspot_bytes.csv'
            if not hotspot.is_file() or not hotspot.stat().st_size:
                raise ValueError(f'{config} did not produce {hotspot.name}; inspect {log}')
        names = DIAGNOSTIC_CSVS + (('window_adjustments.csv',) if workload.get('detailed_sender') else ())
        destination = results / 'diagnostics'
        if flow_ids := workload.get('window_update_flow_ids'):
            destination /= WINDOW_TRACE_FOLDER
            trace = diagnostics / 'window_updates.csv'
            if not trace.is_file():
                raise ValueError(f'{config} did not produce {trace.name}; inspect {log}')
            totals = summarize_window_updates(trace, diagnostics / 'window_update_summary.json', flow_ids)
            print(f'{config}: {totals["commits"]:,} commits, Alpha removed {totals["alpha_removed_bytes"]:,} B, '
                  f'Omega restored {totals["omega_restored_bytes"]:,} B, '
                  f'Delta added {totals["delta_added_bytes"]:,} B and removed {totals["delta_removed_bytes"]:,} B',
                  flush=True)
            names += (trace.name,)
        for name in names:
            csv_path = diagnostics / name
            if not csv_path.is_file() or not csv_path.stat().st_size:
                raise ValueError(f'{config} did not produce {name}; inspect {log}')
            with csv_path.open('rb') as source, gzip.open(csv_path.with_suffix('.csv.gz'), 'wb', compresslevel=3) as target:
                shutil.copyfileobj(source, target)
            csv_path.unlink()
        staged.replace(diagnostics / staged.name)
        destination /= config
        destination.parent.mkdir(parents=True, exist_ok=True)
        backup = root / f'{config}.previous'
        if destination.exists():
            destination.rename(backup)
        try:
            diagnostics.rename(destination)
        except OSError:
            if backup.exists():
                backup.rename(destination)
            raise
        if backup.exists():
            shutil.rmtree(backup)
        print(f'Saved {destination}', flush=True)
        return

    destination = results / staged.name
    destination.parent.mkdir(parents=True, exist_ok=True)
    staged.replace(destination)
    log.unlink(missing_ok=True)
    print(f'Saved {destination}', flush=True)


def run_cases(jobs, cores, layout, *, diagnostic=False):
    pending = deque(jobs)
    running = []
    limit = min(cores, len(jobs))
    completed = 0
    next_memory_check = time.monotonic()
    warned = False

    def finish(case):
        nonlocal completed
        running.remove(case)
        finish_case(case, layout, diagnostic=diagnostic)
        completed += 1
        print(f'Simulations: {completed}/{len(jobs)}', flush=True)

    try:
        while pending or running:
            if STOP.is_set():
                raise KeyboardInterrupt
            now = time.monotonic()
            for case in running[:]:
                if case.process.poll() is not None:
                    finish(case)
                elif now >= case.deadline:
                    terminate(case.process)
                    with case.log.open('a', encoding='utf-8') as output:
                        output.write('\nTIMEOUT\n')
                    raise RuntimeError(f'{case.job[1]} timed out; inspect {case.log}')

            if now >= next_memory_check and (pending or running):
                next_memory_check = now + MEMORY_CHECK_SECONDS
                try:
                    available = available_memory()
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    if not warned:
                        print(f'Unable to check available RAM: {error}. Will retry in 30 seconds.',
                              file=sys.stderr, flush=True)
                    warned = True
                else:
                    warned = False
                    if available <= MEMORY_RESERVE and limit > 1:
                        previous = min(limit, len(running) or len(pending))
                        limit = max(1, previous - MEMORY_WORKER_STEP)
                        print(f'RAM headroom {available / 1e9:.1f} GB. Reducing workers {previous} to {limit}.',
                              flush=True)
                        victims = running[limit:]
                        killed = set()
                        for case in victims:
                            if case.process.poll() is None:
                                try:
                                    # Reclaim RAM immediately and avoid producing a partial result in finish().
                                    os.killpg(case.process.pid, signal.SIGKILL)
                                    killed.add(case.process.pid)
                                except ProcessLookupError:
                                    pass
                        for case in victims:
                            status = case.process.wait()
                            if status == -signal.SIGKILL and case.process.pid in killed:
                                running.remove(case)
                                pending.append(case.job)
                                print(f'Requeued {case.job[1]} after memory cancellation.', flush=True)
                            else:
                                finish(case)

            while pending and len(running) < limit and not STOP.is_set():
                running.append(start_case(pending.popleft(), layout, diagnostic=diagnostic))
            if running:
                time.sleep(min(1, max(0, next_memory_check - time.monotonic())))
        if STOP.is_set():
            raise KeyboardInterrupt
    finally:
        for case in running:
            terminate(case.process)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--layout', choices=LAYOUT_NAMES, default=DEFAULT_LAYOUT,
                        help='Terminal layout (default: %(default)s)')
    parser.add_argument('--sim-time', type=float, default=DURATION, help='Simulation duration in seconds (default: 600)')
    parser.add_argument('--route-store', type=Path, help='Override the selected layout’s saved route store')
    parser.add_argument('--offered-mbps', type=float,
                        help='Expected offered payload in Mbps (default: 520 for eastbound76, 670 for eastbound24, otherwise 640)')
    parser.add_argument('--profile', choices=PROFILES, default=DEFAULT_PROFILE,
                        help='Download sizes: SpaceGEN Web, or the earlier web search (default: %(default)s)')
    parser.add_argument('--workload-seed', nargs='+', type=int,
                        help='One or more workload seeds, each shared across controllers and K (default: 1–5)')
    parser.add_argument('--protocols', nargs='+', choices=(*PROTOCOLS, *DIAGNOSTIC_ONLY_PROTOCOLS),
                        help='Controllers to run. Alpha and Delta are available in the 520 Mbps eastbound76 diagnostic.')
    parser.add_argument('--ks', nargs='+', type=int, choices=SUBFLOW_COUNTS,
                        help='Requested subflow counts for multipath controllers (default: 1–5)')
    parser.add_argument('--diagnostic', action='store_true',
                        help='Seed-1 Omega and OrbUncoupled diagnostics at 640 Mbps (eastbound, K=3 and K=5, '
                             '20–120 s) or 520 Mbps (both eastbound layouts, K=5, 80–180 s)')
    parser.add_argument('--trace-window-updates', action='store_true',
                        help='Trace committed windows for six matched large downloads in the eastbound76 diagnostic')
    parser.add_argument('--cores', type=int, default=1, help='Maximum simultaneous simulations')
    parser.add_argument('--sim-timeout-seconds', type=float, default=16 * 3600,
                        help='Wall-clock limit per traffic simulation (default: 16 hours)')
    parser.add_argument('--dry-run', action='store_true', help='Generate the workload in memory and print the run scope')
    args = parser.parse_args(argv)
    if not math.isfinite(args.sim_time) or args.sim_time <= 3:
        parser.error('--sim-time must be finite and above 3 seconds')
    if args.cores < 1 or not math.isfinite(args.sim_timeout_seconds) or args.sim_timeout_seconds <= 0:
        parser.error('Cores and wall-clock timeout must be positive')
    layout = get_layout(args.layout)
    if args.offered_mbps is None:
        args.offered_mbps = layout.default_offered_mbps
    seeds = tuple(dict.fromkeys(args.workload_seed or ((1,) if args.diagnostic else DEFAULT_WORKLOAD_SEEDS)))
    protocols = args.protocols or (DIAGNOSTIC_PROTOCOLS if args.diagnostic else PROTOCOLS)
    if any(seed < 0 for seed in seeds):
        parser.error('--workload-seed values must be nonnegative')
    if args.diagnostic and args.profile != 'web-search':
        parser.error('--diagnostic replays the web-search workload; add --profile web-search')
    diagnostic_start, diagnostic_end = DIAGNOSTIC_START, DIAGNOSTIC_END
    diagnostic_ks = DIAGNOSTIC_KS
    diagnostic_cuts = None
    hotspot_pairs = ()
    detailed_sender = False
    if args.diagnostic:
        if args.sim_time != DURATION or seeds != (1,):
            parser.error('--diagnostic requires a 600 s source schedule and workload seed 1')
        if args.layout in ('eastbound', 'eastbound76') and args.offered_mbps == 520:
            diagnostic_start, diagnostic_end = MATCHED_DIAGNOSTIC_START, MATCHED_DIAGNOSTIC_END
            diagnostic_ks = (5,)
            diagnostic_cuts = MATCHED_DIAGNOSTIC_CUTS
            detailed_sender = args.layout == 'eastbound76'
            terminal_ids = {name: index for index, (name, _, _) in enumerate(layout.terminals)}
            hotspot_pairs = tuple((terminal_ids[server], terminal_ids[client]) for server, client in HOTSPOT_PAIRS)
            if any(pair not in layout.pairs for pair in hotspot_pairs):
                raise ValueError(f'Hotspot endpoint pairs are missing from {layout.name}')
        elif (args.layout, args.offered_mbps) != ('eastbound', DEFAULT_OFFERED_MBPS):
            parser.error('--diagnostic supports eastbound at 640 Mbps and either eastbound layout at 520 Mbps')
        allowed = (*DIAGNOSTIC_PROTOCOLS, *DIAGNOSTIC_ONLY_PROTOCOLS) if detailed_sender else DIAGNOSTIC_PROTOCOLS
        if set(protocols) - set(allowed) or set(args.ks or ()) - set(diagnostic_ks):
            parser.error(f'--diagnostic supports {", ".join(allowed)} at K={", ".join(map(str, diagnostic_ks))}')
    elif set(protocols) & DIAGNOSTIC_ONLY_PROTOCOLS.keys():
        parser.error('Alpha, Delta and the earlier Omega run only in diagnostics. Alpha and Delta also require '
                     '--layout eastbound76 --offered-mbps 520 --diagnostic')
    if args.trace_window_updates and (not detailed_sender or set(protocols) - set(WINDOW_TRACE_PROTOCOLS)):
        parser.error('--trace-window-updates requires the eastbound76 diagnostic and --protocols Alpha, Delta or Omega')
    subflow_counts = args.ks or (diagnostic_ks if args.diagnostic else SUBFLOW_COUNTS)
    store = (args.route_store or layout.store).resolve()
    cases = list(dict.fromkeys((protocol, k) for protocol in protocols
                              for k in ([1] if protocol == 'OrbSingle' else subflow_counts)))
    scenario = scenario_folder(args.sim_time, args.offered_mbps)
    results = results_root(layout, args.profile)
    staging_parent = results / scenario / 'diagnostics' if args.diagnostic else results
    sizes = size_profile(args.profile)
    print(f'{PROFILE_LABELS[args.profile]} ({layout.name}): {len(cases) * len(seeds)} runs '
          f'({len(cases)} configurations × {len(seeds)} workload seeds)', flush=True)
    if args.dry_run:
        print(f'Saved routes: {store}')
        if args.diagnostic:
            folder = Path('diagnostics')
            if args.trace_window_updates:
                folder /= WINDOW_TRACE_FOLDER
            print(f'Diagnostic results: {results / scenario / folder}')
            print(f'Diagnostic logs: {logs_root(layout, args.profile) / scenario / folder}')
        else:
            print(f'Aggregate results: {results / scenario}')
    else:
        routes.check_workload_routes(store, args.sim_time, routing_definitions(layout))
        if not any(LIBRARY.with_name(f'lib{LIBRARY.name}{suffix}').is_file() for suffix in ('.so', '.dylib')):
            raise FileNotFoundError(f'Build the release library for {leo.PROJECT_DIR} before running this workload')
        staging_parent.mkdir(parents=True, exist_ok=True)

    start, end = arrival_window(args.sim_time)
    with ExitStack() as batches:
        jobs = []
        for seed in seeds:
            flows = layout_flows(layout, start, end, args.offered_mbps, seed, args.profile)
            if not flows:
                raise ValueError(f'Workload seed {seed} has no arrivals. Increase the load or duration.')
            if reuses_ports(args.profile):
                # The receiving endpoint picks each slot when the download starts.
                slots, max_offset = [-1] * len(flows), PORT_SLOTS * PORT_STRIDE - 1
            else:
                slots, max_offset = port_slots(flows, len(layout.terminals))
            payload_bytes = sum(flow.bytes for flow in flows)
            print(f'Seed {seed}: {len(flows):,} downloads over {start:g}–{end:g}s; '
                  f'{args.offered_mbps:g} Mbps offered ({payload_bytes * 8 / (end-start) / 1e6:.1f} Mbps drawn)',
                  flush=True)
            scheduled_flows, scheduled_slots = flows, slots
            scheduled_bytes = payload_bytes
            duration, arrival_end = args.sim_time, end
            diagnostic_ids = ()
            window_trace_ids = ()
            if args.diagnostic:
                duration = arrival_end = diagnostic_end
                scheduled_flows = [flow for flow in flows if flow.start < arrival_end]
                scheduled_slots = slots[:len(scheduled_flows)]
                scheduled_bytes = sum(flow.bytes for flow in scheduled_flows)
                diagnostic_ids = diagnostic_flow_ids(scheduled_flows, diagnostic_start, diagnostic_end,
                                                     cuts=diagnostic_cuts)
                if not diagnostic_ids:
                    raise ValueError(f'No eligible diagnostic downloads in workload seed {seed}')
                print(f'Run to {duration:g}s with {len(scheduled_flows):,} arrivals from the original schedule. '
                      f'Sample {len(diagnostic_ids)} selected downloads over {diagnostic_start}–{diagnostic_end}s.', flush=True)
                if args.trace_window_updates:
                    original_sample = set(diagnostic_ids)
                    eligible = [flow for flow in scheduled_flows
                                if flow.id in original_sample and flow.bytes > 10_000_000]
                    selected_ids = []
                    boundaries = (diagnostic_start, *MATCHED_DIAGNOSTIC_CUTS)
                    for left, right in zip(boundaries, boundaries[1:]):
                        candidates = sorted((flow for flow in eligible if left <= flow.start < right),
                                            key=lambda flow: (-flow.bytes, flow.id))
                        selected_ids.extend(flow.id for flow in candidates[:WINDOW_TRACE_FLOWS_PER_INTERVAL])
                    window_trace_ids = tuple(sorted(selected_ids))
                    if not window_trace_ids:
                        raise ValueError('No eligible large downloads in the diagnostic sample')
                    print(f'Window trace flow IDs: {", ".join(map(str, window_trace_ids))}', flush=True)
            if args.dry_run:
                for protocol, k in cases:
                    print(case_name(protocol, k, seed, args.profile))
                continue

            root = Path(batches.enter_context(tempfile.TemporaryDirectory(
                prefix=f'.{args.profile}-seed{seed}-', dir=staging_parent)))
            schedule = root / 'arrivals.csv'
            write_schedule(schedule, scheduled_flows, scheduled_slots)
            schedule_hash = hashlib.sha256(schedule.read_bytes()).hexdigest()
            workload = dict(profile=args.profile, layout=layout.name, cdf_source=sizes.source, cdf_mean_bytes=sizes.mean_bytes,
                            terminals=[name for name, _, _ in layout.terminals],
                            offered_mbps=args.offered_mbps, seed=seed, arrival_start_s=start,
                            arrival_end_s=arrival_end, duration_s=duration, scheduled_flows=len(scheduled_flows),
                            scheduled_bytes=scheduled_bytes, schedule_sha256=schedule_hash)
            if args.diagnostic:
                archive = root / 'original_arrivals.csv'
                write_schedule(archive, flows, slots)
                baseline_hash = hashlib.sha256(archive.read_bytes()).hexdigest()
                verify_diagnostic_schedule(results / scenario, cases, seed, baseline_hash)
                prefix = root / 'diagnostic_arrivals.csv'
                shutil.copyfile(schedule, prefix)
                cohort = root / 'selected_flows.csv'
                selected = set(diagnostic_ids)
                selected_rows = [(flow, slot) for flow, slot in zip(scheduled_flows, scheduled_slots, strict=True)
                                 if flow.id in selected]
                write_schedule(cohort, *zip(*selected_rows, strict=True))
                publish_diagnostic_inputs((
                    (archive, staging_parent / schedule.name),
                    (prefix, staging_parent / prefix.name),
                    (cohort, staging_parent / cohort.name),
                ))
                arrivals_sizes_hash = hashlib.sha256(''.join(
                    f'{flow.id},{flow.start:.12f},{flow.bytes}\n' for flow in flows
                ).encode('ascii')).hexdigest()
                workload.update(baseline_duration_s=args.sim_time, baseline_arrival_end_s=end,
                                baseline_schedule_sha256=baseline_hash, arrivals_sizes_sha256=arrivals_sizes_hash,
                                tcp_recording_start_s=diagnostic_start, tcp_recording_end_s=diagnostic_end)
                if hotspot_pairs:
                    workload['hotspot'] = dict(start_s=HOTSPOT_START, end_s=HOTSPOT_END, pairs=hotspot_pairs)
                if detailed_sender:
                    workload['detailed_sender'] = True
                if window_trace_ids:
                    selected = set(window_trace_ids)
                    trace_cohort = root / 'window_selected_flows.csv'
                    trace_rows = [(flow, slot) for flow, slot in selected_rows if flow.id in selected]
                    write_schedule(trace_cohort, *zip(*trace_rows, strict=True))
                    trace_folder = staging_parent / WINDOW_TRACE_FOLDER
                    trace_folder.mkdir(exist_ok=True)
                    publish_diagnostic_inputs(((trace_cohort, trace_folder / 'selected_flows.csv'),))
                    workload['window_update_flow_ids'] = window_trace_ids
                print(f'Seed {seed} original schedule SHA-256: {baseline_hash}\n'
                      f'Diagnostic schedule prefix SHA-256: {schedule_hash}\n'
                      f'Full arrival times and sizes SHA-256: {arrivals_sizes_hash}', flush=True)
            write_config(root, store, args.sim_time, max_offset, cases, seed, layout,
                         diagnostic_ids=window_trace_ids or diagnostic_ids, diagnostic_end=diagnostic_end,
                         hotspot_pairs=hotspot_pairs, detailed_sender=detailed_sender,
                         trace_window_updates=args.trace_window_updates, profile=args.profile)
            jobs.extend((root, case_name(protocol, k, seed, args.profile), protocol, k, workload, args.sim_timeout_seconds)
                        for protocol, k in cases)
        if jobs:
            run_cases(jobs, args.cores, layout, diagnostic=args.diagnostic)


def stop(signum, _frame):
    STOP.set()


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit('Cancelled workload simulations')
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit(str(error))
