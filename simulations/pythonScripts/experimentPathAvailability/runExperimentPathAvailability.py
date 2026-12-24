#!/usr/bin/env python3
"""Measure edge-disjoint LEO path availability and propagation RTT."""

import argparse
import csv
import gzip
from itertools import combinations
import json
import math
import os
from pathlib import Path
import random
import runpy
import shutil
import subprocess
import tempfile


SCRIPT_DIR = Path(__file__).resolve().parent
SIM_DIR = SCRIPT_DIR.parents[1]
SAMPLES_DIR = SIM_DIR.parents[1]
DURATION = 6000
K = 10
PAIR_SEED = 1
PAIRS_PER_BAND = 100
SAMPLE_OFFSET = .2
ISL_COUNTS = (3, 4, 6)
BANDS = ('Short-haul', 'Regional', 'Long-haul')
PROJECTS = {'inet4.5': 'INET', 'os3': 'os3', 'leosatellites': 'leosatellites',
            'mporbExperiments': 'mporbExperiments'}


def run_name(name, isls):
    """Results folder name. Four links per satellite keep the original name."""
    return name if isls == 4 else f'{name}_ISL{isls}'


def great_circle_km(first, second):
    lat1, lon1, lat2, lon2 = (math.radians(float(site[key]))
                              for site in (first, second) for key in ('latitude', 'longitude'))
    a = math.sin((lat2 - lat1) / 2)**2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2)**2
    return 6371.0088 * 2 * math.asin(math.sqrt(min(1, a)))


def select_pairs(sites):
    buckets = {band: [] for band in BANDS}
    for (first, source), (second, destination) in combinations(enumerate(sites), 2):
        distance = great_circle_km(source, destination)
        band = BANDS[0] if distance < 1000 else BANDS[1] if distance <= 4000 else BANDS[2]
        buckets[band].append(dict(source=first, destination=second, distance_km=round(distance, 3), band=band,
                                  atlantic=int({source['region'], destination['region']} == {'North America', 'Europe'})))
    rng = random.Random(PAIR_SEED)
    # Draw a balanced sample and require every terminal to appear at least once.
    for _ in range(10_000):
        selected = [pair for band in BANDS for pair in rng.sample(buckets[band], PAIRS_PER_BAND)]
        if len({pair[key] for pair in selected for key in ('source', 'destination')}) == len(sites):
            return selected, {band: len(pairs) for band, pairs in buckets.items()}
    raise ValueError('Could not draw a pair sample that covers all terminal sites')


def read_csv(path):
    with path.open(encoding='utf-8', newline='') as file:
        return list(csv.DictReader(file))


