"""Numerical and file-selection tests only. No rendering or simulations."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'simulations/pythonScripts'))
import plotEvaluationWorkload as plots
import runEvaluationWorkload as runner
from workloadFairness import FairnessStudy, trial_statistics


class FairnessTests(unittest.TestCase):
    def setUp(self):
        self.spec = dict(config='Omega_V1_Run1', controller='Omega', trial=1, value=1, variant=None,
                         experiment='2', capacities=[100], events=[], duration=300,
                         arrival_window_s=[2, 300], drain_downloads=True)

    def test_one_second_distribution_and_window_boundaries(self):
        starts = np.array([1, 2, 3, 4, 299, 300, 301])
        ends = starts + np.array([1, 1, 1, 1, 1, 1, .5])
        # Two equal downloads, then [0, 4], blackout, singleton, [1,1,1,1], drain, partial.
        fields = dict(competing_downloads=np.array([2, 2, 2, 1, 4, 2, 2]),
                      connection_bytes=np.array([4, 4, 0, 1, 4, 4, 4]),
                      connection_bytes_squared=np.array([8, 16, 0, 1, 4, 16, 16]),
                      connection_p10_bytes=np.array([2, 0, 0, 1, 1, 0, 0]),
                      connection_p90_bytes=np.array([2, 4, 0, 1, 1, 4, 4]))
        links = np.ones((len(starts), 1)) * 1e6
        study = FairnessStudy()
        study.add(self.spec, starts, ends, fields, links)
        full, arrival = study.trials
        old = plots.connection_metrics(self.spec, starts, ends, fields, links)
        self.assertEqual(full['r_fair'], old['mean_second_connection_r_fair'])
        self.assertEqual(full['eligible_seconds'], 4)
        self.assertEqual(arrival['eligible_seconds'], 2)
        self.assertEqual(arrival['all_zero_seconds'], 1)
        self.assertEqual(arrival['zero_p10_seconds'], 1)
        self.assertEqual(arrival['cv'], .5)
        self.assertEqual(arrival['concurrency'], 3)
        self.assertEqual(arrival['relative_p10_pct'], 50)
        self.assertEqual(arrival['r_fair'], .25)
        self.assertEqual(arrival['core_utilization_pct'], 8)
        for row in study.strata:
            if row['window'] == 'arrival_window' and row['competing_downloads'] == 2:
                self.assertEqual(row['one_minus_r_fair'], .5)
                self.assertEqual(row['all_zero_seconds'], 1)

    def test_trial_weight_and_unsupported_counts(self):
        study = FairnessStudy()
        for trial, n, total, squares in [(1, [2, 2, 2, 2, 8], [2, 2, 2, 2, 0], [4, 4, 4, 4, 0]),
                                         (2, [2], [2], [2])]:
            starts = np.arange(len(n)) + 2
            fields = dict(competing_downloads=np.array(n), connection_bytes=np.array(total),
                          connection_bytes_squared=np.array(squares), connection_p10_bytes=np.zeros(len(n)))
            study.add(dict(self.spec, trial=trial), starts, starts + 1, fields, np.ones((len(n), 1)))
        point = trial_statistics(study.trials)[0]
        self.assertEqual(point['cv'], .5)
        self.assertAlmostEqual(point['cv_trial_sd'], np.sqrt(.5))
        two, eight, *_ = trial_statistics(study.strata, by_concurrency=True)
        self.assertEqual(two['eligible_seconds'], 5)
        self.assertEqual(two['contributing_trials'], 2)
        self.assertFalse(two['sparse'])
        self.assertEqual(two['one_minus_r_fair'], .75)
        self.assertAlmostEqual(two['one_minus_r_fair_trial_sd'], np.sqrt(.125))
        self.assertEqual(eight['contributing_trials'], 0)
        self.assertTrue(np.isnan(eight['r_fair']))

    def test_dynamic_active_capacity_and_handover(self):
        spec = dict(self.spec, variant='dynamic', experiment='1', value=20, capacities=[20],
                    events=[dict(down=15, up=15.1, capacities=[60])])
        fields = dict(competing_downloads=np.array([2, 2]), connection_bytes=np.array([2, 2]),
                      connection_bytes_squared=np.array([2, 4]), connection_p10_bytes=np.array([1, 0]))
        study = FairnessStudy()
        study.add(spec, np.array([14, 15]), np.array([15, 16]), fields, np.full((2, 1), 1e6))
        before, _, after, _ = study.trials
        self.assertEqual((before['value'], after['value']), (20, 60))
        self.assertAlmostEqual(after['core_utilization_pct'], 800 / 54)
        self.assertEqual((before['cv'], after['cv']), (0, 1))

    def test_bin_only_saved_case_without_flow_csv(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'results').mkdir()
            spec = dict(self.spec, duration=1)
            (root / 'matrix.json').write_text(json.dumps([spec]))
            (root / 'results/Omega_V1_Run1.csv').write_text(
                'start_s,end_s,link_1_wire_bytes,competing_downloads,connection_bytes,'
                'connection_bytes_squared,connection_p10_bytes\n0,1,10,2,2,4,0\n')
            case, = plots.saved_cases(root, [spec['config']], bins_only=True)
            study = FairnessStudy()
            study.add(spec, *plots.read_bins(*case))
            self.assertEqual(study.trials[0]['cv'], 1)
            self.assertTrue(np.isnan(study.trials[1]['cv']))

    def test_fairness_command_never_generates_or_simulates(self):
        argv = ['runEvaluationWorkload.py', '--step', 'fairness', '--offered-mbps', '170']
        with (patch.object(sys, 'argv', argv), patch.object(plots, 'plot') as mocked,
              patch.object(runner, 'generate') as generate, patch.object(runner, 'parallel') as parallel,
              patch.object(runner, 'library_inputs') as libraries):
            runner.main()
            for op in (generate, parallel, libraries):
                op.assert_not_called()
            self.assertEqual(mocked.call_count, 3)
            self.assertTrue(all(call.kwargs['fairness_only'] for call in mocked.call_args_list))
