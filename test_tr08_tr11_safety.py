#!/usr/bin/env python3
"""
Tests fuer Paket A:
- TR-08: Deadlock-freies File-Locking, atomare Writes, Fail-Fast bei korruptem JSON, ID-basierter Positions-Merge.
- TR-11: Waehrungs- & Listing-Sauberkeit in tv_mcp_deep_loader, tv_live_quotes, portfolio_engine und shadow_paper_book.
- Regressionstests fuer Opus-Review Findings H1-H7 und M1-M8.
"""

from __future__ import annotations

import json
import multiprocessing
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

TRADING_DIR = Path(__file__).resolve().parent
if str(TRADING_DIR) not in sys.path:
    sys.path.insert(0, str(TRADING_DIR))

import ai_incubator
import backtest_data_loader
import db_store
import manage_positions
import portfolio_engine
import position_guard
import shadow_paper_book
import sync_watchlists
import tv_live_quotes
import tv_mcp_deep_loader


def _stress_worker(target_str: str, worker_id: int, iterations: int) -> None:
    target = Path(target_str)
    for step in range(iterations):
        def _inc(data):
            data["count"] = int(data.get("count", 0)) + 1
            data.setdefault("events", []).append(f"{worker_id}:{step}")
        db_store.update_json(target, _inc, default_factory=dict, expected_type=dict)


def _hold_lock_worker(lpath_str: str, ready_q, release_q) -> None:
    with db_store.try_file_lock(Path(lpath_str)) as acquired:
        ready_q.put(acquired)
        release_q.get(timeout=10)


