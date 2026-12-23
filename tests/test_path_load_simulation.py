import csv
import sys
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'simulations/pythonScripts/experimentPathAvailability'))

import simulatePathLoad as sim  # noqa: E402
from workloadTopology import write_topology  # noqa: E402


def write_vector(path, rates):
    """A vector file with one receiver thread per pair. rates[pair] lists bits/s at 11 s, 12 s, ..."""
    lines = ['version 3', 'run test']
    for pair in range(len(rates)):
        lines.append(f'vector {pair} Net.userTerminal[{2 * pair + 1}].app[0].thread_{pair} goodput:vector ETV')
    event = 0
    for pair, values in enumerate(rates):
        for second, value in enumerate(values, 11):
            event += 1
            lines.append(f'{pair}\t{event}\t{second}\t{value}')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(lines) + '\n')


class PairsTest(unittest.TestCase):
    def test_pairs_are_the_model_pairs_sent_from_the_americas(self):
        pairs = sim.simulated_pairs()
        self.assertEqual([pair['pair_id'] for pair in pairs],
                         [200, 202, 203, 212, 215, 223, 227, 235, 237, 249, 261, 265, 267, 274, 279, 280, 285, 292])
        for pair in pairs:
            self.assertEqual(sim.REGIONS[pair['sender']['region']], 'Americas')
            self.assertEqual(sim.REGIONS[pair['receiver']['region']], 'Europe')

    def test_each_pair_has_its_own_terminals_and_a_ten_path_catalog(self):
        layout = sim.layout(Path('unused'), sim.simulated_pairs())
        self.assertEqual(len(layout.terminals), 36)
        self.assertEqual(layout.route_pairs, tuple((2 * i, 2 * i + 1) for i in range(18)))
        boston = [terminal for terminal in layout.terminals if terminal[0].startswith('Boston ')]
        self.assertEqual(len(boston), 3)
        self.assertEqual(len({terminal[1:] for terminal in boston}), 1)
        definitions = sim.routing_definitions(layout)
        self.assertEqual((definitions.PATH_COUNT, definitions.MAX_RTT_SPREAD_MS), (10, 1000))


class LinkCountTest(unittest.TestCase):
    def test_each_link_count_has_its_own_folders_and_routes(self):
        pairs = sim.simulated_pairs()
        for isls, suffix, tag in ((3, '_ISL3', '_ISL3'), (4, '', '_ISL'), (6, '_ISL6', '_ISL6')):
            root = sim.results_root(600, isls)
            self.assertEqual(root.name, f'simulation-600s{suffix}')
            self.assertEqual(sim.plots_root(600, isls).name, root.name)
            self.assertEqual(sim.model_root(600, isls).name, f'load-600s{suffix}')
            layout = sim.layout(root, pairs, isls)
            routes, _ = sim.leo.route_directories(layout.store, definitions=sim.routing_definitions(layout))
            self.assertEqual(routes.name, f'1584_550_72_22_53_100{tag}')
            with tempfile.TemporaryDirectory() as temporary:
                topology = Path(temporary) / 'topology.ini'
                write_topology(topology, 600, layout)
                lines = [line for line in topology.read_text().splitlines() if 'islsPerSatellite' in line]
            # Four links leave the file unchanged, so earlier saved routes are still reused.
            self.assertEqual(lines, [] if isls == 4 else [f'*.configurator.islsPerSatellite = {isls}'])


