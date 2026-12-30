"""Generate paired MPOrb evaluation runs and their hard-handover schedules."""

import json
import math
import random
import xml.etree.ElementTree as ET

from experiments import MSS, PROTOCOLS as ORIGINAL_PROTOCOLS, SIM_DIR, general, set_channel, write_scenario
from plotStyle import COLOURS


ROOT = SIM_DIR / 'experiments' / 'evaluation'
OMEGA_PROFILE = 'omega-shuffle10-boost095'
OMEGA_SHUFFLE_THRESHOLD = 0.90
NED = SIM_DIR.parent / 'src' / 'evaluation' / 'EvaluationDumbbell.ned'
PARETO_NED = NED.with_name('EvaluationPareto.ned')
PROTOCOLS = {
    'Delta': (*ORIGINAL_PROTOCOLS['Delta'][:2], 'Delta', COLOURS['Delta']),
    'Omega': (*ORIGINAL_PROTOCOLS['Omega'][:2], 'MPOrb (earlier Omega)', COLOURS['Omega']),
    'OmegaSlope04': ('MpOrb', 'MpOrbOmega', 'MPOrb slope 0.4', COLOURS['OmegaSlope04']),
    'OmegaFlat90': ('MpOrb', 'MpOrbOmega', 'MPOrb flat 0.90', COLOURS['OmegaFlat90']),
    'OmegaBoost10': ('MpOrb', 'MpOrbOmegaBoost10', 'MPOrb 20% boost cap', COLOURS['OmegaBoost10']),
    'OmegaPlus': ('MpOrb', 'MpOrbOmegaPlus', 'MPOrb', COLOURS['OmegaPlus']),
    'OmegaStartup': ('MpOrb', 'MpOrbOmegaStartup', 'MPOrb startup', COLOURS['OmegaStartup']),
    'Alpha': (*ORIGINAL_PROTOCOLS['Alpha'][:2], 'Alpha', COLOURS['Alpha']),
    'OrbUncoupled': (*ORIGINAL_PROTOCOLS['OrbUncoupled'][:2], 'OrbCC uncoupled', COLOURS['OrbUncoupled']),
    'LeoCCUncoupled': ('MpTcp', 'MpTcpMetaCubic', 'LeoCC uncoupled', COLOURS['LeoCCUncoupled']),
    'SaTCPUncoupled': ('EvaluationSatcp', 'MpTcpMetaCubic', 'SaTCP uncoupled', COLOURS['SaTCPUncoupled']),
    'OLIA': ('MpTcp', 'MpTcpOlia', 'OLIA', COLOURS['OLIA']),
    'BALIA': ('MpTcp', 'MpTcpBalia', 'BALIA', COLOURS['BALIA']),
    'OmegaNonEdgeDisjoint': ('MpOrb', 'MpOrbOmegaNonEdgeDisjoint', 'MPOrb shared-link', COLOURS['OmegaNonEdgeDisjoint']),
}
# Plots and tables show OmegaPlus, the newest model, as MPOrb. They leave out the earlier Omega controller and
# its earlier startup variant. CSV summaries keep every controller.
PLOT_HIDDEN = frozenset({'Omega', 'OmegaStartup'})


def plotted(controllers, where):
    """Controllers to plot, in order, without PLOT_HIDDEN. Warns when only hidden MPOrb results exist."""
    controllers = list(dict.fromkeys(controllers))
    shown = [controller for controller in controllers if controller not in PLOT_HIDDEN]
    if 'Omega' in controllers and 'OmegaPlus' not in controllers:
        print(f'{where}: no OmegaPlus results, so MPOrb is left out. Rerun with OmegaPlus to plot it.', flush=True)
    return shown


# MPOrb runs use OmegaPlus. The earlier Omega models run only when --protocols names them.
MAIN = ('OmegaPlus', 'OLIA', 'BALIA', 'OrbUncoupled', 'LeoCCUncoupled', 'SaTCPUncoupled')
EARLIER_PROTOCOLS = ('Omega', 'OmegaStartup')
MECHANISMS = {'A': ('Delta', 'OmegaPlus'), 'B': ('OrbUncoupled', 'Alpha', 'Delta', 'OmegaPlus')}
PARETO_PROTOCOLS = (*MAIN, 'Alpha', 'Delta', 'OmegaNonEdgeDisjoint')
PARETO_JOIN = 30
PARETO_ROUTES = 'pareto_routes.xml'
DURATION = 300
TRIALS = 5
DYNAMIC_TRIALS = 50
RELEASE = 60
HANDOVER_INTERVAL = 15
DYNAMIC_HANDOVER_INTERVAL = 5
RTTS = tuple(range(20, 201, 20))
LINK_RATES = (20, 40, 60, 80, 100)
SWEEPS = {'A': (*LINK_RATES[:-1], 95), 'B': LINK_RATES, '1': LINK_RATES,
          '2': tuple(range(1, 6)), '3': RTTS, '4': (3, 5, 10, 15, 20), '5': LINK_RATES, '6': (4,)}
