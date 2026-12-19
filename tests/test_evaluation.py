import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'simulations' / 'pythonScripts'))

import evaluation
import runEvaluation



class PlottedControllerTests(unittest.TestCase):
    def test_omega_plus_is_plotted_as_mporb_without_the_earlier_omega(self):
        self.assertEqual(evaluation.PROTOCOLS['OmegaPlus'][2], 'MPOrb')
        self.assertNotIn('Plus', ' '.join(protocol[2] for protocol in evaluation.PROTOCOLS.values()))
        self.assertEqual(evaluation.plotted(['Omega', 'OmegaPlus', 'OmegaStartup', 'OLIA'], 'test'),
                         ['OmegaPlus', 'OLIA'])

    def test_warns_when_only_the_earlier_omega_has_results(self):
        from contextlib import redirect_stdout
        from io import StringIO

        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(evaluation.plotted(['Omega', 'OLIA'], 'test'), ['OLIA'])
        self.assertIn('no OmegaPlus results', output.getvalue())

class EvaluationTests(unittest.TestCase):
    def test_numbered_cases_pair_starts_routes_and_handover_times(self):
        args = SimpleNamespace(experiments=evaluation.SWEEPS, variants=None, experiment4_handover='on',
                               values=None, trials=5, duration=300, protocols=None)
        total = 0
        timings = {}
        for experiment, variant, handover in runEvaluation.selected_modes(args):
            self.assertEqual(handover, experiment in ('1', '2', '3', '4', '5'))
            matrix = runEvaluation.build_matrix(args, experiment, variant, handover)
            self.assertEqual(any(spec['controller'] == 'OmegaNonEdgeDisjoint' for spec in matrix), experiment == '6')
            total += len(matrix)
            per_case = {}
            for spec in matrix:
                inputs = (spec['starts'], spec['paths'], spec['events'])
                key = (spec['value'], spec['trial'])
                self.assertEqual(per_case.setdefault(key, inputs), inputs)
                if handover:
                    events = [(event['down'], event['up']) for event in spec['events']]
                    self.assertEqual([down for down, _ in events], list(range(15, 300, 15)))
                    self.assertTrue(all(.045 <= round(up - down, 3) <= .120 for down, up in events))
                    self.assertEqual(timings.setdefault(spec['trial'], events), events)
                else:
                    self.assertFalse(spec['events'])
        self.assertEqual(total, 1455)

    def test_mporb_runs_use_omega_plus_and_earlier_omega_is_opt_in(self):
        args = SimpleNamespace(values=(20,), trials=1, duration=300, protocols=None)
        for experiment in ('1', 'A', 'B'):
            matrix = runEvaluation.build_matrix(args, experiment, 'static', False)
            controllers = {spec['controller'] for spec in matrix}
            self.assertIn('OmegaPlus', controllers)
            self.assertNotIn('Omega', controllers)
        args.protocols = ['Omega', 'OmegaPlus']
        controllers = {spec['controller'] for spec in runEvaluation.build_matrix(args, '1', 'static', False)}
        self.assertEqual(controllers, {'Omega', 'OmegaPlus'})

    def test_pareto_shared_route_and_paired_launch(self):
        args = SimpleNamespace(values=None, trials=1, duration=150, protocols=None)
        matrix = runEvaluation.build_matrix(args, '6', None, False)
        self.assertEqual({spec['controller'] for spec in matrix}, set(evaluation.PARETO_PROTOCOLS))
        reference = matrix[0]
        self.assertEqual(reference['capacities'], [27, 36])
        self.assertEqual(reference['bottleneck_routes'], [[[0], [1]]] * 4 + [[[1], [0, 1]]] * 4)
        self.assertEqual(reference['join'], 30)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            evaluation.generate(root, matrix)
            routes = ET.parse(root / evaluation.PARETO_ROUTES).findall('route')
            self.assertEqual(len(routes), 16)
            self.assertEqual(routes[8].attrib['gateway'], 'left[1]>client[4]')
            self.assertEqual(routes[9].attrib['gateway'], 'left[0]>client[4]')
            self.assertEqual(routes[9].attrib['destination'], 'server[4]>redXExit')
            for spec in matrix:
                self.assertEqual(spec['starts'], reference['starts'])
                lines = evaluation.config_lines(spec, spec['controller'])
                for c, start in enumerate(reference['starts'][4:], 4):
                    self.assertIn(f'*.client[{c}].tcp.conn-*.subflowStartTimes = "0s {30 - start:.6f}s"', lines)
                self.assertEqual('**.tcp.tcpAlgorithmClass = "MpOrbOmegaNonEdgeDisjoint"' in lines,
                                 spec['controller'] == 'OmegaNonEdgeDisjoint')

    def test_dynamic_assignments_are_paired_and_published_on_reconnect(self):
        for variant in evaluation.VARIANTS['4']:
            with self.subTest(variant=variant), TemporaryDirectory() as temp:
                clean = evaluation.scenario('4', 3, 1, 61, variant=variant, handover=False)
                hard = evaluation.scenario('4', 3, 1, 61, variant=variant)
                self.assertEqual(clean['paths'], hard['paths'])
                previous = clean['paths']
                for base, outage in zip(clean['events'], hard['events'], strict=True):
                    paths = base['paths']
                    self.assertEqual(paths, outage['paths'])
                    self.assertNotEqual([set(ranks) for ranks in previous], [set(ranks) for ranks in paths])
                    self.assertTrue(all(len(set(ranks)) == 2 for ranks in paths))
                    self.assertEqual({lane for ranks in paths for lane in ranks}, {0, 1, 2})
                    previous = paths
                for spec in (clean, hard):
                    path = Path(temp) / 'schedule.xml'
                    evaluation.write_routes(path, spec)
                    tree = ET.parse(path)
                    self.assertEqual(len(tree.findall('.//disconnect')), 6 * len(spec['events']) if spec['handover'] else 0)
                    by_time = {float(node.attrib['t'][:-1]): node for node in tree.findall('at')}
                    for event in spec['events']:
                        commands = by_time[event['up']]
                        self.assertEqual(commands[-1].tag, 'set-paths')
                        self.assertEqual(json.loads(commands[-1].attrib['paths']), event['paths'])

    def test_rtt_layouts_and_feasible_access_allocation(self):
        inter = evaluation.scenario('3', 100, 1, variant='inter')
        intra = evaluation.scenario('3', 100, 1, variant='intra')
        self.assertEqual(inter['rtts'], [[20, 20], [100, 100]])
        self.assertEqual(intra['rtts'], [[20, 100], [20, 100]])
        self.assertEqual(inter['events'], intra['events'])
        for capacity in evaluation.LINK_RATES:
            access = evaluation.scenario('5', capacity, 1)
            self.assertEqual(access['paths'], [[0, 1], [0, 1]])
            self.assertEqual(access['access_mbps'], [capacity, 10000])
            self.assertEqual(access['ideal'], [capacity, 200 - capacity])
