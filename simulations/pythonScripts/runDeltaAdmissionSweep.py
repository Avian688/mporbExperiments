#!/usr/bin/env python3
"""Paired Experiment 2 replay for Omega and OmegaPlus admission thresholds."""

import argparse
import csv
from html import escape
import json
import re
import signal
from pathlib import Path

import numpy as np

import evaluation
import runEvaluationWorkload as workload
from plotEvaluation import write_csv
from runEvaluation import interrupted, library_inputs, simulate
from runExperiments import SIM_DIR, parallel

OUTPUT = SIM_DIR / 'experiments/evaluationMechanismSweep/experiment2-V5-Run3-60s-delta-admission-plus'
DEFAULT_KB = (0, 64, 100, 250, 500, 1000)
OTHERS = ('OLIA', 'BALIA', 'OrbUncoupled', 'SaTCPUncoupled', 'LeoCCUncoupled')
OMEGAS = ('Omega', 'OmegaPlus')
STOP = 60


def cases(thresholds):
    # Keep all original arrivals and handover events. Only the simulation stops early.
    base = evaluation.scenario('2', 5, 3, 300, handover=True)
    base.update(duration=STOP, arrivals='arrivals/V5_Run3.csv', scenario='scenarios/V5_Run3.xml',
                arrival_window_s=list(workload.arrival_window(300)), arrival_sigma=1,
                load=.85, offered_mbps_by_pair=workload.legacy_offered_rates(base, .85))
    specs = []
    for kb in thresholds:
        for controller in OMEGAS:
            specs.append(dict(base, controller=controller, config=f'{controller}_{kb}kB_V5_Run3',
                              delta_min_acked_bytes=1000 * kb, delta_shuffle_fraction=.10,
                              delta_shuffle_threshold=evaluation.OMEGA_SHUFFLE_THRESHOLD))
    for controller in OTHERS:
        specs.append(dict(base, controller=controller, config=evaluation.case_name(base, controller)))
    return specs


def run(root, specs, cores, timeout, rerun):
    inputs = {s['controller']: library_inputs(s['controller']) for s in specs}
    workload.generate(root, specs, workload.read_profile('downloads'))
    # Start reference cases early so changes to the workload are visible promptly.
    ordered = sorted(specs, key=lambda s: s.get('delta_min_acked_bytes', 0) not in (0, 1_000_000))

    def run_one(spec):
        try:
            name = simulate((root, spec, *inputs[spec['controller']], timeout, rerun),
                            workload_root=root, workload_ned=workload.NED, log_dir=root / 'logs')
            print(name, flush=True)
        except RuntimeError as error:
            print(error, flush=True)
            return str(error)

    errors = [message for message in parallel(run_one, ordered, cores) if message]
    if errors:
        raise RuntimeError('\n'.join(errors))


def label(spec):
    controller = spec['controller']
    if controller not in OMEGAS:
        return evaluation.PROTOCOLS[controller][2]
    kb = spec['delta_min_acked_bytes'] // 1000
    gate = 'immediate' if not kb else ('1 MB' if kb == 1000 else f'{kb} kB')
    return evaluation.PROTOCOLS[controller][2] + f' · {gate}'


def read_flows(root, spec):
    name = spec['config']
    file = root / 'results' / f'{name}.flows.csv'
    marker = file.with_name(name + '.complete.json')
    if not marker.exists() or json.loads(marker.read_text())['flow_bytes'] != file.stat().st_size:
        raise ValueError(f'Incomplete simulation for {name}')
    with (root / spec['arrivals']).open(newline='') as schedule, file.open(newline='') as results:
        for request, result in zip(csv.DictReader(schedule), csv.DictReader(results), strict=True):
            ident = result['flow_id']
            size, pair = int(result['offered_bytes']), int(result['pair'])
            start = float(result['arrival_s'])
            if (ident != request['id'] or size != int(request['bytes']) or pair != int(request['client'])
                    or abs(start - float(request['start_s'])) > 1e-9):
                raise ValueError(f'{name} differs from the common schedule at request {ident}')
            end, delivered = float(result['completion_s']), int(result['delivered_bytes'])
            if start >= STOP:
                if delivered:
                    raise ValueError(f'{name} delivered future request {ident}')
                continue
            completed = start < end <= STOP
            if not 0 <= delivered <= size or completed != (size == delivered):
                raise ValueError(f'{name} has inconsistent delivery for request {ident}')
            yield pair, size, start, delivered, end - start if completed else None


