import contextlib
import csv
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'simulations/pythonScripts/experimentMechanisms'))
import mechanisms  # noqa: E402
import plotExperimentMechanisms as plots  # noqa: E402
import runExperimentMechanisms as runner  # noqa: E402


def write_results(root, spec, rate, rtt=lambda name, rank, time: .05):
    """Write recorder-shaped bins where rate and rtt(name, rank, time) give each rank's Mb/s and RTT in seconds."""
    names, paths = spec['names'], spec['paths']
    header = ['start_s', 'end_s', *(f'connection_{c}_bytes' for c in range(len(names)))]
    for c, ranks in enumerate(paths):
        for r in range(1, len(ranks) + 1):
            header += [f'connection_{c}_rank_{r}_{field}' for field in ('rx_bytes', 'rtt_s', 'cwnd_bytes')]
    header += [f'link_{k}_tx_bytes' for k in range(1, len(spec['capacities']) + 1)]
    header += [f'link_{k}_drop_packets' for k in range(1, len(spec['capacities']) + 1)]
    path = root / 'results' / f'{spec["config"]}.csv'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        for index in range(round(spec['duration'] * 10)):
            start, end = index / 10, (index + 1) / 10
            ranks = [[rate(name, r, end) for r in range(len(paths[c]))] for c, name in enumerate(names)]
            row = [start, end, *(sum(values) * 1e6 / 80 for values in ranks)]
            for name, values in zip(names, ranks):
                for r, value in enumerate(values):
                    row += [value * 1e6 / 80, rtt(name, r, end), value * 1e6 * .05 / 8]
            links = [0.] * len(spec['capacities'])
            for c, values in enumerate(ranks):
                for lane, value in zip(paths[c], values):
                    links[lane] += value * 1e6 / 80
            writer.writerow(row + links + [0] * len(links))


