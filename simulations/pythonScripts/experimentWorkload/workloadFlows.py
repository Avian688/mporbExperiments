"""Generate finite downloads with SpaceGEN Web sizes, or the earlier UCMP web-search sizes.

SpaceGEN Web is the evaluation workload's size table (../evaluationWorkload/workloadNotes.md).
UCMP web-search CDF and sampling method:
https://github.com/ht-gong/UCMP/blob/master/traffic/websearch.csv
https://github.com/ht-gong/UCMP/blob/master/traffic/generate_websearch_traffic.m
"""

from bisect import bisect_left
import csv
from functools import cache
from itertools import accumulate
import math
from pathlib import Path
import random
from typing import NamedTuple

from workloadTopology import DEFAULT_OFFERED_MBPS, PAIRS


DEFAULT_WORKLOAD_SEED = 1
PROFILES = ('spacegen-web', 'web-search')
DEFAULT_PROFILE = PROFILES[0]
SPACEGEN_WEB = Path(__file__).parent.parent / 'evaluationWorkload/spacegen_web_sizes.csv'
SOURCES = {
    'spacegen-web': 'SpaceGEN data/web/correlation.txt at 158cd35785ab1e2236d830f4eeef8a7f944c1790',
    'web-search': 'https://github.com/ht-gong/UCMP/blob/master/traffic/websearch.csv',
}


class Flow(NamedTuple):
    id: int
    start: float
    server: int
    client: int
    bytes: int


class SizeProfile(NamedTuple):
    sizes: tuple
    cdf: tuple
    mean_bytes: float
    source: str


def _web_search_cdf():
    with Path(__file__).with_name('websearch.csv').open(encoding='utf-8', newline='') as source:
        return zip(*((int(size), float(probability)) for size, probability in csv.reader(source)))


def _spacegen_cdf():
    with SPACEGEN_WEB.open(encoding='utf-8', newline='') as source:
        sizes, weights = zip(*((int(row['size_bytes']), float(row['probability'])) for row in csv.DictReader(source)))
    cdf = [value / math.fsum(weights) for value in accumulate(weights)]
    return sizes, (*cdf[:-1], 1.)


@cache
def size_profile(profile=DEFAULT_PROFILE):
    """Sizes and the cumulative probability of each. A draw takes the first size at or above it."""
    if profile not in SOURCES:
        raise ValueError(f'Unknown workload profile {profile}')
    sizes, cdf = map(tuple, _spacegen_cdf() if profile == 'spacegen-web' else _web_search_cdf())
    if (sizes[0] <= 0 or not 0 <= cdf[0] < 1 or cdf[-1] != 1 or
            any(left >= right for left, right in zip(sizes, sizes[1:])) or
            any(not left < right for left, right in zip(cdf, cdf[1:]))):
        raise ValueError(f'Invalid {profile} flow-size CDF')
    mean = math.fsum(size * (probability - preceding)
                     for size, preceding, probability in zip(sizes, (0, *cdf), cdf))
    return SizeProfile(sizes, cdf, mean, SOURCES[profile])


def generate_flows(start, end, offered_mbps=DEFAULT_OFFERED_MBPS, workload_seed=DEFAULT_WORKLOAD_SEED,
                   profile=DEFAULT_PROFILE):
    """Return time-ordered flows in [start, end) for an expected payload load in Mbps."""
    if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end):
        raise ValueError('The arrival window must have finite times with 0 <= start < end')
    sizes = size_profile(profile)
    arrival_rate = offered_mbps * (1_000_000 / (8 * sizes.mean_bytes))
    if not math.isfinite(arrival_rate) or arrival_rate <= 0:
        raise ValueError('Offered Mbps must give a finite, positive arrival rate')
    rng = random.Random(workload_seed)
    flows = []
    arrival = start
    while True:
        next_arrival = arrival + rng.expovariate(arrival_rate)
        if next_arrival >= end:
            return flows
        if next_arrival == arrival:
            raise ValueError('The interarrival time is below numerical precision')
        arrival = next_arrival
        server, client = rng.choice(PAIRS)
        # UCMP samples the first CDF point at or above the draw, including the largest flows.
        size = sizes.sizes[bisect_left(sizes.cdf, rng.random())]
        flows.append(Flow(len(flows) + 1, arrival, server, client, size))


def assign_pairs(flows, pairs, workload_seed):
    """Change endpoints while preserving the original arrival and size draws."""
    rng = random.Random(f'workload-pairs:{workload_seed}')
    assigned = []
    for flow in flows:
        server, client = rng.choice(pairs)
        assigned.append(flow._replace(server=server, client=client))
    return assigned


def replay_pairs(flows, pairs):
    """Move each download from its original pair to the pair in the same position."""
    moved = dict(zip(PAIRS, pairs, strict=True))
    return [flow._replace(server=server, client=client)
            for flow in flows for server, client in (moved[flow.server, flow.client],)]