VARIANTS = {'1': ('static', 'dynamic'), '3': ('inter', 'intra'), '4': ('deterministic', 'random')}
SWEEP_LABELS = {'A': 'Background load (Mbps)', 'B': 'Link 1 capacity (Mbps)', '1': 'Link 1 capacity (Mbps)',
                '2': 'Subflows per connection (B and C)', '3': 'RTT (ms)',
                '4': 'Competing connections', '5': 'Connection A access capacity (Mbps)'}
ACCESS_MBPS = 10_000
# The simulated UDP, IPv4 and PPP headers/trailer add 8, 20 and 7 bytes.
UDP_WIRE_BYTES = MSS + 8 + 20 + 7


def uses_handover(experiment):
    return experiment not in MECHANISMS and experiment != '6'


def directory(experiment, variant, handover, duration, *, legacy_results=False):
    mode = 'handover' if handover else 'clean'
    if variant:
        mode = f'{variant}-handover' if handover else variant
    root = ROOT if legacy_results else ROOT / OMEGA_PROFILE
    return root / f'experiment{experiment}' / mode / f'{duration:g}s'


def fair_rates(k):
    """Progressive filling when A can use only the first of K 100 Mb/s links."""
    equal_share = 100 * k / 3
    a = min(100, equal_share)
    return (a, (100 * k - a) / 2, (100 * k - a) / 2)


def random_capacities(rng):
    return [rng.randint(min(LINK_RATES), max(LINK_RATES)) for _ in range(3)]


def sharing_paths(variant, connections, epoch, rng, previous=None):
    if variant == 'deterministic':
        # Rotate the connection with exclusive use of Link 1. All share Link 2.
        return [[0, 1] if c == epoch % 3 else [1, 2] for c in range(connections)]
    while True:
        candidate = [rng.sample(range(3), 2) for _ in range(connections)]
        if len({lane for ranks in candidate for lane in ranks}) < 3:
            continue
        if previous is None or any(set(old) != set(new) for old, new in zip(previous, candidate)):
            return candidate


def scenario(experiment, value, trial, duration=DURATION, *, variant=None, handover=None, workload=False):
    # Independent streams keep route/outage draws distinct from start-time variation.
    starts_rng = random.Random(7999 + trial)
    routes_rng = random.Random(20_000 + trial)
    handover_rng = random.Random(30_000 + trial)
    capacities_rng = random.Random(40_000 + trial)
    # The workload suite keeps the dynamic variant that cycles link 1 through LINK_RATES.
    random_links = experiment == '1' and variant == 'dynamic' and not workload
    if handover is None:
        handover = uses_handover(experiment)
    access_mbps = []
    ideal = None
    if experiment == 'A':
        capacities, paths = [100, 100], [[0, 1]]
    elif random_links:
        capacities, paths = random_capacities(capacities_rng), [[0, 1], [1, 2], [1, 2]]
    elif experiment in ('1', 'B'):
        capacities, paths = [value, 100, 100], [[0, 1], [1, 2], [1, 2]]
        ideal = [(value + 200) / 3] * 3
    elif experiment == '2':
        capacities, paths = [100] * value, [[0], list(range(value)), list(range(value))]
        ideal = list(fair_rates(value))
    elif experiment == '3':
        capacities, paths = [100, 100], [[0, 1], [0, 1]]
    elif experiment == '4':
        capacities = [100] * 3
        paths = sharing_paths(variant, value, 0, routes_rng)
    elif experiment == '5':
        capacities, paths = [100, 100], [[0, 1], [0, 1]]
        access_mbps = [value, ACCESS_MBPS]
        ideal = [value, 200 - value]
    elif experiment == '6':
        capacities = [27, 36]
        paths = [[0, 1] for _ in range(value)] + [[1, 0] for _ in range(value)]
    else:
        raise ValueError(f'Unknown experiment {experiment}')

    rtts = [[50] * len(ranks) for ranks in paths]
    if experiment == '3':
        rtts = [[20, 20], [value, value]] if variant == 'inter' else [[20, value], [20, value]]
    foreground = len(paths)
    starts = [round(starts_rng.uniform(1, 2), 6) for _ in paths]
    if experiment == 'A':
        paths = paths + [[0]]
        rtts.append([50])

    events = []
    interval = DYNAMIC_HANDOVER_INTERVAL if random_links else HANDOVER_INTERVAL
    scheduled = range(interval, math.ceil(duration), interval) if handover or experiment == '4' else ()
    previous = paths
    for epoch, time in enumerate(scheduled, 1):
        outage = handover_rng.randint(45, 120) / 1000 if handover else 0
        if experiment == '4':
            previous = sharing_paths(variant, value, epoch, routes_rng, previous)
        events.append(dict(down=time, up=round(time + outage, 6), paths=previous))
        if random_links:
            events[-1]['capacities'] = random_capacities(capacities_rng)
        elif experiment == '1' and variant == 'dynamic':
            capacity = LINK_RATES[(LINK_RATES.index(value) + epoch) % len(LINK_RATES)]
            events[-1]['capacities'] = [capacity, 100, 100]

    spec = dict(experiment=experiment, variant=variant, handover=handover, value=value, trial=trial,
                duration=duration, capacities=capacities, access_mbps=access_mbps,
                paths=paths, rtts=rtts, starts=starts, events=events, foreground=foreground,
                ideal=ideal, background=value if experiment == 'A' else 0,
                release=RELEASE if experiment == 'A' else None)
    if experiment == '6':
        spec.update(join=PARETO_JOIN, bottleneck_routes=[[[0], [1]] for _ in range(value)] +
                    [[[1], [0, 1]] for _ in range(value)])
    return spec