def statistics(spec, flows):
    flows = list(flows)
    identity = dict(controller=label(spec), config=spec['config'],
                    delta_min_acked_bytes=spec.get('delta_min_acked_bytes', ''))
    short, large = identity.copy(), identity.copy()
    for pair, key in enumerate('ABC'):
        subset = [(size, fct) for p, size, _, _, fct in flows if p == pair]
        tiny = [t for n, t in subset if n <= 100_000]
        exact = [t for n, t in subset if n == 1_000_000]
        bigger = [(n, t) for n, t in subset if 1_000_000 < n <= 10_000_000]
        tiny_ms = [1000 * t for t in tiny if t is not None]
        exact_s = [t for t in exact if t is not None]
        rates = [8e-6 * n / t for n, t in bigger if t is not None]
        short[f'{key}_tiny_p95_ms'] = np.percentile(tiny_ms, 95) if tiny_ms else None
        short[f'{key}_1MB_median_s'] = np.median(exact_s) if exact_s else None
        short[f'{key}_1MB_p95_s'] = np.percentile(exact_s, 95) if exact_s else None
        short[f'{key}_tiny_completed'], short[f'{key}_tiny_offered'] = len(tiny_ms), len(tiny)
        short[f'{key}_1MB_completed'], short[f'{key}_1MB_offered'] = len(exact_s), len(exact)
        large[f'{key}_median_mbps'] = np.median(rates) if rates else None
        large[f'{key}_mean_mbps'] = np.mean(rates) if rates else None
        large[f'{key}_completed'], large[f'{key}_offered'] = len(rates), len(bigger)
    twenty = [f for f in flows if f[0] == 2 and f[1] == 20_000_000]
    if len(twenty) != 1:
        raise ValueError(f'Expected one 20 MB download on C, found {len(twenty)}')
    _, _, start, delivered, fct = twenty[0]
    large.update(C_20MB_start_s=start, C_20MB_delivered_bytes=delivered, C_20MB_fct_s=fct,
                 C_20MB_mbps=8e-6 * delivered / (fct if fct is not None else STOP - start))
    return short, large


def match_large(flows_by_case, results):
    # read_flows checks every ID, pair, start and size against the same ordered
    # schedule. Retain the same requests across the full comparison for each pair.
    for p, key in enumerate('ABC'):
        common = [group for group in zip(*flows_by_case, strict=True)
                  if group[0][0] == p and 1_000_000 < group[0][1] <= 10_000_000
                  and all(flow[4] is not None for flow in group)]
        for index, row in enumerate(results):
            rates = [8e-6 * group[index][1] / group[index][4] for group in common]
            row[f'{key}_matched'] = len(rates)
            row[f'{key}_matched_median_mbps'] = np.median(rates) if rates else None


def best_cells(rows, key, *, maximize=False, decimals=2):
    """Compare unrounded measurements. A partial 20 MB transfer cannot win."""
    values = [row[key] for row in rows if row[key] is not None
              and (key != 'C_20MB_mbps' or row['C_20MB_fct_s'] is not None)]
    best = (max if maximize else min)(values, default=None)
    cells = []
    for row in rows:
        value = row[key]
        if value is None:
            cells.append('—')
            continue
        text = f'{value:,.{decimals}f}'
        if key == 'C_20MB_mbps' and row['C_20MB_fct_s'] is None:
            text += '†'
        elif value == best:
            text = f'**{text}**'
        cells.append(text)
    return cells


def markdown_table(headers, columns, kinds=None):
    lines = [headers, ['---'] + ['---:'] * (len(headers) - 1), *zip(*columns, strict=True)]
    return '\n'.join('| ' + ' | '.join(row) + ' |' for row in lines)


def html_table(headers, columns, kinds):
    head = ''.join(f'<th scope="col">{escape(h)}</th>' for h in headers)
    rows = []
    for kind, (label_text, *values) in zip(kinds, zip(*columns, strict=True), strict=True):
        cells = [re.sub(r'\*\*(.*?)\*\*', r'<strong>\1</strong>', escape(v)) for v in values]
        rows.append(f'<tr class="{kind}"><th scope="row">{escape(label_text)}</th>'
                    + ''.join(f'<td>{v}</td>' for v in cells) + '</tr>')
    return f'<div><table><thead><tr>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'