class InputsTest(unittest.TestCase):
    def test_default_selection(self):
        self.assertEqual(sim.DEFAULT_PROTOCOLS, (*sim.MAIN, 'OrbSingle'))
        self.assertEqual([sim.case_name(*case) for case in sim.cases(('OmegaPlus', 'OrbSingle'), (2, 5))],
                         ['OmegaPlus_K2', 'OmegaPlus_K5', 'OrbSingle_K1'])
        self.assertEqual([sim.case_name(*case) for case in sim.cases(sim.DEFAULT_PROTOCOLS, sim.DEFAULT_KS)],
                         [*(f'{protocol}_K3' for protocol in sim.MAIN), 'OrbSingle_K1'])

    def test_cases_use_their_transport_and_queues(self):
        starts = sim.start_times(18)
        single = sim.case_lines('OrbSingle', 1, starts, 600)
        uncoupled = sim.case_lines('OrbUncoupled', 5, starts, 600)
        plus = sim.case_lines('OmegaPlus', 5, starts, 600)
        self.assertIn('**.ipv4.ip.kPathTcpPathGroups = ""', single)
        self.assertIn('*.userTerminal[0].app[0].typename = "TcpGoodputSessionApp"', single)
        groups = ' '.join(map(str, range(18)))
        for lines in (uncoupled, plus):
            self.assertIn(f'**.ipv4.ip.kPathTcpPathGroups = "{groups}"', lines)
            self.assertIn('**.ipv4.ip.kPathTcpSubflows = 5', lines)
            self.assertIn('*.userTerminal[0].app[0].connectAddress = "userTerminal[1]"', lines)
        self.assertIn('*.satellite[*].ppp[*].queue.typename = "PintQueue"', uncoupled)
        self.assertFalse(any('deltaShuffle' in line for line in uncoupled))
        self.assertIn('**.tcp.tcpAlgorithmClass = "MpOrbOmegaPlus"', plus)
        self.assertIn('*.satellite[*].ppp[*].queue.typename = "MpOrbDeltaQueue"', plus)
        self.assertIn('*.satellite[*].ppp[*].queue.pintCountStartingSubflows = true', plus)
        self.assertIn('*.satellite[*].ppp[*].queue.deltaShuffleThreshold = 0.9', plus)
        self.assertIn('*.userTerminal[0].app[0].keepBacklogged = true', plus)
        self.assertNotIn('*.userTerminal[0].app[0].keepBacklogged = true', single)
        # The first matching line wins, so each terminal's app count comes before the wildcard.
        self.assertLess(plus.index('*.userTerminal[35].numApps = 1'), plus.index('*.userTerminal[*].numApps = 0'))

    def test_other_controllers_match_the_evaluation(self):
        starts = sim.start_times(18)
        olia = sim.case_lines('OLIA', 2, starts, 600)
        delta = sim.case_lines('Delta', 2, starts, 600)
        leocc = sim.case_lines('LeoCCUncoupled', 2, starts, 600)
        satcp = sim.case_lines('SaTCPUncoupled', 2, starts, 600)
        self.assertIn('**.tcp.tcpAlgorithmClass = "MpTcpOlia"', olia)
        self.assertIn('*.satellite[*].ppp[*].queue.typename = "DropTailQueue"', olia)
        self.assertIn('*.satellite[*].ppp[*].queue.deltaShuffleFraction = 0.05', delta)
        self.assertIn('*.satellite[*].ppp[*].queue.deltaShuffleThreshold = 0.75', delta)
        self.assertIn('**.tcp.subflowAlgorithmClass = "LeoccFlavour"', leocc)
        self.assertIn('*.satellite[*].ppp[*].queue.typename = "LeoccQueue"', leocc)
        self.assertIn('*.userTerminal[0].numApps = 2', leocc)
        self.assertIn('*.userTerminal[0].app[1].typename = "LeoccPingApp"', leocc)
        self.assertIn('*.userTerminal[0].app[1].srcAddr = "userTerminal[0]"', leocc)
        self.assertIn('**.tcp.typename = "EvaluationSatcp"', satcp)
        self.assertIn('**.tcp.useLeosatellitesHandoverOracle = true', satcp)
        self.assertIn('*.satellite[*].ppp[*].queue.typename = "DropTailQueue"', satcp)

    def test_leocc_and_satcp_load_their_libraries(self):
        leocc = sim.command('LeoCCUncoupled', 'LeoCCUncoupled_K2')
        satcp = sim.command('SaTCPUncoupled', 'SaTCPUncoupled_K2')
        plus = sim.command('OmegaPlus', 'OmegaPlus_K2')
        self.assertTrue(leocc[leocc.index('-n') + 1].endswith('leocc/src'))
        self.assertIn(str(sim.leo.SAMPLES_DIR / 'leocc/src/leocc'), leocc)
        self.assertIn(str(sim.leo.SAMPLES_DIR / 'satcp/src/satcp'), satcp)
        self.assertIn(str(sim.leo.SAMPLES_DIR / 'mporbExperiments/src/mporbExperiments'), satcp)
        self.assertFalse(any('leocc' in part or 'satcp' in part for part in plus))

    def test_only_receiver_goodput_is_recorded(self):
        lines = sim.recording_lines()
        enabled = [line for line in lines if line.endswith('= true')]
        self.assertTrue(enabled and all('.goodput' in line for line in enabled))
        self.assertLess(max(map(lines.index, enabled)), lines.index('**.vector-recording = false'))

    def test_model_cases(self):
        self.assertEqual(sim.model_case('OrbSingle', 1), 'shortest')
        self.assertEqual(sim.model_case('OrbUncoupled', 3), 'uncoupled_k3')
        self.assertEqual(sim.model_case('OmegaPlus', 5), 'balanced_k5')
        self.assertIsNone(sim.model_case('Alpha', 5))


