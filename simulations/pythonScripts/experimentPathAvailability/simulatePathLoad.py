#!/usr/bin/env python3
"""Simulate the link sharing model's Americas–Europe pairs with TCP traffic on the LEO constellation.

Each of the 18 pairs sends one backlogged connection from its Americas end to its Europe end. Every pair has its own
two terminals, so each pair has its own access links, as in the model. All links run at 100 Mb/s. The routes come
from a saved catalog of up to ten edge-disjoint paths per pair, the same limit as the model. The runs compare the
evaluation's controllers on the first K paths with OrbCC single path on the shortest path. Each controller uses the
evaluation's transport, queues and Delta settings. The summary table also gives the model's max-min fair rates for the
matching cases.
"""

import argparse
from argparse import Namespace
from collections import defaultdict
import csv
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import random
import re
import shlex
import shutil
import sys

import numpy as np

SCRIPT_DIR = Path(__file__).resolve().parent
SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPTS / 'experimentWorkload'))
sys.path.insert(0, str(SCRIPTS))

import saveWorkloadRoutes as routes  # noqa: E402  (also puts experimentLeo on the path)
from saveWorkloadRoutes import leo, runner  # noqa: E402
from runExperiments import logged, parallel  # noqa: E402
from workloadTopology import Layout, routing_definitions  # noqa: E402

from evaluation import MAIN, OMEGA_SHUFFLE_THRESHOLD, PROTOCOLS as EVALUATION_PROTOCOLS  # noqa: E402
from modelPathLoad import DURATION, PATH_COUNTS, REGIONS, americas_europe, jain, plots_root as model_root  # noqa: E402
from plotStyle import COLOURS, RTT_SIZE, plot_style, save_figure, top_legend  # noqa: E402
from runExperimentPathAvailability import ISL_COUNTS, SIM_DIR, check_library, run_name, select_pairs  # noqa: E402

CATALOG_PATHS = 10  # The model ranks up to ten edge-disjoint paths per pair.
ACCESS_BPS = 100e6
WARMUP = 10
START_SEED = 1
INI = 'pathLoad.ini'
# The evaluation's controllers and OrbCC single path. Alpha and Delta run when --protocols names them.
DEFAULT_PROTOCOLS = (*MAIN, 'OrbSingle')
PROTOCOLS = (*DEFAULT_PROTOCOLS, 'Alpha', 'Delta')
# Higher K spreads the subflows so far that little contention is left to balance.
DEFAULT_KS = (3,)
TRANSPORTS = {name: leo.PROTOCOLS[name][:2] if name == 'OrbSingle' else EVALUATION_PROTOCOLS[name][:2]
              for name in PROTOCOLS}
LABELS = {name: 'OrbCC single path' if name == 'OrbSingle' else EVALUATION_PROTOCOLS[name][2] for name in PROTOCOLS}
# Queues as in the evaluation. Other controllers use drop-tail queues.
QUEUES = {'OmegaPlus': 'MpOrbDeltaQueue', 'Delta': 'MpOrbDeltaQueue', 'Alpha': 'PintQueue', 'OrbUncoupled': 'PintQueue',
          'OrbSingle': 'PintQueue', 'LeoCCUncoupled': 'LeoccQueue'}
# Delta shuffling as in the evaluation: budget fraction, utilisation threshold and starter counting.
DELTA_QUEUES = {'OmegaPlus': (0.10, OMEGA_SHUFFLE_THRESHOLD, True), 'Delta': (0.05, 0.75, False)}
CONTROLLER_LINES = {
    'LeoCCUncoupled': ['**.tcp.subflowAlgorithmClass = "LeoccFlavour"', f'**.tcp.initialSsthresh = {4000 * leo.MSS}'],
    # The evaluation gives SaTCP a handover schedule. Here the constellation's handover oracle predicts each
    # terminal handover.
    'SaTCPUncoupled': ['**.tcp.subflowAlgorithmClass = "SatcpFlavour"', '**.tcp.scenario = xml("<script></script>")',
                       '**.tcp.useLeosatellitesHandoverOracle = true'],
}
# Projects whose libraries a controller also needs. EvaluationSatcp is defined in mporbExperiments.
CONTROLLER_PROJECTS = {'LeoCCUncoupled': ('leocc',), 'SaTCPUncoupled': ('satcp', 'mporbExperiments')}
# The model case each protocol corresponds to. Ideal balancing is the bound MPOrb aims for.
MODEL_CASES = {'OrbSingle': 'shortest', 'OrbUncoupled': 'uncoupled_k{k}', 'OmegaPlus': 'balanced_k{k}'}


