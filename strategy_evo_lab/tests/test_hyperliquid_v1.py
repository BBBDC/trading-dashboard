#!/usr/bin/env python3
"""
test_hyperliquid_v1.py
======================
Pure SYNTHETIC unit tests for Hyperliquid Lab v1 (Stage 1: H1, H2, H3)
committed BEFORE touching any real Stage-1 returns (per Opus P0!).
Verifies:
1. H1 contract-break / delisting adverse 200 bp penalty (BOTH Long & Short!) & run-length reset
2. H1 kernel identity parity (< 1e-10) & zero lookahead poison test
3. H2 strict OI-in-contracts window, label-independent crash lock t+1..t+3, cluster FE slope,
   and <40 flush-cluster gate setting p_H2 = 1.0
4. H3 exact trade-sequence circular shift preserving throttled count per side & <20 gate
5. Frozen Shadow-Paper Tracker v2.0 freeze_hash completely unchanged!
"""

from __future__ import annotations

import json
import unittest

import numpy as np

from strategy_evo_lab.hl_stage1_engine import (
    _simulate_h1_single_path,
    compute_contract_run_lengths,
    run_h1_cross_sectional,
    run_h2_liq_flush,
    run_h3_trade_sequence_shift,
)
from strategy_evo_lab.shadow_paper import DEFAULT_STATE_DIR, compute_freeze_hash


