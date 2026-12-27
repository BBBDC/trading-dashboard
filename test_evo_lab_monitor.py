#!/usr/bin/env python3
"""
test_evo_lab_monitor.py
=======================
Stdlib-only unit tests for `evo_lab_monitor.py`:
- Real snapshot schema, freeze integrity, and compact JSON size (< 50 KB).
- Telegram alert dispatcher (CRITICAL halts, freeze drift, unexplained mismatches, new trades,
  idempotent once-daily summary).
- Telegram HTML report + inline keyboard formatting.
"""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from typing import List

import evo_lab_monitor as elm


class TestEvoLabMonitor(unittest.TestCase):
    def test_real_snapshot_freeze_ok_and_compact(self) -> None:
        snap = elm.collect_evo_lab_snapshot()
        self.assertIn(snap["overall_status"], ("OK", "WARNING", "CRITICAL"))
        self.assertTrue(snap["hyperliquid"]["initialized"])
        self.assertTrue(snap["shadow_paper"]["initialized"])
        self.assertTrue(snap["shadow_paper"]["freeze"]["freeze_integrity_ok"])
        self.assertEqual(snap["shadow_paper"]["freeze"]["checked_files"], 9)
        self.assertEqual(len(snap["shadow_paper"]["sleeves"]), 3)
        self.assertEqual(len(snap["cronjobs"]), 3)
        self.assertTrue(all(c["active_in_cron"] for c in snap["cronjobs"]))
        stripped = elm._strip_internal_fields(snap)
        encoded = json.dumps(stripped, ensure_ascii=False).encode("utf-8")
        self.assertLess(len(encoded), 50 * 1024, f"Snapshot too large: {len(encoded)} bytes")

    def test_telegram_alerts_critical_events_and_idempotent_digest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            st_p = Path(td) / "alert_state.json"
            sent: List[str] = []

            def fake_send(msg: str) -> int:
                sent.append(msg)
                return 1

            base = {
                "generated_at_utc": "2026-12-27T10:00:00Z",
                "overall_status": "OK",
                "alerts_active": [],
                "hyperliquid": {
                    "halted": False, "halt_reason": "",
                    "reconcile_halted": False, "reconcile_halt_reason": "",
                    "daily_loss_blocked_day": None,
                    "last_processed_day": 20261227,
                    "cum_return_pct": 0.0, "current_dd_pct": 0.0, "open_count": 0,
                    "gate_30d": {
                        "consecutive_clean_reconcile_days": 0,
                        "unexplained_position_deviations": 0,
                        "unexplained_signal_mismatches": 0,
                        "signal_parity_explained": 0,
                        "signal_parity_total": 5,
                        "signal_parity_mismatches": 0,
                        "avg_l2_slippage_bps": 0.39,
                        "avg_model_slippage_bps": 8.83,
                        "gate_30d_passed": False,
                    },
                    "recent_trades": [],
                    "all_trade_ids": [],
                },
                "shadow_paper": {
                    "freeze": {"freeze_integrity_ok": True, "freeze_hash_short": "d780c0b78c9c0fda", "freeze_mismatched_files": []},
                    "sleeves": [
                        {"id": "SLEEVE_A_CRYPTO_MAJORS", "short_label": "Majors F01", "cum_return_pct": 0.0, "days_tracked": 0, "open_count": 0, "last_processed_day": 20261227, "halted": False, "halt_reason": ""},
                    ],
                    "recent_trades": [],
                    "all_trade_ids": [],
                },
                "wma233_8h": {"total_trades": 0, "total_r": 0.0},
            }

            # 1. Seed baseline -> 0 alerts
            r_seed = elm.check_and_send_evo_lab_telegram_alerts(base, daily_summary=True, seed_only=True, state_path=st_p, send_fn=fake_send)
            self.assertEqual(r_seed["messages_sent"], 0)
            self.assertEqual(len(sent), 0)

            # 2. Simulate HL halt + Freeze drift + new trade + next day digest
            ev = copy.deepcopy(base)
            ev["hyperliquid"]["halted"] = True
            ev["hyperliquid"]["halt_reason"] = "DD_KILL_SWITCH_10PCT"
            ev["hyperliquid"]["last_processed_day"] = 20261228
            ev["hyperliquid"]["recent_trades"] = [
                {"_id": "OPEN:20261228:BTC", "event": "OPEN", "direction": 1, "coin": "BTC", "entry_price": 50000.0, "hl_sl_price": "47000", "hl_size": "0.02"}
            ]
            ev["hyperliquid"]["all_trade_ids"] = ["OPEN:20261228:BTC"]
            ev["shadow_paper"]["freeze"]["freeze_integrity_ok"] = False
            ev["shadow_paper"]["freeze"]["freeze_mismatched_files"] = ["engine.py"]
            r1 = elm.check_and_send_evo_lab_telegram_alerts(ev, daily_summary=True, state_path=st_p, send_fn=fake_send)
            self.assertEqual(r1["messages_sent"], 4)  # HL halt + Freeze drift + new trade + daily summary
            self.assertTrue(any("HALTED" in m for m in sent))
            self.assertTrue(any("Freeze-Hash Drift" in m for m in sent))
            self.assertTrue(any("OPEN LONG BTC" in m for m in sent))
            self.assertTrue(any("Täglicher Evo-Lab" in m for m in sent))

            # 3. Re-run with identical state -> 0 duplicate alerts!
            r2 = elm.check_and_send_evo_lab_telegram_alerts(ev, daily_summary=True, state_path=st_p, send_fn=fake_send)
            self.assertEqual(r2["messages_sent"], 0)

    def test_format_telegram_report(self) -> None:
        txt, kb = elm.format_evo_lab_telegram_report()
        self.assertIn("Hyperliquid", txt)
        self.assertIn("Shadow-Paper", txt)
        self.assertIn("GESPERRT", txt)
        self.assertIn("inline_keyboard", kb)
        cbs = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
        self.assertIn("admin_evo_lab_status", cbs)
        self.assertIn("menu_admin_hub", cbs)


if __name__ == "__main__":
    unittest.main()
