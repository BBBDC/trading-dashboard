#!/usr/bin/env python3
"""
test_rsi_divergence_backtest.py
===============================
Unit-Tests für `rsi_divergence_backtest.py`:
- Pessimistische Same-Bar-Regel (SL vor TP!)
- Gap-through-SL füllt exakt zum `open`
- Zero-Lookahead Entry strikt bei `bars[confirm_idx + 1]["o"]`
- Kausales Trailing-SL & TP1+BE werden erst ab Bar `k + 1` aktiv
- Exakte Brutto- vs. Netto-R-Kostenrechnung
- `STRUCT`-SL skippt bereits ausgestoppte Signale & klemmt Risiko auf `[0.8, 3.5] * ATR`
- BH-FDR & Bootstrap-KI Determinismus
"""

from __future__ import annotations

import unittest
from typing import Any, Dict, List

import rsi_divergence_backtest as bt


def _bars(rows: List[tuple], start_ts: int = 1700000000, step: int = 3600) -> List[Dict[str, Any]]:
    return [
        {"t": start_ts + i * step, "o": float(o), "h": float(h), "l": float(l), "c": float(c), "v": 100.0}
        for i, (o, h, l, c) in enumerate(rows)
    ]


class TestRSIDivergenceBacktest(unittest.TestCase):
    def test_same_bar_sl_before_tp_pessimistic(self) -> None:
        # Entry = 100, ATR = 2 -> ATR15 risk_dist = 3 -> SL = 97, TP = 106 (2R)
        bars = _bars([
            (100, 101, 99, 100),   # confirm_idx = 0
            (100, 108, 96, 105),   # Bar 1 erreicht sowohl SL (96<=97) als auch TP (108>=106) -> SL MUSS gewinnen!
        ])
        atr = [2.0, 2.0]
        ev = {"confirm_idx": 0, "direction": "BULL", "p2_price": 98.0, "type": "REG_BULL", "strength": "STARK", "score": 80}
        var = bt.ExitVariant("ATR15__FIXED_2R_ALL", "ATR15", "FIXED_2R_ALL", None, 0.0, False, 2.0, None)
        tr = bt.simulate_trade(bars, atr, ev, var, cost_bps_per_side=0.0)
        self.assertIsNotNone(tr)
        self.assertEqual(tr["exit_reason"], "SL")
        self.assertAlmostEqual(tr["gross_r"], -1.0, places=6)

    def test_gap_through_sl_fills_at_open(self) -> None:
        bars = _bars([
            (100, 101, 99, 100),   # confirm_idx = 0
            (100, 101, 99, 100),   # entry = 100, SL = 97, ok
            (94, 96, 93, 95),      # Gap unter SL (94 <= 97) -> Fill zum Open 94 = -2.0R!
        ])
        atr = [2.0, 2.0, 2.0]
        ev = {"confirm_idx": 0, "direction": "BULL", "p2_price": 98.0, "type": "REG_BULL", "strength": "STARK", "score": 80}
        var = bt.ExitVariant("ATR15__FIXED_2R_ALL", "ATR15", "FIXED_2R_ALL", None, 0.0, False, 2.0, None)
        tr = bt.simulate_trade(bars, atr, ev, var, cost_bps_per_side=0.0)
        self.assertIsNotNone(tr)
        self.assertEqual(tr["exit_reason"], "SL_GAP")
        self.assertAlmostEqual(tr["gross_r"], -2.0, places=6)

    def test_entry_strictly_at_confirm_plus_1_open_and_exact_costs(self) -> None:
        bars = _bars([
            (100, 101, 99, 99),    # confirm_idx = 0 (Close 99 darf NICHT als Entry genutzt werden!)
            (102, 109, 101, 108),  # entry = 102 (Open!), risk_dist = 3 (ATR=2*1.5), TP2 = 108 -> +2R gross
        ])
        atr = [2.0, 2.0]
        ev = {"confirm_idx": 0, "direction": "BULL", "p2_price": 98.0, "type": "REG_BULL", "strength": "STANDARD", "score": 60}
        var = bt.ExitVariant("ATR15__FIXED_2R_ALL", "ATR15", "FIXED_2R_ALL", None, 0.0, False, 2.0, None)
        tr = bt.simulate_trade(bars, atr, ev, var, cost_bps_per_side=10.0)  # 0.1% je Seite
        self.assertIsNotNone(tr)
        self.assertAlmostEqual(tr["entry_px"], 102.0)
        self.assertAlmostEqual(tr["gross_r"], 2.0, places=6)
        exp_cost_r = (0.001 * 102.0 + 0.001 * 108.0) / 3.0
        self.assertAlmostEqual(tr["cost_r"], exp_cost_r, places=6)
        self.assertAlmostEqual(tr["net_r"], 2.0 - exp_cost_r, places=6)

    def test_tp1_be_and_causal_trailing_next_bar_only(self) -> None:
        # Entry = 100, ATR = 2 -> risk_dist = 3, SL = 97, TP1 = 103 (+1R)
        # Bar 1: erreicht 103 (TP1 hit!) und High 107 (MFE=107 -> Trail für Bar 2 = 107 - 2*2 = 103!)
        #   Wichtig: Bar 1 hat Low 99 > 97 -> darf NICHT auf Bar 1 selbst am neuen BE/Trail 103 ausgestoppt werden!
        # Bar 2: fällt auf 102.5 <= 103 -> Rest-50% wird exakt am Trail 103 (+1R) ausgestoppt -> gesamt +1.0R!
        bars = _bars([
            (100, 101, 99, 100),   # confirm = 0
            (100, 107, 99, 105),   # Bar 1: TP1=103 hit, trail -> 103 aktiv ab Bar 2!
            (105, 105, 102.5, 103),# Bar 2: Trail 103 hit!
        ])
        atr = [2.0, 2.0, 2.0]
        ev = {"confirm_idx": 0, "direction": "BULL", "p2_price": 98.0, "type": "REG_BULL", "strength": "STARK", "score": 85}
        var = bt.ExitVariant("ATR15__TP1_1R_BE_TRAIL_2ATR", "ATR15", "TP1_1R_BE_TRAIL_2ATR", 1.0, 0.5, True, None, 2.0)
        tr = bt.simulate_trade(bars, atr, ev, var, cost_bps_per_side=0.0)
        self.assertIsNotNone(tr)
        self.assertTrue(tr["tp1_hit"])
        self.assertEqual(tr["exit_idx"], 2)
        self.assertEqual(tr["exit_reason"], "TRAIL")
        self.assertAlmostEqual(tr["gross_r"], 1.0, places=6)

    def test_struct_sl_already_stopped_skipped_and_clamped(self) -> None:
        # Already stopped: Long entry=95 <= raw_sl (98 - 0.5*2 = 97) -> None
        bars = _bars([(100, 101, 99, 100), (95, 96, 94, 95)])
        atr = [2.0, 2.0]
        ev = {"confirm_idx": 0, "direction": "BULL", "p2_price": 98.0, "type": "REG_BULL", "strength": "STARK", "score": 80}
        var = bt.ExitVariant("STRUCT__FIXED_2R_ALL", "STRUCT", "FIXED_2R_ALL", None, 0.0, False, 2.0, None)
        self.assertIsNone(bt.simulate_trade(bars, atr, ev, var, cost_bps_per_side=0.0))

        # Clamp max risk to 3.5 * ATR (7.0): entry=100, p2=80 -> raw_risk=21 -> clamped to 7.0!
        bars2 = _bars([(100, 101, 99, 100), (100, 115, 99, 114)])
        ev2 = {"confirm_idx": 0, "direction": "BULL", "p2_price": 80.0, "type": "REG_BULL", "strength": "STARK", "score": 80}
        tr2 = bt.simulate_trade(bars2, atr, ev2, var, cost_bps_per_side=0.0)
        self.assertIsNotNone(tr2)
        self.assertAlmostEqual(tr2["risk_dist"], 7.0, places=6)
        self.assertEqual(tr2["exit_reason"], "TP2")  # TP2 = 100 + 2*7 = 114 <= 115!

    def test_bh_fdr_and_bootstrap_deterministic(self) -> None:
        qs = bt.bh_fdr_adjust([0.01, 0.04, 0.20, 0.80])
        self.assertAlmostEqual(qs[0], 0.04, places=6)
        self.assertAlmostEqual(qs[1], 0.08, places=6)
        ci1 = bt.bootstrap_mean_ci([0.5, -0.2, 1.0, -0.5, 0.3], n_boot=500, seed=42)
        ci2 = bt.bootstrap_mean_ci([0.5, -0.2, 1.0, -0.5, 0.3], n_boot=500, seed=42)
        self.assertEqual(ci1, ci2)
        self.assertLessEqual(ci1[0], ci1[1])

    def test_single_position_non_overlap_logic(self) -> None:
        # Short trade entering bar 1, exiting bar 3 -> signal entering bar 2 must be skipped
        bars = _bars([
            (100, 101, 99, 100),   # confirm 0 -> entry 1 (risk=3, SL=103, TP=94)
            (100, 101, 99, 100),   # bar 1 open
            (100, 101, 99, 100),   # bar 2 open
            (100, 101, 93, 94),    # bar 3 TP hit!
        ])
        atr = [2.0, 2.0, 2.0, 2.0]
        ev = {"confirm_idx": 0, "direction": "BEAR", "p2_price": 102.0, "type": "REG_BEAR", "strength": "STARK", "score": 80}
        var = bt.ExitVariant("ATR15__FIXED_2R_ALL", "ATR15", "FIXED_2R_ALL", None, 0.0, False, 2.0, None)
        tr = bt.simulate_trade(bars, atr, ev, var, cost_bps_per_side=0.0)
        self.assertIsNotNone(tr)
        self.assertEqual(tr["exit_idx"], 3)
        self.assertEqual(tr["exit_reason"], "TP2")
        self.assertAlmostEqual(tr["gross_r"], 2.0, places=6)


if __name__ == "__main__":
    unittest.main()
