#!/usr/bin/env python3
"""Compare sender uplink load and route overlap between workload layouts on their saved routes, without traffic."""

import argparse
from collections import Counter
import math
from pathlib import Path
from statistics import fmean
import struct

from saveWorkloadRoutes import leo
from runExperimentWorkload import DEFAULT_WORKLOAD_SEEDS, arrival_window, layout_flows
from workloadFlows import DEFAULT_PROFILE, PROFILES
from workloadTopology import DURATION, LAYOUT_NAMES, PAIRS, get_layout, routing_definitions


ACCESS_MBPS = 100
MAGIC = (0x4c454f4b, 3, 23)
HEADER = struct.Struct('<23i')
GROUP = struct.Struct('<6i')
PATH = struct.Struct('<i3d')


def read_core_links(path, layout):
    """The core links of each ranked path, for each pair in route_pairs order."""
    data = path.read_bytes()
    header = HEADER.unpack_from(data)
    if header[:3] != MAGIC or header[13] != len(layout.pairs):
        raise ValueError(f'Unexpected route snapshot: {path}')
    core, offset, groups = header[6], HEADER.size, []
    for pair in layout.route_pairs:
        source, destination, _, _, count, _ = GROUP.unpack_from(data, offset)
        if (source - core, destination - core) != pair:
            raise ValueError(f'Unexpected endpoint pair in {path}')
        offset += GROUP.size
        paths = []
        for _ in range(count):
            size = PATH.unpack_from(data, offset)[0]
            offset += PATH.size
            nodes = struct.unpack_from(f'<{size}i', data, offset)[1:-1]
            offset += 4 * size
            paths.append(frozenset(zip(nodes, nodes[1:])))
        groups.append(paths)
    if offset != len(data):
        raise ValueError(f'Unexpected bytes at the end of {path}')
    return groups


def read_catalog(store, layout, duration):
    """One snapshot per second."""
    _, catalog = leo.route_directories(store, definitions=routing_definitions(layout))
    return [read_core_links(catalog / ('0.bin' if second == 0 else f'{second + 1e-6:.6f}.bin'), layout)
            for second in range(math.ceil(duration))]


def uplink_load(layout, flows, start, end):
    """Load of the busiest uplink, and the share of time the average uplink has more to send than it can carry."""
    offered = {server: Counter() for server, _ in layout.pairs}
    for flow in flows:
        offered[flow.server][int(flow.start - start)] += flow.bytes * 8 / 1e6
    full = []
    for seconds in offered.values():
        backlog = 0
        busy = 0
        for second in range(math.ceil(end - start)):
            backlog += seconds[second]
            busy += backlog >= ACCESS_MBPS
            backlog = max(0, backlog - ACCESS_MBPS)
        full.append(busy / math.ceil(end - start))
    return max(sum(seconds.values()) for seconds in offered.values()) / (end - start) / ACCESS_MBPS, fmean(full)


def route_overlap(layout, snapshots, k, offered_mbps):
    """Contention between senders on core links when each pair splits an equal load over its first k paths."""
    # The three servers that replace one eastbound server count as one site.
    servers = {server for server, _ in layout.pairs}
    sites = [server if layout.replays_pairs else source if source in servers else destination
             for (server, _), (source, destination) in zip(PAIRS if layout.replays_pairs else layout.route_pairs,
                                                           layout.route_pairs, strict=True)]
    shared, busiest, used = [], [], []
    for groups in snapshots:
        if not any(groups):
            continue  # every terminal is reconnecting
        load, users = Counter(), {}
        for site, paths in zip(sites, groups):
            for links in paths[:k]:
                for link in links:
                    load[link] += offered_mbps / len(groups) / len(paths[:k])
                    users.setdefault(link, set()).add(site)
        contended = {link for link, group in users.items() if len(group) > 1}
        shared.append(fmean(len(links & contended) / len(links) for paths in groups for links in paths[:k] if links))
        busiest.append(max(load.values()))
        used.append(len(load))
    return fmean(shared), fmean(busiest), max(busiest), fmean(used)


def common_links(first, second, k):
    """Share of each pair's core links in the second layout that the pair in the same position uses in the first."""
    shares = []
    for before, after in zip(first, second, strict=True):
        for old, new in zip(before, after, strict=True):
            old, new = (frozenset().union(*paths[:k]) for paths in (old, new))
            if new:
                shares.append(len(old & new) / len(new))
    return fmean(shares)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--layouts', nargs=2, choices=LAYOUT_NAMES, default=('eastbound', 'eastbound24'))
    parser.add_argument('--offered-mbps', type=float, default=670, help='Load of both layouts (default: %(default)s)')
    parser.add_argument('--profile', choices=PROFILES, default=DEFAULT_PROFILE)
    parser.add_argument('--workload-seed', nargs='+', type=int, default=DEFAULT_WORKLOAD_SEEDS)
    parser.add_argument('--ks', nargs='+', type=int, choices=range(1, 6), default=(1, 3, 5))
    parser.add_argument('--sim-time', type=float, default=DURATION, help='Seconds of saved routes (default: 600)')
    parser.add_argument('--uplinks-only', action='store_true', help='Skip the saved routes')
    args = parser.parse_args(argv)
    layouts = [get_layout(name) for name in args.layouts]

    start, end = arrival_window(DURATION)
    print(f'Sender uplinks at {args.offered_mbps:g} Mbps, {len(args.workload_seed)} seeds')
    for layout in layouts:
        loads = [uplink_load(layout, layout_flows(layout, start, end, args.offered_mbps, seed, args.profile), start, end)
                 for seed in args.workload_seed]
        average = args.offered_mbps / len({server for server, _ in layout.pairs}) / ACCESS_MBPS
        print(f'  {layout.name:12s} average {average:6.1%}   busiest {fmean(load for load, _ in loads):6.1%} '
              f'(worst seed {max(load for load, _ in loads):6.1%})   full {fmean(full for _, full in loads):6.1%} of the time')
    if args.uplinks_only:
        return
    catalogs = [read_catalog(layout.store, layout, args.sim_time) for layout in layouts]
    print(f'Core routes over {args.sim_time:g} s')
    for k in args.ks:
        for layout, catalog in zip(layouts, catalogs):
            shared, busiest, peak, used = route_overlap(layout, catalog, k, args.offered_mbps)
            print(f'  K={k} {layout.name:12s} {shared:6.1%} of a path\'s links carry another site\'s traffic   '
                  f'busiest link {busiest:5.0f} Mbps on average, {peak:5.0f} at most   {used:5.0f} links used')
        if len(layouts[0].pairs) == len(layouts[1].pairs):
            print(f'  K={k} {common_links(*catalogs, k):.1%} of a pair\'s links in {layouts[1].name} are also in '
                  f'its {layouts[0].name} routes')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(str(error))