def report(short, large, *, html=False):
    table = html_table if html else markdown_table
    labels = [r['controller'] for r in short]
    # OmegaPlus rows are styled as startup rows and the earlier Omega rows as base rows.
    kinds = ['startup' if r['config'].startswith('OmegaPlus_') else 'base' if r['config'].startswith('Omega_')
             else 'other' for r in short]
    ms = [best_cells(short, f'{p}_tiny_p95_ms', decimals=0) for p in 'ABC']
    seconds = []
    for p in 'ABC':
        med = best_cells(short, f'{p}_1MB_median_s')
        tail = best_cells(short, f'{p}_1MB_p95_s')
        seconds.append([f'{x} / {y}' for x, y in zip(med, tail, strict=True)])
    counts = best_cells(short, 'A_1MB_completed', maximize=True, decimals=0)
    fct = table(['Controller', '≤100 kB A', '≤100 kB B', '≤100 kB C', '1 MB A', '1 MB B', '1 MB C',
                 f"A finished / {short[0]['A_1MB_offered']}"], [labels, *ms, *seconds, counts], kinds)
    rates = [best_cells(large, f'{p}_matched_median_mbps', maximize=True) for p in 'ABC']
    cohort = ', '.join(f"{p} {large[0][p + '_matched']} of {large[0][p + '_offered']}" for p in 'ABC')
    goodput = table(['Controller', '1–10 MB A', '1–10 MB B', '1–10 MB C', '20 MB C'],
                    [labels, *rates, best_cells(large, 'C_20MB_mbps', maximize=True)], kinds)
    notes = [f"† {r['controller']} delivered {r['C_20MB_delivered_bytes'] / 1e6:.2f} MB of 20 MB. "
             'Its rate uses bytes delivered from arrival until the cutoff.' for r in large
             if r['C_20MB_fct_s'] is None]
    title = 'Experiment 2 · Delta admission'
    intro = [
        'K = 5 · Trial 3 · 85% offered load · 60 s cutoff · No drain period',
        'The threshold is cumulative payload acknowledged across the connection. It gates Delta rate '
        'advertisement. OmegaPlus startup uses PINT independently of this gate. Bold marks the best unrounded value '
        'in each metric. A dash means no completed requests.']
    sections = [
        ('Short downloads — FCT',
        'For requests up to 100 kB, cells show p95 in milliseconds. For exactly 1 MB, cells show '
        'median / p95 in seconds. Only requests completed by 60 s contribute. The final column counts '
        'completed 1 MB requests on A.', fct),
        ('Large downloads — goodput',
        'Values are in Mbps. The first three columns show median per-download goodput for requests '
        f'over 1 MB through 10 MB completed by every configuration ({cohort}). '
        'The last column tracks the same single 20 MB request on C. '
        'Elapsed time starts at the scheduled arrival and includes connection setup.', goodput)]
    if not html:
        parts = [f'# {title}', *intro]
        for heading, text, data in sections:
            parts.extend([f'## {heading}', text, data])
        return '\n\n'.join(parts + notes) + '\n'

    page = ['''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Experiment 2 · Delta admission</title>
<style>
body{font:15px/1.45 system-ui,sans-serif;color:#172b40;max-width:1160px;margin:3% auto;padding:0 2%}
h1,h2{letter-spacing:-.025em;margin-bottom:.25em}h2{margin-top:1.7em}
p{color:#42556a;max-width:95ch;margin:.4em 0 1em}h1+p,strong{color:#006852;font-weight:750}
div{overflow-x:auto}table{border-collapse:separate;border-spacing:0;width:100%;font-variant-numeric:tabular-nums}
th,td{text-align:right;white-space:nowrap;padding:.52em .64em;border-bottom:1px solid #dce3ea;background:white}
th:first-child{text-align:left;position:sticky;left:0}th{font-weight:550}
thead th{background:#172b40;color:white}.startup>*{background:#eff5fa}.startup th{color:#224e79}
.startup+.other>*{border-top:2px solid #8a9bad}tbody tr:hover>*{background:#fff3cc}
@media print{body{font-size:10pt}div{overflow:visible}section+section{break-before:page}th,td{padding:.36em}}
</style><body>''', f'<h1>{title}</h1>', *(f'<p>{escape(t)}</p>' for t in intro)]
    for heading, text, data in sections:
        page.append(f'<section><h2>{heading}</h2><p>{escape(text)}</p>{data}</section>')
    return '\n'.join([*page, *(f'<p>{escape(t)}</p>' for t in notes), '</body></html>'])


def summarize(root, specs):
    flows = [list(read_flows(root, spec)) for spec in specs]
    summaries = [statistics(spec, case) for spec, case in zip(specs, flows, strict=True)]
    short, large = zip(*summaries)
    match_large(flows, large)
    markdown = report(short, large)
    write_csv(root / 'short_fct.csv', short)
    write_csv(root / 'large_goodput.csv', large)
    (root / 'summary.md').write_text(markdown, encoding='utf-8')
    (root / 'summary.html').write_text(report(short, large, html=True), encoding='utf-8')
    print(markdown)
    print(f"Saved tables in {root}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--thresholds-kb', type=int, nargs='+', default=DEFAULT_KB,
                        help='Decimal kB of acknowledged payload. Zero enables immediate admission.')
    parser.add_argument('--cores', type=int, default=4)
    parser.add_argument('--timeout', type=int, default=2400, help='Wall-clock seconds per simulation')
    parser.add_argument('--output', type=Path, default=OUTPUT)
    parser.add_argument('--step', choices=('all', 'prepare', 'summarize'), default='all')
    parser.add_argument('--rerun', action='store_true')
    args = parser.parse_args()
    if args.cores <= 0 or args.timeout <= 0 or any(not 0 <= kb <= 2147483 for kb in args.thresholds_kb):
        parser.error('Use positive cores and timeout, and thresholds in [0, 2147483] kB')
    root = args.output.resolve()
    specs = cases(sorted(set(args.thresholds_kb)))
    try:
        if args.step == 'prepare':
            workload.generate(root, specs, workload.read_profile('downloads'))
            print(f'Prepared {len(specs)} cases in {root}')
            return
        if args.step == 'all':
            run(root, specs, args.cores, args.timeout, args.rerun)
        summarize(root, specs)
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, interrupted)
    main()
