import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'simulations/pythonScripts/experimentPathAvailability'))

from modelPathLoad import balanced_rates, jain, water_fill  # noqa: E402


class WaterFillTest(unittest.TestCase):
    def test_shared_link_splits_evenly(self):
        rates = water_fill([{('a', 'b')}, {('a', 'b'), ('b', 'c')}, {('b', 'c')}])
        self.assertEqual(rates.round(6).tolist(), [.5, .5, .5])

    def test_unshared_capacity_goes_to_the_other_flow(self):
        rates = water_fill([{('a', 'b')}, {('a', 'b')}, {('a', 'b'), ('b', 'c')}, {('b', 'c')}])
        self.assertEqual(rates.round(6).tolist(), [round(1 / 3, 6)] * 3 + [round(2 / 3, 6)])

    def test_access_cap_limits_a_pair_across_subflows(self):
        rates = water_fill([{('a', 'b')}, {('c', 'd')}], [([0, 1], 1)])
        self.assertEqual(rates.round(6).tolist(), [.5, .5])


class BalancedRatesTest(unittest.TestCase):
    def test_pair_moves_off_a_shared_link(self):
        # Pair 0 has only the shared link; pair 1 can also use a private path.
        rates = balanced_rates([[{('a', 'b')}], [{('a', 'b')}, {('x', 'y')}]], cap=1)
        self.assertEqual(rates.round(6).tolist(), [1, 1])

    def test_bottleneck_is_shared_fairly(self):
        rates = balanced_rates([[{('a', 'b')}], [{('a', 'b')}], [{('a', 'b')}, {('x', 'y')}]], cap=1)
        self.assertEqual(rates.round(6).tolist(), [.5, .5, 1])

    def test_jain_index(self):
        self.assertAlmostEqual(jain(water_fill([{('a', 'b')}, {('c', 'd')}])), 1)


if __name__ == '__main__':
    unittest.main()
