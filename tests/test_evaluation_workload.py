import csv
import json
import math
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'simulations' / 'pythonScripts'))

import evaluation
import plotEvaluationWorkload as workload_plots
import runEvaluationWorkload as workload
from runEvaluation import build_matrix
from runExperiments import logged
from workloadStallDiagnostics import StallMonitor, start_diagnostics


class WorkloadEvaluationTests(unittest.TestCase):
    def test_shared_arrival_file_and_opt_in_configuration(self):
        args = SimpleNamespace(values=None, protocols=('Omega', 'OmegaNonEdgeDisjoint'), trials=1, duration=44)
        specs = build_matrix(args, '6', None, False)
        profile = workload.read_profile()
        self.assertAlmostEqual(sum(weight for _, weight in profile), 1)
        self.assertAlmostEqual(sum(size * weight for size, weight in profile), 713364.0818, places=3)
        for spec in specs:
            spec.update(arrivals='arrivals/V4_Run1.csv', profile_sha256='example',
                        arrival_window_s=list(workload.arrival_window(44)), arrival_sigma=1,
                        offered_mbps_by_pair=workload.offered_rates(spec, .85))
        self.assertEqual(workload.make_arrivals(specs[0], profile), workload.make_arrivals(specs[1], profile))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workload.generate(root, specs[:1], profile)
            workload.generate(root, specs[1:], profile)
            matrix = json.loads((root / 'matrix.json').read_text())
            self.assertEqual({spec['controller'] for spec in matrix}, {'Omega', 'OmegaNonEdgeDisjoint'})
            text = (root / 'evaluation.ini').read_text()
            self.assertIn('network = mporbexperiments.evaluation.EvaluationWorkloadPareto', text)
            self.assertIn('max(0s, 30s - simTime())', text)
            with (root / specs[0]['arrivals']).open() as f:
                arrivals = list(csv.DictReader(f))
            self.assertTrue(arrivals)
            self.assertEqual(len({(row['server'], row['port_slot']) for row in arrivals}), len(arrivals))
            self.assertTrue(all(row['server'] == row['client'] for row in arrivals))

    def test_load_uses_feasible_rates(self):
        access = evaluation.scenario('5', 20, 1)
        self.assertEqual(workload.offered_rates(access, .85), [17, 153])
        self.assertEqual(workload.ROOT.name, 'evaluationWorkload')
        self.assertEqual(evaluation.ROOT.name, 'evaluation')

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
                name = f'Omega_V20_Run{trial}'
                spec.update(config=name, controller='Omega', arrivals='arrivals.csv',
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
            self.assertEqual([float(row['long_flow_mean_goodput_mbps']) for row in rows], [48, 64])
            self.assertEqual([int(row['fairness_bins']) for row in rows], [1, 1])
            self.assertAlmostEqual(float(rows[0]['mean_second_demand_jain']), 152**2 / (2 * (72**2 + 80**2)))
            self.assertAlmostEqual(float(rows[0]['mean_second_demand_r_fair']), 4 / 152)
            for figure in ('demand_fairness', 'demand_fairness_r_fair', 'long_flow_goodput'):
                self.assertTrue((output / f'{figure}.pdf').is_file())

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