class AnalysisTest(unittest.TestCase):
    def test_samples_are_spread_over_whole_seconds(self):
        rates = sim.second_rates([(1.5, 10.), (2.5, 20.), (3.5, 30.)], 1, 4)
        self.assertEqual(rates.tolist(), [15, 25, 15])

    def test_receiver_goodput_becomes_pair_rates(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'run.vec'
            write_vector(path, [[50e6, 50e6], [100e6, 100e6]])
            self.assertEqual(sim.pair_rates(path, 2, 10, 12).tolist(), [[.5, .5], [1, 1]])

    def test_summary_ignores_seconds_the_model_leaves_out(self):
        row = sim.summary_row('case', 'model', np.array([[.5, np.nan], [1, 1]]))
        self.assertAlmostEqual(row['mean_min'], .75)
        self.assertAlmostEqual(row['mean_total'], 1.25)

    def test_analysis_writes_tables_and_compares_with_the_model(self):
        pairs = [dict(pair_id=7, name='A–B'), dict(pair_id=9, name='C–D')]
        selected = [('OrbSingle', 1), ('OmegaPlus', 2)]
        with tempfile.TemporaryDirectory() as temporary:
            root, model, plots = (Path(temporary) / name for name in ('run', 'model', 'plots'))
            write_vector(sim.output(root, 'OrbSingle_K1', '.vec'), [[20e6] * 3, [80e6] * 3])
            write_vector(sim.output(root, 'OmegaPlus_K2', '.vec'), [[50e6] * 3, [50e6] * 3])
            model.mkdir()
            with (model / 'load_model_pairs.csv').open('w', newline='') as target:
                writer = csv.writer(target)
                writer.writerow(['time_s', 'pair_id', 'pair', 'shortest', 'balanced_k2'])
                for second in range(14):
                    writer.writerows([[second, 7, 'A–B', .25, .5], [second, 9, 'C–D', .75, .5]])
            with mock.patch.object(sim, 'model_root', lambda duration, isls: model):
                _, summary = sim.analyse(root, plots, 14, pairs, selected)
            rows = {(row['case'], row['source']): row for row in summary}
            self.assertAlmostEqual(rows['OrbSingle_K1', 'simulation']['mean_min'], .2)
            self.assertAlmostEqual(rows['OmegaPlus_K2', 'simulation']['mean_jain'], 1)
            self.assertAlmostEqual(rows['OrbSingle_K1', 'model']['mean_min'], .25)
            for name in ('simulation_seconds.csv', 'simulation_pairs.csv', 'simulation_summary.csv',
                         'simulation_rate_cdf_k2.pdf'):
                self.assertTrue((plots / name).is_file(), name)


if __name__ == '__main__':
    unittest.main()
