#!/usr/bin/env python3
"""Unit tests for market_evaluator block diagnostics and scanner_nearmiss_shadow."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from backtest_audit import scanner_nearmiss_shadow
from market_evaluator import evaluate_quantitative_confluence


class TestScannerDiagnostics(unittest.TestCase):
    def test_block_reason_single_trigger_vs_rsi_low_points(self):
        # 1. Bullish macro + 1D Buy Pocket (z=25) + RSI=45 -> missing ONLY "kein Trigger", cand_points >= 50
        tf_map = {
            "1D": {
                "price": 100.0,
                "trend": "BULLISH",
                "in_buy_pocket": True,
                "in_sell_pocket": False,
                "in_golden_pocket": False,
                "channel_position": "Lower Half",
                "active_signals": [],
                "divergences": [],
                "rsi": 45.0,
            },
            "4h": {
                "price": 100.0,
                "trend": "BULLISH",
                "in_buy_pocket": False,
                "in_sell_pocket": False,
                "in_golden_pocket": False,
                "active_signals": [],
                "divergences": [],
                "rsi": 45.0,
                "vsa_class": "Normal",
            },
            "1h": {"price": 100.0, "active_signals": [], "divergences": [], "rsi": 45.0, "vsa_class": "Normal"},
        }
        res = evaluate_quantitative_confluence(tf_map, {"asset_type": "Stock"})
        self.assertEqual(res["signal"], "NEUTRAL")
        self.assertEqual(res["near_miss_direction"], "LONG")
        self.assertEqual(res["missing_conditions"], ["kein Trigger"])
        self.assertGreaterEqual(res["cand_points"], 50)

        # 2. Missing RSI <= 65 AND having low bull_points (no trigger, only FVG z=10) -> must NOT count as 1-blocker
        tf_bad_rsi = {
            "1D": {
                "price": 100.0,
                "trend": "BULLISH",
                "in_buy_pocket": False,
                "in_sell_pocket": False,
                "in_golden_pocket": False,
                "active_fvg": {"type": "Bullish", "bottom": 98.0, "top": 99.0},
                "channel_position": "Mid",
                "active_signals": [],
                "divergences": [],
                "rsi": 55.0,
            },
            "4h": {
                "price": 100.0,
                "trend": "BULLISH",
                "in_buy_pocket": False,
                "in_sell_pocket": False,
                "in_golden_pocket": False,
                "active_signals": ["1h Good Buy Signal"],
                "divergences": [],
                "rsi": 68.0,  # > 65
                "vsa_class": "Normal",
            },
            "1h": {"price": 100.0, "active_signals": [], "divergences": [], "rsi": 68.0, "vsa_class": "Normal"},
        }
        res2 = evaluate_quantitative_confluence(tf_bad_rsi, {"asset_type": "Stock"})
        self.assertGreater(len(res2["missing_conditions"]), 1)

    def test_nearmiss_cand_points_cooldown_and_total_cap(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_file = Path(td) / "nearmiss.json"
            t0 = datetime(2026, 12, 6, tzinfo=timezone.utc)
            with patch.object(scanner_nearmiss_shadow, "NEARMISS_FILE", tmp_file), \
                 patch.object(scanner_nearmiss_shadow, "_fetch_ohlc_for_shadow", return_value=[]):
                # 1. cand_points < 50 is rejected even if score == 68
                low_pts = [{
                    "symbol": "XETR:NOV", "name": "Novo", "category": "Pharma", "price": 50.0,
                    "signal": "NEUTRAL", "score": 68, "cand_points": 35, "opp_points": 20,
                    "missing_conditions": ["kein Trigger"], "block_reason": "kein Trigger", "near_miss_direction": "LONG",
                }]
                m0 = scanner_nearmiss_shadow.update_and_log_nearmisses(low_pts, now_dt=t0)
                self.assertEqual(m0["active_count"], 0)

                # 2. Valid cand_points >= 50 opens
                valid_asset = [{
                    "symbol": "XETR:NOV", "name": "Novo", "category": "Pharma", "price": 50.0,
                    "signal": "NEUTRAL", "score": 68, "cand_points": 58, "opp_points": 0,
                    "missing_conditions": ["kein Trigger"], "block_reason": "kein Trigger", "near_miss_direction": "LONG",
                }]
                m1 = scanner_nearmiss_shadow.update_and_log_nearmisses(valid_asset, now_dt=t0)
                self.assertEqual(m1["active_count"], 1)

                # 3. Simulate close -> 7-day cooldown blocks re-entry on day +1, allows on day +8
                book = scanner_nearmiss_shadow.load_nearmiss_book()
                closed_item = book["active_trades"].pop()
                closed_item.update({"status": "CLOSED", "realized_r": 0.2, "exit_timestamp": int(t0.timestamp())})
                book["closed_trades"].append(closed_item)
                scanner_nearmiss_shadow.save_nearmiss_book(book)

                m_cd = scanner_nearmiss_shadow.update_and_log_nearmisses(valid_asset, now_dt=t0 + timedelta(days=1))
                self.assertEqual(m_cd["active_count"], 0)

                m_after = scanner_nearmiss_shadow.update_and_log_nearmisses(valid_asset, now_dt=t0 + timedelta(days=8))
                self.assertEqual(m_after["active_count"], 1)

                # 4. Total cap (open + closed == 50) blocks any further opens
                book = scanner_nearmiss_shadow.load_nearmiss_book()
                book["closed_trades"] = [{"realized_r": 0.1, "cell_key": "NEARMISS_OLD_LONG"} for _ in range(49)]
                scanner_nearmiss_shadow.save_nearmiss_book(book)
                other_asset = [{
                    "symbol": "NYSE:JNJ", "name": "JNJ", "category": "Pharma", "price": 150.0,
                    "signal": "NEUTRAL", "score": 68, "cand_points": 58, "opp_points": 0,
                    "missing_conditions": ["kein Trigger"], "block_reason": "kein Trigger", "near_miss_direction": "LONG",
                }]
                m_cap = scanner_nearmiss_shadow.update_and_log_nearmisses(other_asset, now_dt=t0 + timedelta(days=8))
                self.assertEqual(m_cap["active_count"] + m_cap["closed_count"], 50)


if __name__ == "__main__":
    unittest.main()
