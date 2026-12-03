#!/usr/bin/env python3
"""Unit tests for monte_carlo_bootstrap.py."""

import unittest

from backtest_audit.monte_carlo_bootstrap import (
    max_drawdown_r,
    outlier_trim_stress,
    stationary_block_bootstrap,
    trade_order_monte_carlo,
)


class TestMonteCarloBootstrap(unittest.TestCase):
    def test_max_drawdown_r(self):
        # Peak +3.0 -> drops -1.0 -1.5 = -2.5 DD -> recovers +4.0
        seq = [1.0, 2.0, -1.0, -1.5, 4.0]
        self.assertAlmostEqual(max_drawdown_r(seq), 2.5, places=6)

    def test_monte_carlo_and_bootstrap_on_positive_series(self):
        seq = [1.5, -1.0, 2.0, -0.5, 1.2, -1.0, 1.8, -0.8, 1.0, -0.4] * 10
        mc = trade_order_monte_carlo(seq, n_sim=500, seed=42)
        self.assertEqual(mc["n_trades"], 100)
        self.assertGreaterEqual(mc["mc_mdd_p95_r"], mc["mc_mdd_p50_r"])
        self.assertGreaterEqual(mc["mc_mdd_p99_r"], mc["mc_mdd_p95_r"])

        bb = stationary_block_bootstrap(seq, n_boot=500, mean_block=5.0, seed=42)
        self.assertLess(bb["boot_p_value"], 0.05)
        self.assertGreater(bb["boot_exp_r_ci95"][0], 0.0)

        ot = outlier_trim_stress(seq, trim_pct=0.05)
        self.assertEqual(ot["removed_top_trades"], 5)
        self.assertLess(ot["trimmed_exp_r"], bb["observed_exp_r"])


if __name__ == "__main__":
    unittest.main()
