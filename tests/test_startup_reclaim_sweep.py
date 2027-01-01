import contextlib
import csv
import io
import math
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from test_experiment_mechanisms import write_results

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'simulations/pythonScripts/experimentMechanisms'))
import plotStartupReclaimSweep as plots  # noqa: E402
import runStartupReclaimSweep as runner  # noqa: E402
import startupReclaimSweep as sweep  # noqa: E402


def first_values(spec):
    """The value OMNeT++ uses for each key: the first one in the configuration."""
    values = {}
    for line in sweep.config_lines(spec):
        key, separator, value = line.partition(' = ')
        if separator:
            values.setdefault(key, value)
    return values


def write_queue(root, spec, lengths, drops=0):
    path = root / 'results' / f'{spec["config"]}.sca'
    lines = [f'scalar EvaluationDumbbell.left[{link}].ppp[0].queue {name} {value}'
             for link, length in enumerate(lengths)
             for name, value in (('queueLength:max', length), ('droppedPacketsQueueOverflow:count', drops))]
    path.write_text('\n'.join(['version 3', *lines, 'attr unit pk']) + '\n')


class SweepTests(unittest.TestCase):
    def test_each_run_changes_at_most_one_setting(self):
        total = 0
        for test, (_, _, settings) in sweep.TESTS.items():
            matrix = sweep.build_matrix(test)
            total += len(matrix)
            self.assertEqual(len({spec['config'] for spec in matrix}), len(matrix))
            tested = {setting: set() for setting in settings}
            for spec in matrix:
                self.assertRegex(spec['config'], r'^[A-Za-z0-9_]+$')
                changed = [setting for setting, value in spec['values'].items() if value != sweep.DEFAULTS[setting]]
                self.assertLessEqual(len(changed), 1)
                self.assertEqual(spec['config'].startswith('Default_'), not changed)
                for setting in settings:
                    if changed in ([], [setting]):
                        tested[setting].add(spec['values'][setting])
            self.assertEqual(tested, {setting: set(sweep.SETTINGS[setting][1]) for setting in settings})
            for trial in range(1, sweep.TRIALS + 1):
                inputs = {(str(spec['starts']), str(spec['events'])) for spec in matrix if spec['trial'] == trial}
                self.assertEqual(len(inputs), 1)
        self.assertEqual(total, 305)

    def test_settings_recording_and_buffer_take_effect(self):
        for test in sweep.TESTS:
            for spec in sweep.build_matrix(test, trials=1):
                lines, values = sweep.config_lines(spec), first_values(spec)
                header = lines.index(f'[Config {spec["config"]}]')
                self.assertEqual(lines[header + 1:][:len(spec['settings'])], spec['settings'])
                self.assertEqual(values['*.recorder.interval'], '10ms')
                for statistic, mode in (('queueLength', 'max'), ('droppedPacketsQueueOverflow', 'count')):
                    queue = f'*.left[*].ppp[0].queue.{statistic}'
                    self.assertEqual(values[f'{queue}.statistic-recording'], 'true')
                    self.assertEqual(values[f'{queue}.result-recording-modes'], mode)
                    self.assertEqual(values[f'{queue}:{mode}.scalar-recording'], 'true')
                for setting, value in spec['values'].items():
                    self.assertEqual(float(values[f'**.tcp.{sweep.SETTINGS[setting][0]}']), value)
                self.assertEqual(values['output-scalar-file'], f'"results/{spec["config"]}.sca"')
                self.assertEqual(values['output-vector-file'], f'"results/{spec["config"]}.staged.vec"')
                self.assertEqual(values['warmup-period'], f'{spec["since"]}s')
                self.assertEqual(values['**.tcp.tcpAlgorithmClass'], '"MpOrbOmegaPlus"')
                for link in range(len(spec['capacities'])):
                    self.assertEqual(values[f'*.left[{link}].ppp[0].queue.packetCapacity'], str(sweep.BUFFER))
                self.assertEqual({rtt for rtts in spec['rtts'] for rtt in rtts}, {50})

    def test_scenarios_match_their_description(self):
        for trial in range(1, sweep.TRIALS + 1):
            start, burst, joins = (sweep.scenario(test, trial) for test in ('Start', 'Burst', 'Joins'))
            self.assertEqual((len(start['starts']), len(burst['starts']), len(joins['starts'])), (1, 20, 23))
            self.assertEqual(burst['since'], min(burst['starts']))
            self.assertLessEqual(max(burst['starts']) - 1, .05)
            outage, = joins['events']
            self.assertEqual((outage['down'], joins['since']), (10, 10))
            self.assertTrue(.045 <= outage['up'] - 10 <= .12)
            self.assertTrue(all(1 <= time <= 2 for time in joins['starts'][:3]))
            self.assertTrue(all(0 <= time - outage['up'] <= .05 for time in joins['starts'][3:]))
            for test, count in (('Double3', 3), ('Double50', 50)):
                self.assertEqual(len(sweep.scenario(test, trial)['starts']), count)
                self.assertEqual(sweep.scenario(test, trial)['since'], 10)
            capacity, routes = (sweep.scenario(test, trial) for test in ('Capacity', 'Routes'))
            self.assertEqual([event['down'] for event in capacity['events']], list(range(5, 60, 5)))
            self.assertEqual([event['down'] for event in routes['events']], [15, 30, 45])
            self.assertEqual((len(capacity['paths']), len(routes['paths'])), (3, 10))

    def test_generated_files(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for test in ('Double3', 'Joins'):
                sweep.generate(root / test, sweep.build_matrix(test, trials=2))
                self.assertEqual(len(list((root / test / 'scenarios').iterdir())), 2)
            ini = (root / 'Double3/evaluation.ini').read_text()
            self.assertEqual(ini.count('[Config '), 14)
            for spec in sweep.build_matrix('Double3', trials=2):
                self.assertIn('\n'.join(sweep.config_lines(spec)), ini)
            script = ET.parse(root / 'Double3/scenarios/Run1.xml').getroot()
            self.assertEqual([(event.get('t'), {change.get('value') for change in event}) for event in script],
                             [('0s', {'50Mbps'}), ('10s', {'100Mbps'})])
            self.assertIn('<crash module="left[0].ppp[0]" />', (root / 'Joins/scenarios/Run1.xml').read_text())
        with contextlib.redirect_stdout(io.StringIO()) as output:
            runner.main(['--dry-run', '--tests', 'Start', '--trials', '1'])
        self.assertIn('7 sweep runs selected', output.getvalue())
        self.assertEqual(len(re.findall(r'^(?:Default|Startup\d+)_Run1$', output.getvalue(), re.M)), 7)

    def test_interrupted_run_does_not_count_as_finished(self):
        with TemporaryDirectory() as directory:
            root, spec = Path(directory), sweep.build_matrix('Start', trials=1)[0]
            sweep.generate(root, [spec])
            result = root / 'results' / f'{spec["config"]}.csv'

            def run(library, rerun=False, finish=False, cancelled=False):
                def logged(*_, **__):
                    if finish:
                        result.with_suffix('.staged.csv').write_text('results')
                    return finish
                stop = threading.Event()
                if cancelled:
                    stop.set()
                with (patch.object(runner, 'STOP', stop), patch.object(runner, 'LOG_ROOT', root / 'logs'),
                      patch.object(runner.runEvaluation, 'logged', logged)):
                    runner.simulate((root, spec, (), {'library': library}, 1, rerun))

            # Runs start again with --rerun or after a rebuild. Those a cancelled batch never started stay finished.
            for library, rerun in ((1, True), (2, False)):
                for cancelled in (True, False):
                    run(1, rerun=True, finish=True)
                    run(1)  # Already finished, so it is skipped.
                    with self.assertRaises(RuntimeError):
                        run(library, rerun, cancelled=cancelled)
                    self.assertEqual(result.is_file(), cancelled)

    def test_each_point_averages_one_run_per_trial(self):
        for test, (_, _, settings) in sweep.TESTS.items():
            rows = [dict(test=test, **spec['values'], trial=spec['trial']) for spec in sweep.build_matrix(test)]
            for setting in settings:
                for value in sweep.SETTINGS[setting][1]:
                    selected = plots.select(rows, test, setting, value)
                    self.assertEqual([row['trial'] for row in selected], list(range(1, sweep.TRIALS + 1)))

    def test_metrics_and_figures_from_recorded_bins(self):
        with TemporaryDirectory() as directory:
            root, output = Path(directory) / 'runs', Path(directory) / 'plots'
            for test in ('Start', 'Capacity', 'Routes', 'Joins'):
                matrix = sweep.build_matrix(test, trials=2)
                sweep.generate(root / test, matrix)
                for spec in matrix:
                    value = spec['values']['Startup' if test == 'Start' else 'Reclaim']

                    def rate(name, rank, time, spec=spec, value=value):
                        if not spec['events']:
                            # The link fills after 1 - value / 2 seconds and is idle again after 1.7 s.
                            return 100 if spec['since'] + 1 - value / 2 < time <= spec['since'] + 1.7 else 0
                        event = max((event for event in spec['events'] if event['down'] < time), default=None,
                                    key=lambda event: event['down'])
                        if event is None or time <= event['up']:
                            return 0
                        index = spec['names'].index(name)
                        ideal = plots.max_min_allocation(event['paths'], event.get('capacities', spec['capacities']))
                        # The first connection keeps half of its share when reclaim is 1.
                        return ideal[index] * (.5 if value == 1 and index == 0 else 1) / len(spec['paths'][index])

                    def rtt(name, rank, time, spec=spec, value=value):
                        event = max((event for event in spec['events'] if event['up'] < time), default=None,
                                    key=lambda event: event['up'])
                        if event is None:
                            return .05
                        if time <= event['up'] + .2:
                            return 1  # Includes the outage.
                        if time > event['up'] + 1:
                            return math.nan
                        # The queue on link k peaks at value / (k + 1) of the buffer and then halves.
                        link = event['paths'][spec['names'].index(name)][rank]
                        queue = sweep.BUFFER * value / (link + 1) / (1 if time <= event['up'] + .5 else 2)
                        capacity = event.get('capacities', spec['capacities'])[link]
                        return .05 + queue * 8 * plots.PACKET / (capacity * 1e6)
                    write_results(root / test, spec, rate, rtt)
                    # The longest queue of a whole run only counts without handovers.
                    lengths = [1 if spec['events'] else sweep.BUFFER * value] + [1] * (len(spec['capacities']) - 1)
                    write_queue(root / test, spec, lengths, drops=2)
            (root / 'Start/results/Startup10_Run2.csv').unlink()
            (root / 'Start/results/Startup20_Run2.sca').unlink()
            with contextlib.redirect_stdout(io.StringIO()) as printed:
                plots.plot(root, output)
            self.assertIn('Start: 2 of 14 results are missing', printed.getvalue())
            with (output / 'metrics.csv').open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 12 + 20 + 20 + 26)
            self.assertFalse([row for row in rows if 'nan' in row.values()])
            for row in rows:
                links = 3 if row['test'] in ('Capacity', 'Routes') else 1
                value = float(row['Startup' if row['test'] == 'Start' else 'Reclaim'])
                share = sum(1 / (link + 1) for link in range(links)) / links
                self.assertAlmostEqual(float(row[plots.QUEUE]), 100 * value * share, places=3)
                self.assertEqual(float(row[plots.DROPS]), 2 * links)
                if row['test'] == 'Start':
                    self.assertEqual(row[plots.JAIN], '')
                    self.assertAlmostEqual(float(row[plots.UNUSED]), 1000 * (1 - value / 2) + 300, delta=101)
                    continue
                self.assertEqual(row[plots.UNUSED], '')
                if value == 1:
                    self.assertAlmostEqual(float(row[plots.LOWEST]), 50, places=3)
                    self.assertLess(float(row[plots.JAIN]), .99)
                else:
                    self.assertAlmostEqual(float(row[plots.LOWEST]), 100, places=3)
                    self.assertAlmostEqual(float(row[plots.JAIN]), 1, places=5)
                    self.assertGreater(float(row[plots.GOODPUT]), 99)
            with (output / 'summary.csv').open() as stream:
                summary = list(csv.DictReader(stream))
            self.assertEqual([row['Startup'] for row in summary if row['test'] == 'Start'],
                             ['0.1', '0.2', '0.3', '0.4', '0.5', '0.7', '1'])
            self.assertEqual([row['trials'] for row in summary][:3], ['1', '1', '2'])
            for name in plots.FIGURES:
                self.assertTrue((output / f'{name}.pdf').is_file())


if __name__ == '__main__':
    unittest.main()
