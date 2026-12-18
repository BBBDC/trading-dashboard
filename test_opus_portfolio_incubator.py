#!/usr/bin/env python3
"""Unit-Tests fuer opus_portfolio_incubator.py (Signale, Kausalitaet, SL-First, Kill-Switch)."""

from __future__ import annotations

import unittest
from unittest.mock import patch
from opus_portfolio_incubator import (
    _close_trade,
    _recalculate_metrics,
    compute_incubator_freeze_hash,
    evaluate_signal_and_exit,
    load_incubator_portfolio,
    run_opus_portfolio_incubator,
)


def _make_uptrend_bars(n: int = 230) -> list[dict]:
    bars = []
    p = 100.0
    for i in range(n):
        o = p
        h = p * 1.01
        l = p * 0.995
        c = p * 1.004
        bars.append({"t": 1700000000 + i * 14400, "o": o, "h": h, "l": l, "c": c, "v": 1000.0 + i * 10})
        p = c
    return bars


class TestOpusPortfolioIncubator(unittest.TestCase):
    def test_all_strategies_evaluate_without_error(self) -> None:
        bars = _make_uptrend_bars(240)
        for sid in ("STRAT_01", "STRAT_16", "STRAT_23", "STRAT_42", "STRAT_43", "STRAT_69"):
            res = evaluate_signal_and_exit(bars, sid, idx=238, next_open=float(bars[239]["o"]))
            self.assertIn("entry_sig", res)
            self.assertIn("sl_cand", res)
            self.assertIn("exit_sig", res)
            self.assertIn("trail_sl_floor", res)

    def test_causality_no_future_leak(self) -> None:
        bars_a = _make_uptrend_bars(240)
        bars_b = [dict(b) for b in bars_a]
        # Veraendere nur die zukuenftige Bar 239 (ausser Open, das als next_open uebergeben wird)
        bars_b[239]["c"] = 1.0
        bars_b[239]["h"] = 99999.0
        bars_b[239]["l"] = 0.5
        bars_b[239]["v"] = 99999999.0
        for sid in ("STRAT_01", "STRAT_16", "STRAT_23", "STRAT_42", "STRAT_43", "STRAT_69"):
            ra = evaluate_signal_and_exit(bars_a, sid, idx=238, next_open=float(bars_a[239]["o"]))
            rb = evaluate_signal_and_exit(bars_b, sid, idx=238, next_open=float(bars_b[239]["o"]))
            self.assertEqual(ra, rb, f"Lookahead leak detected in {sid}")

    def test_close_trade_and_kill_switch(self) -> None:
        state = load_incubator_portfolio()
        state["active_trades"] = []
        state["closed_trades"] = []
        state["peak_capital"] = 10000.0
        tr = {
            "trade_id": "T1",
            "entry_price": 100.0,
            "init_risk": 5.0,
            "cost_rt": 0.002,
            "risk_usd": 1200.0,
        }
        closed = _close_trade(tr, 95.0, 1700000000, "STOP_LOSS")
        self.assertLess(closed["net_r"], -1.0)
        state["closed_trades"].append(closed)
        _recalculate_metrics(state)
        self.assertTrue(state["kill_switch_active"])
        self.assertGreaterEqual(state["drawdown_pct"], 10.0)

    def test_freeze_hash_and_health_logging(self) -> None:
        h1 = compute_incubator_freeze_hash()
        h2 = compute_incubator_freeze_hash()
        self.assertEqual(len(h1), 16)
        self.assertEqual(h1, h2)

        bars = _make_uptrend_bars(240)
        base_state = {
            "virtual_capital": 10000.0,
            "peak_capital": 10000.0,
            "kill_switch_active": False,
            "active_trades": [],
            "closed_trades": [],
        }
        with patch("opus_portfolio_incubator.load_incubator_portfolio", return_value=base_state), \
             patch("opus_portfolio_incubator.save_incubator_portfolio"), \
             patch("opus_portfolio_incubator.fetch_binance_klines", return_value=bars):
            res = run_opus_portfolio_incubator(fetch_equities=False)
            self.assertEqual(res["freeze_hash"], h1)
            self.assertEqual(res["last_run_health"]["status"], "OK")
            self.assertEqual(res["last_run_health"]["crypto_ok_pairs"], 10)
            self.assertEqual(res["last_run_health"]["fetch_errors"], [])

        with patch("opus_portfolio_incubator.load_incubator_portfolio", return_value=dict(base_state, active_trades=[], closed_trades=[])), \
             patch("opus_portfolio_incubator.save_incubator_portfolio"), \
             patch("opus_portfolio_incubator.fetch_binance_klines", return_value=[]):
            res_err = run_opus_portfolio_incubator(fetch_equities=False)
            self.assertEqual(res_err["last_run_health"]["status"], "FETCH_ERROR")
            self.assertEqual(res_err["last_run_health"]["crypto_ok_pairs"], 0)
            self.assertGreater(len(res_err["last_run_health"]["fetch_errors"]), 0)


if __name__ == "__main__":
    unittest.main()