@dataclass(frozen=True)
class PathLoadLayout(Layout):
    root: Path = None

    @property
    def store(self):
        return self.root / 'routes'

    @property
    def logs(self):
        return SIM_DIR / 'logs/experimentPathAvailability' / self.root.name


def results_root(duration, isls=4):
    return SIM_DIR / 'experiments/experimentPathAvailability/results' / run_name(f'simulation-{duration}s', isls)


def plots_root(duration, isls=4):
    return SIM_DIR / 'plots/experimentPathAvailability' / run_name(f'simulation-{duration}s', isls)


def simulated_pairs():
    """The model's Americas–Europe pairs, each from its Americas site to its Europe site."""
    with (SCRIPT_DIR / 'sites.csv').open(encoding='utf-8', newline='') as source:
        sites = list(csv.DictReader(source))
    drawn, _ = select_pairs(sites)
    pairs = []
    for pair_id, pair in enumerate(drawn):
        sender, receiver = sites[pair['source']], sites[pair['destination']]
        if not americas_europe(sender, receiver):
            continue
        if REGIONS[sender['region']] == 'Europe':
            sender, receiver = receiver, sender
        pairs.append(dict(pair_id=pair_id, sender=sender, receiver=receiver,
                          name=f"{sender['site']}–{receiver['site']}"))
    return pairs


def layout(root, pairs, isls=4):
    """Terminal 2i sends pair i's traffic and terminal 2i+1 receives it. Saved path group i is pair i."""
    terminals = tuple((f"{site['site']} {pair['pair_id']}", float(site['latitude']), float(site['longitude']))
                      for pair in pairs for site in (pair['sender'], pair['receiver']))
    return PathLoadLayout('pathload', terminals, 'PathLoad', tuple((2 * i, 2 * i + 1) for i in range(len(pairs))),
                          path_count=CATALOG_PATHS, isls_per_satellite=isls, root=root)


def case_name(protocol, k):
    return f'{protocol}_K{k}'


def cases(protocols, ks):
    return [(protocol, k) for protocol in protocols for k in ((1,) if protocol == 'OrbSingle' else ks)]


def start_times(count):
    rng = random.Random(START_SEED)
    return [round(rng.uniform(1, 2), 6) for _ in range(count)]


def recording_lines():
    # Senders run session apps without threads, so this records receiver goodput only.
    scope = '*.userTerminal[*].app[0].thread_*.goodput'
    return [f'{scope}.statistic-recording = true', f'{scope}.result-recording-modes = vector',
            f'{scope}:vector.vector-recording = true',
            '**.tcp.conn-temp.**.statistic-recording = false', '**.statistic-recording = false',
            '**.vector-recording = false', '**.scalar-recording = false', '**.bin-recording = false',
            '**.param-recording = false']


def case_lines(protocol, k, starts, duration):
    tcp, algorithm = TRANSPORTS[protocol]
    single, leocc = protocol == 'OrbSingle', protocol == 'LeoCCUncoupled'
    groups = '' if single else ' '.join(map(str, range(len(starts))))
    lines = ['', f'[Config {case_name(protocol, k)}]', 'extends = PathLoad',
             f'**.tcp.typename = "{tcp}"', f'**.tcp.tcpAlgorithmClass = "{algorithm}"',
             *CONTROLLER_LINES.get(protocol, ()),
             f'**.numberOfSubflows = {k}', f'**.ipv4.ip.kPathTcpPathGroups = "{groups}"',
             '**.ipv4.ip.kPathTcpPathGroup = -1', f'**.ipv4.ip.kPathTcpSubflows = {k}']
    for host in ('satellite', 'groundStation', 'userTerminal'):
        queue = f'*.{host}[*].ppp[*].queue'
        lines.append(f'{queue}.typename = "{QUEUES.get(protocol, "DropTailQueue")}"')
        if protocol in DELTA_QUEUES:
            fraction, threshold, starters = DELTA_QUEUES[protocol]
            lines += [f'{queue}.deltaShuffleFraction = {fraction:g}', f'{queue}.deltaShuffleInterval = 0s',
                      f'{queue}.deltaShuffleThreshold = {threshold:g}']
            if starters:
                lines.append(f'{queue}.pintCountStartingSubflows = true')
    for index, start in enumerate(starts):
        sender, receiver = 2 * index, 2 * index + 1
        lines += [f'*.userTerminal[{sender}].numApps = {2 if leocc else 1}', f'*.userTerminal[{receiver}].numApps = 1']
        source = dict(typename='"TcpGoodputSessionApp"' if single else '"MpTcpSessionApp"',
                      localPort=4000, connectPort=1000, connectAddress=f'"userTerminal[{receiver}]"',
                      tOpen=f'{start}s', tSend=f'{start}s', tClose=f'{duration + 1:g}s',
                      sendBytes='1MiB', dataTransferMode='"bytecount"')
        if not single:
            source.update(abortAtClose='false', keepBacklogged='true')
        lines += leo.app_lines(f'*.userTerminal[{sender}].app[0]', source)
        if leocc:
            # LeoCC reads reconfiguration from a probe of its path. The subflows share the terminal's address, so
            # one probe on the shortest path serves them all.
            lines += leo.app_lines(f'*.userTerminal[{sender}].app[1]', dict(
                typename='"LeoccPingApp"', startTime='0s', srcAddr=f'"userTerminal[{sender}]"',
                destAddr=f'"userTerminal[{receiver}]"', sendInterval='10ms', packetSize='1B'))
        lines += leo.app_lines(f'*.userTerminal[{receiver}].app[0]', dict(
            typename='"TcpSinkApp"' if single else '"MpTcpSinkApp"', localPort=1000,
            serverThreadModuleType='"tcpgoodputapplications.applications.tcpapp.TcpGoodputSinkAppThread"'))
    return lines + ['*.userTerminal[*].numApps = 0']


