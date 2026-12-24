import sys
from pathlib import Path
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'simulations/pythonScripts/experimentPathAvailability'))

import modelPathLoad as model  # noqa: E402
import runExperimentPathAvailability as study  # noqa: E402

GATEWAYS = study.read_csv(study.SCRIPT_DIR / 'ground_stations.csv')


class GroundStationsTest(unittest.TestCase):
    def test_every_gateway_reaches_the_simulation(self):
        self.assertEqual(len({row['name'] for row in GATEWAYS}), len(GATEWAYS))
        with tempfile.TemporaryDirectory() as temporary:
            study.generate(Path(temporary), 10, GATEWAYS)
            lines = (Path(temporary) / 'study.ini').read_text(encoding='utf-8').splitlines()
        self.assertIn(f'*.numOfGS = {len(GATEWAYS)}', lines)
        self.assertEqual(sum(line.startswith('*.groundStation[') and '.cityName' in line for line in lines),
                         len(GATEWAYS))
        last = len(GATEWAYS) - 1
        self.assertIn(f'*.groundStation[{last}].mobility.latitude = {GATEWAYS[last]["latitude"]}', lines)
        self.assertIn(f'*.groundStation[{last}].mobility.longitude = {GATEWAYS[last]["longitude"]}', lines)

    def test_a_run_with_other_stations_is_not_reused(self):
        arguments = ['run', '--duration', '10', '--step', 'simulate']
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(study, 'SIM_DIR', Path(temporary)), \
                mock.patch.object(sys, 'argv', arguments), mock.patch.object(study, 'simulate') as simulate:
            root = Path(temporary) / 'experiments/experimentPathAvailability/results/10s'
            root.mkdir(parents=True)
            (root / 'samples.csv.gz').touch()
            # Runs from before the gateway list have no saved stations.
            self.assertRaises(SystemExit, study.main)
            study.write_csv(root / 'ground_stations.csv', study.shared_ground_stations())
            self.assertRaises(SystemExit, study.main)
            study.write_csv(root / 'ground_stations.csv', GATEWAYS)
            study.main()
            simulate.assert_not_called()

    def test_the_link_sharing_model_keeps_the_shared_stations(self):
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(model, 'SIM_DIR', Path(temporary)), \
                mock.patch.object(sys, 'argv', ['model', '--step', 'simulate']), \
                mock.patch.object(model, 'simulate') as simulate:
            model.main()
        self.assertEqual(simulate.call_args.args[2], study.shared_ground_stations())
        self.assertEqual(len(simulate.call_args.args[2]), 100)


if __name__ == '__main__':
    unittest.main()
