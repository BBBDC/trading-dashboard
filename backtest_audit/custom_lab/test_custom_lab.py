#!/usr/bin/env python3
"""Unit-Tests fuer strikte Kausalitaet, Ausfuehrung & Kostenlogik im Custom Lab."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backtest_audit.custom_lab.data_loader import extract_ny_session_arrays, extract_utc_slot_arrays
from backtest_audit.custom_lab.engine import compute_full_metrics, simulate_symbol_signals
from backtest_audit.custom_lab.indicators import (
    compute_cex_features,
    compute_ffx_features,
    compute_orax_features,
    compute_reg_features,
    compute_tpq_features,
)


def make_synthetic_bars(n: int = 800, seed: int = 123, start_ts: int = 1700000000, step: int = 900) -> dict:
    rng = np.random.default_rng(seed)
    t = start_ts + np.arange(n, dtype=np.int64) * step
    rets = rng.normal(0.0, 0.005, size=n)
    c = 100.0 * np.exp(np.cumsum(rets))
    o = np.empty(n, dtype=np.float64)
    o[0] = 100.0
    o[1:] = c[:-1] * (1.0 + rng.normal(0.0, 0.001, size=n - 1))
    spread = np.abs(rng.normal(0.004, 0.002, size=n)) * c
    h = np.maximum(o, c) + spread
    l = np.maximum(0.01, np.minimum(o, c) - spread)
    v = rng.uniform(1000.0, 20000.0, size=n)
    qv = v * c
    trades = rng.integers(50, 800, size=n).astype(np.float64)
    return {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v, "qv": qv, "trades": trades}


def poison_future(bars: dict, t_cut: int) -> dict:
    rng = np.random.default_rng(999)
    out = {k: v.copy() for k, v in bars.items()}
    m = len(bars["t"]) - (t_cut + 1)
    out["o"][t_cut + 1:] = rng.uniform(0.1, 9999.0, size=m)
    out["h"][t_cut + 1:] = out["o"][t_cut + 1:] * 1.5
    out["l"][t_cut + 1:] = out["o"][t_cut + 1:] * 0.5
    out["c"][t_cut + 1:] = out["o"][t_cut + 1:] * 1.1
    out["v"][t_cut + 1:] = rng.uniform(1.0, 1e9, size=m)
    out["qv"][t_cut + 1:] = out["v"][t_cut + 1:] * out["c"][t_cut + 1:]
    out["trades"][t_cut + 1:] = rng.uniform(1.0, 1e6, size=m)
    return out


class TestCustomLabCausalityAndEngine(unittest.TestCase):
    def test_all_indicators_poisoned_future_bit_identical(self) -> None:
        bars = make_synthetic_bars(n=700, step=900)
        t_cut = 520
        p_bars = poison_future(bars, t_cut)

        day_u, slots_u = extract_utc_slot_arrays(bars["t"], slot_minutes=15)
        bid_u = np.zeros(len(bars["t"]), dtype=np.int32)
        prev_d, cnt = -1, 0
        for i, d in enumerate(day_u.tolist()):
            if d != prev_d:
                prev_d, cnt = d, 0
            else:
                cnt += 1
            bid_u[i] = cnt

        bench = make_synthetic_bars(n=700, seed=456, step=900)
        b_day, _ = extract_utc_slot_arrays(bench["t"], slot_minutes=15)
        p_bench = poison_future(bench, t_cut)

        # 1. ORAX
        f1 = compute_orax_features(bars, day_u, bid_u, slots_u, or_bars=2, bench_bars=bench, bench_day_int=b_day)
        f2 = compute_orax_features(p_bars, day_u, bid_u, slots_u, or_bars=2, bench_bars=p_bench, bench_day_int=b_day)
        for k in f1:
            np.testing.assert_array_equal(f1[k][:t_cut + 1], f2[k][:t_cut + 1], err_msg=f"ORAX lookahead in {k}")

        # 2. FFX
        g1 = compute_ffx_features(bars, day_u, slots_u, shock_k=3)
        g2 = compute_ffx_features(p_bars, day_u, slots_u, shock_k=3)
        for k in g1:
            np.testing.assert_array_equal(g1[k][:t_cut + 1], g2[k][:t_cut + 1], err_msg=f"FFX lookahead in {k}")

        # 3. CEX
        c1 = compute_cex_features(bars, day_u, bars_per_day=24)
        c2 = compute_cex_features(p_bars, day_u, bars_per_day=24)
        for k in c1:
            np.testing.assert_array_equal(c1[k][:t_cut + 1], c2[k][:t_cut + 1], err_msg=f"CEX lookahead in {k}")

        # 4. TPQ
        q1 = compute_tpq_features(bars)
        q2 = compute_tpq_features(p_bars)
        for k in q1:
            np.testing.assert_array_equal(q1[k][:t_cut + 1], q2[k][:t_cut + 1], err_msg=f"TPQ lookahead in {k}")

        # 5. REG
        r1 = compute_reg_features(bars)
        r2 = compute_reg_features(p_bars)
        for k in r1:
            np.testing.assert_array_equal(r1[k][:t_cut + 1], r2[k][:t_cut + 1], err_msg=f"REG lookahead in {k}")

    def test_sl_before_tp_and_gap_fill(self) -> None:
        # Bar 30 erzeugt Signal -> Bar 31 Open=100 Entry -> Bar 31 hat Low<=95 UND High>=110 -> SL gewinnt!
        n = 40
        t = np.arange(n, dtype=np.int64) * 3600 + 1700000000
        o = np.full(n, 100.0)
        h = np.full(n, 101.0)
        l = np.full(n, 99.0)
        c = np.full(n, 100.0)
        # Bar 31: sowohl SL (<=95) als auch TP (>=110) getroffen -> SL muss gewinnen
        h[31] = 115.0
        l[31] = 90.0
        bars = {"t": t, "o": o, "h": h, "l": l, "c": c}

        def sig_fn(i: int, pos):
            if pos is None and i == 30:
                return {"side": 1, "sl_dist": 5.0, "tp_dist": 10.0}
            return {"side": 0, "exit": False}

        trs = simulate_symbol_signals("TEST", bars, sig_fn, int(t[0]), int(t[-1]), base_cost_rt=0.001, min_stop_pct=0.01)
        self.assertEqual(len(trs), 1)
        self.assertEqual(trs[0].exit_reason, "SL")
        self.assertAlmostEqual(trs[0].exit_price, 95.0)
        # SL-Exit zahlt 2x Base-Cost (1x + 1x Slippage): -1R - (0.002 / 0.05) = -1.04R
        self.assertAlmostEqual(trs[0].net_r, -1.04, places=6)

        # Gap-through-SL Test: Bar 31 Entry zu Open=100, Bar 32 eroeffnet bei 92 (< 95) -> Fill at 92!
        bars["h"][31] = 101.0
        bars["l"][31] = 99.0
        bars["o"][32] = 92.0
        bars["h"][32] = 93.0
        bars["l"][32] = 90.0
        trs2 = simulate_symbol_signals("TEST", bars, sig_fn, int(t[0]), int(t[-1]), base_cost_rt=0.001, min_stop_pct=0.01)
        self.assertEqual(len(trs2), 1)
        self.assertEqual(trs2[0].exit_reason, "SL")
        self.assertAlmostEqual(trs2[0].exit_price, 92.0)
        self.assertLess(trs2[0].gross_r, -1.5)

    def test_min_stop_pct_enforced(self) -> None:
        n = 40
        t = np.arange(n, dtype=np.int64) * 3600 + 1700000000
        bars = {k: np.full(n, 100.0) for k in ["o", "h", "l", "c"]}
        bars["t"] = t

        def tight_sig(i: int, pos):
            if pos is None and i == 30:
                return {"side": 1, "sl_dist": 0.5, "tp_dist": 1.0}  # 0.5% < 2.0% min_stop_pct
            return {"side": 0, "exit": False}

        trs = simulate_symbol_signals("TEST", bars, tight_sig, int(t[0]), int(t[-1]), base_cost_rt=0.002, min_stop_pct=0.02)
        self.assertEqual(len(trs), 0)

    def test_metrics_computation(self) -> None:
        n = 50
        t = np.arange(n, dtype=np.int64) * 86400 + 1700000000
        o = np.full(n, 100.0)
        h = np.full(n, 106.0)
        l = np.full(n, 99.0)
        c = np.full(n, 101.0)
        bars = {"t": t, "o": o, "h": h, "l": l, "c": c}

        def sig(i: int, pos):
            if pos is None and i % 5 == 0 and i >= 30:
                return {"side": 1, "sl_dist": 3.0, "tp_dist": 4.0}
            return {"side": 0, "exit": False}

        trs = simulate_symbol_signals("TEST", bars, sig, int(t[0]), int(t[-1]), base_cost_rt=0.001, min_stop_pct=0.01)
        m = compute_full_metrics(trs, n_boot=100)
        self.assertGreater(m["trades"], 0)
        self.assertGreater(m["exp_r"], 0.0)


if __name__ == "__main__":
    unittest.main()