def write_inputs(root, store, duration, pair_count):
    """Write every case, selected or not, so a run's inputs do not depend on the selection."""
    shutil.copyfile(store / 'topology.ini', root / 'topology.ini')
    starts = start_times(pair_count)
    lines = ['include topology.ini', '', '[Config PathLoad]', 'seed-set = 1', f'sim-time-limit = {duration:g}s',
             'cmdenv-status-frequency = 60s', 'record-eventlog = false', *leo.replay_lines(store, root),
             *leo.transport_parameters(), *recording_lines()]
    for protocol, k in cases(PROTOCOLS, PATH_COUNTS):
        lines += case_lines(protocol, k, starts, duration)
    (root / INI).write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return starts


def ensure_routes(args, path_layout, definitions):
    try:
        routes.check_workload_routes(path_layout.store, args.duration, definitions)
        print(f'Reusing the saved routes at {path_layout.store}', flush=True)
    except (FileNotFoundError, ValueError):
        routes.save_routes(Namespace(sim_time=args.duration, primary_store=args.primary_store, rerun=False,
                                     sim_timeout_seconds=args.sim_timeout_seconds), path_layout, definitions)
    return leo.check_routes(path_layout.store, args.duration, definitions=definitions)


def libraries(protocol):
    extra = [leo.SAMPLES_DIR / project / 'src' / project for project in CONTROLLER_PROJECTS.get(protocol, ())]
    return [*runner.libraries(dict(protocol='PathLoad')), *extra]


def command(protocol, config):
    arguments = runner.command(dict(config=config, protocol='PathLoad'))
    arguments[arguments.index('-f') + 1] = INI
    for project in CONTROLLER_PROJECTS.get(protocol, ()):
        arguments[arguments.index('-n') + 1] += f':{leo.SAMPLES_DIR / project / "src"}'
        arguments += ['-l', str(leo.SAMPLES_DIR / project / 'src' / project)]
    return arguments


def output(root, config, suffix):
    return root / 'results' / f'{config}-#0{suffix}'


def fingerprint(root, protocol, config, route_hash):
    digest = hashlib.sha256(config.encode())
    digest.update(route_hash.encode())
    for name in (INI, 'topology.ini'):
        digest.update((root / name).read_bytes())
    for library in libraries(protocol):
        path = next((path for extension in ('.dylib', '.so')
                     if (path := library.parent / f'lib{library.name}{extension}').is_file()), None)
        if path is None:
            raise FileNotFoundError(f'Missing built library: {library}. Build it before simulating.')
        digest.update(json.dumps([str(path), leo.stat(path)]).encode())
    return digest.hexdigest()


def simulate(job):
    root, logs, protocol, config, route_hash, args = job
    expected = fingerprint(root, protocol, config, route_hash)
    marker = output(root, config, '.complete.json')
    if (not args.rerun and marker.is_file() and output(root, config, '.vec').is_file() and
            json.loads(marker.read_text()).get('fingerprint') == expected):
        return config
    for suffix in ('.vec', '.vci', '.sca', '.complete.json'):
        output(root, config, suffix).unlink(missing_ok=True)
    log = logs / f'{config}.log'
    if not logged(command(protocol, config), root, log, args.sim_timeout_seconds) or not output(root, config, '.vec').is_file():
        raise RuntimeError(f'{config} failed. See {log}')
    marker.write_text(json.dumps(dict(config=config, fingerprint=expected), indent=2) + '\n')
    return config


