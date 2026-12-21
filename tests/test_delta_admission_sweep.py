import csv
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'simulations/pythonScripts'))

import runDeltaAdmissionSweep as sweep


class AdmissionSweepTests(unittest.TestCase):
    def test_paired_thresholds_and_reference_controllers(self):
        specs = sweep.cases(sweep.DEFAULT_KB)
        self.assertEqual(len(specs), 17)
        self.assertEqual(len({s['config'] for s in specs}), len(specs))
        self.assertEqual([s['controller'] for s in specs[-5:]], list(sweep.OTHERS))
        for s in specs:
            self.assertEqual(s['offered_mbps_by_pair'], [85, 170, 170])
            self.assertEqual(s['paths'], [[0], list(range(5)), list(range(5))])
            self.assertEqual(s['arrival_window_s'], [2, 285])
            self.assertEqual(s['duration'], 60)
            self.assertEqual(s['events'], specs[0]['events'])
            lines = sweep.evaluation.config_lines(s, s['controller'], workload=True)
            gates = [line for line in lines if 'deltaMinAckedBytes' in line]
            if s['controller'] in sweep.OMEGAS:
                self.assertEqual(gates, [f'**.tcp.deltaMinAckedBytes = {s["delta_min_acked_bytes"]}'])
                self.assertEqual('**.tcp.omegaBoostThreshold = 0.95' in lines, s['controller'] == 'Omega')
                self.assertEqual(sum('pintCountStartingSubflows = true' in line for line in lines),
                                 5 if s['controller'] == 'OmegaPlus' else 0)
                self.assertFalse(any('deltaGrantStarters' in line for line in lines))
                self.assertEqual(sum('deltaShuffleThreshold = 0.9' in line for line in lines), 5)
                fractions = [float(line.split('=')[1]) for line in lines if '.deltaShuffleFraction =' in line]
                self.assertEqual(fractions, [.10] * 5)
                self.assertIn(f'**.tcp.tcpAlgorithmClass = "MpOrb{s["controller"]}"', lines)
            else:
                self.assertFalse(gates)

    def test_replay_population(self):
        spec = sweep.cases([0])[0]
        arrivals = sweep.workload.make_arrivals(spec, sweep.workload.read_profile('downloads'))
        scheduled = [(pair, size) for start, pair, size, _ in arrivals if start < 60]
        self.assertEqual(len(scheduled), 4283)
        self.assertEqual(scheduled.count((0, 1_000_000)), 533)
        self.assertEqual(scheduled.count((2, 20_000_000)), 1)

    def test_size_boundaries_and_unfinished_downloads(self):
        spec = sweep.cases([0])[0]
        flows = [(0, 100_000, 2, 100_000, .12), (0, 100_001, 2, 100_001, 10),
                 (0, 999_999, 2, 999_999, 30), (0, 1_000_000, 2, 1_000_000, 1),
                 (0, 1_000_000, 3, 1_000_000, 3), (0, 1_000_000, 4, 1200, None),
                 (1, 2_000_000, 5, 2_000_000, 2), (1, 10_000_000, 2, 10_000_000, 2),
                 (1, 2_000_000, 2, 2_000_000, 4), (1, 3_000_000, 2, 900, None),
                 (2, 20_000_000, 20, 15_000_000, None)]
        short, large = sweep.statistics(spec, flows)
        self.assertEqual(short['A_tiny_p95_ms'], 120)
        self.assertEqual(short['A_1MB_median_s'], 2)
        self.assertAlmostEqual(short['A_1MB_p95_s'], 2.9)
        self.assertEqual((short['A_1MB_completed'], short['A_1MB_offered']), (2, 3))
        self.assertEqual(large['B_median_mbps'], 8)
        self.assertEqual((large['B_completed'], large['B_offered']), (3, 4))
        self.assertEqual(large['C_20MB_mbps'], 3)
        self.assertEqual(sweep.best_cells([large], 'C_20MB_mbps', maximize=True), ['3.00†'])
        sweep.match_large([flows], [large])
        self.assertIn('**2.00** / **2.90**', sweep.report([short], [large]))

    def test_goodput_uses_identical_requests_across_cases(self):
        left = [(0, 2_000_000, 2, 2_000_000, 1), (0, 2_000_000, 4, 2_000_000, 4)]
        right = [(0, 2_000_000, 2, 0, None), (0, 2_000_000, 4, 2_000_000, 2)]
        rows = [{}, {}]
        sweep.match_large([left, right], rows)
        self.assertEqual([r['A_matched'] for r in rows], [1, 1])
        self.assertEqual([r['A_matched_median_mbps'] for r in rows], [4, 8])
        self.assertIsNone(rows[0]['C_matched_median_mbps'])

    def test_flow_identity_cutoff_and_table_export(self):
        spec = sweep.cases([0])[0]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'results').mkdir()
            (root / 'arrivals').mkdir()
            schedule = root / spec['arrivals']
            schedule.write_text('id,start_s,client,bytes\n0,20,2,20000000\n1,60,0,1000000\n')
            path = root / 'results' / (spec['config'] + '.flows.csv')
            path.write_text('flow_id,arrival_s,pair,offered_bytes,completion_s,delivered_bytes\n'
                            '0,20,2,20000000,60,20000000\n1,60,0,1000000,-1,0\n')
            with self.assertRaisesRegex(ValueError, 'Incomplete'):
                list(sweep.read_flows(root, spec))
            path.with_name(spec['config'] + '.complete.json').write_text(json.dumps({'flow_bytes': path.stat().st_size}))
            sweep.summarize(root, [spec])
            with (root / 'short_fct.csv').open() as f:
                self.assertEqual(next(csv.DictReader(f))['A_1MB_offered'], '0')
            self.assertIn('**4.00**', (root / 'summary.md').read_text())
            self.assertEqual((root / 'summary.html').read_text().count('<table>'), 2)
            schedule.write_text(schedule.read_text().replace('0,20,2', '0,21,2'))
            with self.assertRaisesRegex(ValueError, 'schedule'):
                list(sweep.read_flows(root, spec))