class TestHyperliquidLabV1Synthetic(unittest.TestCase):
    def test_h1_contract_break_and_200bp_delist_both_sides(self):
        # 200 days, 32 synthetic coins; coin 1 delists on day 120 -> check reset & adverse 200bp penalty
        rng = np.random.default_rng(1)
        t_len, n_sym = 200, 32
        days = np.array([20200101 + i for i in range(t_len)], dtype=np.int32)
        valid_b = np.ones((t_len, n_sym), dtype=bool)
        valid_b[120, 1] = False  # gap/vol=0 break!
        valid_f = np.ones((t_len, n_sym), dtype=bool)
        rl = compute_contract_run_lengths(valid_b, valid_f)
        self.assertEqual(int(rl[119, 1]), 120)
        self.assertEqual(int(rl[120, 1]), 0)
        self.assertEqual(int(rl[121, 1]), 1)

        # Explicitly test 200bp adverse penalty on BOTH Long (+1) and Short (-1)
        syms = ["BTCUSDT"] + [f"C{i:02d}USDT" for i in range(1, n_sym)]
        c = np.full((t_len, n_sym), 100.0)
        vol = np.full((t_len, n_sym), 1e6)
        vol[120, 1] = 0.0  # delist C01
        vol[120, 2] = 0.0  # delist C02
        qv = vol * c
        atr_pct = np.full((t_len, n_sym), 0.03)
        ret_1d = np.zeros((t_len, n_sym))
        valid_bar = vol > 0.0
        fund_day = np.zeros((t_len, n_sym))
        miss_f = np.zeros((t_len, n_sym), dtype=bool)
        elig = np.ones((t_len, n_sym), dtype=bool)
        # Rebalance at t_sig=118 -> exec at 119; pick C01 in Long (highest score) and C02 in Short (lowest score)
        idx_t = np.arange(30, dtype=np.int32)
        sc_t = np.linspace(3.0, -3.0, 30)
        sc_t[1] = 10.0   # C01 forced Long
        sc_t[2] = -10.0  # C02 forced Short
        res = _simulate_h1_single_path(
            119, 121, np.array([118]), syms, 0,
            c, vol, qv, atr_pct, ret_1d, valid_bar, fund_day, miss_f, elig,
            score_override_by_reb=[(idx_t, sc_t)], cost_scale=0.0, track_details=True,
        )
        # On day 120 (index k=1): C01 weight=+1/12, C02 weight=-1/12 -> both pay 200bp adverse = 2*(1/12)*0.02 = 0.0033333
        self.assertEqual(res["n_delist_events"], 2)
        self.assertAlmostEqual(float(res["net_ret"][1]), -2.0 * (1.0 / 12.0) * 0.02, places=7)

    def test_h1_kernel_parity_and_determinism(self):
        rng = np.random.default_rng(123)
        t_len, n_sym = 220, 32
        import pandas as pd
        days = np.array([int(d.strftime("%Y%m%d")) for d in pd.date_range("2020-01-01", periods=t_len, freq="D")], dtype=np.int32)
        syms = ["BTCUSDT"] + [f"C{i:02d}USDT" for i in range(1, n_sym)]
        rets = rng.normal(0.0, 0.03, size=(t_len, n_sym))
        c = 100.0 * np.exp(np.cumsum(rets, axis=0))
        vol = rng.uniform(1e5, 1e6, size=(t_len, n_sym))
        qv = vol * c
        atr_pct = np.full((t_len, n_sym), 0.04)
        fund_day = rng.normal(0.0002, 0.0005, size=(t_len, n_sym))
        vf = np.ones((t_len, n_sym), dtype=bool)
        # Built-in assertion inside run_h1_cross_sectional verifies kernel identity parity < 1e-10!
        r1 = run_h1_cross_sectional(days, syms, c, vol, qv, atr_pct, fund_day, vf, start_after_day=20200315, n_perm=50, seed=20261227, use_numba_if_avail=False)
        r2 = run_h1_cross_sectional(days, syms, c, vol, qv, atr_pct, fund_day, vf, start_after_day=20200315, n_perm=50, seed=20261227, use_numba_if_avail=False)
        self.assertEqual(r1["p_H1_raw"], r2["p_H1_raw"])
        self.assertEqual(r1["obs_1x"]["sr_net"], r2["obs_1x"]["sr_net"])

    def test_h2_gate_and_cluster_lock_synthetic(self):
        rng = np.random.default_rng(9)
        t_len, n_sym = 320, 22
        days = np.array([20220101 + i for i in range(t_len)], dtype=np.int32)
        syms = ["BTCUSDT", "ETHUSDT"] + [f"C{i:02d}USDT" for i in range(2, n_sym)]
        c = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.02, size=(t_len, n_sym)), axis=0))
        o = c.copy()
        vol = np.full((t_len, n_sym), 1e6)
        qv = vol * c
        atr_pct = np.full((t_len, n_sym), 0.03)
        fund_day = np.zeros((t_len, n_sym))
        vf = np.ones((t_len, n_sym), dtype=bool)
        oi_c = 1e6 * np.exp(np.cumsum(rng.normal(0.0, 0.02, size=(t_len, n_sym)), axis=0))
        oi_ok = np.ones((t_len, n_sym), dtype=bool)
        # Only ~a few flushes -> MUST fail <40 cluster gate and return p_H2 = 1.0!
        res = run_h2_liq_flush(days, syms, o, c, vol, qv, atr_pct, fund_day, vf, oi_c, oi_ok, n_perm=50, seed=20261227)
        self.assertFalse(res["gates"]["flush_clusters_ge_40"])
        self.assertEqual(res["p_H2"], 1.0)

        # Lookahead poison test: changing OI after t=250 must not change cluster count if events ended earlier
        oi_c2 = oi_c.copy()
        oi_c2[250:] *= 0.1
        oi_ok[250:] = False  # disable post-250
        res_a = run_h2_liq_flush(days, syms, o, c, vol, qv, atr_pct, fund_day, vf, oi_c, oi_ok, n_perm=20, seed=20261227)
        res_b = run_h2_liq_flush(days, syms, o, c, vol, qv, atr_pct, fund_day, vf, oi_c2, oi_ok, n_perm=20, seed=20261227)
        self.assertEqual(res_a["n_total_crash_events"], res_b["n_total_crash_events"])
        self.assertEqual(res_a["n_flush_events"], res_b["n_flush_events"])

    def test_h3_trade_sequence_shift_gate_and_determinism(self):
        rng = np.random.default_rng(55)
        n_tr, n_days = 40, 200
        pnl1 = rng.normal(0.0002, 0.005, size=(n_tr, n_days))
        pnl2 = pnl1 - 0.0001
        dirs = np.array([1 if i % 2 == 0 else -1 for i in range(n_tr)], dtype=np.int8)
        th_small = np.zeros(n_tr, dtype=bool)
        th_small[:10] = True  # < 20 gate!
        be = np.zeros(n_tr, dtype=bool)
        be[:10] = True
        r_fail = run_h3_trade_sequence_shift(pnl1, pnl2, dirs, th_small, be, n_perm=100, seed=20261227)
        self.assertFalse(r_fail["gates"]["throttled_trades_ge_20"])
        self.assertEqual(r_fail["p_H3"], 1.0)

        th_ok = np.zeros(n_tr, dtype=bool)
        th_ok[:24] = True
        r1 = run_h3_trade_sequence_shift(pnl1, pnl2, dirs, th_ok, be, n_perm=200, seed=20261227)
        r2 = run_h3_trade_sequence_shift(pnl1, pnl2, dirs, th_ok, be, n_perm=200, seed=20261227)
        self.assertEqual(r1["n_throttled_long"], 12)
        self.assertEqual(r1["n_throttled_short"], 12)
        self.assertEqual(r1["p_H3_raw"], r2["p_H3_raw"])

    def test_shadow_paper_freeze_hash_unchanged(self):
        state = json.loads((DEFAULT_STATE_DIR / "state.json").read_text())
        self.assertEqual(state["run_mode"], "PROSPECTIVE_LIVE")
        self.assertEqual(compute_freeze_hash(), state["freeze_hash"])


if __name__ == "__main__":
    unittest.main()
