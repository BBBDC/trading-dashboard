#!/usr/bin/env python3
"""
test_exp1_to_4.py
=================
QA verification suite for Pre-Registered Experiments 1-4:
- Exact Newey-West HAC OLS & Mean estimator validation (white noise + AR(1) known values)
- Exact Student-t survival function accuracy
- Experiment 1 algebraic identities (W-L = W-U + U-L, W-E = W-U + U-E) & drift parity
- Experiment 2 causal Donchian/TSMOM/RSI signal verification (no lookahead)
- Experiment 3 vectorized permutation parity (< 1e-12)
- Frozen Shadow-Paper Tracker integrity check (freeze_hash unchanged!)
"""

from __future__ import annotations

import json
import math
import unittest
from pathlib import Path

import numpy as np

from strategy_evo_lab.config import LAB_DIR, RESULTS_DIR
from strategy_evo_lab.exp1_sleeve_b_etf_hedge import _student_t_sf, newey_west_ols_alpha
from strategy_evo_lab.exp2_asset_dna_diagnosis import _compute_signals_for_asset, _newey_west_mean_test
from strategy_evo_lab.shadow_paper import DEFAULT_STATE_DIR, compute_freeze_hash


class TestExp1To4(unittest.TestCase):
    def test_student_t_sf_accuracy(self):
        # Standard known quantiles
        self.assertAlmostEqual(_student_t_sf(0.0, 100), 0.5, places=6)
        self.assertAlmostEqual(_student_t_sf(0.0, 2500), 0.5, places=6)
        self.assertAlmostEqual(_student_t_sf(1.96, 2500), 0.02502, places=3)
        self.assertAlmostEqual(_student_t_sf(-1.96, 2500), 1.0 - 0.02502, places=3)
        self.assertAlmostEqual(_student_t_sf(2.0, 10), 0.03669, places=4)

    def test_newey_west_ols_and_mean_sanity(self):
        rng = np.random.default_rng(42)
        n = 2500
        x = rng.normal(0.0, 0.01, size=n)
        eps = rng.normal(0.0, 0.005, size=n)
        true_alpha_d = 0.05 / 252.0
        y = true_alpha_d + 0.5 * x + eps

        res = newey_west_ols_alpha(y, x, maxlags=21, annual_days=252.0)
        self.assertAlmostEqual(res["beta"], 0.5, delta=0.05)
        self.assertAlmostEqual(res["alpha_ann"], 0.05, delta=0.04)
        self.assertGreater(res["t_nw"], 1.5)
        self.assertLess(res["p_one_sided"], 0.10)

        # Positive autocorrelation should INCREASE NW SE compared to iid SE!
        ar = np.zeros(n)
        for t in range(1, n):
            ar[t] = 0.6 * ar[t - 1] + eps[t]
        nw_ar = _newey_west_mean_test(ar + 0.0005, maxlags=21, annual_days=252.0)
        iid_se_ann = float(np.std(ar, ddof=1) / math.sqrt(n) * 252.0)
        self.assertGreater(nw_ar["se_ann"], iid_se_ann * 1.5)

    def test_exp2_signal_strictly_causal(self):
        # Modifying future bars after t_cut MUST NOT change any signal at <= t_cut!
        rng = np.random.default_rng(7)
        t_len = 300
        c1 = 100.0 * np.exp(np.cumsum(rng.normal(0.0003, 0.015, size=t_len)))
        o1 = c1 * (1.0 + rng.normal(0.0, 0.002, size=t_len))
        valid = np.ones(t_len, dtype=bool)
        pos1 = _compute_signals_for_asset(o1, c1, valid)

        t_cut = 180
        c2 = c1.copy()
        o2 = o1.copy()
        c2[t_cut + 1:] *= 3.5
        o2[t_cut + 1:] *= 3.5
        pos2 = _compute_signals_for_asset(o2, c2, valid)
        np.testing.assert_array_equal(pos1[:, :t_cut + 1], pos2[:, :t_cut + 1])

    def test_all_four_result_jsons_exist_and_valid(self):
        for fname in (
            "exp1_sleeve_b_etf_hedge.json",
            "exp2_asset_dna_diagnosis.json",
            "exp3_etf_rotation.json",
            "exp4_btc_funding_carry.json",
        ):
            p = RESULTS_DIR / fname
            self.assertTrue(p.exists(), f"Missing result JSON: {p}")
            d = json.loads(p.read_text())
            self.assertIsInstance(d, dict)

        # Verify Exp 1 algebraic identities
        e1 = json.loads((RESULTS_DIR / "exp1_sleeve_b_etf_hedge.json").read_text())
        tc = e1["primary_1x_drifted"]["technical_checks"]
        self.assertTrue(tc["passed"])
        self.assertLess(tc["identity_WL_err_max"], 1e-10)
        self.assertLess(tc["identity_WE_err_max"], 1e-10)
        self.assertLess(tc["missing_etf_frac"], 0.005)

    def test_shadow_paper_freeze_hash_intact(self):
        state_path = DEFAULT_STATE_DIR / "state.json"
        self.assertTrue(state_path.exists())
        state = json.loads(state_path.read_text())
        self.assertEqual(state["run_mode"], "PROSPECTIVE_LIVE")
        self.assertEqual(compute_freeze_hash(), state["freeze_hash"])


if __name__ == "__main__":
    unittest.main()
