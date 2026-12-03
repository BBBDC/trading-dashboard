#!/usr/bin/env python3
"""Unit tests for shadow_wma233_8h.py (<=2R cap, short funding, kill-switch)."""

import unittest
from unittest.mock import patch

from backtest_audit.shadow_wma233_8h import (
    evaluate_strategy_health,
    sync_shadow_wma233_8h,
)


def _make_cross_bars(direction: int) -> list:
    # 235 warmup bars at 100.0, then final closed bar crosses above or below WMA233
    bars = []
    t0 = 1700000000
    for i in range(235):
        bars.append({"t": t0 + i * 28800, "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.0, "v": 10.0})
    last_c = 105.0 if direction == 1 else 95.0
    bars.append({"t": t0 + 235 * 28800, "o": 100.0, "h": 106.0, "l": 94.0, "c": last_c, "v": 10.0})
    return bars


class TestShadowWma233(unittest.TestCase):
    def test_kill_switch_dd_and_expectancy(self):
        # DD > 17R triggers kill switch
        closed_dd = [{"cell_key": "WMA233_8H_BTCUSDT", "realized_r": -1.0} for _ in range(18)]
        h1 = evaluate_strategy_health(closed_dd)
        self.assertTrue(h1["kill_switch_triggered"])
        self.assertGreater(h1["max_dd_r"], 17.0)

        # >= 50 trades with E[R] < 0 triggers kill switch
        closed_neg = [{"cell_key": "WMA233_8H_ETHUSDT", "realized_r": -0.05} for _ in range(50)]
        h2 = evaluate_strategy_health(closed_neg)
        self.assertTrue(h2["kill_switch_triggered"])

        # >= 60 trades with E[R] >= 0.10 and low DD -> pilot_eligible
        closed_ok = [{"cell_key": "WMA233_8H_BTCUSDT", "realized_r": 0.25} for _ in range(60)]
        h3 = evaluate_strategy_health(closed_ok)
        self.assertFalse(h3["kill_switch_triggered"])
        self.assertTrue(h3["pilot_eligible"])

    def test_max_2r_directional_cap_blocks_3rd_same_dir(self):
        fake_book = {"active_trades": [], "closed_trades": [], "metrics": {}}
        bars_all = {
            s: _make_cross_bars(1)
            for s in ("BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT")
        }
        with patch("backtest_audit.shadow_wma233_8h.load_shadow_book", return_value=fake_book), \
             patch("backtest_audit.shadow_wma233_8h.save_shadow_book"):
            res = sync_shadow_wma233_8h(dry_run=False, bars_override=bars_all)

        self.assertEqual(len(res["opened"]), 2)
        self.assertEqual(len(res["blocked_cap"]), 3)
        self.assertEqual(len(fake_book["active_trades"]), 2)


if __name__ == "__main__":
    unittest.main()