class TestDbStoreConcurrencyAndSafety(unittest.TestCase):
    def test_multiprocess_update_json_preserves_every_update(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "state.json"
            workers = 8
            iterations = 15
            ctx = multiprocessing.get_context("spawn")
            procs = [
                ctx.Process(target=_stress_worker, args=(str(target), wid, iterations))
                for wid in range(workers)
            ]
            for p in procs:
                p.start()
            for p in procs:
                p.join(timeout=30)
                self.assertEqual(p.exitcode, 0)

            final_data = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(final_data["count"], workers * iterations)
            self.assertEqual(len(set(final_data["events"])), workers * iterations)

            leftover_tmps = [p.name for p in Path(tmpdir).iterdir() if ".tmp" in p.name]
            self.assertEqual(leftover_tmps, [])

    def test_load_json_strict_creates_and_dedups_corrupt_backup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "user_positions.json"
            target.write_text('{"positions": [BROKEN', encoding="utf-8")

            with self.assertRaises(db_store.CorruptStateError):
                db_store.load_json_strict(target, lambda: {"positions": []}, expected_type=dict)
            with self.assertRaises(db_store.CorruptStateError):
                db_store.load_json_strict(target, lambda: {"positions": []}, expected_type=dict)

            backups = list(Path(tmpdir).glob("user_positions.json.corrupt.*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), '{"positions": [BROKEN')

            empty_target = Path(tmpdir) / "empty.json"
            empty_target.write_text("   \n", encoding="utf-8")
            with self.assertRaises(db_store.CorruptStateError):
                db_store.load_json_strict(empty_target, dict, expected_type=dict)

    def test_try_file_lock_non_blocking_across_processes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            lock_path = Path(tmpdir) / ".update_dashboard.lock"
            ctx = multiprocessing.get_context("spawn")
            q_ready = ctx.Queue()
            q_release = ctx.Queue()
            proc = ctx.Process(target=_hold_lock_worker, args=(str(lock_path), q_ready, q_release))
            proc.start()
            self.assertTrue(q_ready.get(timeout=10))

            with db_store.try_file_lock(lock_path) as got_second:
                self.assertFalse(got_second)

            q_release.put("done")
            proc.join(timeout=10)
            self.assertEqual(proc.exitcode, 0)

            with db_store.try_file_lock(lock_path) as got_after:
                self.assertTrue(got_after)

    def test_merge_evaluated_positions_handles_concurrent_telegram_mutations(self):
        initial = [
            {"id": "p_keep", "symbol": "NASDAQ:NVDA", "stop_loss": 100.0, "updated_at": "t0"},
            {"id": "p_edited", "symbol": "BINANCE:BTCUSDT", "stop_loss": 80000.0, "updated_at": "t0"},
            {"id": "p_deleted", "symbol": "BINANCE:ETHUSDT", "stop_loss": 2000.0, "updated_at": "t0"},
            {"id": "p_autoclose", "symbol": "NASDAQ:MSFT", "stop_loss": 350.0, "updated_at": "t0"},
        ]
        initial_map = {db_store.position_key(p): p.get("updated_at") for p in initial}

        fresh = [
            {"id": "p_keep", "symbol": "NASDAQ:NVDA", "stop_loss": 100.0, "updated_at": "t0"},
            {"id": "p_edited", "symbol": "BINANCE:BTCUSDT", "stop_loss": 85000.0, "note": "SL nachgezogen", "updated_at": "t1"},
            {"id": "p_autoclose", "symbol": "NASDAQ:MSFT", "stop_loss": 350.0, "updated_at": "t0"},
            {"id": "p_new", "symbol": "BINANCE:SOLUSDT", "entry_price": 150.0, "updated_at": "t1"},
        ]

        evaluated = [
            {"id": "p_keep", "symbol": "NASDAQ:NVDA", "stop_loss": 100.0, "current_price": 120.0, "updated_at": "t0"},
            {"id": "p_edited", "symbol": "BINANCE:BTCUSDT", "stop_loss": 80000.0, "current_price": 91000.0, "updated_at": "t0"},
            {"id": "p_deleted", "symbol": "BINANCE:ETHUSDT", "stop_loss": 2000.0, "current_price": 2500.0, "updated_at": "t0"},
        ]

        merged = db_store.merge_evaluated_positions(
            fresh,
            evaluated,
            initial_updated_map=initial_map,
            closed_keys={"p_autoclose"},
        )
        by_id = {p["id"]: p for p in merged}
        self.assertEqual(set(by_id.keys()), {"p_keep", "p_edited", "p_new"})
        self.assertEqual(by_id["p_keep"]["current_price"], 120.0)
        self.assertEqual(by_id["p_edited"]["stop_loss"], 85000.0)
        self.assertEqual(by_id["p_edited"]["current_price"], 91000.0)
        self.assertEqual(by_id["p_edited"]["note"], "SL nachgezogen")
        self.assertEqual(by_id["p_new"]["symbol"], "BINANCE:SOLUSDT")


class TestH2AutoCloseAndPartialRollback(unittest.TestCase):
    def test_try_auto_close_respects_concurrent_sl_update_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pos_file = tmp / "user_positions.json"
            hist_file = tmp / "user_positions_history.json"
            db_file = tmp / "market_analysis_db.json"
            db_file.write_text(json.dumps({"assets": []}), encoding="utf-8")

            with mock.patch.object(manage_positions, "POSITIONS_FILE", pos_file), \
                 mock.patch.object(manage_positions, "USER_HISTORY_FILE", hist_file), \
                 mock.patch.object(manage_positions, "DB_FILE", db_file), \
                 mock.patch("single_asset_rescan.rescan_and_evaluate_asset", return_value=None):
                p = manage_positions.add_position(
                    "NASDAQ:AAPL", "LONG", 200.0, 2.0, stop_loss=190.0, sync_db=False, git_push=False
                )
                self.assertTrue(bool(p.get("updated_at")))  # M1
                orig_updated_at = p["updated_at"]

                # Simuliere Telegram-Update waehrend langsamem Guard-Lauf
                manage_positions.update_position(
                    p["id"], stop_loss=180.0, sync_db=False, git_push=False
                )

                # H2: try_auto_close mit veraltetem updated_at darf NICHT schliessen/archivieren
                stale_close = manage_positions.try_auto_close_position(
                    p,
                    expected_updated_at=orig_updated_at,
                    exit_price=189.0,
                    exit_reason="STOP_LOSS_TRIGGERED",
                )
                self.assertIsNone(stale_close)
                self.assertEqual(len(manage_positions.load_positions()), 1)
                self.assertEqual(manage_positions.load_history(), [])

                # M2: partial_close_position Rollback bei defekter History-Datei
                cur_p = manage_positions.load_positions()[0]
                hist_file.write_text("{CORRUPT_HISTORY", encoding="utf-8")
                with self.assertRaises(db_store.CorruptStateError):
                    manage_positions.partial_close_position(
                        cur_p["id"],
                        portion_pct=50.0,
                        exit_price=215.0,
                        sync_db=False,
                        git_push=False,
                        notify=False,
                        require_tp1_unhit=True,
                    )
                restored = manage_positions.load_positions()
                self.assertEqual(len(restored), 1)
                self.assertEqual(restored[0]["remaining_size_pct"], 100.0)
                self.assertFalse(restored[0]["tp1_hit"])

                # Nach bereinigter History funktioniert partial_close + doppelte TP1-Sperre
                hist_file.unlink()
                rec1, up1, _ = manage_positions.partial_close_position(
                    cur_p["id"],
                    portion_pct=50.0,
                    exit_price=215.0,
                    exit_reason="TP1_TRIGGERED",
                    sync_db=False,
                    git_push=False,
                    notify=False,
                    require_tp1_unhit=True,
                )
                self.assertIsNotNone(rec1)
                rec2, _, _ = manage_positions.partial_close_position(
                    cur_p["id"],
                    portion_pct=50.0,
                    exit_price=215.0,
                    exit_reason="TP1_TRIGGERED",
                    sync_db=False,
                    git_push=False,
                    notify=False,
                    require_tp1_unhit=True,
                )
                self.assertIsNone(rec2)
                self.assertEqual(len(manage_positions.load_history()), 1)

                # Echtes Auto-Close mit aktuellem updated_at poppt und archiviert sauber
                latest_p = manage_positions.load_positions()[0]
                closed = manage_positions.try_auto_close_position(
                    latest_p,
                    expected_updated_at=latest_p["updated_at"],
                    exit_price=179.0,
                    exit_reason="STOP_LOSS_TRIGGERED",
                )
                self.assertIsNotNone(closed)
                self.assertEqual(manage_positions.load_positions(), [])
                self.assertEqual(len(manage_positions.load_history()), 2)

                # Zweiter Auto-Close-Versuch (z. B. paralleler Pfad) gibt None statt Doppel-Archivierung
                second_close = manage_positions.try_auto_close_position(
                    latest_p,
                    expected_updated_at=latest_p["updated_at"],
                    exit_price=179.0,
                    exit_reason="STOP_LOSS_TRIGGERED",
                )
                self.assertIsNone(second_close)
                self.assertEqual(len(manage_positions.load_history()), 2)

    def test_guard_merge_preserves_telegram_add_and_corrupt_abort(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pos_file = tmp / "user_positions.json"
            hist_file = tmp / "user_positions_history.json"
            db_file = tmp / "market_analysis_db.json"
            db_file.write_text(json.dumps({"assets": []}), encoding="utf-8")

            with mock.patch.object(manage_positions, "POSITIONS_FILE", pos_file), \
                 mock.patch.object(manage_positions, "USER_HISTORY_FILE", hist_file), \
                 mock.patch.object(manage_positions, "DB_FILE", db_file), \
                 mock.patch.object(position_guard, "POSITIONS_FILE", pos_file), \
                 mock.patch.object(position_guard, "DB_FILE", db_file), \
                 mock.patch("single_asset_rescan.rescan_and_evaluate_asset", return_value=None):
                p1 = manage_positions.add_position(
                    "NASDAQ:AAPL", "LONG", 200.0, 2.0, user_id="101", sync_db=False, git_push=False
                )
                initial_loaded = position_guard.load_user_positions()
                initial_map = {db_store.position_key(p): p.get("updated_at") for p in initial_loaded}

                manage_positions.add_position(
                    "BINANCE:BTCUSDT", "LONG", 90000.0, 3.0, user_id="42", sync_db=False, git_push=False
                )

                eval_p1 = dict(p1)
                eval_p1["current_price"] = 210.0
                merged = position_guard.merge_user_positions([eval_p1], initial_updated_map=initial_map)
                position_guard.update_db_user_positions(merged)
                self.assertEqual({p["symbol"] for p in merged}, {"NASDAQ:AAPL", "BINANCE:BTCUSDT"})

                pos_file.write_text("{corrupt!", encoding="utf-8")
                with mock.patch.object(position_guard, "BASE_DIR", tmp):
                    self.assertEqual(position_guard.run_position_guard_cycle(), 0)
                self.assertEqual(pos_file.read_text(encoding="utf-8"), "{corrupt!")


class TestH1H4H5H6PortfolioIncubatorWatchlists(unittest.TestCase):
    def test_h1_autonomous_portfolio_persists_scorecard_and_preserves_constitution(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            port_file = tmp / "autonomous_portfolio.json"
            mem_file = tmp / "trade_memory.json"
            port_file.write_text(
                json.dumps({
                    "created_at": "2026-01-01T00:00:00+00:00",
                    "base_capital_per_trade": 1000.0,
                    "active_trades": [],
                    "closed_trades": [{
                        "symbol": "BINANCE:BTCUSDT",
                        "setup_name": "WMA233_TEST",
                        "category": "Krypto",
                        "realized_pnl_leveraged_pct": 12.5,
                        "realized_r": 1.2,
                        "result": "WIN",
                    }],
                    "metrics": {},
                }),
                encoding="utf-8",
            )
            mem_file.write_text(
                json.dumps({
                    "updated_at": "2026-01-01T00:00:00+00:00",
                    "total_experience_records": 1,
                    "master_constitution": [{"id": "AX-01", "rule": "Protect capital"}],
                    "learnings": [{"trade_id": "old_1", "timestamp": "t0", "symbol": "BTC", "text": "Old"}],
                }),
                encoding="utf-8",
            )

            with mock.patch.object(portfolio_engine, "PORTFOLIO_FILE", port_file), \
                 mock.patch.object(portfolio_engine, "TRADE_MEMORY_FILE", mem_file):
                _, mem = portfolio_engine.update_autonomous_portfolio([])
                self.assertIn("setup_performance", mem)
                self.assertIn("WMA233_TEST", mem["setup_performance"])
                self.assertIn("category_performance", mem)
                self.assertIn("Krypto", mem["category_performance"])
                self.assertEqual(mem["master_constitution"], [{"id": "AX-01", "rule": "Protect capital"}])

    def test_h4_and_n1_no_cross_currency_and_no_autoclose_without_valid_price(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            pos_file = tmp / "user_positions.json"
            db_file = tmp / "market_analysis_db.json"
            db_file.write_text(json.dumps({"assets": []}), encoding="utf-8")

            # Legacy list-format + Break-Even SL (entry == stop_loss == 220.0), OHNE current_price:
            # ohne price_valid=False wuerde curr_p = entry_p = 220.0 <= SL=220.0 sofort Auto-Close ausloesen!
            pos_file.write_text(
                json.dumps([{
                    "id": "p_sap",
                    "symbol": "XETR:SAP",
                    "direction": "LONG",
                    "entry_price": 220.0,
                    "leverage": 1.0,
                    "stop_loss": 220.0,
                    "last_price_update": "stale_ts",
                    "updated_at": "t0",
                }]),
                encoding="utf-8",
            )
            # DB enthaelt NYSE:SAP in USD (darf XETR:SAP NIE matchen!) und ein unanalysiertes Placeholder-Asset
            db_assets = [
                {"symbol": "NYSE:SAP", "name": "SAP US", "price": 150.0, "signal": "LONG"},
                {"symbol": "TRADEGATE:SAP", "name": "SAP Placeholder", "price": 100.0, "price_is_placeholder": True, "last_analyzed": None},
            ]
            with mock.patch.object(portfolio_engine, "USER_POSITIONS_FILE", pos_file), \
                 mock.patch("manage_positions.try_auto_close_position") as m_auto_close, \
                 mock.patch("tv_live_quotes.fetch_tradingview_live_quotes", return_value={}), \
                 mock.patch("gemini_evaluator.audit_open_positions_with_opus", return_value={}), \
                 mock.patch("notifications.check_and_notify_user_positions"):
                res = portfolio_engine.evaluate_user_positions(db_assets)
                self.assertEqual(len(res["positions"]), 1)
                m_auto_close.assert_not_called()  # N1: Kein Break-Even Auto-Close ohne echten Kurs!
                self.assertEqual(res["positions"][0]["current_price"], 220.0)
                self.assertEqual(res["positions"][0]["last_price_update"], "stale_ts")

            # Position Guard N1-Pfad: wenn fetch_bars_direct keine Kerzen liefert und current_price <= SL (veraltet),
            # darf position_guard weder Auto-Close noch frisches last_price_update schreiben.
            pos_file.write_text(
                json.dumps({
                    "positions": [{
                        "id": "p_sap_guard",
                        "symbol": "XETR:SAP",
                        "direction": "LONG",
                        "entry_price": 220.0,
                        "current_price": 215.0,
                        "leverage": 1.0,
                        "stop_loss": 220.0,
                        "last_price_update": "stale_guard_ts",
                        "updated_at": "t0",
                    }]
                }),
                encoding="utf-8",
            )
            with mock.patch.object(position_guard, "BASE_DIR", tmp), \
                 mock.patch.object(position_guard, "POSITIONS_FILE", pos_file), \
                 mock.patch.object(position_guard, "DB_FILE", db_file), \
                 mock.patch.object(position_guard, "evaluate_position_with_gemini_ai", return_value={"action": "HOLD"}), \
                 mock.patch("fetch_real_ohlcv_cache.fetch_bars_direct", return_value=[]), \
                 mock.patch("manage_positions.try_auto_close_position") as m_guard_close, \
                 mock.patch("notifications.check_and_notify_user_positions"):
                cnt = position_guard.run_position_guard_cycle()
                self.assertEqual(cnt, 1)
                m_guard_close.assert_not_called()
                saved = json.loads(pos_file.read_text(encoding="utf-8"))["positions"][0]
                self.assertEqual(saved["last_price_update"], "stale_guard_ts")

    def test_h5_incubator_state_fail_fast_and_atomic(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            inc_file = Path(tmpdir) / "incubator_trades.json"
            inc_file.write_text("{BROKEN_INCUBATOR", encoding="utf-8")
            with mock.patch.object(ai_incubator, "INCUBATOR_FILE", inc_file):
                with self.assertRaises(db_store.CorruptStateError):
                    ai_incubator.load_incubator_state()

                inc_file.unlink()
                state = ai_incubator.load_incubator_state()
                state["metrics"]["total_trades"] = 7
                ai_incubator.save_incubator_state(state)
                reloaded = ai_incubator.load_incubator_state()
                self.assertEqual(reloaded["metrics"]["total_trades"], 7)

    def test_h6_sync_watchlists_preserves_custom_local_watchlists(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            wl_file = Path(tmpdir) / "live_watchlists.json"
            wl_file.write_text(
                json.dumps({
                    "watchlists": [
                        {"id": 99999999, "name": "Eigene Trades", "type": "custom", "symbols": ["BINANCE:SOLUSDT"]},
                        {"id": 1, "name": "Crypto", "symbols": ["BINANCE:BTCUSDT"]},
                    ]
                }),
                encoding="utf-8",
            )
            remote_wls = [{"id": 1, "name": "Crypto", "symbols": ["BINANCE:BTCUSDT", "BINANCE:ETHUSDT"]}]
            with mock.patch.object(sync_watchlists, "WL_CACHE", wl_file), \
                 mock.patch("fetch_real_ohlcv_cache.refresh_access_token", return_value="tok"), \
                 mock.patch("batch_analyzer.fetch_live_watchlists", return_value=remote_wls):
                wls = sync_watchlists.load_live_watchlists(refresh_from_mcp=True, force=True)
                names = {w["name"] for w in wls}
                self.assertIn("Eigene Trades", names)
                self.assertIn("Crypto", names)


class TestTr11ListingAndCurrencyHygiene(unittest.TestCase):
    def test_is_primary_yahoo_match_separates_cross_listings(self):
        self.assertTrue(tv_mcp_deep_loader.is_primary_yahoo_match("NASDAQ:AAPL", "yahoo", "AAPL"))
        self.assertTrue(tv_mcp_deep_loader.is_primary_yahoo_match("NYSE:JNJ", "yahoo", "JNJ"))
        self.assertTrue(tv_mcp_deep_loader.is_primary_yahoo_match("XETR:SAP", "yahoo", "SAP.DE"))
        self.assertTrue(tv_mcp_deep_loader.is_primary_yahoo_match("FWB:BMW", "yahoo", "BMW.F"))
        self.assertTrue(tv_mcp_deep_loader.is_primary_yahoo_match("SP:SPX", "yahoo", "^GSPC"))
        self.assertEqual(tv_mcp_deep_loader._EXACT_INDEX_TARGETS["TVC:NI225"], "^N225")  # M5 Typo fix

        self.assertFalse(tv_mcp_deep_loader.is_primary_yahoo_match("TRADEGATE:APC", "yahoo", "AAPL"))
        self.assertFalse(tv_mcp_deep_loader.is_primary_yahoo_match("TRADEGATE:45C", "yahoo", "CRWD"))
        self.assertFalse(tv_mcp_deep_loader.is_primary_yahoo_match("CAPITALCOM:GOLD", "yahoo", "GC=F"))
        self.assertFalse(tv_mcp_deep_loader.is_primary_yahoo_match("COMEX:GC1!", "yahoo", "GC=F"))
        self.assertFalse(tv_mcp_deep_loader.is_primary_yahoo_match("TVC:SILVER", "yahoo", "SI=F"))

    def test_h3_tv_live_quotes_rejects_eur_usd_alias_and_mixed_cache(self):
        self.assertNotIn("TRADEGATE:34Q0", tv_live_quotes.SYMBOL_ALIASES)
        self.assertFalse(tv_live_quotes._is_quote_currency_compatible("TRADEGATE:34Q0", "USD"))
        self.assertTrue(tv_live_quotes._is_quote_currency_compatible("TRADEGATE:34Q0", "EUR"))
        self.assertFalse(tv_live_quotes._is_quote_currency_compatible("NASDAQ:COIN", "EUR"))

        with tempfile.TemporaryDirectory() as tmpdir:
            cache_dir = Path(tmpdir)
            eur_file = cache_dir / "TRADEGATE_34Q0_1h.json"
            orig_payload = {"bars": [{"t": 1700000000, "o": 200.0, "h": 202.0, "l": 199.0, "c": 201.0, "v": 10}]}
            eur_file.write_text(json.dumps(orig_payload), encoding="utf-8")
            with mock.patch.object(tv_live_quotes, "CACHE_DIR", cache_dir):
                cnt = tv_live_quotes.update_ohlcv_cache_with_live_quotes({
                    "TRADEGATE:34Q0": {
                        "price": 299.0, "high": 300.0, "low": 295.0, "volume": 500, "currency": "USD",
                    }
                })
                self.assertEqual(cnt, 0)
                self.assertEqual(json.loads(eur_file.read_text(encoding="utf-8")), orig_payload)

            # N3: 24h Tages-High/Low darf NICHT in 1h-Kerzen geschrieben werden (nur in 1D)
            h1_us = cache_dir / "NASDAQ_AAPL_1h.json"
            d1_us = cache_dir / "NASDAQ_AAPL_1D.json"
            now_ts = int(datetime.now(timezone.utc).timestamp())
            bar_1h = (now_ts // 3600) * 3600
            bar_1d = (now_ts // 86400) * 86400
            h1_us.write_text(json.dumps({"bars": [{"t": bar_1h, "o": 200.0, "h": 201.0, "l": 199.0, "c": 200.0, "v": 1}]}), encoding="utf-8")
            d1_us.write_text(json.dumps({"bars": [{"t": bar_1d, "o": 200.0, "h": 201.0, "l": 199.0, "c": 200.0, "v": 1}]}), encoding="utf-8")
            with mock.patch.object(tv_live_quotes, "CACHE_DIR", cache_dir):
                cnt2 = tv_live_quotes.update_ohlcv_cache_with_live_quotes({
                    "NASDAQ:AAPL": {"price": 202.0, "high": 225.0, "low": 180.0, "volume": 900, "currency": "USD"}
                })
                self.assertEqual(cnt2, 2)
                b1h = json.loads(h1_us.read_text(encoding="utf-8"))["bars"][-1]
                b1d = json.loads(d1_us.read_text(encoding="utf-8"))["bars"][-1]
                self.assertEqual(b1h["h"], 202.0)
                self.assertEqual(b1h["l"], 199.0)
                self.assertEqual(b1h["v"], 1)  # Tagesvolumen darf NICHT in 1h-Kerzen landen!
                self.assertEqual(b1d["h"], 225.0)
                self.assertEqual(b1d["l"], 180.0)
                self.assertEqual(b1d["v"], 900)

    def test_m6_backtest_data_loader_fails_fast_on_corrupt_archive(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(backtest_data_loader, "CACHE_DIR", Path(tmpdir)):
                arch = backtest_data_loader.archive_path("tv", "TRADEGATE_SAP", "1h")
                arch.write_text("[{BROKEN_ARCHIVE", encoding="utf-8")
                with self.assertRaises(db_store.CorruptStateError):
                    backtest_data_loader.merge_and_save_bars(
                        "tv", "TRADEGATE_SAP", "1h",
                        [{"t": 1700000000, "o": 1, "h": 2, "l": 1, "c": 2, "v": 1}],
                    )

    def test_shadow_paper_book_currency_and_archive_dedup(self):
        self.assertEqual(shadow_paper_book._infer_trade_currency("TRADEGATE:45C"), "EUR")
        self.assertEqual(shadow_paper_book._infer_trade_currency("XETR:SAP"), "EUR")
        self.assertEqual(shadow_paper_book._infer_trade_currency("45C.DE"), "EUR")
        self.assertEqual(shadow_paper_book._infer_trade_currency("NASDAQ:CRWD"), "USD")
        self.assertEqual(shadow_paper_book._infer_trade_currency("BINANCE:BTCUSDT"), "CRYPTO_USD")
        self.assertEqual(shadow_paper_book._infer_trade_currency("BITSTAMP:BTCEUR"), "CRYPTO_EUR")

        self.assertTrue(shadow_paper_book._is_currency_compatible("TRADEGATE:45C", "45C.DE"))
        self.assertFalse(shadow_paper_book._is_currency_compatible("TRADEGATE:45C", "CRWD"))
        self.assertFalse(shadow_paper_book._is_currency_compatible("TRADEGATE:APC", "NASDAQ:AAPL"))
        self.assertFalse(shadow_paper_book._is_currency_compatible("BITSTAMP:BTCEUR", "BTCUSDT"))

        with tempfile.TemporaryDirectory() as tmpdir:
            arch_file = Path(tmpdir) / "shadow_paper_archive.json"
            with mock.patch.object(shadow_paper_book, "SHADOW_ARCHIVE_FILE", arch_file):
                shadow_paper_book._archive_overflow([{"trade_id": "t1", "realized_r": 1.0}])
                shadow_paper_book._archive_overflow([{"trade_id": "t1", "realized_r": 1.0}, {"trade_id": "t2", "realized_r": -1.0}])
                archived = json.loads(arch_file.read_text(encoding="utf-8"))
                self.assertEqual([x["trade_id"] for x in archived], ["t1", "t2"])

    def test_shadow_fetch_and_65pct_sanity_guard(self):
        eur_bars = [{"t": 1700000000, "o": 218.0, "h": 220.0, "l": 217.0, "c": 219.0, "v": 100}]
        with mock.patch("fetch_real_ohlcv_cache.fetch_bars_direct", return_value=eur_bars) as m_direct, \
             mock.patch("backtest_data_loader.get_cached_bars", return_value=[{"t": 1700000000, "o": 450.0, "h": 455.0, "l": 445.0, "c": 452.0, "v": 100}]):
            bars = shadow_paper_book._fetch_ohlc_for_shadow("TRADEGATE:45C", "1h")
            self.assertEqual(bars, eur_bars)
            m_direct.assert_called_once_with("TRADEGATE:45C", interval="1h", count=120)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            sp_file = tmp / "shadow_paper_portfolio.json"
            arch_file = tmp / "shadow_paper_archive.json"
            opened_dt = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
            now_dt = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
            book = shadow_paper_book._default_shadow_book()
            book["active_trades"] = [{
                "trade_id": "sh_test_45c",
                "symbol": "TRADEGATE:45C",
                "currency": "EUR",
                "direction": "LONG",
                "timeframe": "1h",
                "status": "OPEN",
                "opened_at": opened_dt.isoformat(),
                "entry_price": 218.0,
                "stop_loss": 200.0,
                "take_profit_1": 240.0,
                "take_profit_2": 260.0,
                "tp1_hit": False,
                "partial_tp1_pnl_frac": 0.0,
                "max_favorable_pct": 0.0,
                "max_adverse_pct": 0.0,
            }]
            sp_file.write_text(json.dumps(book), encoding="utf-8")

            bad_usd_bars = [{
                "t": int(opened_dt.timestamp()) + 3600,
                "o": 450.0, "h": 460.0, "l": 440.0, "c": 452.0, "v": 100,
            }]
            with mock.patch.object(shadow_paper_book, "SHADOW_PAPER_FILE", sp_file), \
                 mock.patch.object(shadow_paper_book, "SHADOW_ARCHIVE_FILE", arch_file), \
                 mock.patch.object(shadow_paper_book, "_fetch_ohlc_for_shadow", return_value=bad_usd_bars):
                updated_book = shadow_paper_book.update_shadow_paper_book([], now_dt)
                self.assertEqual(len(updated_book["active_trades"]), 1)
                self.assertEqual(len(updated_book["closed_trades"]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