def connect(event, source, source_gate, destination, destination_gate, rate, delay):
    node = ET.SubElement(event, 'connect', **{'src-module': source, 'src-gate': f'pppg$o[{source_gate}]',
        'dest-module': destination, 'dest-gate': f'pppg$i[{destination_gate}]',
        'channel-type': 'ned.DatarateChannel'})
    ET.SubElement(node, 'param', name='datarate', value=f'{rate}Mbps')
    ET.SubElement(node, 'param', name='delay', value=f'{delay:.12g}ms')


def disconnect(event, node, gate):
    ET.SubElement(event, 'disconnect', **{'src-module': node, 'src-gate': f'pppg$o[{gate}]'})


def write_routes(path, spec):
    script = ET.Element('scenario')
    initial = ET.SubElement(script, 'at', t='0s')
    for lane, rate in enumerate(spec['capacities']):
        for router in ('left', 'right'):
            set_channel(initial, f'{router}[{lane}]', 0, 'datarate', f'{rate}Mbps')
    routed = spec['experiment'] in ('4', '5')
    for event in spec['events']:
        if spec['handover']:
            down = ET.SubElement(script, 'at', t=f'{event["down"]}s')
            up = ET.SubElement(script, 'at', t=f'{event["up"]}s')
            for lane, rate in enumerate(event.get('capacities', spec['capacities'])):
                left, right = f'left[{lane}]', f'right[{lane}]'
                for router in (left, right):
                    disconnect(down, router, 0)
                    ET.SubElement(down, 'crash', module=f'{router}.ppp[0]')
                connect(up, left, 0, right, 0, rate, .5)
                connect(up, right, 0, left, 0, rate, .5)
                for router in (left, right):
                    ET.SubElement(up, 'start', module=f'{router}.ppp[0]')
        else:
            up = ET.SubElement(script, 'at', t=f'{event["up"]}s')
        if routed:
            ET.SubElement(up, 'set-paths', module='routeSteering', paths=json.dumps(event['paths']))
        else:
            ET.SubElement(up, 'update', module='configurator')
    write_scenario(path, script)


def write_pareto_routes(path, spec):
    config = ET.Element('config')
    ET.SubElement(config, 'interface', hosts='**', address='10.x.x.x', netmask='255.x.x.x')
    ET.SubElement(config, 'autoroute', sourceHosts='left[*] right[*] blueXExit blueTExit redXExit redTExit server[*]',
                  metric='delay')
    for c, paths in enumerate(spec['paths']):
        exits = ('blueXExit', 'blueTExit') if c < spec['value'] else ('redTExit', 'redXExit')
        for lane, exit_router in zip(paths, exits):
            ET.SubElement(config, 'route', hosts=f'client[{c}]', destination=f'server[{c}]>{exit_router}',
                          netmask='/32', gateway=f'left[{lane}]>client[{c}]')
    ET.indent(config)
    ET.ElementTree(config).write(path, encoding='unicode')


