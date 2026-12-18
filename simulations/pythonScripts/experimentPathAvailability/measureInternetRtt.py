#!/usr/bin/env python3
"""Measure Internet RTT between the path availability site pairs with Globalping.

Each pair is pinged from a Globalping datacentre probe near one site to a RIPE
Atlas anchor near the other, alternating direction across rounds where both
ends are covered. Measurements are appended to internetRtt/measurements.csv so
an interrupted run resumes, and internetRtt/internet_rtt.csv holds the median
of the per-measurement averages for each pair.
"""

import argparse
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics
import sys
import time
import urllib.error
import urllib.request

from runExperimentPathAvailability import SIM_DIR, great_circle_km, write_csv


API = 'https://api.globalping.io/v1'
ANCHORS = 'https://atlas.ripe.net/api/v2/anchors/?page_size=500&format=json'
OUTPUT = Path(__file__).resolve().parent / 'internetRtt'
MAX_KM = 150
PACKETS = 16
ROUNDS = 2
FIELDS = ['pair_id', 'round', 'probe_site', 'anchor_site', 'probe_city', 'probe_country', 'probe_network',
          'probe_asn', 'probe_km', 'anchor', 'anchor_km', 'min_ms', 'avg_ms', 'max_ms', 'loss_pct', 'measured_at']


def request_json(url, body=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json',
                                                              'User-Agent': 'path-availability-study'})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response), response.headers


def load_probes(path):
    probes = json.loads(path.read_text()) if path else request_json(f'{API}/probes')[0]
    return [probe['location'] for probe in probes if 'datacenter-network' in probe.get('tags', [])]


def load_anchors(paths):
    pages = [json.loads(path.read_text()) for path in paths]
    url = None if pages else ANCHORS
    while url:
        page = request_json(url)[0]
        pages.append(page)
        url = page.get('next')
    return [anchor for page in pages for anchor in page['results']
            if anchor['ip_v4'] and not anchor['is_disabled'] and not anchor['date_decommissioned']]


def position(latitude, longitude):
    return dict(latitude=latitude, longitude=longitude)


def match_sites(sites, probes, anchors):
    """Find the nearest datacentre probe city and anchor for each site, within MAX_KM."""
    matches = {}
    for site in sites:
        probe = min(probes, key=lambda item: great_circle_km(site, item))
        anchor = min(anchors, key=lambda item: great_circle_km(site, position(*item['geometry']['coordinates'][::-1])))
        probe_km = great_circle_km(site, probe)
        anchor_km = great_circle_km(site, position(*anchor['geometry']['coordinates'][::-1]))
        location = {key: probe[key] for key in ('city', 'state', 'country') if probe[key]}
        matches[int(site['site_id'])] = dict(
            site=site['site'], probe=location | {'tags': ['datacenter-network']} if probe_km <= MAX_KM else None,
            probe_km=probe_km, anchor=anchor if anchor_km <= MAX_KM else None, anchor_km=anchor_km)
    return matches


def schedule(pairs, matches, rounds=ROUNDS):
    """Return (pair, round, probe site, anchor site) jobs, alternating direction where possible."""
    jobs = []
    for pair in pairs:
        first, second = int(pair['source']), int(pair['destination'])
        directions = [(probe, anchor) for probe, anchor in ((first, second), (second, first))
                      if matches[probe]['probe'] and matches[anchor]['anchor']]
        jobs += [(pair, repeat, *directions[repeat % len(directions)]) for repeat in range(rounds) if directions]
    return jobs


def measure(location, target):
    body = dict(type='ping', target=target, locations=[location | {'limit': 1}],
                measurementOptions={'packets': PACKETS})
    while True:
        try:
            measurement = request_json(f'{API}/measurements', body)[0]
            break
        except urllib.error.HTTPError as error:
            if error.code == 429:
                wait = int(error.headers.get('Retry-After') or error.headers.get('X-RateLimit-Reset') or 60)
                print(f'Rate limited, waiting {wait} s', flush=True)
                time.sleep(wait + 5)
            elif error.code == 422:
                return None
            else:
                raise
    for _ in range(60):
        time.sleep(2)
        result = request_json(f'{API}/measurements/{measurement["id"]}')[0]
        if result['status'] != 'in-progress':
            return result['results'][0] if result['results'] else None
    return None


def load_pairs(root, only):
    """The run's pairs, or only those whose two sites match one of the given (source, destination) names."""
    pairs = list(csv.DictReader((root / 'pairs.csv').open(encoding='utf-8')))
    if not only:
        return pairs
    chosen = [pair for pair in pairs if {(pair['source_site'], pair['destination_site']),
                                         (pair['destination_site'], pair['source_site'])} & set(only)]
    if len(chosen) != len(only):
        raise ValueError(f'Not every requested pair is in {root / "pairs.csv"}')
    return chosen


