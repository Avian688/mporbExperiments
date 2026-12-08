import csv
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'simulations' / 'pythonScripts'))

import evaluation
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