def write_csv(path, rows):
    with path.open('w', encoding='utf-8', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def shared_ground_stations():
    """The 100 ground stations of the other LEO experiments."""
    shared = runpy.run_path(str(SAMPLES_DIR / 'leosatellites/simulations/pythonScripts/routingExamples/generateRoutingExamples.py'))
    ground = [dict(name=name, latitude=latitude, longitude=longitude)
              for name, (latitude, longitude) in shared['CITY_COORDINATES'].items()]
    ground.extend(dict(name=row['Location Comment'], latitude=row['Latitude'], longitude=row['Longitude'])
                  for row in shared['load_ground_stations']())
    return ground


def generate(root, duration, ground, pair_filter=None, record_paths=False, isls=4):
    """Write the run inputs. ground lists the ground stations. pair_filter(source_site, destination_site) keeps a
    subset of the drawn pairs, which keep their pair_id. record_paths also writes the nodes of each core pair's
    paths to paths.csv."""
    sites = read_csv(SCRIPT_DIR / 'sites.csv')
    if len(sites) != 100 or len({site['site'] for site in sites}) != 100:
        raise ValueError('Expected 100 distinct terminal sites')
    pairs, population = select_pairs(sites)
    pairs = [dict(pair_id=index, **pair) for index, pair in enumerate(pairs)
             if pair_filter is None or pair_filter(sites[pair['source']], sites[pair['destination']])]
    if not pairs:
        raise ValueError('The pair filter keeps no pairs')
    write_csv(root / 'ground_stations.csv', ground)
    write_csv(root / 'sites.csv', [dict(site_id=index, **site) for index, site in enumerate(sites)])
    write_csv(root / 'pairs.csv', [dict(**pair, source_site=sites[pair['source']]['site'],
                                      destination_site=sites[pair['destination']]['site']) for pair in pairs])
    (root / 'pairs.txt').write_text(''.join(f'{pair["source"]} {pair["destination"]}\n' for pair in pairs))
    metadata = dict(duration_s=duration, sample_interval_s=1, sample_offset_s=SAMPLE_OFFSET, k=K,
                    pair_seed=PAIR_SEED, site_count=len(sites), pair_count=len(pairs), population=population,
                    isls_per_satellite=isls, ground_station_count=len(ground))
    (root / 'study.json').write_text(json.dumps(metadata, indent=2) + '\n', encoding='utf-8')

    lines = ['[General]', 'network = mporbexperiments.pathavailability.PathAvailabilityNetwork',
             f'sim-time-limit = {duration}s', 'cmdenv-express-mode = true', 'record-eventlog = false',
             '**.cmdenv-log-level = off', '**.vector-recording = false', '**.scalar-recording = false',
             '**.bin-recording = false', '**.param-recording = false', '**.statistic-recording = false',
             f'*.numOfGS = {len(ground)}',
             '*.configurator.loadFiles = false', '*.configurator.configLocation = ".routing-internal"',
             f'*.configurator.numOfKPaths = {K}', f'*.configurator.islsPerSatellite = {isls}',
             '*.configurator.pairFile = "pairs.txt"', '*.configurator.sampleFile = "samples.csv"',
             '*.configurator.attachmentFile = "attachments.csv"',
             *(['*.configurator.pathFile = "paths.csv"'] if record_paths else []),
             f'*.configurator.sampleOffset = {SAMPLE_OFFSET}s', '*.configurator.sampleInterval = 1s',
             '*.channelConstructor.userTerminalUpdateInterval = 15s', '*.channelConstructor.dataRate = 100Mbps',
             '*.channelConstructor.queueSize = 300', '*.userTerminal[*].numApps = 0',
             '**.satellite[*].mobility.typename = "SatelliteMobility"',
             '**.satellite[*].mobility.updateInterval = 100ms',
             '**.satellite[*].NoradModule.satIndex = parentIndex()',
             '**.satellite[*].NoradModule.satName = "Starlink Satellite"',
             '**.satellite[*].NoradModule.altitude = 550',
             '**.satellite[*].NoradModule.inclination = 53*0.0174533',
             '*.*.ipv4.typename = "LeoIpv4NetworkLayer"',
             '**.ipv4.configurator.typename = "LeoIpv4NodeConfigurator"',
             '*.*.ipv4.arp.typename = "GlobalArp"', '*.*.ipv4.routingTable.netmaskRoutes = ""',
             '**.constraintAreaMinX = 0m', '**.constraintAreaMaxX = 2160m',
             '**.constraintAreaMinY = 0m', '**.constraintAreaMaxY = 1080m',
             '**.constraintAreaMinZ = 0m', '**.constraintAreaMaxZ = 0m',
             '*.groundStation[*].mobility.typename = "GroundStationMobility"',
             '*.groundStation[*].mobility.initFromDisplayString = false',
             '*.userTerminal[*].mobility.initFromDisplayString = false']
    for kind, name_parameter, rows in (
        ('groundStation', 'cityName', [(row['name'], row['latitude'], row['longitude']) for row in ground]),
        ('userTerminal', 'terminalName', [(site['site'], site['latitude'], site['longitude']) for site in sites]),
    ):
        for index, (name, latitude, longitude) in enumerate(rows):
            module = f'*.{kind}[{index}]'
            lines.extend((f'{module}.{name_parameter} = {json.dumps(name, ensure_ascii=False)}',
                          f'{module}.mobility.latitude = {latitude}', f'{module}.mobility.longitude = {longitude}'))
    (root / 'study.ini').write_text('\n'.join(lines) + '\n', encoding='utf-8')


def command():
    opp_run = SAMPLES_DIR.parent / 'bin/opp_run'
    executable = os.environ.get('OPP_RUN', str(opp_run) if opp_run.is_file() else 'opp_run')
    paths = {project: SAMPLES_DIR / project / 'src' for project in PROJECTS}
    libraries = [paths[project] / library for project, library in PROJECTS.items()]
    return [executable, '-u', 'Cmdenv', '-r', '0', '-m', '-f', 'study.ini',
            '-n', os.pathsep.join(map(str, paths.values())),
            '-x', 'mporbexperiments.visualizer;mporbexperiments.workload;mporbexperiments.evaluation',
            *(argument for library in libraries for argument in ('-l', str(library)))]


def check_library():
    """An older leosatellites library ignores the link count without an error."""
    library = SAMPLES_DIR / 'leosatellites/src/libleosatellites'
    built = [path for path in (library.with_suffix('.so'), library.with_suffix('.dylib')) if path.is_file()]
    if not any(b'islsPerSatellite' in path.read_bytes() for path in built):
        raise RuntimeError('Rebuild leosatellites first. Its library is missing or predates islsPerSatellite.')


def simulate(root, duration, ground, pair_filter=None, record_paths=False, isls=4):
    check_library()
    with tempfile.TemporaryDirectory(prefix='run-', dir=root) as temporary:
        stage = Path(temporary)
        generate(stage, duration, ground, pair_filter, record_paths, isls)
        log_path = root / 'simulation.log'
        print(f'Simulating {duration} s. Log at {log_path}', flush=True)
        with log_path.open('w', encoding='utf-8') as log:
            process = subprocess.run(command(), cwd=stage, stdout=log, stderr=subprocess.STDOUT)
        if process.returncode:
            raise RuntimeError(f'Path availability run failed. See {log_path}')
        outputs = ['samples'] + (['paths'] if record_paths else [])
        for name in outputs:
            with (stage / f'{name}.csv').open('rb') as source, \
                    gzip.open(stage / f'{name}.csv.gz', 'wb', compresslevel=3) as output:
                shutil.copyfileobj(source, output)
        for name in ('study.ini', 'pairs.txt', 'ground_stations.csv', 'sites.csv', 'pairs.csv', 'study.json',
                     'attachments.csv', *(f'{name}.csv.gz' for name in outputs)):
            (stage / name).replace(root / name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--duration', type=int, default=DURATION, help='Simulated seconds, default 6000')
    parser.add_argument('--isls', type=int, choices=ISL_COUNTS, default=4,
                        help='Inter-satellite links per satellite, default 4')
    parser.add_argument('--step', choices=('all', 'generate', 'simulate', 'plot'), default='all')
    parser.add_argument('--rerun', action='store_true', help='Replace an existing completed run')
    args = parser.parse_args()
    if args.duration < 1:
        parser.error('The duration must be at least one second')
    root = SIM_DIR / 'experiments/experimentPathAvailability/results' / run_name(f'{args.duration}s', args.isls)
    ground = read_csv(SCRIPT_DIR / 'ground_stations.csv')
    if args.step == 'generate':
        target = root / 'inputs'
        target.mkdir(parents=True, exist_ok=True)
        generate(target, args.duration, ground, isls=args.isls)
        print(f'Inputs at {target}')
        return
    if args.step in ('all', 'simulate'):
        saved = root / 'ground_stations.csv'
        if args.rerun or not (root / 'samples.csv.gz').is_file():
            root.mkdir(parents=True, exist_ok=True)
            simulate(root, args.duration, ground, isls=args.isls)
        elif not saved.is_file() or read_csv(saved) != ground:
            raise SystemExit(f'The run at {root} used other ground stations. Use --rerun to replace it.')
        else:
            print(f'Reusing the completed run at {root}')
    if args.step in ('all', 'plot'):
        from plotExperimentPathAvailability import plot

        plot(root, SIM_DIR / 'plots/experimentPathAvailability' / root.name)


if __name__ == '__main__':
    main()