def run(root, output, probes, anchors, only=(), rounds=ROUNDS):
    sites = list(csv.DictReader((root / 'sites.csv').open(encoding='utf-8')))
    pairs = load_pairs(root, only)
    matches = match_sites(sites, probes, anchors)
    output.mkdir(parents=True, exist_ok=True)
    write_csv(output / 'sites.csv', [
        dict(site_id=site_id, site=match['site'],
             probe_location='/'.join(match['probe'][key] for key in ('city', 'state', 'country')
                                     if key in match['probe']) if match['probe'] else '',
             probe_km=round(match['probe_km'], 1), anchor=match['anchor']['fqdn'] if match['anchor'] else '',
             anchor_ip=match['anchor']['ip_v4'] if match['anchor'] else '', anchor_km=round(match['anchor_km'], 1))
        for site_id, match in matches.items()])
    jobs = schedule(pairs, matches, rounds)
    path = output / 'measurements.csv'
    done = set()
    if path.exists():
        done = {(row['pair_id'], row['round']) for row in csv.DictReader(path.open(encoding='utf-8'))}
    print(f'{len({job[0]["pair_id"] for job in jobs})} of {len(pairs)} pairs covered, '
          f'{len(jobs) - len(done)} of {len(jobs)} measurements left', flush=True)
    with path.open('a', encoding='utf-8', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS)
        if not done:
            writer.writeheader()
        for count, (pair, repeat, probe_site, anchor_site) in enumerate(jobs, 1):
            if (pair['pair_id'], str(repeat)) in done:
                continue
            anchor = matches[anchor_site]['anchor']
            result = measure(matches[probe_site]['probe'], anchor['ip_v4'])
            stats = result['result'].get('stats', {}) if result else {}
            probe = result['probe'] if result else {}
            probe_km = great_circle_km(sites[probe_site], probe) if probe else float('nan')
            writer.writerow(dict(
                pair_id=pair['pair_id'], round=repeat, probe_site=probe_site, anchor_site=anchor_site,
                probe_city=probe.get('city', ''), probe_country=probe.get('country', ''),
                probe_network=probe.get('network', ''), probe_asn=probe.get('asn', ''), probe_km=round_or_blank(probe_km),
                anchor=anchor['fqdn'], anchor_km=round(matches[anchor_site]['anchor_km'], 1),
                min_ms=stats.get('min'), avg_ms=stats.get('avg'), max_ms=stats.get('max'), loss_pct=stats.get('loss'),
                measured_at=datetime.now(timezone.utc).isoformat(timespec='seconds')))
            file.flush()
            print(f'{count}/{len(jobs)} {sites[probe_site]["site"]} -> {sites[anchor_site]["site"]}: '
                  f'{stats.get("avg")} ms', flush=True)
    summarize(pairs, output)


def round_or_blank(value):
    return '' if value != value else round(value, 1)


def summarize(pairs, output):
    measurements = {}
    for row in csv.DictReader((output / 'measurements.csv').open(encoding='utf-8')):
        if row['avg_ms'] not in ('', 'None') and row['probe_km'] and float(row['probe_km']) <= MAX_KM:
            measurements.setdefault(row['pair_id'], []).append(row)
    rows = []
    for pair in pairs:
        found = measurements.get(pair['pair_id'], [])
        rows.append(dict(source=pair['source'], destination=pair['destination'], source_site=pair['source_site'],
                         destination_site=pair['destination_site'], distance_km=pair['distance_km'],
                         measurements=len(found),
                         internet_rtt_ms=round(statistics.median(float(row['avg_ms']) for row in found), 3)
                         if found else '',
                         min_rtt_ms=min(float(row['min_ms']) for row in found) if found else ''))
    write_csv(output / 'internet_rtt.csv', rows)
    print(f'{sum(1 for row in rows if row["measurements"])} of {len(rows)} pairs measured, '
          f'written to {output / "internet_rtt.csv"}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=SIM_DIR / 'experiments/experimentPathAvailability/results/6000s',
                        help='Path availability run with sites.csv and pairs.csv')
    parser.add_argument('--output', type=Path, default=OUTPUT)
    parser.add_argument('--probes', type=Path, help='Saved Globalping /probes response, fetched if omitted')
    parser.add_argument('--anchors', type=Path, nargs='*', default=[],
                        help='Saved RIPE Atlas anchor pages, fetched if omitted')
    parser.add_argument('--pairs', nargs='*', default=[], metavar='SOURCE:DESTINATION',
                        help='Measure only these site pairs, e.g. Boston:London')
    parser.add_argument('--rounds', type=int, default=ROUNDS, help=f'Measurements per pair, default {ROUNDS}')
    parser.add_argument('--summary-only', action='store_true', help='Rebuild internet_rtt.csv without pinging')
    args = parser.parse_args()
    only = [tuple(pair.split(':')) for pair in args.pairs]
    if args.summary_only:
        summarize(load_pairs(args.root, only), args.output)
    else:
        run(args.root, args.output, load_probes(args.probes), load_anchors(args.anchors), only, args.rounds)


if __name__ == '__main__':
    sys.exit(main())
