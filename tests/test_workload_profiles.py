from collections import Counter
import contextlib
import io
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'simulations/pythonScripts/experimentWorkload'))

import runExperimentWorkload as workload  # noqa: E402
import workloadFlows as flows  # noqa: E402
from workloadTopology import get_layout  # noqa: E402


class SizeProfileTest(unittest.TestCase):
    def test_spacegen_web_matches_the_evaluation_table(self):
        sizes = flows.size_profile('spacegen-web')
        self.assertEqual(flows.DEFAULT_PROFILE, 'spacegen-web')
        self.assertEqual((len(sizes.sizes), sizes.sizes[0], sizes.sizes[-1]), (84, 1_000, 1_500_000_000))
        self.assertAlmostEqual(sizes.mean_bytes / 1e3, 303.72, places=2)

    def test_web_search_draws_are_unchanged(self):
        self.assertAlmostEqual(flows.size_profile('web-search').mean_bytes, 1_875_928, delta=1)
        drawn = flows.generate_flows(10, 490, 640, 3, 'web-search')
        self.assertEqual(len(drawn), 20_427)
        self.assertEqual(drawn[:2], [flows.Flow(1, 10.006372581218512, 7, 29, 8722),
                                     flows.Flow(2, 10.064439156378779, 6, 26, 620119)])

    def test_spacegen_gives_the_offered_load(self):
        drawn = flows.generate_flows(10, 490, 640, 1)
        self.assertEqual(len(drawn), 126_525)
        self.assertAlmostEqual(sum(flow.bytes for flow in drawn) * 8 / 480 / 1e6, 640, delta=25)
        self.assertEqual(set(flow.bytes for flow in drawn) - set(flows.size_profile().sizes), set())

    def test_poisson_arrivals_and_uniform_pairs_as_in_the_evaluation(self):
        for name in ('eastbound', 'eastbound76', 'eastbound24'):
            layout = get_layout(name)
            drawn = workload.layout_flows(layout, 10, 490, layout.default_offered_mbps, 1)
            gaps = [later.start - earlier.start for earlier, later in zip(drawn, drawn[1:])]
            mean = sum(gaps) / len(gaps)
            # Exponential gaps have equal mean and standard deviation.
            spread = (sum((gap - mean) ** 2 for gap in gaps) / len(gaps)) ** .5
            self.assertAlmostEqual(spread / mean, 1, delta=.02, msg=name)
            counts = Counter((flow.server, flow.client) for flow in drawn)
            self.assertEqual(set(counts), set(layout.pairs), name)
            expected = len(drawn) / len(layout.pairs)
            chi2 = sum((counts[pair] - expected) ** 2 / expected for pair in layout.pairs)
            dof = len(layout.pairs) - 1
            self.assertLess(chi2, dof + 4 * (2 * dof) ** .5, name)


class Eastbound24Test(unittest.TestCase):
    def test_three_senders_replace_each_eastbound_sender(self):
        old, new = get_layout('eastbound'), get_layout('eastbound24')
        self.assertEqual((len(new.terminals), len(set(new.pairs)), new.path_count, new.isls_per_satellite), (48, 72, 5, 4))
        self.assertEqual(len({name for name, _, _ in new.terminals}), 48)
        self.assertEqual(set(Counter(server for server, _ in new.pairs).values()), {3})
        # The route groups keep their order and orientation too.
        self.assertEqual(new.route_pairs, new.pairs)
        self.assertNotEqual((new.store, new.snapshot_set), (old.store, old.snapshot_set))

    def test_downloads_match_eastbound_except_for_the_sender(self):
        old, new = get_layout('eastbound'), get_layout('eastbound24')
        for profile, seed in (('spacegen-web', 1), ('spacegen-web', 2), ('web-search', 1)):
            before, after = (workload.layout_flows(layout, 10, 490, 670, seed, profile) for layout in (old, new))
            self.assertEqual(before, flows.generate_flows(10, 490, 670, seed, profile))
            for first, second in zip(before, after, strict=True):
                self.assertEqual((first.id, first.start, first.bytes, old.terminals[first.client], first.server),
                                 (second.id, second.start, second.bytes, new.terminals[second.client], second.server // 3))


class PortReuseConfigTest(unittest.TestCase):
    def test_spacegen_reuses_ports_and_shortens_time_wait(self):
        layout = get_layout('eastbound')
        max_offset = workload.PORT_SLOTS * workload.PORT_STRIDE - 1
        lines = workload.shared_config(Path('routes'), 600, max_offset, layout, 'spacegen-web')
        for line in ('*.userTerminal[*].app[0].reusePorts = true',
                     f'*.userTerminal[*].app[0].portSlots = {workload.PORT_SLOTS}',
                     '*.userTerminal[*].app[0].portReuseDelay = 60s', '*.userTerminal[*].tcp.msl = 5s',
                     f'*.userTerminal[*].ipv4.ip.kPathTcpSubflows = {max_offset}'):
            self.assertIn(line, lines)
        self.assertLess(max_offset, workload.ACTIVE_PORT - workload.PASSIVE_PORT)
        self.assertLessEqual(workload.ACTIVE_PORT + max_offset, 65535)
        # The reuse delay must cover TIME_WAIT.
        self.assertGreater(workload.PORT_REUSE_DELAY, 2 * workload.TCP_MSL)

    def test_web_search_keeps_scheduled_slots_and_folders(self):
        layout = get_layout('eastbound')
        lines = workload.shared_config(Path('routes'), 600, 11, layout, 'web-search')
        self.assertFalse(any('reusePorts' in line or '.msl' in line for line in lines))
        self.assertEqual(workload.results_root(layout, 'web-search'), layout.results)
        self.assertEqual(workload.logs_root(layout, 'web-search'), layout.logs / 'web-search')
        self.assertEqual(workload.plots_root(layout, 'web-search'), layout.plots)
        self.assertEqual(workload.results_root(layout, 'spacegen-web'), layout.results.with_name('spacegen-web'))
        self.assertEqual(workload.case_name('OmegaPlus', 3, 1, 'web-search'), 'WebSearch_OmegaPlus_K3_Seed1')
        self.assertEqual(workload.case_name('OmegaPlus', 3, 1), 'SpaceGenWeb_OmegaPlus_K3_Seed1')
        self.assertIn('extends = Workload', workload.case_config('OmegaPlus', 3, 1))

    def test_dry_run_and_diagnostic_profile(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            workload.main(['--dry-run', '--workload-seed', '1', '--protocols', 'OmegaPlus', '--ks', '3'])
        self.assertIn('SpaceGEN Web (eastbound): 1 runs', output.getvalue())
        self.assertIn('126,525 downloads', output.getvalue())
        self.assertIn('SpaceGenWeb_OmegaPlus_K3_Seed1', output.getvalue())
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            workload.main(['--dry-run', '--diagnostic'])


if __name__ == '__main__':
    unittest.main()