class MechanismTests(unittest.TestCase):
    def test_matrices_share_starts_across_variants_and_jitter_each_trial(self):
        for experiment, definition in mechanisms.EXPERIMENTS.items():
            matrix = mechanisms.build_matrix(experiment, trials=2)
            self.assertEqual(len(matrix), 2 * len(definition['variants']))
            for trial in (1, 2):
                starts = {tuple(spec['starts']) for spec in matrix if spec['trial'] == trial}
                self.assertEqual(len(starts), 1)
                for nominal, actual in zip((c['start'] for c in definition['connections']), next(iter(starts))):
                    self.assertTrue(nominal <= actual <= nominal + mechanisms.JITTER)
        self.assertEqual(mechanisms.build_matrix('M3', trials=1)[0]['paths'], [[0], [0, 0, 0, 0]])
        selected = mechanisms.build_matrix('M1', trials=1, variants=['NoReclaim', 'Alpha'])
        self.assertEqual([spec['config'] for spec in selected], ['NoReclaim_Run1'])

    def test_settings_come_before_the_generated_lines_they_replace(self):
        specs = {spec['mechanism_variant']: spec for spec in mechanisms.build_matrix('M1', trials=1)}
        for variant, key in (('NoStartup', '**.tcp.omegaJumpStart'), ('NoReclaim', '**.tcp.omegaReclaimGain')):
            lines = mechanisms.config_lines(specs[variant])
            matches = [line for line in lines if line.split(' = ')[0].endswith(key)]
            self.assertTrue(matches[0].endswith(('= 0', '= false')), (variant, matches))
            self.assertGreater(len(matches), 1)
        lines = mechanisms.config_lines(specs['OmegaPlus'])
        for joiner in range(2, 6):
            closes = [line for line in lines if line.startswith(f'*.client[{joiner}].app[0].tClose')]
            self.assertEqual(closes[0], f'*.client[{joiner}].app[0].tClose = 60s')
            self.assertIn(f'*.client[{joiner}].app[0].abortAtClose = true', lines)
            self.assertLess(lines.index(f'*.client[{joiner}].app[0].abortAtClose = true'),
                            lines.index(f'*.client[{joiner}].app[0].abortAtClose = false'))
        self.assertNotIn('*.client[0].app[0].abortAtClose = true', lines)
        self.assertIn('*.recorder.recordMechanismB = true', lines)
        self.assertIn('*.recorder.recordWindowUpdates = true', lines)
        delta = mechanisms.config_lines(specs['Delta'])
        self.assertIn('*.left[0].ppp[0].queue.deltaShuffleFraction = 0.1', delta)
        self.assertIn('*.left[0].ppp[0].queue.deltaShuffleThreshold = 0.9', delta)
        counting = mechanisms.config_lines(mechanisms.build_matrix('M3', trials=1, variants=['NoCounting'])[0])
        self.assertIn('*.rankSlots = 4', counting)
        self.assertLess(counting.index('*.left[*].ppp[0].queue.pintCountStartingSubflows = false'),
                        counting.index('*.left[0].ppp[0].queue.pintCountStartingSubflows = true'))

    def test_generate_and_dry_run_write_nothing_unexpected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / 'M2'
            matrix = mechanisms.build_matrix('M2', trials=1)
            mechanisms.generate(root, matrix)
            ini = (root / 'evaluation.ini').read_text()
            self.assertEqual(ini.count('[Config '), 4)
            self.assertIn('*.rttMs = [[50, 50], [50]]', ini)
            self.assertTrue((root / mechanisms.SCENARIO).is_file())
            self.assertEqual(json.loads((root / 'matrix.json').read_text())[0]['names'], ['A', 'B'])
        with contextlib.redirect_stdout(io.StringIO()) as output:
            runner.main(['--dry-run', '--trials', '1'])
        self.assertIn('20 mechanism runs selected', output.getvalue())
        self.assertIn('M2rtt', output.getvalue())

    def test_fair_share_follows_joins_and_leaves(self):
        self.assertEqual(mechanisms.fair_share('M1', 'S1', 10), 200)
        self.assertAlmostEqual(mechanisms.fair_share('M1', 'J3', 45), 200 / 6)
        self.assertIsNone(mechanisms.fair_share('M1', 'J3', 70))
        self.assertEqual(mechanisms.fair_share('M3', 'S', 30), 50)
        self.assertEqual(mechanisms.fair_share('M0', 'S', 5), 200)
        self.assertIsNone(mechanisms.fair_share('M0', 'S', .5))

    def test_startup_experiment_uses_a_100_ms_rtt_and_bold_distinct_colours(self):
        spec = mechanisms.build_matrix('M0', trials=1, variants=['NoStartup'])[0]
        lines = mechanisms.config_lines(spec)
        self.assertIn('*.rttMs = [[100, 100]]', lines)
        self.assertIn('*.left[0].ppp[0].queue.packetCapacity = 1042', lines)
        self.assertEqual(lines[lines.index('[Config NoStartup_Run1]') + 1], '**.tcp.omegaJumpStart = 0')
        colours = [colour for _, _, colour, _ in mechanisms.VARIANTS.values()]
        self.assertEqual(len(set(colours)), len(colours))

    def test_plots_and_metrics_from_recorded_bins(self):
        with TemporaryDirectory() as directory:
            root, output = Path(directory) / 'runs', Path(directory) / 'plots'
            matrix = mechanisms.build_matrix('M2', trials=2, variants=['Alpha', 'OmegaPlus'])
            for spec in matrix:
                joined = spec['starts'][1]
                ramp = 1 if spec['mechanism_variant'] == 'OmegaPlus' else 10

                def rate(name, rank, time, joined=joined, ramp=ramp):
                    shared = min(1, max(0, (time - joined) / ramp)) * 50 if time > joined else 0
                    if name == 'B':
                        return 50 + shared if time > joined else 0
                    return 100 if rank == 0 else 100 - (50 + shared if time > joined else 0)
                write_results(root, spec, rate)
            with contextlib.redirect_stdout(io.StringIO()):
                plots.plot('M2', matrix, root=root, output=output)
            with (output / 'metrics.csv').open() as stream:
                rows = {(row['variant'], row['trial']): row for row in csv.DictReader(stream)}
            fast, slow = rows['OmegaPlus', '1'], rows['Alpha', '1']
            self.assertLess(float(fast['B to 90 Mb/s (s)']), float(slow['B to 90 Mb/s (s)']))
            self.assertAlmostEqual(float(fast['B at +30 s (Mb/s)']), 100, places=3)
            self.assertAlmostEqual(float(fast['A on link 2 at +30 s (Mb/s)']), 0, places=3)
            self.assertAlmostEqual(float(fast['Jain in last 20 s']), 1, places=3)
            with (output / 'summary.csv').open() as stream:
                summary = list(csv.DictReader(stream))
            self.assertEqual([row['variant'] for row in summary], ['Alpha', 'OmegaPlus'])
            self.assertEqual(summary[0]['trials'], '2')
            for name in ('b_goodput', 'a_link2'):
                self.assertTrue((output / f'{name}.pdf').is_file())

    def test_m1_and_m3_figures_and_metrics(self):
        with TemporaryDirectory() as directory:
            root, output = Path(directory) / 'runs', Path(directory) / 'plots'
            for experiment in ('M0', 'M1', 'M3'):
                matrix = mechanisms.build_matrix(experiment, trials=1, variants=['OmegaPlus', 'NoReclaim', 'Alpha'])
                for spec in matrix:
                    starts = dict(zip(spec['names'], spec['starts']))
                    stops = dict(zip(spec['names'], spec['stops']))

                    def rate(name, rank, time, starts=starts, stops=stops, experiment=experiment):
                        if time <= starts[name] or (stops[name] is not None and time > stops[name]):
                            return 0
                        share = mechanisms.fair_share(experiment, name, time) or 0
                        return share / len(spec['paths'][spec['names'].index(name)])
                    write_results(root / experiment, spec, rate)
                with contextlib.redirect_stdout(io.StringIO()):
                    plots.plot(experiment, matrix, root=root / experiment, output=output / experiment)
            for name in ('timeline_OmegaPlus', 'events', 'cwnd'):
                self.assertTrue((output / 'M1' / f'{name}.pdf').is_file())
            self.assertTrue((output / 'M3' / 'goodput.pdf').is_file())
            self.assertTrue((output / 'M0' / 'goodput.pdf').is_file())
            with (output / 'M0' / 'metrics.csv').open() as stream:
                row = next(csv.DictReader(stream))
            self.assertLess(float(row['Links 90% full (s)']), .5)
            with (output / 'M1' / 'metrics.csv').open() as stream:
                row = next(csv.DictReader(stream))
            self.assertAlmostEqual(float(row['Jain after leave']), 1, places=3)
            self.assertLess(float(row['Stayers to 80% of share (s)']), 1)
            with (output / 'M3' / 'metrics.csv').open() as stream:
                row = next(csv.DictReader(stream))
            self.assertAlmostEqual(float(row['S share in last 30 s']), .5, places=3)


if __name__ == '__main__':
    unittest.main()
