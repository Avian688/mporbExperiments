from contextlib import redirect_stderr, redirect_stdout
import csv
from io import StringIO
import json
import math
import os
from pathlib import Path
import random
import statistics
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'simulations' / 'pythonScripts'))

import evaluation
import plotEvaluationWorkload as workload_plots
import runEvaluationMechanismSweep as mechanism_sweep
import runEvaluationWorkload as workload
import runEvaluationWorkloadDiagnostic as diagnostic
from runEvaluation import build_matrix
from runExperiments import logged
from summarizeEvaluationWorkloadDiagnostic import (
    focus_flow, inspect_handshakes, mechanism_summary, read_scheduler_trace, summarize_bypass, write_csv,
)
from workloadStallDiagnostics import StallMonitor, start_diagnostics


class WorkloadEvaluationTests(unittest.TestCase):
    def test_boost_ablation_matches_170_web_and_changes_only_boost_settings(self):
        argv = ['runEvaluationWorkload.py', '--step', 'generate', '--trials', '1']
        with TemporaryDirectory() as directory, patch.object(workload, 'ROOT', Path(directory)):
            with patch.object(sys, 'argv', argv + ['--boost-ablation']):
                workload.main()
            with patch.object(sys, 'argv', argv + ['--experiments', '1', '--variants', 'static', '--values', '20', '60', '100', '--offered-mbps', '170', '--protocols', 'Omega']):
                workload.main()
            base = Path(directory) / 'drain/poisson-uniform'
            suffix = 'web/experiment1/static-handover/300s/170Mbps'
            root = base / 'boost-ablation' / suffix
            specs = json.loads((root / 'matrix.json').read_text())
            self.assertEqual(len(specs), 18)
            self.assertEqual({s['value'] for s in specs}, {20, 60, 100})
            for capacity in (20, 60, 100):
                cases = {s['controller']: s for s in specs if s['value'] == capacity}
                self.assertEqual(set(cases), set(workload.BOOST_ABLATION))
                for spec in cases.values():
                    self.assertEqual(spec['capacities'], [capacity, 100, 100])
                for key in ('arrivals', 'scenario'):
                    relative, = {s[key] for s in cases.values()}
                    self.assertEqual((root / relative).read_bytes(), (base / suffix / relative).read_bytes())
            cases = {s['controller']: s for s in specs if s['value'] == 20}
            ini = (root / 'evaluation.ini').read_text()
            shared = None
            for controller, spec in cases.items():
                self.assertTrue(spec['drain_downloads'])
                section = ini.split(f'[Config {spec["config"]}]\n')[1].split('[Config ')[0]
                if controller == 'OrbUncoupled':
                    self.assertIn('tcpAlgorithmClass = "MpOrbUncoupled"', section)
                    self.assertNotIn('deltaShuffle', section)
                    continue
                self.assertIn('deltaShuffleFraction = 0.1', section)
                self.assertIn('deltaShuffleThreshold = 0.9', section)
                common = [line.replace(spec['config'], 'CASE') for line in section.splitlines()
                          if line and not any(key in line for key in ('tcpAlgorithmClass', 'omegaBoost',
                              'omegaJumpStart', 'omegaReclaim', 'pintCountStartingSubflows'))]
                if shared is None:
                    shared = common
                self.assertEqual(common, shared)
                if controller in ('Delta', 'OmegaPlus'):
                    self.assertNotIn('omegaBoost', section)
                    self.assertEqual('pintCountStartingSubflows = true' in section, controller == 'OmegaPlus')
                    self.assertNotIn('deltaGrantStarters', section)
                    continue
                self.assertIn('omegaBoostThreshold = 0.9', section)
                self.assertIn('omegaBoostTarget = 0.9', section)
                self.assertIn('omegaBoostSlope = ' + ('0.4' if controller == 'OmegaSlope04' else '0.2'), section)
                self.assertIn('omegaBoostFlat = ' + ('true' if controller == 'OmegaFlat90' else 'false'), section)

    def test_boost_comparisons_pair_by_capacity_and_trial(self):
        runs = [dict(value=1, trial=trial, controller=name, config=name, completed=10, failed=0,
                     goodput_mbps=rate, long_flow_mean_goodput_mbps=rate, mean_second_demand_jain=1, simulation_end_s=310)
                for trial, name, rate in [(1, 'Delta', 70), (1, 'Omega', 80), (2, 'OmegaPlus', 90)]]
        fcts = [dict(config=r['config'], size_band='up_to_100kB', p95_ms=100-r['goodput_mbps']) for r in runs]
        row, = workload_plots.boost_comparisons(runs, fcts)
        self.assertEqual((row['reference'], row['controller']), ('Delta', 'Omega'))
        self.assertEqual((row['change_short_p95_ms'], row['change_goodput_mbps']), (-10, 10))

    def test_default_workload_suite_replays_identical_requests_across_k(self):
        protocols = {'OmegaPlus', 'OLIA', 'BALIA', 'OrbUncoupled', 'SaTCPUncoupled', 'LeoCCUncoupled'}
        argv = ['runEvaluationWorkload.py', '--step', 'generate', '--trials', '1', '--duration', '12']
        with (TemporaryDirectory() as directory, patch.object(workload, 'ROOT', Path(directory)),
              patch.object(sys, 'argv', argv), patch.object(workload, 'parallel') as parallel,
              patch.object(workload, 'library_inputs') as libraries):
            workload.main()
            parallel.assert_not_called()
            libraries.assert_not_called()
            manifests = list((Path(directory) / 'drain/poisson-uniform/web').rglob('85Mbps/matrix.json'))
            self.assertEqual(len(manifests), 8)
            self.assertEqual({m.parents[3].name for m in manifests}, {f'experiment{i}' for i in range(1, 6)})
            schedules = {}
            for manifest in manifests:
                specs = json.loads(manifest.read_text())
                self.assertEqual({s['profile'] for s in specs}, {'SpaceGEN web'})
                self.assertTrue(all(s['drain_downloads'] and s['arrival_window_s'] == [2, 12] for s in specs))
                ini = (manifest.parent / 'evaluation.ini').read_text()
                self.assertNotIn('OmegaStartup', ini)
                self.assertNotIn('tcpAlgorithmClass = "MpOrbOmega"', ini)
                for spec in specs:
                    section = ini.split(f'[Config {spec["config"]}]\n')[1].split('[Config ')[0]
                    if spec['controller'] != 'OmegaPlus':
                        self.assertNotIn('deltaGrantStarters', section)
                        self.assertNotIn('pintCountStartingSubflows', section)
                        continue
                    self.assertIn('tcpAlgorithmClass = "MpOrbOmegaPlus"', section)
                    self.assertNotIn('omegaBoost', section)
                    self.assertIn('omegaJumpStart = 0.3', section)
                    self.assertIn('omegaReclaimGain = 0.3', section)
                    self.assertIn('omegaReclaimCap = 0.5', section)
                    n = 3 if spec['variant'] == 'dynamic' else len(spec['capacities'])
                    self.assertNotIn('deltaGrantStarters', section)
                    for field in ('deltaShuffleThreshold = 0.9', 'deltaShuffleFraction = 0.10',
                                  'deltaShuffleInterval = 0s'):
                        self.assertEqual(section.count(field), n)
                    self.assertEqual(section.count('pintCountStartingSubflows = true'), n + (spec['experiment'] == '5'))
                self.assertIn('*.workloadMetrics.arrivalCutoff = 12s', ini)
                self.assertNotIn('sim-time-limit', ini)
                self.assertTrue(all(s['profile_origin'].endswith('/data/web/correlation.txt') for s in specs))
                for value in {s['value'] for s in specs}:
                    cases = [s for s in specs if s['value'] == value]
                    self.assertCountEqual([s['controller'] for s in cases], protocols)
                    self.assertEqual(len({s['arrivals'] for s in cases}), 1)
                    spec = cases[0]
                    self.assertEqual((spec['arrival_model'], spec['pair_selection']), ('poisson', 'uniform'))
                    self.assertEqual(spec['aggregate_offered_mbps'], 85)
                    pairs = spec['foreground']
                    self.assertEqual(spec['offered_mbps_by_pair'], [85 / pairs] * pairs)
                    if spec['experiment'] == '2':
                        schedules[value] = (manifest.parent / spec['arrivals']).read_bytes()
            self.assertEqual(set(schedules), {1, 2, 3, 4, 5})
            self.assertEqual(len(set(schedules.values())), 1)

    def test_spacegen_selection_keeps_web_and_downloads_separate(self):
        args = ['runEvaluationWorkload.py', '--experiments', '2', '--values', '1', '--trials', '1',
                '--duration', '12', '--protocols', 'Omega']
        with TemporaryDirectory() as directory, patch.object(workload, 'SIM_DIR', Path(directory)):
            root = Path(directory) / 'experiments/evaluationWorkload'
            mode = Path('experiment2/handover/12s/85Mbps')
            with patch.object(workload, 'ROOT', root), patch.object(workload_plots, 'plot') as plot:
                for model, folder in [('web', 'poisson-uniform/web'), ('downloads', 'poisson-uniform')]:
                    options = [] if model == 'web' else ['--workload', model]
                    with patch.object(sys, 'argv', [*args, '--step', 'generate', *options]):
                        workload.main()
                    case = root / 'drain' / folder / mode
                    spec, = json.loads((case / 'matrix.json').read_text())
                    self.assertEqual(spec['profile'], f'SpaceGEN {model}')
                    with (case / spec['arrivals']).open() as stream:
                        rows = list(csv.DictReader(stream))
                    expected = workload.make_arrivals(spec, workload.read_profile(model))
                    self.assertEqual([int(row['bytes']) for row in rows], [size for _, _, size, _ in expected])
                    with patch.object(sys, 'argv', [*args, '--step', 'plot', '--workload', model]):
                        workload.main()
                    plot.assert_called_once_with(case, Path(directory) / 'plots/evaluationWorkload/drain' / folder / mode,
                                                 [spec['config']], baseline_root=None)
                    plot.reset_mock()

    def test_poisson_times_sizes_and_uniform_pair_selection(self):
        profile = workload.read_profile()
        self.assertEqual(len(profile), 84)
        self.assertEqual((profile[0][0], profile[-1][0]), (1_000, 1_500_000_000))
        self.assertAlmostEqual(sum(weight for _, weight in profile), 1)
        self.assertAlmostEqual(sum(size * weight for size, weight in profile), 303717.34507, places=3)
        gaps, counts = [], [0] * 3
        for trial in range(1, 6):
            spec = evaluation.scenario('2', 5, trial)
            spec.update(arrival_model='poisson', arrival_window_s=[2, 285], aggregate_offered_mbps=85,
                        offered_mbps_by_pair=workload.offered_rates(spec, .85))
            requests = workload.make_arrivals(spec, profile)
            previous, slots = 2, [0] * 3
            for time, pair, size, slot in requests:
                self.assertTrue(previous < time < 285)
                self.assertEqual(slot, slots[pair])
                slots[pair] += 1
                counts[pair] += 1
                gaps.append(time - previous)
                previous = time
            if trial == 1:
                other = evaluation.scenario('5', 20, trial)
                other.update(arrival_window_s=[2, 285], aggregate_offered_mbps=85,
                             offered_mbps_by_pair=workload.offered_rates(other, .85))
                self.assertEqual([(t, size) for t, _, size, _ in requests],
                                 [(t, size) for t, _, size, _ in workload.make_arrivals(other, profile)])
        mean_gap = 8 * sum(size * weight for size, weight in profile) / 85e6
        self.assertAlmostEqual(statistics.mean(gaps) / mean_gap, 1, delta=.03)
        self.assertAlmostEqual(statistics.pstdev(gaps) / mean_gap, 1, delta=.05)
        for count in counts:
            self.assertAlmostEqual(count / len(gaps), 1 / 3, delta=.015)

    def test_capacity_load_follows_each_setting_and_keeps_its_own_results(self):
        argv = ['runEvaluationWorkload.py', '--step', 'generate', '--trials', '1', '--duration', '32']
        with TemporaryDirectory() as directory, patch.object(workload, 'ROOT', Path(directory)):
            with patch.object(sys, 'argv', [*argv, '--capacity-load']):
                workload.main()
            suite = Path(directory) / 'drain/poisson-capacity85/web'
            manifests = list(Path(directory).rglob('matrix.json'))
            self.assertEqual({manifest.parent for manifest in manifests}, {suite / mode / '32s' for mode in (
                'experiment1/static-handover', 'experiment1/dynamic-handover', 'experiment2/handover',
                'experiment3/inter-handover', 'experiment3/intra-handover', 'experiment4/deterministic-handover',
                'experiment4/random-handover', 'experiment5/handover')})
            totals, requests, saved = {}, {}, {}
            for manifest in manifests:
                for spec in json.loads(manifest.read_text()):
                    key = spec['experiment'], spec['variant'], spec['value']
                    rates = spec['offered_mbps_by_pair']
                    self.assertEqual((spec['load'], spec['arrival_window_s'], spec['drain_downloads'], spec['profile']),
                                     (.85, [2, 32], True, 'SpaceGEN web'))
                    self.assertEqual(len(rates), spec['foreground'])
                    self.assertAlmostEqual(sum(rates), spec['aggregate_offered_mbps'])
                    changes = [spec, *spec['events']] if spec['variant'] == 'dynamic' else []
                    np.testing.assert_allclose([rate for _, rate in spec.get('offered_steps', ())],
                                               [.85 * sum(change['capacities']) for change in changes])
                    if spec['experiment'] == '5':
                        self.assertEqual((spec['pair_selection'], rates), ('weighted', [.85 * spec['value'], 85]))
                    else:
                        self.assertEqual((spec['pair_selection'], len(set(rates))), ('uniform', 1))
                    schedule = manifest.parent / spec['arrivals']
                    # Every controller replays the same file with the same rates.
                    self.assertEqual(totals.setdefault(key, (schedule, rates)), (schedule, rates))
                    with schedule.open() as stream:
                        requests[key] = [(row['start_s'], row['bytes']) for row in csv.DictReader(stream)]
                    if spec['experiment'] == '2':
                        saved[spec['config']] = spec, schedule.read_bytes()
            offered = {key: round(sum(rates), 6) for key, (_, rates) in totals.items()}
            self.assertEqual([offered['1', 'static', value] for value in evaluation.LINK_RATES], [187, 204, 221, 238, 255])
            self.assertEqual([offered['5', None, value] for value in evaluation.LINK_RATES], [102, 119, 136, 153, 170])
            for experiment, total in (('2', 85), ('3', 170), ('4', 255)):
                self.assertEqual({rate for key, rate in offered.items() if key[0] == experiment}, {total})
                # Times and sizes stay the same across K, both RTT sweeps and every number of pairs.
                self.assertEqual(len({tuple(rows) for key, rows in requests.items() if key[0] == experiment}), 1)
            self.assertEqual(sorted(key[1:] for key in offered if key[0] == '4'),
                             [('deterministic', 3), *(('random', pairs) for pairs in (3, 5, 10, 15, 20))])

            # Experiment 2 also keeps its pair assignments, and matches the fixed 85 Mbps mode.
            self.assertEqual(len({schedule for _, schedule in saved.values()}), 1)
            with patch.object(sys, 'argv', [*argv, '--experiments', '2']):
                workload.main()
            fixed = Path(directory) / 'drain/poisson-uniform/web/experiment2/handover/32s/85Mbps'
            specs = json.loads((fixed / 'matrix.json').read_text())
            self.assertEqual({spec['config']: (spec, (fixed / spec['arrivals']).read_bytes()) for spec in specs}, saved)

    def test_dynamic_experiment_1_matches_the_bulk_suite(self):
        argv = ['runEvaluationWorkload.py', '--experiments', '1', '--variants', 'dynamic', '--duration', '32']
        args = SimpleNamespace(values=None, trials=2, duration=32, protocols=('OLIA',))
        bulk = build_matrix(args, '1', 'dynamic', True)
        with TemporaryDirectory() as directory, patch.object(workload, 'ROOT', Path(directory)):
            evaluation.generate(Path(directory) / 'bulk', bulk)
            for options, folder in ([], 'poisson-uniform/web'), (['--capacity-load'], 'poisson-capacity85/web'):
                with patch.object(sys, 'argv', [*argv, *options, '--protocols', 'OLIA', '--trials', '2', '--step', 'generate']):
                    workload.main()
                manifest, = (Path(directory) / 'drain' / folder).rglob('matrix.json')
                for ours, theirs in zip(json.loads(manifest.read_text()), bulk, strict=True):
                    self.assertEqual({key: ours[key] for key in theirs}, json.loads(json.dumps(theirs)))
                    self.assertEqual((manifest.parent / ours['scenario']).read_bytes(),
                                     (Path(directory) / 'bulk' / theirs['scenario']).read_bytes())
        for options, runs in ([], 300), (['--trials', '5'], 30):
            with patch.object(sys, 'argv', [*argv, *options, '--dry-run']), redirect_stdout(StringIO()) as output:
                workload.main()
            self.assertIn(f'{runs} workload evaluation runs selected', output.getvalue())

    def test_dynamic_figures_are_cdfs_over_runs(self):
        import matplotlib.pyplot as plt

        metric = 'mean_second_demand_r_fair'
        rows = [{'value': 'Random', 'trial': trial, 'controller': 'OLIA', metric: trial / 8} for trial in range(1, 4)]
        with patch('plotEvaluation.save_pdf') as save:
            workload_plots.sweep_plot(plt, Path('plots/fairness'), rows, metric, None, workload_plots.R_FAIR_LABEL)
        _, figure, path = save.call_args.args
        self.assertEqual(path, Path('plots/fairness'))
        np.testing.assert_allclose(figure.axes[0].lines[0].get_xdata(), [.625, .625, .75, .875])
        plt.close(figure)

    def test_capacity_load_changes_the_poisson_rate_with_the_links(self):
        profile = workload.read_profile()
        request_mbits = 8e-6 * sum(size * weight for size, weight in profile)
        for trial in range(1, 4):
            spec = evaluation.scenario('1', 'Random', trial, 100, variant='dynamic')
            spec['arrival_window_s'] = [2, 100]
            spec.update(arrival_model='poisson', **workload.capacity_demand(spec, .85))
            starts = [2, *(event['up'] for event in spec['events'])]
            self.assertEqual([begin for begin, _ in spec['offered_steps']], starts)
            np.testing.assert_allclose([rate for _, rate in spec['offered_steps']],
                                       [.85 * sum(change['capacities']) for change in (spec, *spec['events'])])
            ends = [*starts[1:], 100]
            average = sum(rate * (end - begin) for (begin, rate), end in zip(spec['offered_steps'], ends)) / 98
            self.assertAlmostEqual(spec['aggregate_offered_mbps'], average)
            self.assertEqual(spec['offered_mbps_by_pair'], [spec['aggregate_offered_mbps'] / 3] * 3)

            # Counting expected requests up to each arrival must leave unit exponential gaps.
            arrivals = workload.make_arrivals(spec, profile)
            unit = random.Random(f'{trial}:poisson:time')
            expected = 0
            for time, *_ in arrivals:
                expected += unit.expovariate(1)
                offered = sum(rate * max(0, min(time, end) - begin)
                              for (begin, rate), end in zip(spec['offered_steps'], ends))
                self.assertAlmostEqual(offered / request_mbits, expected, places=6)
            self.assertGreater(expected + unit.expovariate(1), 98 * average / request_mbits)

            # Sizes and pairs keep the order of the fixed schedules.
            static = evaluation.scenario('1', 20, trial, 100, variant='static')
            static.update(arrival_window_s=[2, 100], aggregate_offered_mbps=spec['offered_steps'][0][1])
            constant = workload.make_arrivals(static, profile)
            shared = min(len(constant), len(arrivals))
            self.assertEqual([row[1:] for row in constant[:shared]], [row[1:] for row in arrivals[:shared]])
            before = [time for time, *_ in arrivals if time < starts[1]]
            self.assertEqual(before, [time for time, *_ in constant[:len(before)]])

    def test_capacity_load_weights_the_access_limited_pair(self):
        profile = workload.read_profile()
        for uplink in evaluation.LINK_RATES:
            counts = [0, 0]
            for trial in range(1, 6):
                spec = evaluation.scenario('5', uplink, trial)
                spec['arrival_window_s'] = [2, 300]
                spec.update(arrival_model='poisson', **workload.capacity_demand(spec, .85))
                for _, pair, _, slot in workload.make_arrivals(spec, profile):
                    counts[pair] += 1
            self.assertAlmostEqual(counts[0] / sum(counts), uplink / (uplink + 100), delta=.01)

    def test_capacity_load_accepts_only_its_own_workload_and_plots_its_folder(self):
        argv = ['runEvaluationWorkload.py', '--capacity-load', '--experiments', '1', '--variants', 'static']
        for options in (['--load', '.85'], ['--offered-mbps', '170'], ['--fixed-stop'], ['--workload', 'downloads'],
                        ['--arrival-model', 'lognormal'], ['--arrival-sigma', '1'], ['--boost-ablation'],
                        ['--legacy-results', '--step', 'plot']):
            with (self.subTest(options=options), patch.object(sys, 'argv', [*argv, *options]),
                  redirect_stderr(StringIO()) as message, self.assertRaises(SystemExit)):
                workload.main()
            self.assertRegex(message.getvalue(), 'not allowed with|uses Poisson Web|uses static Experiment 1')
        with TemporaryDirectory() as directory, patch.object(workload, 'SIM_DIR', Path(directory)):
            root = Path(directory) / 'experiments/evaluationWorkload'
            case = Path('drain/poisson-capacity85/web/experiment1/static-handover/300s')
            with patch.object(workload, 'ROOT', root), patch.object(workload_plots, 'plot') as plot:
                for step, extra in (('plot', {}), ('fairness', {'fairness_only': True})):
                    with patch.object(sys, 'argv', [*argv, '--values', '20', '--trials', '1', '--protocols', 'OLIA',
                                                    '--step', step]):
                        workload.main()
                    plot.assert_called_once_with(root / case, Path(directory) / 'plots/evaluationWorkload' / case,
                                                 ['OLIA_V20_Run1'], baseline_root=None, **extra)
                    plot.reset_mock()

    def test_workload_access_queue_is_plain_orbcc_for_orb_controllers(self):
        args = SimpleNamespace(values=(20,), protocols=workload.WORKLOAD_PROTOCOLS, trials=1, duration=300)
        for spec in build_matrix(args, '5', None, True):
            spec['arrivals'] = 'arrivals/V20_Run1.csv'
            controller = spec['controller']
            default = 'LeoccQueue' if controller == 'LeoCCUncoupled' else 'DropTailQueue'
            for finite in (True, False):
                lines = evaluation.config_lines(spec, controller, workload=finite)
                orb = controller in ('Omega', 'OmegaPlus', 'OrbUncoupled')
                queue = 'PintQueue' if finite and orb else default
                self.assertIn(f'*.entry[0].ppp[0].queue.typename = "{queue}"', lines)
                self.assertIn('*.entry[0].ppp[0].queue.packetCapacity = 105', lines)
                if controller in ('Omega', 'OmegaPlus'):
                    self.assertIn('*.left[0].ppp[0].queue.typename = "MpOrbDeltaQueue"', lines)

    def test_bulk_omega_startup_is_opt_in_and_paired(self):
        args = SimpleNamespace(values=(5,), protocols=None, trials=1, duration=60)
        default = build_matrix(args, '2', None, True)
        self.assertNotIn('OmegaStartup', {s['controller'] for s in default})
        args.protocols = ('Omega', 'OmegaStartup')
        ordinary, startup = build_matrix(args, '2', None, True)
        self.assertEqual(startup['controller'], 'OmegaStartup')
        for use_workload in (False, True):
            configs = []
            for spec in (ordinary, startup):
                spec['arrivals'] = 'arrivals/V5_Run1.csv'
                configs.append('\n'.join(evaluation.config_lines(spec, spec['controller'], workload=use_workload)))
            self.assertIn('**.tcp.tcpAlgorithmClass = "MpOrbOmegaStartup"', configs[1])
            self.assertEqual(configs[0], configs[1].replace('OmegaStartup', 'Omega'))

    def test_omega_defaults_and_output_paths(self):
        for experiment, variant, value in (('1', 'static', 40), ('2', None, 5), ('B', None, 40)):
            handover = evaluation.uses_handover(experiment)
            fraction, boost = ('0.05', '0.75') if experiment == 'B' else ('0.10', '0.95')
            args = SimpleNamespace(values=(value,), protocols=('Omega',), trials=1, duration=300)
            for spec in build_matrix(args, experiment, variant, handover):
                spec['arrivals'] = f'arrivals/V{value}_Run1.csv'
                for use_workload in (False, True):
                    lines = evaluation.config_lines(spec, spec['controller'], workload=use_workload)
                    config = '\n'.join(evaluation.base_config() + lines)
                    self.assertIn('**.schedulerMode = "defaultCwnd"', config)
                    self.assertIn(f'**.tcp.omegaBoostThreshold = {boost}', config)
                    self.assertEqual(config.count(f'.deltaShuffleFraction = {fraction}\n'), len(spec['capacities']))
                    threshold = '0.75' if experiment == 'B' else '0.9'
                    self.assertEqual(config.count(f'.deltaShuffleThreshold = {threshold}\n'), len(spec['capacities']))
            current = evaluation.directory(experiment, variant, handover, 300)
            previous = evaluation.directory(experiment, variant, handover, 300, legacy_results=True)
            self.assertEqual(current, evaluation.ROOT / 'omega-shuffle10-boost095' / previous.relative_to(evaluation.ROOT))

    def test_mechanism_sweep_changes_one_setting_per_case(self):
        baseline, *variants = mechanism_sweep.cases()
        self.assertEqual(len(variants), 11)
        self.assertEqual(baseline['capacities'], [40, 100, 100])
        self.assertEqual(baseline['rtts'], [[50, 50]] * 3)
        self.assertEqual(baseline['offered_mbps_by_pair'], [80, 80, 80])
        self.assertFalse(baseline['events'])
        for variant in variants:
            settings = {'config', 'varied_parameter', 'parameter_value', variant['varied_parameter']}
            self.assertEqual({key for key in baseline if baseline[key] != variant[key]}, settings)
        with TemporaryDirectory() as directory:
            output = Path(directory) / 'sweep'
            mechanism_sweep.prepare(output)
            self.assertEqual(len(list((output / 'arrivals').iterdir())), 1)
            self.assertEqual(len(list((output / 'scenarios').iterdir())), 1)
            ini = (output / 'evaluation.ini').read_text()
            for spec in (baseline, *variants):
                name = spec['config']
                config = ini.split(f'[Config {name}]\n', 1)[1].split('[Config ', 1)[0]
                self.assertIn('sim-time-limit = 38s', config)
                self.assertIn('*.diagnosticRecorder.recordAllPairs = true', config)
                self.assertIn(f'*.diagnosticRecorder.outputDirectory = "trace/{name}"', config)
                self.assertIn(f'omegaBoostThreshold = {spec["omega_boost_threshold"]:g}', config)
                self.assertEqual(config.count(f'deltaShuffleThreshold = {spec["delta_shuffle_threshold"]:g}'), 3)
                self.assertEqual(config.count(f'deltaShuffleFraction = {spec["delta_shuffle_fraction"]:g}'), 3)

    def test_long_flow_sweep_uses_native_backlogged_sessions_and_combined_case(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / 'long-flows'
            mechanism_sweep.prepare(output, suite=mechanism_sweep.LONG_FLOWS)
            specs = json.loads((output / 'matrix.json').read_text())
            baseline, *variants, combined = specs
            self.assertEqual(len(variants), 11)
            self.assertEqual(baseline['starts'], mechanism_sweep.cases()[0]['starts'])
            self.assertTrue(baseline['handover'])
            events = baseline['events']
            self.assertEqual([(event['down'], event['up']) for event in events], [(15, 15.117), (30, 30.081)])
            self.assertEqual([(phase, start, end) for phase, start, end, _ in mechanism_sweep.long_flow_windows(baseline)],
                             [('startup', 1, 8), ('steady_1', 10, 15), ('handover_1', 15, 21),
                              ('steady_2', 21, 30), ('handover_2', 30, 36), ('steady_3', 36, 38)])
            scenario = ElementTree.parse(output / baseline['scenario'])
            interfaces = {f'{side}[{link}].ppp[0]' for side in ('left', 'right') for link in range(3)}
            for event in events:
                for action, time in (('crash', event['down']), ('start', event['up'])):
                    at = scenario.find(f'./at[@t="{time}s"]')
                    self.assertEqual({entry.attrib['module'] for entry in at.findall(action)}, interfaces)
            self.assertEqual(baseline['ideal'], [80, 80, 80])
            self.assertEqual((combined['omega_boost_threshold'], combined['delta_shuffle_fraction'],
                              combined['delta_shuffle_threshold']), (0.95, 0.10, 0.75))
            for variant in variants:
                self.assertEqual({key for key in baseline if baseline[key] != variant[key]},
                                 {'config', 'varied_parameter', 'parameter_value', variant['varied_parameter']})
            self.assertFalse((output / 'arrivals').exists())
            ini = (output / 'evaluation.ini').read_text()
            self.assertNotIn('EvaluationWorkloadEndpoint', ini)
            self.assertNotIn('EvaluationWorkloadHandshake', ini)
            for spec in specs:
                config = ini.split(f'[Config {spec["config"]}]\n', 1)[1].split('[Config ', 1)[0]
                self.assertIn('sim-time-limit = 38s', config)
                self.assertIn('*.recorder.recordWindowUpdates = true', config)
                self.assertEqual(config.count('keepBacklogged = true'), 3)
                self.assertIn(f'omegaBoostThreshold = {spec["omega_boost_threshold"]:g}', config)
                self.assertEqual(config.count(f'deltaShuffleFraction = {spec["delta_shuffle_fraction"]:g}'), 3)
                self.assertEqual(config.count(f'deltaShuffleThreshold = {spec["delta_shuffle_threshold"]:g}'), 3)

    def test_controllers_share_one_arrival_file(self):
        args = SimpleNamespace(values=(5,), protocols=('Omega', 'OmegaPlus'), trials=1, duration=44)
        specs = build_matrix(args, '2', None, True)
        profile = workload.read_profile('downloads')
        self.assertAlmostEqual(sum(weight for _, weight in profile), 1)
        self.assertAlmostEqual(sum(size * weight for size, weight in profile), 713364.0818, places=3)
        for spec in specs:
            spec.update(arrivals='arrivals/V5_Run1.csv', profile_sha256='example',
                        arrival_window_s=list(workload.arrival_window(44)), arrival_sigma=1,
                        offered_mbps_by_pair=workload.legacy_offered_rates(spec, .85))
        self.assertEqual(workload.make_arrivals(specs[0], profile), workload.make_arrivals(specs[1], profile))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workload.generate(root, specs[:1], profile)
            workload.generate(root, specs[1:], profile)
            matrix = json.loads((root / 'matrix.json').read_text())
            self.assertEqual({spec['controller'] for spec in matrix}, {'Omega', 'OmegaPlus'})
            text = (root / 'evaluation.ini').read_text()
            self.assertIn('network = mporbexperiments.evaluation.EvaluationWorkloadDumbbell', text)
            with (root / specs[0]['arrivals']).open() as f:
                arrivals = list(csv.DictReader(f))
            self.assertTrue(arrivals)
            self.assertEqual(len({(row['server'], row['port_slot']) for row in arrivals}), len(arrivals))
            self.assertTrue(all(row['server'] == row['client'] for row in arrivals))

    def test_legacy_load_uses_feasible_rates(self):
        access = evaluation.scenario('5', 20, 1)
        self.assertEqual(workload.legacy_offered_rates(access, .85), [17, 153])
        self.assertEqual(workload.ROOT.name, 'evaluationWorkload')
        self.assertEqual(evaluation.ROOT.name, 'evaluation')

    def test_handshake_diagnostic_prepares_only_the_two_saved_cases(self):
        replay = diagnostic.HANDSHAKE
        _, arrivals, _ = replay.inputs
        args = SimpleNamespace(values=(3,), protocols=('Omega', 'OrbUncoupled', 'OLIA'), trials=2, duration=300)
        specs = [case for case in build_matrix(args, '2', None, True) if case['trial'] == 2]
        for spec in specs:
            spec.update(arrivals=str(arrivals), arrival_window_s=[2, 285], arrival_sigma=1,
                        offered_mbps_by_pair=workload.legacy_offered_rates(spec, .85))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workload.generate(root, specs, workload.read_profile('downloads'))
            before = {path: (root / path).read_bytes() for path in replay.inputs}
            output = root / replay.output
            diagnostic.prepare(root, output)
            self.assertEqual({case.name for case in output.iterdir()}, set(replay.cases))
            for name in replay.cases:
                case = output / name
                for relative in replay.inputs[1:]:
                    self.assertEqual((case / relative).read_bytes(), before[relative])
                ini = (case / 'evaluation.ini').read_text()
                self.assertEqual(ini.count('[Config '), 1)
                self.assertIn(f'[Config {name}]', ini)
                self.assertIn('sim-time-limit = 300s', ini)
                self.assertIn('EvaluationWorkloadHandshake', ini)
                self.assertIn(f'diagnosticRecorder.omega = {str(name.startswith("Omega")).lower()}', ini)
                self.assertFalse((case / 'trace').exists())
            self.assertEqual({path: (root / path).read_bytes() for path in replay.inputs}, before)
            with self.assertRaises(FileExistsError):
                diagnostic.prepare(root, output)

    def test_bypass_diagnostic_keeps_original_schedule_and_changes_only_runtime_stop(self):
        replay = diagnostic.BYPASS
        ini, arrivals, scenario = replay.inputs
        args = SimpleNamespace(values=(5,), protocols=('Omega', 'OrbUncoupled', 'OLIA'), trials=3, duration=300)
        specs = [case for case in build_matrix(args, '2', None, True) if case['trial'] == 3]
        for spec in specs:
            spec.update(arrivals=str(arrivals), arrival_window_s=[2, 285], arrival_sigma=1,
                        offered_mbps_by_pair=workload.legacy_offered_rates(spec, .85))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workload.generate(root, specs, workload.read_profile('downloads'))
            # Recreate an INI saved before the boost gate was explicit and the default shuffle changed.
            saved_ini = (root / ini).read_text().replace('**.tcp.omegaBoostThreshold = 0.95\n', '').replace(
                '.deltaShuffleFraction = 0.10\n', '.deltaShuffleFraction = 0.05\n')
            (root / ini).write_text(saved_ini)
            saved = {path: (root / path).read_bytes() for path in replay.inputs}
            with (root / arrivals).open() as stream:
                self.assertTrue(any(34.2 <= float(row['start_s']) < 38 for row in csv.DictReader(stream)))
            output = root / replay.output
            diagnostic.prepare(root, output, replay)
            self.assertEqual({case.name for case in output.iterdir()}, set(replay.cases))
            for name in replay.cases:
                case = output / name
                self.assertEqual((case / arrivals).read_bytes(), saved[arrivals])
                self.assertEqual((case / scenario).read_bytes(), saved[scenario])
                config = (case / ini).read_text()
                self.assertIn('*.diagnosticRecorder.captureStart = 30s', config)
                self.assertIn('*.diagnosticRecorder.captureEnd = 38s', config)
                self.assertIn('*.diagnosticRecorder.recordHandshake = false', config)
                actual = config.split(f'[Config {name}]\n', 1)[1].split('*.diagnosticRecorder.', 1)[0].rstrip()
                original = saved[ini].decode().split(f'[Config {name}]\n', 1)[1].split('[Config ', 1)[0].rstrip()
                if name == replay.cases[0]:
                    self.assertIn('**.tcp.omegaBoostThreshold = 0.75\n', actual)
                    self.assertEqual(actual.count('.deltaShuffleFraction = 0.05\n'), replay.k)
                    actual = actual.replace('**.tcp.omegaBoostThreshold = 0.75\n', '')
                self.assertEqual(actual.replace('sim-time-limit = 38s', 'sim-time-limit = 300s')
                                       .replace('EvaluationWorkloadHandshake', 'EvaluationWorkloadDumbbell'), original)
                self.assertFalse((case / 'trace').exists())
            boost = diagnostic.BYPASS_BOOST
            self.assertEqual(boost.cases, ('Omega_V5_Run3',))
            boosted_output = root / boost.output
            diagnostic.prepare(root, boosted_output, boost)
            self.assertEqual({case.name for case in boosted_output.iterdir()}, set(boost.cases))
            name = boost.cases[0]
            boosted = boosted_output / name
            for relative in (arrivals, scenario):
                self.assertEqual((boosted / relative).read_bytes(), saved[relative])
            baseline_ini = (output / name / ini).read_text()
            boosted_ini = (boosted / ini).read_text()
            override = '**.tcp.omegaBoostThreshold = 0.95\n'
            self.assertEqual(boosted_ini.count(override), 1)
            self.assertEqual(boosted_ini.replace(override, '**.tcp.omegaBoostThreshold = 0.75\n'), baseline_ini)

            scheduler_replay = diagnostic.BYPASS_BOOST_SCHEDULER
            scheduled_name = 'OmegaBoost095UtilizationScheduler_V5_Run3'
            self.assertEqual(scheduler_replay.cases, (scheduled_name,))
            self.assertEqual(scheduler_replay.source_case(scheduled_name), name)
            scheduler_output = root / scheduler_replay.output
            diagnostic.prepare(root, scheduler_output, scheduler_replay)
            self.assertEqual({case.name for case in scheduler_output.iterdir()}, {scheduled_name})
            scheduled = scheduler_output / scheduled_name
            for relative in (arrivals, scenario):
                self.assertEqual((scheduled / relative).read_bytes(), (boosted / relative).read_bytes())
            scheduler_override = '**.schedulerMode = "utilizationAware"\n'
            scheduler_verification = '*.diagnosticRecorder.expectedSchedulerMode = "utilizationAware"\n'
            scheduler_ini = (scheduled / ini).read_text()
            self.assertIn(f'[Config {scheduled_name}]\n{scheduler_override}', scheduler_ini)
            self.assertIn(f'results/{scheduled_name}.staged.flows.csv', scheduler_ini)
            self.assertIn(scheduler_verification, scheduler_ini)
            self.assertEqual(scheduler_ini.replace(scheduler_override, '').replace(scheduler_verification, '')
                             .replace(scheduled_name, name), boosted_ini)

            sweep_output = root / 'mechanism-sweep'
            mechanism_sweep.prepare(sweep_output, root)
            self.assertEqual((sweep_output / arrivals).read_bytes(), saved[arrivals])
            self.assertEqual((sweep_output / scenario).read_bytes(), saved[scenario])
            sweep_specs = json.loads((sweep_output / 'matrix.json').read_text())
            self.assertEqual(len(sweep_specs), 12)
            sweep_ini = (sweep_output / ini).read_text()
            baseline_name = 'Omega_Baseline_V5_Run3'
            baseline_config = sweep_ini.split(f'[Config {baseline_name}]\n', 1)[1].split('[Config ', 1)[0].strip()
            for spec in sweep_specs:
                name = spec['config']
                config = sweep_ini.split(f'[Config {name}]\n', 1)[1].split('[Config ', 1)[0].strip()
                self.assertEqual(spec['duration'], 38)
                self.assertEqual(spec['mechanism_comparison_s'], [32, 38])
                self.assertIn('*.diagnosticRecorder.captureStart = 30s', config)
                self.assertIn('*.diagnosticRecorder.recordAllPairs = true', config)
                self.assertNotIn('schedulerMode', config)
                normal = config.replace(name, baseline_name)
                if name != baseline_name:
                    field = dict(delta_shuffle_fraction='deltaShuffleFraction', omega_boost_threshold='omegaBoostThreshold',
                                 delta_shuffle_threshold='deltaShuffleThreshold')[spec['varied_parameter']]
                    normal = normal.replace(f'{field} = {spec["parameter_value"]:g}',
                                            f'{field} = {sweep_specs[0][spec["varied_parameter"]]:g}', 1)
                self.assertEqual(normal, baseline_config)
            self.assertEqual({path: (root / path).read_bytes() for path in replay.inputs}, saved)

    def test_pair_boost_thresholds_keep_shuffle_and_scheduler_fixed(self):
        replay = diagnostic.BYPASS
        ini, arrivals, scenario = replay.inputs
        spec = evaluation.scenario('2', replay.k, replay.trial, 300, handover=True)
        spec.update(config=replay.cases[0], controller='Omega', arrivals=str(arrivals), scenario=str(scenario),
                    arrival_window_s=[2, 285], arrival_sigma=1, offered_mbps_by_pair=workload.legacy_offered_rates(spec, .85))
        with TemporaryDirectory() as directory:
            source = Path(directory) / 'saved'
            output = Path(directory) / 'boost-shuffle10'
            workload.generate(source, [spec], workload.read_profile('downloads'))
            mechanism_sweep.prepare(output, source, suite=mechanism_sweep.BOOST_SHUFFLE10)
            for path in (arrivals, scenario):
                self.assertEqual((output / path).read_bytes(), (source / path).read_bytes())
            specs = json.loads((output / 'matrix.json').read_text())
            self.assertEqual([case['omega_boost_threshold'] for case in specs], [0.75, 0.95])
            self.assertEqual({(case['duration'], case['delta_shuffle_fraction'], case['delta_shuffle_threshold'],
                               case['scheduler_mode']) for case in specs}, {(38, 0.10, 0.75, 'defaultCwnd')})
            settings = (output / ini).read_text()
            baseline, boosted = (case['config'] for case in specs)
            first = settings.split(f'[Config {baseline}]\n', 1)[1].split(f'[Config {boosted}]\n', 1)[0].strip()
            second = settings.split(f'[Config {boosted}]\n', 1)[1].strip()
            self.assertTrue(first.startswith('*.left[*].ppp[0].queue.deltaShuffleFraction = 0.1\n'
                                             '*.left[*].ppp[0].queue.deltaShuffleThreshold = 0.75\n'
                                             '**.schedulerMode = "defaultCwnd"\n'))
            self.assertIn('sim-time-limit = 38s', first)
            self.assertEqual(second.replace(boosted, baseline).replace('omegaBoostThreshold = 0.95',
                                                                       'omegaBoostThreshold = 0.75'), first)

    def test_shuffle_after_1mb_changes_only_advertisement_threshold(self):
        replay = mechanism_sweep.ADMISSION_REPLAY
        ini, arrivals, scenario = replay.inputs
        spec = evaluation.scenario('2', replay.k, replay.trial, 300, handover=True)
        spec.update(config=replay.cases[0], controller='Omega', arrivals=str(arrivals), scenario=str(scenario),
                    arrival_window_s=[2, 285], arrival_sigma=1, offered_mbps_by_pair=workload.legacy_offered_rates(spec, .85))
        with TemporaryDirectory() as directory:
            source = Path(directory) / 'saved'
            output = Path(directory) / 'replay'
            workload.generate(source, [spec], workload.read_profile('downloads'))
            mechanism_sweep.prepare(output, source, suite=mechanism_sweep.SHUFFLE_AFTER_1MB)
            for path in (arrivals, scenario):
                self.assertEqual((output / path).read_bytes(), (source / path).read_bytes())
            baseline, gated = json.loads((output / 'matrix.json').read_text())
            self.assertEqual({key for key in baseline if baseline[key] != gated[key]},
                             {'config', 'parameter_value', 'delta_min_acked_bytes'})
            settings = (output / ini).read_text()
            baseline_name, gated_name = baseline['config'], gated['config']
            first = settings.split(f'[Config {baseline_name}]\n', 1)[1].split('[Config ', 1)[0].strip()
            second = settings.split(f'[Config {gated_name}]\n', 1)[1].strip()
            for line in ('sim-time-limit = 60s', '*.diagnosticRecorder.captureStart = 20s',
                         '*.diagnosticRecorder.captureEnd = 60s', '**.schedulerMode = "defaultCwnd"',
                         '**.tcp.omegaBoostThreshold = 0.95', 'deltaShuffleFraction = 0.1', 'deltaShuffleThreshold = 0.75'):
                self.assertIn(line, first)
            self.assertEqual(second.replace(gated_name, baseline_name).replace('deltaMinAckedBytes = 1000000',
                                                                               'deltaMinAckedBytes = 0'), first)
            self.assertEqual(baseline['mechanism_comparison_s'], [32, 60])
            for name, delivered, completion in ((baseline_name, 20_000_000, 32), (gated_name, 18_000_000, -1)):
                (output / 'results' / f'{name}.flows.csv').write_text(
                    'flow_id,pair,arrival_s,offered_bytes,delivered_bytes,completion_s\n'
                    f'1,2,20,20000000,{delivered},{completion}\n2,1,21,1000000,1000000,22\n'
                    '3,0,61,20000000,0,-1\n')
            mechanism_sweep.summarize_matched_downloads(output, [baseline, gated])
            with (output / 'matched_large_downloads.csv').open(newline='') as stream:
                one, = csv.DictReader(stream)
            self.assertEqual((one['flow_id'], one['pair'], float(one['current_fct_s'])), ('1', 'C', 12.0))
            self.assertAlmostEqual(float(one['current_goodput_mbps']), 160 / 12)
            self.assertEqual((one['after_1mb_delivered_bytes'], one['after_1mb_fct_s'], one['after_1mb_goodput_mbps']),
                             ('18000000', '', ''))

    def test_workload_shuffle_replays_current_web_schedule_at_v20(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / 'shuffle'
            mechanism_sweep.prepare(output, suite=mechanism_sweep.WORKLOAD_SHUFFLE)
            argv = ['runEvaluationWorkload.py', '--experiments', '1', '--variants', 'static', '--values', '20',
                    '--trials', '2', '--protocols', 'Omega', 'OrbUncoupled', '--step', 'generate', '--fixed-stop']
            with patch.object(workload, 'ROOT', Path(directory)), patch.object(sys, 'argv', argv):
                workload.main()
            source = Path(directory) / 'poisson-uniform/web/experiment1/static-handover/300s/85Mbps'
            copied = Path(directory) / 'saved-replay'
            mechanism_sweep.prepare(copied, source, suite=mechanism_sweep.WORKLOAD_SHUFFLE)
            specs = json.loads((output / 'matrix.json').read_text())
            configs = (output / 'evaluation.ini').read_text()
            self.assertEqual(len(specs), 6)
            self.assertIn('**.schedulerMode = "defaultCwnd"', configs)
            for trial, start, stop, comparison in mechanism_sweep.SHUFFLE_WINDOWS:
                cases = [case for case in specs if case['trial'] == trial]
                self.assertEqual({case['duration'] for case in cases}, {stop})
                self.assertEqual({tuple(case['mechanism_comparison_s']) for case in cases}, {comparison})
                self.assertEqual({case['arrivals'] for case in cases}, {f'arrivals/V20_Run{trial}.csv'})
                baseline, boosted, uncoupled = cases
                self.assertEqual([case['controller'] for case in cases], ['Omega', 'OmegaBoost10', 'OrbUncoupled'])
                self.assertEqual([case.get('omega_boost_cap') for case in cases], [0.10, 0.20, None])
                self.assertEqual({key for key in baseline if baseline[key] != boosted[key]},
                                 {'config', 'controller', 'omega_boost_cap', 'parameter_value'})
                for case in cases:
                    section = configs.split(f'[Config {case["config"]}]\n', 1)[1].split('[Config ', 1)[0]
                    self.assertIn(f'sim-time-limit = {stop}s', section)
                    self.assertIn(f'*.diagnosticRecorder.captureStart = {start}s', section)
                    is_omega = case != uncoupled
                    self.assertIn(f'*.diagnosticRecorder.omega = {str(is_omega).lower()}', section)
                    if is_omega:
                        algorithm = evaluation.PROTOCOLS[case['controller']][1]
                        self.assertIn(f'**.tcp.tcpAlgorithmClass = "{algorithm}"', section)
                        self.assertIn('**.tcp.omegaBoostThreshold = 0.95', section)
                        self.assertIn('deltaShuffleFraction = 0.1', section)
                        self.assertIn('deltaShuffleThreshold = 0.9', section)
                arrivals = mechanism_sweep.downloads_by_id(output, cases[0])
                self.assertGreater(max(info[1] for info in arrivals.values()), stop)
                self.assertIn('285s', {at.get('t') for at in ElementTree.parse(output / cases[0]['scenario']).findall('at')})
                focus = mechanism_sweep.focus_downloads(cases[0], arrivals)
                self.assertEqual(set(focus), {'7834'} if trial == 1 else {'3265', '3280', '3396'})
                for kind in ('arrivals', 'scenario'):
                    relative = cases[0][kind]
                    self.assertEqual((source / relative).read_bytes(), (output / relative).read_bytes())
                    self.assertEqual((source / relative).read_bytes(), (copied / relative).read_bytes())

    def test_bypass_summary_matches_the_same_download_and_comparison_bin(self):
        with TemporaryDirectory() as directory:
            output = Path(directory)
            case_names = diagnostic.BYPASS.cases
            for name in case_names:
                case_dir = output / name
                trace = case_dir / 'trace'
                trace.mkdir(parents=True)
                (case_dir / 'completed').touch()
                write_csv(trace / 'delivery_bins.csv', ('start_s', 'pair', 'delivered_bytes'),
                          ((tick / 10, 0, 100_000) for tick in range(320, 380)))
                write_csv(trace / 'queue_bins.csv', ('start_s', 'link', 'direction', 'wire_bytes',
                          'peak_packets', 'limit_packets', 'drops', 'carrier_at_end'),
                          ((tick / 10, link, 'forward', 1_250_000 if link == 1 else 900_000, 4, 50, 0, 1)
                           for tick in range(320, 380) for link in range(1, 6)))
                write_csv(trace / 'sender_bins.csv', ('start_s', 'flow_id', 'pair', 'rank', 'link', 'new_payload_bytes',
                          'active', 'stale', 'rank_unsent_bytes', 'meta_available_bytes', 'cwnd_limited', 'cwnd_bytes', 'pacing_mbps'),
                          ((31.9, 7, 1, 1, 1, 500_000, 1, 0, 0, 0, 0, 2400, 5),
                           (32, 7, 1, 1, 1, 300_000, 1, 0, 0, 0, 0, 2400, 5),
                           (32, 7, 1, 2, 2, 180_000, 1, 0, 1200, 0, 1, 2400, 5),
                           (32, 8, 1, 2, 2, 0, 1, 0, 1200, 0, 1, 2400, 5),
                           (32.1, 7, 1, 2, 2, 0, 1, 0, 1200, 0, 1, 2400, 5)))
                if name.startswith('Omega'):
                    write_csv(trace / 'window_updates.csv', ('time_s', 'flow_id', 'pair', 'rank', 'u', 'alpha_removed_bytes',
                              'omega_added_bytes', 'delta_pending_bytes', 'delta_applied_bytes'),
                              ((32.09, 7, 1, 2, .81, 150, 0, -200, -100),
                               (32.11, 7, 1, 2, .78, 150, 0, -200, -100)))
            summarize_bypass(output, case_names)
            with (output / 'bypass_opportunities.csv').open() as stream:
                opportunities = list(csv.DictReader(stream))
            self.assertEqual(len(opportunities), 2)
            self.assertTrue(all(row['flow_id'] == '7' and row['start_s'] == '32.0' for row in opportunities))
            self.assertEqual(opportunities[0]['delta_applied_bytes'], '-100')
            self.assertEqual(opportunities[1]['delta_applied_bytes'], '')
            self.assertIn('| Omega_V5_Run3 | 0.40 | 0.24 | 8.00 | 100.00 | 72.00 |',
                          (output / 'summary.md').read_text())
            replay = diagnostic.BYPASS_BOOST_SCHEDULER
            (output / case_names[0]).rename(output / replay.cases[0])
            trace = output / replay.cases[0] / 'trace'
            with self.assertRaisesRegex(ValueError, 'scheduler.csv is missing'):
                read_scheduler_trace(trace, replay.scheduler_mode)
            scheduler_columns = ('start_s', 'end_s', 'selected_mode', 'verified_schedulers',
                                 'redirects', 'redirected_bytes', 'bc_rank1_redirects')
            write_csv(trace / 'scheduler.csv', scheduler_columns,
                      ((tick / 10, (tick + 1) / 10, 'default', 5, 0, 0, 0) for tick in range(300, 380)))
            with self.assertRaisesRegex(ValueError, 'did not verify the active utilizationAware'):
                read_scheduler_trace(trace, replay.scheduler_mode)
            write_csv(trace / 'scheduler.csv', scheduler_columns,
                      ((tick / 10, (tick + 1) / 10, replay.scheduler_mode, 5, 2, 2400, 1) for tick in range(300, 380)))
            summarize_bypass(output, replay.cases, boost_threshold=0.95, scheduler_mode=replay.scheduler_mode)
            summary = (output / 'summary.md').read_text()
            self.assertIn('Omega boost gate: U < 0.95', summary)
            self.assertIn('verified `utilizationAware` at runtime for 5 scheduler instances', summary)
            self.assertIn('redirected 160 segment assignments in 30–38 s', summary)
            self.assertIn('redirected 120 assignments (144,000 bytes), including 60 from B/C rank 1', summary)
            self.assertIn(f'| {replay.cases[0]} | 0.40 | 0.24 | 8.00 | 100.00 | 72.00 |', summary)
            self.assertIn('0 of 1 committed updates reported U ≥ 0.95', summary)
            with (output / 'bypass_opportunities.csv').open() as stream:
                omega_opportunity, = csv.DictReader(stream)
            self.assertEqual(omega_opportunity['u_at_least_0_75'], '1')
            self.assertEqual(omega_opportunity['u_at_or_above_boost_threshold'], '0')

    def test_handshake_diagnostic_distinguishes_explicit_drops_and_missing_receives(self):
        sent = dict(pair='0', rank='1', direction='forward', phase='SYN', flow_id='9', packet_tree_id='42',
                    event='sent', time_s='255.1')
        dropped = dict(sent, event='dropped', time_s='255.101')
        retry = dict(sent, event='syn_timer', time_s='258.1', packet_tree_id='', phase='')
        sent_again = dict(sent, time_s='258.1', packet_tree_id='43')
        link_sent = dict(sent_again, event='link_sent', time_s='258.101')
        inferred_loss = dict(sent, flow_id='12', packet_tree_id='44')
        counters, failures = inspect_handshakes([sent, dropped, retry, sent_again, link_sent, inferred_loss])
        self.assertEqual(counters[('0', '1', 'forward')], dict(sent=3, timers=1, explicit=1, unconfirmed=2))
        self.assertEqual([explicit for _, _, explicit in failures], [True, False, False])
        omega = {'9': dict(arrival_s='255.1', established_s='258.15'),
                 '12': dict(arrival_s='255.1', established_s='-1')}
        uncoupled = {'9': dict(arrival_s='255.1', established_s='255.15')}
        self.assertEqual(focus_flow(omega, uncoupled, failures, [retry]), '9')

    def test_window_diagnostic_totals_use_applied_bytes(self):
        with TemporaryDirectory() as directory:
            trace = Path(directory)
            (trace / 'sender_bins.csv').write_text('flow_id,pair,rank,start_s,sent_bytes,retransmitted_bytes\n'
                                                   '7,1,2,254.9,2400,1200\n')
            (trace / 'window_updates.csv').write_text(
                'flow_id,time_s,pair,rank,link,cwnd_limited,fair_share_mbps,alpha_removed_bytes,omega_added_bytes,'
                'delta_applied_bytes,delta_pending_bytes,cwnd_before_bytes,cwnd_after_bytes,delta_no_grant_echoes,'
                'delta_budget_clipped_grants\n'
                '7,254.93,1,2,2,1,33,100,30,10,10,5000,5040,2,1\n'
                '7,254.95,1,1,1,1,33,100,30,-125,-200,5000,4905,1,0\n')
            report = '\n'.join(mechanism_summary(trace, 255.01))
            for text in ('Alpha removed 200', 'Omega restored 60', 'rank 1 lost 125',
                         'removed 100 bytes of growth in 1', '1 commits clipped', 'boost added 30 bytes'):
                self.assertIn(text, report)

    def test_connection_metrics_keep_zero_rates_and_exclude_partial_seconds(self):
        # [300,200], [1,0,...,0], two stalled downloads, a singleton, a partial bin.
        fields = dict(competing_downloads=np.array([2, 10, 2, 1, 2]),
                      connection_bytes=np.array([500, 1, 0, 50, 2]),
                      connection_bytes_squared=np.array([130000, 1, 0, 2500, 2]),
                      connection_p10_bytes=np.array([210, 0, 0, 50, 1]),
                      connection_p90_bytes=np.array([290, .1, 0, 50, 1]))
        spec = dict(capacities=[100], events=[dict(down=1, up=1.1)])
        stats = workload_plots.connection_metrics(spec, np.arange(5), np.array([1, 2, 3, 4, 4.5]),
                                                 fields, np.full((5, 1), 1_000_000))
        self.assertEqual(stats['connection_competition_seconds'], 3)
        self.assertEqual(stats['connection_fairness_seconds'], 2)
        self.assertEqual(stats['connection_all_zero_seconds'], 1)
        self.assertEqual(stats['connection_p90_p10_finite_seconds'], 1)
        self.assertEqual(stats['connection_p90_p10_infinite_seconds'], 1)
        self.assertAlmostEqual(stats['mean_second_connection_jain'], (500**2 / (2 * 130000) + .1) / 2)
        self.assertAlmostEqual(stats['mean_second_connection_r_fair'], (.1 + .3) / 2)
        self.assertAlmostEqual(stats['mean_second_connection_p10_mbps'], 210 * 8e-6 / 3)
        self.assertAlmostEqual(stats['mean_second_connection_p90_p10'], 290 / 210)
        self.assertAlmostEqual(stats['connection_fairness_core_utilization_pct'], 1600 / 190)
        self.assertEqual(workload_plots.connection_metrics(spec, None, None, {}, None), {})

    def test_drain_downloads_keep_completions_past_arrival_cutoff(self):
        spec = evaluation.scenario('2', 1, 1, 3)
        spec.update(config='Omega_V1_Run1', controller='Omega', arrivals='arrivals.csv',
                    arrival_window_s=[2, 3], offered_mbps_by_pair=[20, 20, 20], drain_downloads=True)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            results = root / 'results'
            results.mkdir()
            (root / 'arrivals.csv').write_text('id,start_s,server,client,bytes,port_slot\n0,2.5,0,0,2000,0\n')
            (results / 'Omega_V1_Run1.flows.csv').write_text(
                'flow_id,pair,offered_bytes,delivered_bytes,arrival_s,established_s,completion_s,failure_s\n'
                '0,0,2000,2000,2.5,2.6,3.5,-1\n')
            (results / 'Omega_V1_Run1.csv').write_text(
                'start_s,end_s,pair_0_app_bytes,pair_1_app_bytes,pair_2_app_bytes,link_1_wire_bytes\n'
                '0,1,0,0,0,0\n1,2,0,0,0,0\n2,3,1000,0,0,1000\n3,3.500000000001,1000,0,0,1000\n')
            summary, fct = workload_plots.summarize(root, spec)
            self.assertAlmostEqual(summary['simulation_end_s'], 3.5)
            self.assertEqual(summary['completed'], 1)
            self.assertEqual(fct[0]['median_ms'], 1000)
            self.assertAlmostEqual(summary['goodput_mbps'], .008)
            self.assertEqual(summary['failed'], 0)

            # A lost handshake and a receiver closed after partial delivery
            # both stay in the denominator, without entering FCT percentiles.
            with (root / 'arrivals.csv').open('a') as schedule:
                schedule.write('1,2.7,1,1,10000,0\n2,2.8,2,2,1000,0\n')
            flow_file = results / 'Omega_V1_Run1.flows.csv'
            with flow_file.open('a') as stream:
                stream.write('1,1,10000,0,2.7,-1,-1,3.1\n2,2,1000,200,2.8,2.9,-1,3.2\n')
            bins = results / 'Omega_V1_Run1.csv'
            bins.write_text(bins.read_text().replace('2,3,1000,0,0,1000', '2,3,1000,0,200,1200'))
            summary, fct = workload_plots.summarize(root, spec)
            self.assertEqual((summary['flows'], summary['completed'], summary['failed']), (3, 1, 2))
            self.assertEqual((fct[0]['offered'], fct[0]['completed'], fct[0]['median_ms']), (3, 1, 1000))
            valid = flow_file.read_text()
            for invalid in (valid.replace('2.6,3.5,-1', '2.6,3.5,3.5'),
                            valid.replace('2.7,-1,-1,3.1', '2.7,-1,-1,-1')):
                flow_file.write_text(invalid)
                with self.assertRaisesRegex(ValueError, 'exactly one terminal outcome'):
                    workload_plots.summarize(root, spec)

    def test_fairness_and_long_flow_goodput_from_saved_results(self):
        from matplotlib.axes import Axes

        with TemporaryDirectory() as directory:
            root = Path(directory)
            results = root / 'results'
            results.mkdir()
            (root / 'arrivals.csv').write_text('id,start_s,server,client,bytes,port_slot\n'
                                               '1,0,0,0,12000000,0\n'
                                               '2,0,1,1,10000000,0\n'
                                               '3,1.75,2,2,16000000,0\n')
            specs = []
            for trial, finish in ((1, 2), (2, 1.5)):
                spec = evaluation.scenario('1', 20, trial, duration=3, variant='static')
                name = f'OmegaPlus_V20_Run{trial}'
                spec.update(config=name, controller='OmegaPlus', arrivals='arrivals.csv',
                            arrival_window_s=[0, 3], offered_mbps_by_pair=[20, 20, 20])
                specs.append(spec)
                (results / f'{name}.csv').write_text('start_s,end_s,pair_0_app_bytes,pair_1_app_bytes,'
                                                     'pair_2_app_bytes,link_1_wire_bytes,link_2_wire_bytes,link_3_wire_bytes\n'
                                                     '0,1,9000000,10000000,0,0,0,0\n'
                                                     '1,2,3000000,0,0,0,0,0\n'
                                                     '2,3,0,0,1000000,0,0,0\n')
                (results / f'{name}.flows.csv').write_text('flow_id,pair,offered_bytes,delivered_bytes,arrival_s,'
                                                           'established_s,completion_s,failure_s\n'
                                                           f'1,0,12000000,12000000,0,0,{finish},-1\n'
                                                           '2,1,10000000,10000000,0,0,1,-1\n'
                                                           '3,2,16000000,1000000,1.75,1.75,-1,-1\n')
            (root / 'matrix.json').write_text(json.dumps(specs))

            output = root / 'plots'
            with patch.object(Axes, 'errorbar', autospec=True, side_effect=Axes.errorbar) as errorbar:
                workload_plots.plot(root, output, [spec['config'] for spec in specs])
                errorbar.assert_called_once()
                self.assertAlmostEqual(errorbar.call_args.args[2][0], 56)
                self.assertAlmostEqual(errorbar.call_args.kwargs['yerr'][0], math.sqrt(128))

            with (output / 'runs.csv').open(newline='') as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(float(rows[0]['offered_mbps']), 60)
            self.assertAlmostEqual(float(rows[0]['realised_offered_mbps']), 38 * 8 / 3)
            self.assertEqual([float(row['long_flow_mean_goodput_mbps']) for row in rows], [48, 64])
            self.assertEqual([int(row['fairness_bins']) for row in rows], [1, 1])
            self.assertAlmostEqual(float(rows[0]['mean_second_demand_jain']), 152**2 / (2 * (72**2 + 80**2)))
            self.assertAlmostEqual(float(rows[0]['mean_second_demand_r_fair']), 4 / 152)
            for figure in ('demand_fairness', 'demand_fairness_r_fair', 'long_flow_goodput'):
                self.assertTrue((output / f'{figure}.pdf').is_file())

    def test_replot_mixes_tuned_omega_and_saved_baselines_in_the_standard_plot_folder(self):
        from matplotlib.axes import Axes

        with TemporaryDirectory() as directory:
            sim_dir = Path(directory)
            results = sim_dir / 'experiments' / 'evaluationWorkload'
            relative = Path('experiment2/handover/12s/load0.85-sigma1')
            old = results / relative
            tuned = results / evaluation.OMEGA_PROFILE / relative
            plots = sim_dir / 'plots' / 'evaluationWorkload'
            archive = plots / 'oldResults' / relative
            archive.mkdir(parents=True)
            (archive / 'runs.csv').write_text('archived plots')
            names = ('Omega_V2_Run1', 'OrbUncoupled_V2_Run1')
            spec = evaluation.scenario('2', 2, 1, duration=12)
            spec.update(arrivals='arrivals.csv', scenario='scenario.xml', arrival_window_s=[2, 10],
                        offered_mbps_by_pair=workload.legacy_offered_rates(spec, .85))
            flow_header = ('flow_id,pair,offered_bytes,delivered_bytes,arrival_s,'
                           'established_s,completion_s,failure_s\n')
            for root, cases in ((old, {names[0]: 10, names[1]: 8}), (tuned, {names[0]: 6})):
                (root / 'results').mkdir(parents=True)
                (root / spec['arrivals']).write_text('id,start_s,server,client,bytes,port_slot\n'
                                                    '1,2,0,0,12000000,0\n2,3,1,1,1000,0\n')
                (root / spec['scenario']).write_text('<scenario/>\n')
                matrix = [dict(spec, config=name, controller=name.split('_')[0]) for name in cases]
                (root / 'matrix.json').write_text(json.dumps(matrix))
                for name, completion in cases.items():
                    short_bytes = 1000 if name == names[1] else 0
                    short_completion = 7 if short_bytes else -1
                    (root / 'results' / f'{name}.csv').write_text(
                        'start_s,end_s,pair_0_app_bytes,pair_1_app_bytes,pair_2_app_bytes,'
                        'link_1_wire_bytes,link_2_wire_bytes\n0,2,0,0,0,0,0\n'
                        f'2,10,12000000,{short_bytes},0,12000000,{short_bytes}\n10,12,0,0,0,0,0\n')
                    (root / 'results' / f'{name}.flows.csv').write_text(
                        f'{flow_header}1,0,12000000,12000000,2,2,{completion},-1\n'
                        f'2,1,1000,{short_bytes},3,3,{short_completion},-1\n')

            argv = ['runEvaluationWorkload.py', '--experiments', '2', '--values', '2', '--trials', '1',
                    '--duration', '12', '--protocols', 'Omega', 'OrbUncoupled', '--step', 'plot',
                    '--arrival-model', 'lognormal']
            with (patch.object(workload, 'ROOT', results), patch.object(workload, 'SIM_DIR', sim_dir),
                  patch.object(sys, 'argv', argv), patch.object(workload, 'generate') as generate,
                  patch.object(workload, 'library_inputs') as libraries, patch.object(workload, 'parallel') as parallel,
                  patch.object(Axes, 'table', autospec=True, side_effect=Axes.table) as table):
                workload.main()
                for simulation_action in (generate, libraries, parallel):
                    simulation_action.assert_not_called()
                compact, detail = (call.kwargs for call in table.call_args_list)
                header = 'Downloads\ncompleted (%)'
                self.assertNotIn(header, compact['colLabels'])
                column = detail['colLabels'].index(header)
                # Tables leave out the earlier Omega controller; runs.csv below still mixes both sources.
                self.assertEqual([row[column] for row in detail['cellText']], ['100.000'])
            with (plots / relative / 'runs.csv').open(newline='') as stream:
                rows = list(csv.DictReader(stream))
            # Requested earlier controllers follow the default matrix.
            self.assertEqual([(row['config'], float(row['long_flow_mean_goodput_mbps'])) for row in rows],
                             [(names[1], 16), (names[0], 24)])
            self.assertTrue((plots / relative / 'goodput.pdf').is_file())
            for filename in ('workload_summary_table.pdf', 'workload_breakdown_table.pdf'):
                self.assertTrue((plots / relative / filename).is_file())
            self.assertEqual((archive / 'runs.csv').read_text(), 'archived plots')

            (old / spec['scenario']).write_text('<scenario><at t="15s"/></scenario>\n')
            with self.assertRaisesRegex(ValueError, 'different saved workloads or scenarios'):
                workload_plots.saved_cases(tuned, names, old)
            (tuned / 'results' / f'{names[0]}.flows.csv').unlink()
            with self.assertRaisesRegex(ValueError, f'missing saved results for {names[0]}'):
                workload_plots.saved_cases(tuned, names, old)

    def test_table_stats_use_available_capacity_and_pool_flows(self):
        spec = dict(capacities=[20, 100, 100], events=[dict(down=15, up=15.1, capacities=[40, 100, 100]),
                                                      dict(down=30, up=30.2, capacities=[60, 100, 100])])
        self.assertAlmostEqual(workload_plots.available_core_mbits(spec, 2, 35),
                               220 * 13 + 240 * 14.9 + 260 * 4.8)
        self.assertAlmostEqual(workload_plots.available_core_mbits(spec, 20, 25), 240 * 5)
        # The first run has one completion and the second has two.
        self.assertEqual(workload_plots.mean_spread([[1, 2, 4], [2, 10, 52]]), '4.0 ± 2.0')
        self.assertEqual(workload_plots.mean_spread([[2, .02, .00025]], decimals=3), '0.010 ± 0.007')
        self.assertEqual(workload_plots.mean_spread([[0, 0, 0]]), '—')

    def test_stall_captures_live_process_before_timeout(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            cwd = root / 'experiment'
            cwd.mkdir()
            log, wait = start_diagnostics(root / 'diagnostics', .08, cwd, {'config': 'StallTest'}, 'abc', ())
            captures = []

            def capture(pid, label, storage=False):
                os.kill(pid, 0)
                captures.append((label, storage))

            child = ('import time\n'
                     'print("** Event #42   t=54.922   Elapsed: 2s", flush=True)\n'
                     'time.sleep(30)\n')
            with (patch('workloadStallDiagnostics.POLL_SECONDS', .04),
                  patch.object(StallMonitor, 'process_state', return_value={'state': 'S'}),
                  patch.object(StallMonitor, 'capture', side_effect=capture)):
                self.assertFalse(logged([sys.executable, '-c', child], cwd, log, .7, wait=wait))

            rows = [json.loads(line) for line in log.with_name('progress.jsonl').read_text().splitlines()]
            self.assertIn(('stall-1', True), captures)
            self.assertEqual(captures[-1], ('timeout', True))
            self.assertEqual((rows[-1]['kind'], rows[-1]['event'], rows[-1]['sim_time']), ('timeout', 42, '54.922'))
            self.assertIn('TIMEOUT', log.read_text())
            self.assertEqual(list(cwd.iterdir()), [])
