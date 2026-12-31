#!/usr/bin/env python3
"""
Unit tests for backtest_audit/degencoder_single_engine.py
1. Rule-0 causality truncation test on real SPY_1d.json and binance_BTCUSDT_1d.json.
2. Pure-Python vs Numba parity test (if numba available).
3. Zero-volume guard test for VSA indicators.
4. Intrabar SL-before-TP and gap-down-past-SL fill tests.
5. Forward event-study actionable Open(t+1) entry & MFE/MAE check.
6. Mark-to-market open position closure at window end.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from backtest_audit.degencoder_single_engine import (
    HAS_NUMBA,
    INDICATOR_COUNT,
    INDICATOR_NAMES,
    compute_base_and_signals,
    compute_forward_arrays,
    run_causality_and_parity_self_test,
    simulate_indicator_window,
    summarize_forward,
    summarize_trades,
)


def _bars_to_arrays(bars):
    return (
        np.array([int(b["t"]) for b in bars], dtype=np.int64),
        np.array([float(b["o"]) for b in bars], dtype=np.float64),
        np.array([float(b["h"]) for b in bars], dtype=np.float64),
        np.array([float(b["l"]) for b in bars], dtype=np.float64),
        np.array([float(b["c"]) for b in bars], dtype=np.float64),
        np.array([float(b.get("v") or 0.0) for b in bars], dtype=np.float64),
    )


class TestDegencoderSingleEngine(unittest.TestCase):
    def test_rule0_causality_and_parity_on_real_data(self) -> None:
        for rel_path in (
            "knowledge_base/audit_cache/SPY_1d.json",
            "knowledge_base/backtest_cache/binance_BTCUSDT_1d.json",
        ):
            with self.subTest(rel_path=rel_path):
                p = BASE_DIR / rel_path
                bars = json.loads(p.read_text(encoding="utf-8"))
                res = run_causality_and_parity_self_test(bars)
                self.assertTrue(res["causality_ok"])
                self.assertTrue(res["parity_ok"])
                self.assertLess(res["max_atr_diff"], 1e-10)
                self.assertLess(res["max_r_diff"], 1e-10)

                sample = bars[:400]
                _, o, h, l, c, v = _bars_to_arrays(sample)
                sigs, _ = compute_base_and_signals(o, h, l, c, v, use_numba=HAS_NUMBA)
                self.assertEqual(sigs.shape, (INDICATOR_COUNT, len(sample)))
                self.assertTrue(np.all(sigs[:, :233] == 0))

    def test_zero_volume_guard_for_vsa(self) -> None:
        p = BASE_DIR / "knowledge_base/audit_cache/SPY_1d.json"
        bars = json.loads(p.read_text(encoding="utf-8"))[:500]
        _, o, h, l, c, v = _bars_to_arrays(bars)
        v[:] = 0.0
        sigs, _ = compute_base_and_signals(o, h, l, c, v, use_numba=False)
        idx_climax = INDICATOR_NAMES.index("DGC_VSA_Climax")
        idx_nosup = INDICATOR_NAMES.index("DGC_VSA_NoSupply")
        self.assertTrue(np.all(sigs[idx_climax] == 0))
        self.assertTrue(np.all(sigs[idx_nosup] == 0))

    def test_sl_before_tp_and_gap_fill_long_and_short(self) -> None:
        n = 260
        t_arr = np.arange(n, dtype=np.int64) * 86400
        o = np.full(n, 100.0, dtype=np.float64)
        h = np.full(n, 101.0, dtype=np.float64)
        l = np.full(n, 99.0, dtype=np.float64)
        c = np.full(n, 100.0, dtype=np.float64)
        atr = np.full(n, 1.0, dtype=np.float64)  # init_risk = 2.0

        # Entry bar hits both SL (98) and TP2 (106) -> MUST fill at SL (-1.0R)
        sig = np.zeros(n, dtype=np.int8)
        sig[235] = 1
        o[236], h[236], l[236], c[236] = 100.0, 110.0, 95.0, 108.0
        _, r1, r2 = simulate_indicator_window(t_arr, o, h, l, c, atr, sig, 234, 240, 1, 0.0, use_numba=False)
        self.assertEqual(r1.shape[0], 1)
        self.assertAlmostEqual(float(r1[0]), -1.0, places=12)
        self.assertAlmostEqual(float(r2[0]), -1.0, places=12)

        # Gap down past SL on bar AFTER entry -> MUST fill at Open(237) = 94.0 -> (-3.0R)
        o[236], h[236], l[236], c[236] = 100.0, 100.5, 99.5, 100.0
        o[237], h[237], l[237], c[237] = 94.0, 110.0, 93.0, 108.0
        _, r1_gap, _ = simulate_indicator_window(t_arr, o, h, l, c, atr, sig, 234, 240, 1, 0.0, use_numba=False)
        self.assertEqual(r1_gap.shape[0], 1)
        self.assertAlmostEqual(float(r1_gap[0]), -3.0, places=12)

        # Short gap up past SL (102) on bar AFTER entry -> Open(237) = 106 -> (-3.0R)
        sig_s = np.zeros(n, dtype=np.int8)
        sig_s[235] = -1
        o[236], h[236], l[236], c[236] = 100.0, 100.5, 99.5, 100.0
        o[237], h[237], l[237], c[237] = 106.0, 107.0, 90.0, 92.0
        _, r1_sg, _ = simulate_indicator_window(t_arr, o, h, l, c, atr, sig_s, 234, 240, -1, 0.0, use_numba=False)
        self.assertEqual(r1_sg.shape[0], 1)
        self.assertAlmostEqual(float(r1_sg[0]), -3.0, places=12)

    def test_open_trade_mtm_and_cost_doubling(self) -> None:
        n = 260
        t_arr = np.arange(n, dtype=np.int64) * 86400
        o = np.full(n, 100.0, dtype=np.float64)
        h = np.full(n, 100.5, dtype=np.float64)
        l = np.full(n, 99.5, dtype=np.float64)
        c = np.full(n, 100.0, dtype=np.float64)
        atr = np.full(n, 1.0, dtype=np.float64)  # init_risk = 2.0

        sig = np.zeros(n, dtype=np.int8)
        sig[250] = 1
        c[259] = 101.0  # +0.5R gross, cost_rt=0.002 -> cost_r = 100*0.002/2 = 0.1R
        days, r1, r2 = simulate_indicator_window(t_arr, o, h, l, c, atr, sig, 234, 259, 0, 0.002, use_numba=False)
        self.assertEqual(days.shape[0], 1)
        self.assertAlmostEqual(float(r1[0]), 0.4, places=12)
        self.assertAlmostEqual(float(r2[0]), 0.3, places=12)
        sm = summarize_trades(days, r1, r2)
        self.assertEqual(sm["trades"], 1)
        self.assertEqual(sm["wr"], 100.0)

    def test_forward_event_study_uses_open_t_plus_1(self) -> None:
        n = 260
        o = np.full(n, 100.0, dtype=np.float64)
        h = np.full(n, 100.0, dtype=np.float64)
        l = np.full(n, 100.0, dtype=np.float64)
        c = np.full(n, 100.0, dtype=np.float64)
        sig = np.zeros(n, dtype=np.int8)
        sig[240] = 1
        o[241] = 100.0
        c[241] = 102.0  # +2% at k=1
        c[243] = 103.0  # +3% at k=3
        h[244] = 110.0  # MFE_5 = +10%
        l[242] = 95.0   # MAE_5 = +5%
        c[245] = 105.0  # +5% at k=5
        c[250] = 110.0  # +10% at k=10

        arrs = compute_forward_arrays(o, h, l, c, sig, 233, 259, 0, use_numba=False)
        fs = summarize_forward(*arrs)
        self.assertEqual(fs["n_sig"], 1)
        self.assertEqual(fs["hit_1"], 100.0)
        self.assertAlmostEqual(fs["avg_ret_1"], 2.0, places=9)
        self.assertAlmostEqual(fs["avg_ret_3"], 3.0, places=9)
        self.assertAlmostEqual(fs["avg_ret_5"], 5.0, places=9)
        self.assertAlmostEqual(fs["avg_ret_10"], 10.0, places=9)
        self.assertAlmostEqual(fs["avg_mfe_5"], 10.0, places=9)
        self.assertAlmostEqual(fs["avg_mae_5"], 5.0, places=9)
        self.assertAlmostEqual(fs["asym_5"], 2.0, places=9)

    def test_min_risk_floor_blocks_stale_atr(self) -> None:
        n = 260
        t_arr = np.arange(n, dtype=np.int64) * 86400
        o = np.full(n, 43.67, dtype=np.float64)
        h = np.full(n, 43.67, dtype=np.float64)
        l = np.full(n, 43.67, dtype=np.float64)
        c = np.full(n, 43.67, dtype=np.float64)
        atr = np.full(n, 1e-9, dtype=np.float64)  # stale/frozen ATR
        sig = np.zeros(n, dtype=np.int8)
        sig[240] = -1
        days, r1, r2 = simulate_indicator_window(t_arr, o, h, l, c, atr, sig, 234, 259, 0, 0.0010, use_numba=False)
        self.assertEqual(days.shape[0], 0)
        self.assertEqual(r1.shape[0], 0)
        self.assertEqual(r2.shape[0], 0)

    def test_packager_drops_flat_runs_and_wick_spikes(self) -> None:
        from backtest_audit.degencoder_data_packager import _clean_arrays
        n = 300
        t = np.arange(n, dtype=np.int64) * 86400
        o = np.linspace(100.0, 120.0, n)
        h = o * 1.01
        l = o * 0.99
        c = o * 1.005
        v = np.full(n, 1000.0, dtype=np.float64)

        # Inject 10-bar zero-volume completely flat run (like DOW spin-off gap)
        o[50:60] = 43.67
        h[50:60] = 43.67
        l[50:60] = 43.67
        c[50:60] = 43.67
        v[50:60] = 0.0

        # Inject 2-bar flat run (should NOT be dropped since run < 3)
        o[100:102] = 55.0
        h[100:102] = 55.0
        l[100:102] = 55.0
        c[100:102] = 55.0
        v[100:102] = 0.0

        # Inject 900,000x Yahoo wick spike (like EWT-BTC)
        h[150] = o[150] * 900000.0

        # Inject downward wick spike
        l[180] = o[180] / 100.0

        res = _clean_arrays(t, o, h, l, c, v, track_stats=False)
        self.assertIsNotNone(res)
        tc, oc, hc, lc, cc, vc = res
        # Expected removed: 10 flat + 2 spikes = 12 bars
        self.assertEqual(tc.shape[0], n - 12)
        self.assertTrue(np.all((hc / np.maximum(oc, cc)) <= 5.0))
        self.assertTrue(np.all((np.minimum(oc, cc) / lc) <= 5.0))
        # Verify 2-bar flat run survived
        self.assertIn(t[100], tc)
        self.assertIn(t[101], tc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