def base_config():
    # Reuse the existing OrbCC-aligned transport and scheduler parameters.
    excluded = ('network ', '*.numberOfConnections ', 'sim-time-limit ', '*.client[*].app',
                '*.server[*].app', '*.client[*].numApps', '*.server[*].numApps')
    return [line for line in general(3) if not line.startswith(excluded)] + [
        'network = mporbexperiments.evaluation.EvaluationDumbbell',
        '**.statistic-recording = false', '**.vector-recording = false',
        '**.scalar-recording = false', '**.bin-recording = false', '**.param-recording = false',
    ]


def case_name(spec, controller):
    return f'{controller}_V{spec["value"]}_Run{spec["trial"]}'


def config_lines(spec, controller, *, workload=False):
    tcp, algorithm, _, _ = PROTOCOLS[controller]
    name = spec['config']
    experiment = spec['experiment']
    pareto = experiment == '6'
    if controller == 'OmegaNonEdgeDisjoint' and not pareto:
        raise ValueError('OmegaNonEdgeDisjoint is only available in Experiment 6')
    paths, rtts = spec['paths'], spec['rtts']
    window_updates = spec.get('mechanism_window_updates', False)
    capture = spec.get('mechanism_capture_s') if workload else None
    omega = algorithm.startswith('MpOrbOmega')
    plus = controller == 'OmegaPlus'
    uses_boost = omega and not plus
    tuned_omega = plus or (omega and experiment not in MECHANISMS)
    boost_threshold = spec.get('omega_boost_threshold', 0.95 if tuned_omega else 0.75)
    boost_assignment = f'**.tcp.omegaBoostThreshold = {boost_threshold:g}'
    layout = [] if pareto else [f'*.routed = {"true" if experiment in ("4", "5") else "false"}',
                               f'*.accessMbps = {json.dumps(spec["access_mbps"])}',
                               f'*.rankSlots = {max(map(len, paths))}']
    duration_key = '*.workloadMetrics.arrivalCutoff' if workload and spec.get('drain_downloads') else 'sim-time-limit'
    lines = ['', f'[Config {name}]', 'seed-set = 1', f'{duration_key} = {spec["duration"]:g}s',
             f'*.numConnections = {len(paths)}', f'*.bottlenecks = {len(spec["capacities"])}',
             *layout, f'*.paths = {json.dumps(paths)}', *([] if pareto else [f'*.rttMs = {json.dumps(rtts)}']),
             f'*.recorder.numConnections = {spec["foreground"]}',
             '*.recorder.recordPathMetrics = true', '*.recorder.recordCoreLinks = true',
             f'*.recorder.recordAccessLinks = {"true" if experiment == "5" else "false"}',
             f'*.recorder.recordMechanismA = {"true" if experiment == "A" or window_updates else "false"}',
             f'*.recorder.recordMechanismB = {"true" if experiment == "B" else "false"}',
             f'*.recorder.outputFile = "results/{name}.staged.csv"',
             f'output-vector-file = "results/{name}.staged.vec"',
             f'output-scalar-file = "results/{name}.staged.sca"',
             f'*.scenarioManager.script = xmldoc("{spec["scenario"]}")',
             f'**.tcp.typename = "{tcp}"', f'**.tcp.tcpAlgorithmClass = "{algorithm}"']
    if window_updates:
        lines.append('*.recorder.recordWindowUpdates = true')
        if uses_boost:
            lines.append(boost_assignment)
    if pareto:
        lines.append(f'*.configurator.config = xmldoc("{PARETO_ROUTES}")')
    if workload:
        network = 'EvaluationWorkloadPareto' if pareto else 'EvaluationWorkloadDumbbell'
        if capture:
            network = 'EvaluationWorkloadHandshake'
            start, end = capture
            lines += [f'*.diagnosticRecorder.outputDirectory = "trace/{name}"',
                      f'*.diagnosticRecorder.omega = {str(omega).lower()}', '*.diagnosticRecorder.recordHandshake = false',
                      '*.diagnosticRecorder.recordAllPairs = true',
                      f'*.diagnosticRecorder.captureStart = {start:g}s', f'*.diagnosticRecorder.captureEnd = {end:g}s']
            if uses_boost and not window_updates:
                lines.append(boost_assignment)
        stride = max(map(len, paths)) + 1
        lines += [f'network = mporbexperiments.evaluation.{network}', '*.recorder.enabled = false',
                  '**.tcp.independentAppConnections = true', f'*.workloadMetrics.portStride = {stride}',
                  f'*.workloadMetrics.flowFile = "results/{name}.staged.flows.csv"',
                  f'*.workloadMetrics.binFile = "results/{name}.staged.csv"']
    elif pareto:
        lines.insert(len(lines) - 1, 'network = mporbexperiments.evaluation.EvaluationPareto')
    if uses_boost and not (window_updates or capture):
        lines.append(boost_assignment)
    if plus:
        lines += ['**.tcp.omegaJumpStart = 0.3', '**.tcp.omegaReclaimGain = 0.3', '**.tcp.omegaReclaimCap = 0.5']
    if uses_boost and 'omega_boost_target' in spec:
        lines.append(f'**.tcp.omegaBoostTarget = {spec["omega_boost_target"]:g}')
        lines.append(f'**.tcp.omegaBoostSlope = {spec["omega_boost_slope"]:g}')
        lines.append(f'**.tcp.omegaBoostFlat = {str(spec["omega_boost_flat"]).lower()}')
    if omega and 'delta_min_acked_bytes' in spec:
        lines.append(f'**.tcp.deltaMinAckedBytes = {spec["delta_min_acked_bytes"]}')
    leocc = controller == 'LeoCCUncoupled'
    if leocc:
        lines += ['**.tcp.subflowAlgorithmClass = "LeoccFlavour"', f'**.tcp.initialSsthresh = {4000 * MSS}']
    if controller == 'SaTCPUncoupled':
        lines += ['**.tcp.subflowAlgorithmClass = "SatcpFlavour"',
                  f'**.tcp.scenario = xmldoc("{spec["scenario"]}")']
    shuffle = controller == 'Delta' or omega
    shuffle_fraction = '0.10' if tuned_omega else '0.05'
    if 'delta_shuffle_fraction' in spec:
        shuffle_fraction = f'{spec["delta_shuffle_fraction"]:g}'
    shuffle_threshold = spec.get('delta_shuffle_threshold', OMEGA_SHUFFLE_THRESHOLD if tuned_omega else 0.75)
    drop_queue = 'LeoccQueue' if leocc else 'DropTailQueue'
    queue_type = 'MpOrbDeltaQueue' if shuffle else ('PintQueue' if controller in ('Alpha', 'OrbUncoupled') else drop_queue)
    path_rtts = [rtt for connection in rtts[:spec['foreground']] for rtt in connection]
    reference_rtt = sum(path_rtts) / len(path_rtts)
    queue_capacities = [max(LINK_RATES), 100, 100] if spec['variant'] == 'dynamic' else spec['capacities']
    for lane, capacity in enumerate(queue_capacities):
        packets = math.ceil(capacity * 1000 * reference_rtt / (8 * MSS))
        for side in ('left', 'right'):
            queue = f'*.{side}[{lane}].ppp[0].queue'
            lines += [f'{queue}.typename = "{queue_type if side == "left" else drop_queue}"',
                      f'{queue}.packetCapacity = {packets}']
            if shuffle and side == 'left':
                lines += [f'{queue}.deltaShuffleFraction = {shuffle_fraction}', f'{queue}.deltaShuffleInterval = 0s',
                          f'{queue}.deltaShuffleThreshold = {shuffle_threshold:g}']
                if plus:
                    lines.append(f'{queue}.pintCountStartingSubflows = true')
    if experiment == '5':
        # A's two ranks share this forward link. Give OrbCC the bottleneck
        # telemetry here without enabling a second Delta shuffler.
        access_queue = 'PintQueue' if workload and tcp == 'MpOrb' else drop_queue
        packets = math.ceil(spec['access_mbps'][0] * 1000 * reference_rtt / (8 * MSS))
        lines += [f'*.entry[0].ppp[0].queue.typename = "{access_queue}"',
                  f'*.entry[0].ppp[0].queue.packetCapacity = {packets}']
        if plus and workload:
            lines.append('*.entry[0].ppp[0].queue.pintCountStartingSubflows = true')
    lines += [f'**.ppp[*].queue.typename = "{drop_queue}"', '**.ppp[*].queue.packetCapacity = 1000']
    if not leocc:
        lines.append('*.client[*].numApps = 1')
    lines.append('*.server[*].numApps = 1')
    for c, start in enumerate(spec['starts']):
        ranks = len(paths[c])
        client, server = f'*.client[{c}]', f'*.server[{c}]'
        source, sink = f'{client}.app[0]', f'{server}.app[0]'
        if workload:
            for app in (source, sink):
                lines += [f'{app}.typename = "mporbexperiments.evaluation.EvaluationWorkloadEndpoint"',
                          f'{app}.workloadFile = "{spec["arrivals"]}"', f'{app}.portStride = {stride}']
            lines += [f'{client}.tcp.**.numberOfSubflows = {ranks}', f'{server}.tcp.**.numberOfSubflows = {ranks}',
                      f'{client}.tcp.subflowRemoteAddresses = "{" ".join(f"server[{c}]%ppp{r}" for r in range(ranks))}"']
        else:
            lines += [f'{source}.typename = "MpTcpSessionApp"', f'{sink}.typename = "MpTcpSinkApp"',
                  f'{source}.connectAddress = "server[{c}]%ppp0"', f'{source}.connectPort = 1000',
                  f'{source}.localPort = 4000', f'{sink}.localPort = 1000',
                  f'{source}.tOpen = {start}s', f'{source}.tSend = {start}s',
                  f'{source}.tClose = {spec["duration"] + 1:.12g}s', f'{source}.abortAtClose = false',
                  f'{source}.sendBytes = 1MiB', f'{source}.keepBacklogged = true',
                  f'{source}.dataTransferMode = "bytecount"',
                  f'{sink}.serverThreadModuleType = "tcpgoodputapplications.applications.tcpapp.TcpGoodputSinkAppThread"',
                  f'{client}.tcp.**.numberOfSubflows = {ranks}', f'{server}.tcp.**.numberOfSubflows = {ranks}',
                  f'{source}.numberOfSubflows = {ranks}', f'{sink}.numberOfSubflows = {ranks}',
                  f'{client}.tcp.subflowRemoteAddresses = "{" ".join(f"server[{c}]%ppp{r}" for r in range(ranks))}"']
        if pareto and c >= spec['value']:
            offsets = (f'"0s " + string(max(0s, {spec["join"]}s - simTime()))' if workload else
                       f'"0s {spec["join"] - start:.6f}s"')
            lines.append(f'{client}.tcp.conn-*.subflowStartTimes = {offsets}')
        if leocc:
            lines.append(f'{client}.numApps = {1 + ranks}')
            for rank in range(ranks):
                ping = f'{client}.app[{rank + 1}]'
                ping_start = spec['join'] if pareto and c >= spec['value'] and rank == 1 else 0
                lines += [f'{ping}.typename = "LeoccPingApp"', f'{ping}.startTime = {ping_start}s',
                          f'{ping}.srcAddr = "client[{c}]%ppp{rank}"',
                          f'{ping}.destAddr = "server[{c}]%ppp{rank}"',
                          f'{ping}.sendInterval = 10ms', f'{ping}.packetSize = 1B']
    if rate := spec['background']:
        c = spec['foreground']
        source, sink = f'*.client[{c}].app[0]', f'*.server[{c}].app[0]'
        lines += [f'{source}.typename = "UdpBasicApp"', f'{sink}.typename = "UdpSink"',
                  f'{source}.destAddresses = "server[{c}]"', f'{source}.destPort = 5000', f'{sink}.localPort = 5000',
                  f'{source}.messageLength = {MSS}B',
                  f'{source}.sendInterval = {8 * UDP_WIRE_BYTES / (rate * 1e6):.12g}s',
                  f'{source}.startTime = 0.5s', f'{source}.stopTime = {spec["release"]}s']
    return lines


def generate(root, specs, *, workload=False):
    root.mkdir(parents=True, exist_ok=True)
    (root / 'results').mkdir(exist_ok=True)
    lines = base_config()
    paths = set()
    if specs[0]['experiment'] == '6':
        write_pareto_routes(root / PARETO_ROUTES, specs[0])
    for spec in specs:
        relative = spec['scenario']
        if relative not in paths:
            write_routes(root / relative, spec)
            paths.add(relative)
        lines.extend(config_lines(spec, spec['controller'], workload=workload))
    (root / 'evaluation.ini').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    (root / 'matrix.json').write_text(json.dumps(specs, indent=2) + '\n', encoding='utf-8')