def read_goodput(path):
    """Goodput samples of each module in an OMNeT++ vector file."""
    vectors, series = {}, defaultdict(list)
    with path.open(encoding='utf-8') as source:
        for line in source:
            if line.startswith('vector '):
                parts = shlex.split(line)
                if parts[3].split(':')[0] == 'goodput':
                    columns = parts[4] if len(parts) > 4 else 'ETV'
                    vectors[parts[1]] = parts[2], 1 + columns.index('T'), 1 + columns.index('V')
            elif line[:1].isdigit():
                fields = line.split()
                if fields[0] in vectors:
                    module, time, value = vectors[fields[0]]
                    series[module].append((float(fields[time]), float(fields[value])))
    return series


def second_rates(samples, start, end, interval=1.0):
    """Mean rate in each whole second from start to end. Each sample is the rate over the interval before it."""
    rates = np.zeros(end - start)
    previous = None
    for time, value in samples:
        left = time - interval if previous is None else previous
        previous = time
        for second in range(max(start, math.floor(left)), min(end, math.ceil(time))):
            overlap = min(time, second + 1) - max(left, second)
            if overlap > 0:
                rates[second - start] += value * overlap
    return rates


def pair_rates(path, pair_count, start, end):
    """Each pair's goodput in each second, as a fraction of its access link."""
    rates = np.zeros((pair_count, end - start))
    for module, samples in read_goodput(path).items():
        match = re.search(r'userTerminal\[(\d+)\]\.app\[0\]\.thread_', module)
        if match and int(match[1]) % 2:
            rates[int(match[1]) // 2] += second_rates(samples, start, end)
    return rates / ACCESS_BPS


def model_rates(duration, pairs, start, end, isls=4):
    """The model's per-pair rates in the same seconds, keyed by model case, or None if the model has not run."""
    path = model_root(duration, isls) / 'load_model_pairs.csv'
    if not path.is_file():
        return None
    index = {pair['pair_id']: position for position, pair in enumerate(pairs)}
    rates = defaultdict(lambda: np.full((len(pairs), end - start), np.nan))
    with path.open(encoding='utf-8', newline='') as source:
        for row in csv.DictReader(source):
            second, pair = int(row['time_s']), int(row['pair_id'])
            if start <= second < end and pair in index:
                for key, value in row.items():
                    if key not in ('time_s', 'pair_id', 'pair'):
                        rates[key][index[pair], second - start] = float(value)
    return rates


def summary_row(case, source, rates):
    columns = [column[~np.isnan(column)] for column in rates.T]
    columns = [column for column in columns if column.size]
    values = rates[~np.isnan(rates)]
    return dict(case=case, source=source, mean_jain=np.mean([jain(column) for column in columns]),
                mean_min=np.mean([column.min() for column in columns]),
                mean_total=np.mean([column.sum() for column in columns]),
                mean_rate=values.mean(), p10_rate=np.percentile(values, 10))


def model_case(protocol, k):
    return MODEL_CASES[protocol].format(k=k) if protocol in MODEL_CASES else None


def analyse(root, output_dir, duration, pairs, selected, isls=4):
    start, end = WARMUP, duration - 1
    simulated = {case_name(protocol, k): pair_rates(output(root, case_name(protocol, k), '.vec'), len(pairs),
                                                    start, end)
                 for protocol, k in selected}
    model = model_rates(duration, pairs, start, end, isls)
    output_dir.mkdir(parents=True, exist_ok=True)
    seconds = range(start, end)
    write_rows(output_dir / 'simulation_seconds.csv', [
        dict(time_s=second, **{f'{metric}_{name}': value for name, rates in simulated.items()
                               for metric, value in (('jain', jain(rates[:, i])), ('min', rates[:, i].min()),
                                                     ('total', rates[:, i].sum()))})
        for i, second in enumerate(seconds)])
    write_rows(output_dir / 'simulation_pairs.csv', [
        dict(time_s=second, pair_id=pair['pair_id'], pair=pair['name'],
             **{name: rates[p, i] for name, rates in simulated.items()})
        for i, second in enumerate(seconds) for p, pair in enumerate(pairs)])
    summary = [summary_row(name, 'simulation', rates) for name, rates in simulated.items()]
    if model is None:
        print(f'No model results at {model_root(duration, isls)}. '
              f'Run modelPathLoad.py --duration {duration} --isls {isls} to compare.')
    else:
        summary += [summary_row(name, 'model', model[key]) for name, key in
                    ((case_name(protocol, k), model_case(protocol, k)) for protocol, k in selected) if key in model]
    write_rows(output_dir / 'simulation_summary.csv', summary)
    for k in sorted({k for protocol, k in selected if protocol != 'OrbSingle'}):
        plot([(protocol, case_k) for protocol, case_k in selected if protocol == 'OrbSingle' or case_k == k],
             k, simulated, output_dir)
    print(f'Simulation results at {output_dir}')
    return simulated, summary


def write_rows(path, rows):
    with path.open('w', encoding='utf-8', newline='') as target:
        writer = csv.DictWriter(target, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def cdf(ax, values, **style):
    values = np.sort(values[~np.isnan(values)])
    ax.step([0, *values, values.max() * 1.1], np.r_[0, np.arange(1, values.size + 1) / values.size, 1],
            where='post', **style)


def plot(selected, k, simulated, output_dir):
    """CDF over pair-seconds of each pair's goodput in Mb/s."""
    import matplotlib.pyplot as plt

    capacity = ACCESS_BPS / 1e6
    with plot_style():
        fig, ax = plt.subplots(figsize=RTT_SIZE)
        for protocol, case_k in selected:
            cdf(ax, simulated[case_name(protocol, case_k)].ravel() * capacity, color=COLOURS[protocol],
                linewidth=.9, label=LABELS[protocol])
        # Leave room past the access rate so the jump of pairs at their full rate shows.
        ax.set(xlabel=f'Goodput, $K{{=}}{k}$ (Mb/s)', ylabel='CDF', xlim=(0, 1.03 * capacity), ylim=(0, 1),
               xticks=np.linspace(0, capacity, 6), yticks=(0, .5, 1))
        ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda value, _: f'{value:g}'))
        top_legend(ax)
        save_figure(fig, output_dir / f'simulation_rate_cdf_k{k}', formats=('pdf',))
        plt.close(fig)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--duration', type=int, default=DURATION, help=f'Simulated seconds, default {DURATION}')
    parser.add_argument('--protocols', nargs='+', choices=PROTOCOLS, default=DEFAULT_PROTOCOLS)
    parser.add_argument('--ks', nargs='+', type=int, choices=PATH_COUNTS, default=DEFAULT_KS,
                        help='Paths per multipath connection, default 3')
    parser.add_argument('--isls', type=int, choices=ISL_COUNTS, default=4,
                        help='Inter-satellite links per satellite, default 4')
    parser.add_argument('--cores', type=int, default=1)
    parser.add_argument('--step', choices=('all', 'routes', 'simulate', 'analyse'), default='all')
    parser.add_argument('--primary-store', type=Path, help='Reuse primary routes covering the duration from this store')
    parser.add_argument('--sim-timeout-seconds', type=float, default=72 * 3600,
                        help='Wall-clock limit per simulation, default 72 hours')
    parser.add_argument('--rerun', action='store_true', help='Replace completed simulations')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    if args.duration <= WARMUP + 2:
        parser.error(f'The duration must leave a measurement window after the {WARMUP} s warmup')
    if args.cores < 1:
        parser.error('--cores must be at least 1')
    root = results_root(args.duration, args.isls)
    pairs = simulated_pairs()
    path_layout = layout(root, pairs, args.isls)
    definitions = routing_definitions(path_layout)
    selected = cases(args.protocols, args.ks)
    if args.dry_run:
        print(f'{len(pairs)} Americas–Europe pairs, {args.duration} s, up to {CATALOG_PATHS} saved paths per pair')
        print(f'Routes at {path_layout.store}')
        print(f'{len(selected)} simulations selected')
        for protocol, k in selected:
            print(case_name(protocol, k))
        return
    root.mkdir(parents=True, exist_ok=True)
    if args.step in ('all', 'routes', 'simulate'):
        check_library()
        route_hash = ensure_routes(args, path_layout, definitions)
    if args.step in ('all', 'simulate'):
        write_inputs(root, path_layout.store, args.duration, len(pairs))
        jobs = [(root, path_layout.logs, protocol, case_name(protocol, k), route_hash, args)
                for protocol, k in selected]
        print(f'Simulating {len(jobs)} runs of {args.duration} s. Logs in {path_layout.logs}', flush=True)
        parallel(simulate, jobs, args.cores)
    if args.step in ('all', 'analyse'):
        analyse(root, plots_root(args.duration, args.isls), args.duration, pairs, selected, args.isls)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit('Cancelled')
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit(str(error))
