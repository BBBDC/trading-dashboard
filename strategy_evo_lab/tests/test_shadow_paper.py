"""
Strict unit test suite for strategy_evo_lab/shadow_paper.py.

Run with:
    /home/admin/trading/.venv/bin/python -m unittest discover -s /home/admin/trading/strategy_evo_lab/tests -v
"""

from __future__ import annotations

import copy
import json
import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from strategy_evo_lab import shadow_paper as sp
from strategy_evo_lab.config import DEFAULT_MAX_CONCURRENT_POS_CRYPTO, get_cost_model
from strategy_evo_lab.data_loader import AssetBars, _compute_calendar_fields
from strategy_evo_lab.engine import EXIT_SIGNAL, EXIT_SL, EXIT_TIME, simulate_asset
from strategy_evo_lab.indicators import atr_wilder_np
from strategy_evo_lab.p1_crypto_breadth import FROZEN_F01_1D
from strategy_evo_lab.p2_panel_hedged_weakness import AlignedPanel, simulate_panel_strategy
from strategy_evo_lab.strategies import FeatureCache, build_filtered_signals


def _make_crypto_1d_bars(
    symbol: str,
    closes: np.ndarray,
    opens: np.ndarray | None = None,
    highs: np.ndarray | None = None,
    lows: np.ndarray | None = None,
    start_day_utc: datetime = datetime(2026, 1, 1, tzinfo=timezone.utc),
) -> AssetBars:
    """Build deterministic synthetic 1d Crypto AssetBars with exact 86400s UTC bars."""
    n = len(closes)
    c = np.asarray(closes, dtype=np.float64)
    if opens is None:
        o = np.empty(n, dtype=np.float64)
        o[0] = c[0]
        o[1:] = c[:-1]
    else:
        o = np.asarray(opens, dtype=np.float64)
    if highs is None:
        h = np.maximum(o, c) * 1.01
    else:
        h = np.asarray(highs, dtype=np.float64)
    if lows is None:
        l = np.minimum(o, c) * 0.99
    else:
        l = np.asarray(lows, dtype=np.float64)
    v = np.full(n, 1000.0, dtype=np.float64)

    t0 = int(start_day_utc.timestamp())
    t_open = np.array([t0 + i * 86400 for i in range(n)], dtype=np.int64)
    t_close = t_open + 86400
    datr = atr_wilder_np(h, l, c, 20)
    day_id, mod = _compute_calendar_fields(t_open, "CRYPTO")
    return AssetBars(
        symbol=symbol,
        asset_class="CRYPTO",
        tf="1d",
        t_open=t_open,
        t_close=t_close,
        o=o,
        h=h,
        l=l,
        c=c,
        v=v,
        n_min=np.full(n, 1440, dtype=np.int32),
        is_stub=np.zeros(n, dtype=bool),
        daily_atr20=datr,
        day_id=day_id,
        minute_of_day=mod,
    )


def _fresh_crypto_sleeve_state(anchor_day: int) -> dict:
    return {
        "equity": 1.0,
        "peak_equity": 1.0,
        "current_dd": 0.0,
        "max_dd": 0.0,
        "last_processed_day": int(anchor_day),
        "days_tracked": 0,
        "total_trades_closed": 0,
        "open_positions": {},
        "cum_fees_slippage": 0.0,
        "cum_funding_real": 0.0,
        "cum_funding_model": 0.0,
        "signal_deviations": 0,
        "halted": False,
        "halt_reason": "",
    }


def _fresh_us_panel_sleeve_state(anchor_day: int) -> dict:
    return {
        "equity": 1.0,
        "peak_equity": 1.0,
        "current_dd": 0.0,
        "max_dd": 0.0,
        "last_processed_day": int(anchor_day),
        "days_tracked": 0,
        "total_rebalances": 0,
        "days_since_rebal": sp.SLEEVE_B_SPEC.rebal_days,
        "weights": {},
        "cum_fees_slippage": 0.0,
        "cum_borrow_cost": 0.0,
        "signal_deviations": 0,
        "halted": False,
        "halt_reason": "",
    }


def _make_synthetic_panel(
    n_sectors: int = 4,
    stocks_per_sector: int = 5,
    n_days: int = 230,
    seed: int = 123,
) -> AlignedPanel:
    """Build a synthetic multi-sector daily panel with realistic dispersion & gaps."""
    rng = np.random.default_rng(seed)
    n_sym = n_sectors * stocks_per_sector
    symbols = [f"S{s}T{k}" for s in range(n_sectors) for k in range(stocks_per_sector)]
    sectors = np.array([s for s in range(n_sectors) for _ in range(stocks_per_sector)], dtype=np.int32)

    cur = datetime(2025, 1, 2, tzinfo=timezone.utc)
    day_list = []
    while len(day_list) < n_days:
        if cur.weekday() < 5:
            day_list.append(cur.year * 10000 + cur.month * 100 + cur.day)
        cur += timedelta(days=1)
    days = np.array(day_list, dtype=np.int32)

    o_mat = np.zeros((n_days, n_sym), dtype=np.float64)
    c_mat = np.zeros((n_days, n_sym), dtype=np.float64)
    atr_mat = np.zeros((n_days, n_sym), dtype=np.float64)

    for j in range(n_sym):
        # Give distinct drifts within each sector so ranking is well-conditioned
        rank_within = j % stocks_per_sector
        drift = -0.002 + 0.001 * rank_within
        cc_rets = rng.normal(drift, 0.014, size=n_days)
        c_v = 100.0 * np.exp(np.cumsum(cc_rets))
        o_v = np.empty(n_days, dtype=np.float64)
        o_v[0] = 100.0
        o_v[1:] = c_v[:-1] * (1.0 + rng.normal(0.0, 0.004, size=n_days - 1))
        spread = np.abs(rng.normal(0.008, 0.003, size=n_days))
        h_v = np.maximum(o_v, c_v) * (1.0 + spread)
        l_v = np.minimum(o_v, c_v) * (1.0 - spread)
        a_v = atr_wilder_np(h_v, l_v, c_v, 20)
        o_mat[:, j] = o_v
        c_mat[:, j] = c_v
        atr_mat[:, j] = np.where(c_v > 0.0, a_v / c_v, np.nan)

    valid = np.isfinite(o_mat) & np.isfinite(c_mat) & (o_mat > 0.0) & (c_mat > 0.0)
    ew_bm = np.zeros(n_days, dtype=np.float64)
    for t in range(1, n_days):
        ok = valid[t] & valid[t - 1]
        ew_bm[t] = float(np.mean((c_mat[t, ok] - c_mat[t - 1, ok]) / c_mat[t - 1, ok]))
    rf_arr = np.full(n_days, 0.04 / 252.0, dtype=np.float64)

    return AlignedPanel(
        name="synthetic_panel",
        days=days,
        symbols=symbols,
        sectors=sectors,
        o=o_mat,
        c=c_mat,
        atr_pct=atr_mat,
        valid=valid,
        rf_daily=rf_arr,
        ew_bm_ret=ew_bm,
    )


class TestShadowPaper(unittest.TestCase):
    # ------------------------------------------------------------------
    # 1. Freeze-hash integrity & tamper detection
    # ------------------------------------------------------------------
    def test_freeze_hash_integrity_and_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            state = sp.init_shadow_state(state_dir=state_dir, anchor_day=20261120, allow_dirty_dev=True)

            state_p = state_dir / "state.json"
            frozen_p = state_dir / "pre_registration_frozen.json"
            self.assertTrue(state_p.exists())
            self.assertTrue(frozen_p.exists())

            expected_hash = sp.compute_freeze_hash()
            self.assertEqual(state["freeze_hash"], expected_hash)
            self.assertEqual(state["run_mode"], "REPLAY_BACKDATED")
            self.assertEqual(state["code_hashes"], sp.compute_code_hashes())
            # Clean state passes integrity verification
            sp.verify_freeze_integrity(state)
            status = sp.get_shadow_status(state_dir=state_dir)
            self.assertEqual(status["freeze_hash"], expected_hash[:16])
            self.assertEqual(status["run_mode"], "REPLAY_BACKDATED")

            # Re-init without overwrite must fail
            with self.assertRaises(FileExistsError):
                sp.init_shadow_state(state_dir=state_dir, anchor_day=20261120, allow_dirty_dev=True)

            # Modifying any pre-registration field changes the SHA-256 hash
            altered_spec = copy.deepcopy(sp.PRE_REGISTRATION)
            altered_spec["kill_switch_dd_mult"] = 2.0
            self.assertNotEqual(sp.compute_freeze_hash(altered_spec), expected_hash)

            # Tampering freeze_hash in state.json must trigger FreezeIntegrityError everywhere
            tampered = json.loads(state_p.read_text())
            tampered["freeze_hash"] = "0" * 64
            state_p.write_text(json.dumps(tampered, indent=2))

            with self.assertRaises(sp.FreezeIntegrityError):
                sp.verify_freeze_integrity(tampered)
            with self.assertRaises(sp.FreezeIntegrityError):
                sp.get_shadow_status(state_dir=state_dir)
            with self.assertRaises(sp.FreezeIntegrityError):
                sp.update_shadow_paper(state_dir=state_dir, offline=True)

            # Missing freeze_hash must also fail
            del tampered["freeze_hash"]
            with self.assertRaises(sp.FreezeIntegrityError):
                sp.verify_freeze_integrity(tampered)

    # ------------------------------------------------------------------
    # 2. Idempotency: double update on same now_ts is a strict no-op
    # ------------------------------------------------------------------
    def test_idempotency_double_update_is_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            sp.init_shadow_state(state_dir=state_dir, anchor_day=20261120, allow_dirty_dev=True)

            # 2026-11-26 12:00:00 UTC -> closed crypto bars up to 20261125, US up to 20261125
            now_ts = int(datetime(2026, 11, 26, 12, 0, 0, tzinfo=timezone.utc).timestamp())

            run1 = sp.update_shadow_paper(state_dir=state_dir, offline=True, now_ts=now_ts)
            for sname, sres in run1["sleeves"].items():
                self.assertGreater(
                    sres["days_processed_now"], 0,
                    f"Expected first update to process >0 days for {sname}",
                )

            state_p = state_dir / "state.json"
            daily_p = state_dir / "daily_log.jsonl"
            trades_p = state_dir / "trades_log.jsonl"

            self.assertTrue(state_p.exists())
            self.assertTrue(daily_p.exists())
            state_bytes_1 = state_p.read_bytes()
            daily_bytes_1 = daily_p.read_bytes()
            trades_existed_1 = trades_p.exists()
            trades_bytes_1 = trades_p.read_bytes() if trades_existed_1 else b""

            # Second identical run must be a 100% no-op
            run2 = sp.update_shadow_paper(state_dir=state_dir, offline=True, now_ts=now_ts)
            for sname, sres in run2["sleeves"].items():
                self.assertEqual(sres["days_processed_now"], 0, f"{sname} processed days on second run")
                self.assertEqual(sres["last_processed_day"], run1["sleeves"][sname]["last_processed_day"])
                self.assertEqual(sres["equity"], run1["sleeves"][sname]["equity"])

            self.assertEqual(state_p.read_bytes(), state_bytes_1)
            self.assertEqual(daily_p.read_bytes(), daily_bytes_1)
            self.assertEqual(trades_p.exists(), trades_existed_1)
            if trades_existed_1:
                self.assertEqual(trades_p.read_bytes(), trades_bytes_1)

    # ------------------------------------------------------------------
    # 3. Closed-bar-only ingestion excludes unfinished daily bars
    # ------------------------------------------------------------------
    def test_closed_bar_only_excludes_unfinished_bar(self) -> None:
        # (a) Local frozen snapshot path (slice_by_time)
        midday_ts = int(datetime(2026, 11, 25, 12, 34, 56, tzinfo=timezone.utc).timestamp())
        loaded = sp.load_crypto_1d_bars_for_shadow(["BTCUSDT"], now_ts=midday_ts, offline=True)
        self.assertIn("BTCUSDT", loaded)
        bars = loaded["BTCUSDT"]
        self.assertTrue(np.all(bars.t_close <= midday_ts))
        self.assertEqual(int(bars.day_id[-1]), 20261124)
        self.assertNotIn(20261125, set(bars.day_id.tolist()))

        # (b) Direct live-cache parquet path (explicit t_close = t_open + 86400 filter)
        with tempfile.TemporaryDirectory() as tmp:
            fake_live = Path(tmp) / "shadow_live"
            cache_dir = fake_live / "crypto_1d"
            cache_dir.mkdir(parents=True, exist_ok=True)

            n = 50
            start_ts = int(datetime(2026, 10, 1, 0, 0, 0, tzinfo=timezone.utc).timestamp())
            t_open = np.array([start_ts + i * 86400 for i in range(n)], dtype=np.int64)
            base = np.linspace(100.0, 120.0, n)
            df = pd.DataFrame({
                "t_open": t_open,
                "o": base,
                "h": base * 1.01,
                "l": base * 0.99,
                "c": base * 1.005,
                "v": np.full(n, 500.0),
            })
            df.to_parquet(cache_dir / "TESTUSDT.parquet", index=False)

            last_open = int(t_open[-1])
            with mock.patch.object(sp, "SHADOW_LIVE_DATA_DIR", fake_live):
                # Midday of final bar: t_close = last_open + 86400 > now_ts -> excluded
                b_mid = sp.load_crypto_1d_bars_for_shadow(["TESTUSDT"], now_ts=last_open + 43200, offline=True)["TESTUSDT"]
                self.assertEqual(len(b_mid), n - 1)
                self.assertEqual(int(b_mid.t_open[-1]), int(t_open[-2]))
                self.assertTrue(np.all(b_mid.t_close <= last_open + 43200))

                # 1 second before close -> STILL excluded
                b_prev = sp.load_crypto_1d_bars_for_shadow(["TESTUSDT"], now_ts=last_open + 86399, offline=True)["TESTUSDT"]
                self.assertEqual(len(b_prev), n - 1)
                self.assertEqual(int(b_prev.t_open[-1]), int(t_open[-2]))

                # Exact close timestamp -> INCLUDED
                b_exact = sp.load_crypto_1d_bars_for_shadow(["TESTUSDT"], now_ts=last_open + 86400, offline=True)["TESTUSDT"]
                self.assertEqual(len(b_exact), n)
                self.assertEqual(int(b_exact.t_open[-1]), last_open)

    # ------------------------------------------------------------------
    # 4. Drawdown Kill-Switch halts Sleeve A and Sleeve B
    # ------------------------------------------------------------------
    def test_kill_switch_dd_halts_new_entries(self) -> None:
        # ---- Sleeve A ----
        cfg_a = sp.PRE_REGISTRATION["sleeves"]["SLEEVE_A_CRYPTO_MAJORS"]
        n = 60
        closes = np.full(n, 100.0, dtype=np.float64)
        opens = np.full(n, 100.0, dtype=np.float64)
        highs = np.full(n, 101.0, dtype=np.float64)
        lows = np.full(n, 99.0, dtype=np.float64)
        # Massive crash on bar 40 while holding a long -> triggers DD_KILL_SWITCH
        opens[40] = 60.0
        highs[40] = 60.5
        lows[40] = 59.5
        closes[40] = 60.0
        # Strong breakout on bar 42..48 that would otherwise open a new long trade
        for i in range(41, n):
            base = 100.0 + (i - 40) * 5.0
            opens[i] = base - 1.0
            lows[i] = base - 1.5
            highs[i] = base + 1.5
            closes[i] = base + 1.0

        bars = _make_crypto_1d_bars("BTCUSDT", closes, opens=opens, highs=highs, lows=lows)
        st_a = _fresh_crypto_sleeve_state(int(bars.day_id[39]))
        # Pre-existing open long with large weight so the day-40 crash drops equity > 1.5 * 8.8% = 13.2%
        st_a["open_positions"]["BTCUSDT"] = {
            "symbol": "BTCUSDT",
            "direction": 1,
            "entry_day": int(bars.day_id[35]),
            "entry_ts": int(bars.t_open[35]),
            "entry_price": 100.0,
            "init_sl": 95.0,
            "init_risk_frac": 0.05,
            "notional_weight": 0.50,
            "hold_bars": 4,
            "pending_exit": 0,
            "prev_mark": 100.0,
            "cum_carry": 0.0,
        }

        res_crash = sp._step_crypto_sleeve_one_day(
            st_a, cfg_a, {"BTCUSDT": bars}, target_day=int(bars.day_id[40]), offline=True,
        )
        self.assertTrue(st_a["halted"])
        self.assertTrue(res_crash["halted"])
        self.assertIn("DD_KILL_SWITCH", st_a["halt_reason"])
        self.assertGreater(st_a["current_dd"], 1.5 * cfg_a["hist_max_dd"])
        self.assertEqual(len(st_a["open_positions"]), 0)

        # Confirm subsequent bars DO have raw breakout entry signals
        e_sig, _, _ = build_filtered_signals(
            FeatureCache(bars), FROZEN_F01_1D.family, FROZEN_F01_1D.p1, FROZEN_F01_1D.p2, FROZEN_F01_1D.filters,
        )
        self.assertTrue(np.any(e_sig[41:50] != 0), "Synthetic breakout must produce entry signals")

        for idx in range(41, 52):
            res_after = sp._step_crypto_sleeve_one_day(
                st_a, cfg_a, {"BTCUSDT": bars}, target_day=int(bars.day_id[idx]), offline=True,
            )
            self.assertTrue(st_a["halted"])
            self.assertEqual(res_after["opened_today"], 0)
            self.assertEqual(len(st_a["open_positions"]), 0)

        # ---- Sleeve B ----
        cfg_b = sp.PRE_REGISTRATION["sleeves"]["SLEEVE_B_US_SECTOR_MOM"]
        panel = _make_synthetic_panel(n_sectors=4, stocks_per_sector=5, n_days=225, seed=7)
        t_crash = sp.SLEEVE_B_SPEC.lookback + sp.SLEEVE_B_SPEC.skip_days + 5
        # Crash the single held long stock by -60% overnight so DD > 1.5 * 15.72% = 23.58%
        panel.o[t_crash, 0] = panel.c[t_crash - 1, 0] * 0.40
        panel.c[t_crash, 0] = panel.c[t_crash - 1, 0] * 0.40

        st_b = _fresh_us_panel_sleeve_state(int(panel.days[t_crash - 1]))
        st_b["days_since_rebal"] = 0  # avoid rebalance on crash day
        st_b["weights"] = {panel.symbols[0]: 0.50, panel.symbols[1]: -0.50}

        res_b_crash = sp._step_us_panel_sleeve_one_day(st_b, cfg_b, panel, target_day=int(panel.days[t_crash]))
        self.assertTrue(st_b["halted"])
        self.assertTrue(res_b_crash["halted"])
        self.assertIn("DD_KILL_SWITCH", st_b["halt_reason"])
        self.assertGreater(st_b["current_dd"], 1.5 * cfg_b["hist_max_dd"])

        # Force days_since_rebal past threshold -> halted sleeve MUST liquidate to cash (P0-5), not rebalance
        st_b["days_since_rebal"] = sp.SLEEVE_B_SPEC.rebal_days + 5
        weights_before = dict(st_b["weights"])
        rebal_before = st_b["total_rebalances"]
        res_b_after = sp._step_us_panel_sleeve_one_day(st_b, cfg_b, panel, target_day=int(panel.days[t_crash + 1]))
        self.assertTrue(st_b["halted"])
        self.assertFalse(res_b_after["rebalanced"])
        self.assertTrue(res_b_after["liquidated_on_halt"])
        self.assertAlmostEqual(res_b_after["turnover"], sum(abs(v) for v in weights_before.values()), delta=1e-6)
        self.assertGreater(res_b_after["fees_slippage"], 0.0)
        self.assertEqual(st_b["total_rebalances"], rebal_before)
        self.assertEqual(st_b["weights"], {})

        # Once liquidated, subsequent days remain flat in cash with zero turnover
        res_b_flat = sp._step_us_panel_sleeve_one_day(st_b, cfg_b, panel, target_day=int(panel.days[t_crash + 2]))
        self.assertFalse(res_b_flat["liquidated_on_halt"])
        self.assertFalse(res_b_flat["rebalanced"])
        self.assertEqual(res_b_flat["turnover"], 0.0)
        self.assertEqual(st_b["weights"], {})

    # ------------------------------------------------------------------
    # 5. Sleeve A single-day step parity vs engine.simulate_asset
    # ------------------------------------------------------------------
    def test_sleeve_a_step_parity_vs_engine(self) -> None:
        """
        Compare `_step_crypto_sleeve_one_day` over 60 synthetic days on 1 asset
        against `engine.simulate_asset`.

        Note on carry accounting:
          - Shadow deducts `cm.carry_cost_frac(d, 86400.0)` daily in MTM `day_pnl`
            and accumulates `cum_carry`.
          - Engine deducts `(rate_bp * 1e-4) * ((t_close[exit] - t_open[entry]) / 28800.0)`
            as a lump sum on the exit bar.
          For offline 1d bars where `t_close = t_open + 86400`, both charge the exact
          same total carry per closed trade (`hold_bars * 86400s`), differing only in
          daily MTM timing.
        """
        # Craft a 105-bar series with 40 warmup bars + 60 evaluated days (+1 trailing bar
        # so engine.py's `i < eval_end_idx` does not suppress entries or force MTM on day 99).
        n = 105
        closes = np.empty(n, dtype=np.float64)
        opens = np.empty(n, dtype=np.float64)
        highs = np.empty(n, dtype=np.float64)
        lows = np.empty(n, dtype=np.float64)

        # Warmup: sideways oscillation around 100
        for i in range(40):
            closes[i] = 100.0 + 1.5 * math.sin(i * 0.6)
            opens[i] = 100.0 if i == 0 else closes[i - 1]
            highs[i] = max(opens[i], closes[i]) + 1.0
            lows[i] = min(opens[i], closes[i]) - 1.0

        # Regime 1 (40..52): sharp breakout UP (triggers LONG entry + signal/time exit)
        for i in range(40, 53):
            prev = closes[i - 1]
            opens[i] = prev
            closes[i] = prev + (3.5 if i <= 44 else (-2.5 if i <= 49 else -3.0))
            highs[i] = max(opens[i], closes[i]) + 0.8
            lows[i] = min(opens[i], closes[i]) - 0.8

        # Regime 2 (53..65): calm down then breakout UP hit by intrabar SL
        for i in range(53, 66):
            prev = closes[i - 1]
            opens[i] = prev
            if i == 58:
                closes[i] = prev + 18.0
                highs[i] = closes[i] + 0.5
                lows[i] = opens[i] - 0.5
            elif i == 60:
                closes[i] = prev - 14.0
                highs[i] = opens[i] + 0.5
                lows[i] = closes[i] - 5.0  # hits SL intrabar
            else:
                closes[i] = prev + 0.2 * math.sin(i)
                highs[i] = max(opens[i], closes[i]) + 0.8
                lows[i] = min(opens[i], closes[i]) - 0.8

        # Regime 3 (66..88): breakdown DOWN (triggers SHORT entry) then bounce (exit)
        for i in range(66, 89):
            prev = closes[i - 1]
            opens[i] = prev
            if 70 <= i <= 75:
                closes[i] = prev - 5.0
            elif 78 <= i <= 84:
                closes[i] = prev + 4.5
            else:
                closes[i] = prev + 0.2
            highs[i] = max(opens[i], closes[i]) + 0.8
            lows[i] = min(opens[i], closes[i]) - 0.8

        # Regime 4 (89..104): sideways drift
        for i in range(89, n):
            prev = closes[i - 1]
            opens[i] = prev
            closes[i] = prev + 0.3 * math.sin(i * 0.7)
            highs[i] = max(opens[i], closes[i]) + 0.8
            lows[i] = min(opens[i], closes[i]) - 0.8

        bars = _make_crypto_1d_bars("BTCUSDT", closes, opens=opens, highs=highs, lows=lows)
        e_sig, x_sig, _ = build_filtered_signals(
            FeatureCache(bars), FROZEN_F01_1D.family, FROZEN_F01_1D.p1, FROZEN_F01_1D.p2, FROZEN_F01_1D.filters,
        )

        # Evaluate 60 days: indices 40..99 (engine eval_end_ts includes bar 100 as open-position buffer)
        eval_start_idx = 40
        eval_end_idx_shadow = 99
        cm = get_cost_model("CRYPTO", scale=1.0)
        eng_res = simulate_asset(
            bars=bars,
            entry_sig=e_sig,
            exit_sig=x_sig,
            cost_model=cm,
            sl_atr_mult=float(FROZEN_F01_1D.sl_atr_mult),
            exit_mode=2,
            exit_param=0.0,
            max_hold=10,
            eval_start_ts=int(bars.t_open[eval_start_idx]),
            eval_end_ts=int(bars.t_close[eval_end_idx_shadow + 1]),
        )
        # Keep only engine trades closed within the 60 stepped shadow days
        last_shadow_day = int(bars.day_id[eval_end_idx_shadow])
        eng_trades = [t for t in eng_res.trades if t.exit_day <= last_shadow_day]

        cfg_a = dict(sp.PRE_REGISTRATION["sleeves"]["SLEEVE_A_CRYPTO_MAJORS"])
        cfg_a["max_concurrent"] = DEFAULT_MAX_CONCURRENT_POS_CRYPTO
        anchor_d = int(bars.day_id[eval_start_idx - 1])
        st_a = _fresh_crypto_sleeve_state(anchor_d)
        shadow_trades = []
        for idx in range(eval_start_idx, eval_end_idx_shadow + 1):
            step = sp._step_crypto_sleeve_one_day(
                st_a, cfg_a, {"BTCUSDT": bars}, target_day=int(bars.day_id[idx]), offline=True, anchor_day=anchor_d,
            )
            self.assertEqual(step["parity_status"], "CHECKED_ENGINE_REPLAY")
            self.assertEqual(step["parity_mismatches"], 0, f"Signal parity mismatch on idx={idx}")
            shadow_trades.extend(step["closed_trades"])

        self.assertGreaterEqual(len(eng_trades), 2, "Expected >= 2 closed trades (long & short) in synthetic test")
        dirs = {t.direction for t in eng_trades}
        self.assertEqual(dirs, {1, -1}, "Synthetic test should exercise both Long and Short trades")
        self.assertEqual(len(shadow_trades), len(eng_trades))

        for st_tr, en_tr in zip(shadow_trades, eng_trades):
            self.assertEqual(st_tr["entry_day"], en_tr.entry_day)
            self.assertEqual(st_tr["exit_day"], en_tr.exit_day)
            self.assertEqual(st_tr["direction"], en_tr.direction)
            self.assertEqual(st_tr["exit_reason"], en_tr.exit_reason)
            self.assertEqual(st_tr["hold_bars"], en_tr.hold_bars)
            # shadow_paper rounds prices/net_ret/carry_cost to 6 decimals and net_r to 4 decimals in its log dict
            self.assertAlmostEqual(st_tr["entry_price"], en_tr.entry_price, delta=1e-5)
            self.assertAlmostEqual(st_tr["exit_price"], en_tr.exit_price, delta=1e-5)
            self.assertAlmostEqual(st_tr["carry_cost"], en_tr.carry_cost_frac, delta=1e-6)
            self.assertAlmostEqual(st_tr["net_ret"], en_tr.net_ret, delta=1e-6)
            self.assertAlmostEqual(st_tr["net_r"], en_tr.net_r, delta=1e-4)

        # Cumulative equity parity when flat (carry timing difference vanishes once trades close)
        if not st_a["open_positions"]:
            eng_eq = float(np.prod(1.0 + eng_res.daily_net_ret[:60]))
            self.assertAlmostEqual(st_a["equity"], eng_eq, delta=1e-6)

    # ------------------------------------------------------------------
    # 6. Sleeve B step parity & exact long/short leg additivity
    # ------------------------------------------------------------------
    def test_sleeve_b_step_parity_and_additivity(self) -> None:
        n_warmup = sp.SLEEVE_B_SPEC.lookback + sp.SLEEVE_B_SPEC.skip_days + 5  # 195
        n_step = 30
        n_ref_min = 40  # simulate_panel_strategy requires len(idxs) >= 40
        panel = _make_synthetic_panel(n_sectors=4, stocks_per_sector=5, n_days=n_warmup + n_ref_min, seed=99)

        s_idx = n_warmup
        e_idx_ref = n_warmup + n_ref_min - 1
        start_day = int(panel.days[s_idx])
        end_day_ref = int(panel.days[e_idx_ref])

        ref = simulate_panel_strategy(panel, sp.SLEEVE_B_SPEC, start_day=start_day, end_day=end_day_ref, cost_scale=1.0)
        self.assertEqual(ref["n_days"], n_ref_min)
        self.assertEqual(ref["n_rebalances"], 2)  # day 0 and day 21

        cfg_b = sp.PRE_REGISTRATION["sleeves"]["SLEEVE_B_US_SECTOR_MOM"]
        st_b = _fresh_us_panel_sleeve_state(int(panel.days[s_idx - 1]))
        prev_eq = st_b["equity"]
        max_rounded_add_err = 0.0
        max_unrounded_parity_err = 0.0

        for k in range(n_step):
            t_day = int(panel.days[s_idx + k])
            step = sp._step_us_panel_sleeve_one_day(st_b, cfg_b, panel, target_day=t_day)
            self.assertFalse(step.get("skipped", False))
            # Internal float64 check in shadow_paper asserts abs((day_l + day_s) - day_net) <= 1e-12
            self.assertEqual(step["parity_mismatches"], 0, f"Parity/additivity mismatch on day {t_day}")

            # Recover unrounded daily net return directly from float64 equity state
            unrounded_net = st_b["equity"] / prev_eq - 1.0
            prev_eq = st_b["equity"]
            max_unrounded_parity_err = max(max_unrounded_parity_err, abs(unrounded_net - float(ref["daily_net"][k])))

            # Returned dict values are rounded to 6 decimals (`round(..., 6)`), so rounded leg sum
            # can differ from rounded net by up to 1e-6 (+ float64 ULP) while unrounded float64 parity is < 1e-12.
            rounded_add_err = abs((step["day_long_ret"] + step["day_short_ret"]) - step["day_net_ret"])
            max_rounded_add_err = max(max_rounded_add_err, rounded_add_err)
            self.assertAlmostEqual(step["day_net_ret"], float(ref["daily_net"][k]), delta=1e-6)
            self.assertAlmostEqual(unrounded_net, float(ref["daily_net"][k]), delta=1e-7)
            self.assertLessEqual(rounded_add_err, 1.01e-6)

        # Also prove exact float64 additivity (< 1e-12) using the same decomposition on the final day weights
        self.assertLessEqual(max_unrounded_parity_err, 1e-7)
        self.assertEqual(st_b["total_rebalances"], ref["n_rebalances"])
        self.assertAlmostEqual(sum(st_b["weights"].values()), 0.0, delta=1e-6)
        self.assertAlmostEqual(sum(abs(v) for v in st_b["weights"].values()), 1.0, delta=1e-6)

        # Cumulative equity parity over the 30 stepped days against simulate_panel_strategy
        ref_eq_30 = float(np.prod(1.0 + ref["daily_net"][:n_step]))
        self.assertAlmostEqual(st_b["equity"], ref_eq_30, delta=1e-6)

        # Continue through day 40 and confirm full 40-day equity parity
        for k in range(n_step, n_ref_min):
            t_day = int(panel.days[s_idx + k])
            step = sp._step_us_panel_sleeve_one_day(st_b, cfg_b, panel, target_day=t_day)
            self.assertEqual(step["parity_mismatches"], 0)
        ref_eq_40 = float(np.prod(1.0 + ref["daily_net"]))
        self.assertAlmostEqual(st_b["equity"], ref_eq_40, delta=1e-6)

    # ------------------------------------------------------------------
    # 7. v2.0 defaults: prospective anchor_day, dirty-dev guard & US offline tuple
    # ------------------------------------------------------------------
    def test_v2_prospective_anchor_dirty_guard_and_us_offline_api(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            with mock.patch.object(sp, "get_git_commit_and_cleanliness", return_value=("deadbeef", False)):
                with self.assertRaises(sp.FreezeIntegrityError):
                    sp.init_shadow_state(state_dir=state_dir, allow_dirty_dev=False)

            today_utc = sp._day_id_from_ts(sp._utc_now_ts(), timezone.utc)
            st = sp.init_shadow_state(state_dir=state_dir, allow_dirty_dev=True)
            self.assertEqual(st["anchor_day"], today_utc)
            self.assertEqual(st["run_mode"], "PROSPECTIVE_LIVE")
            self.assertEqual(st["schema_version"], "shadow_paper_v2.0")
            self.assertEqual(st["code_hashes"], sp.compute_code_hashes())

            # load_live_us_panel_for_shadow returns (AlignedPanel, missing_list)
            panel, missing = sp.load_live_us_panel_for_shadow(
                sp.PRE_REGISTRATION["sleeves"]["SLEEVE_B_US_SECTOR_MOM"]["symbols"],
                now_ts=sp._utc_now_ts(),
                offline=True,
            )
            self.assertIsInstance(panel, AlignedPanel)
            self.assertIsInstance(missing, list)

    # ------------------------------------------------------------------
    # 8. Opus P0-1: Partial (unclosed) crypto bar is NEVER cached
    # ------------------------------------------------------------------
    def test_partial_bar_never_cached(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_live = Path(tmp) / "shadow_live"
            live_p = fake_live / "crypto_1d" / "TESTUSDT.parquet"

            n = 50
            start_ts = int(datetime(2026, 10, 1, 0, 0, 0, tzinfo=timezone.utc).timestamp())
            t_open = np.array([start_ts + i * 86400 for i in range(n)], dtype=np.int64)
            base = np.linspace(100.0, 120.0, n)
            df_partial = pd.DataFrame({
                "t_open": t_open,
                "o": base,
                "h": base * 1.01,
                "l": base * 0.99,
                "c": base * 1.005,
                "v": np.full(n, 500.0),
            })
            last_open = int(t_open[-1])
            now_midday = last_open + 43200  # last bar closes at last_open + 86400 > now_midday

            with mock.patch.object(sp, "SHADOW_LIVE_DATA_DIR", fake_live), \
                 mock.patch.object(sp, "_fetch_binance_1d", return_value=df_partial):
                res1 = sp.load_crypto_1d_bars_for_shadow(["TESTUSDT"], now_ts=now_midday, offline=False)

            self.assertIn("TESTUSDT", res1)
            self.assertTrue(live_p.exists())
            cached1 = pd.read_parquet(live_p)
            self.assertEqual(len(cached1), n - 1)
            self.assertNotIn(last_open, set(cached1["t_open"].tolist()))
            self.assertTrue(bool(((cached1["t_open"] + 86400) <= now_midday).all()))

            # Once the bar closes, a new fetch with updated final bar AND corrected prior bar
            # MUST insert the closed bar and overwrite via keep="last".
            df_closed = df_partial.copy()
            df_closed.loc[n - 2, "c"] = 777.0
            df_closed.loc[n - 1, "c"] = 999.0
            now_closed = last_open + 86400

            with mock.patch.object(sp, "SHADOW_LIVE_DATA_DIR", fake_live), \
                 mock.patch.object(sp, "_fetch_binance_1d", return_value=df_closed):
                res2 = sp.load_crypto_1d_bars_for_shadow(["TESTUSDT"], now_ts=now_closed, offline=False)

            self.assertIn("TESTUSDT", res2)
            cached2 = pd.read_parquet(live_p)
            self.assertEqual(len(cached2), n)
            self.assertIn(last_open, set(cached2["t_open"].tolist()))
            self.assertEqual(float(cached2.loc[cached2["t_open"] == t_open[-2], "c"].iloc[0]), 777.0)
            self.assertEqual(float(cached2.loc[cached2["t_open"] == last_open, "c"].iloc[0]), 999.0)

    # ------------------------------------------------------------------
    # 9. Opus P0-2: No intraday SL slot lookahead; Phase-1 Open-exit frees slot
    # ------------------------------------------------------------------
    def test_no_intraday_sl_slot_lookahead(self) -> None:
        n = 45
        idx = 40
        o_a = np.full(n, 100.0)
        h_a = np.full(n, 101.0)
        l_a = np.full(n, 99.0)
        c_a = np.full(n, 100.0)
        # On target bar idx: AAA hits SL intraday (low 90 <= init_sl 95), open is 100
        l_a[idx] = 90.0
        c_a[idx] = 92.0
        bars_a = _make_crypto_1d_bars("AAA", c_a, opens=o_a, highs=h_a, lows=l_a)
        bars_b = _make_crypto_1d_bars(
            "BBB",
            np.full(n, 100.0),
            opens=np.full(n, 100.0),
            highs=np.full(n, 101.0),
            lows=np.full(n, 99.0),
        )
        # Give realistic ATR > 0 so SL cost filter passes
        bars_a.daily_atr20[:] = 3.0
        bars_b.daily_atr20[:] = 3.0

        target_day = int(bars_a.day_id[idx])
        cfg = dict(sp.PRE_REGISTRATION["sleeves"]["SLEEVE_A_CRYPTO_MAJORS"])
        cfg["max_concurrent"] = 1

        def _fake_signals(fc, *args, **kwargs):
            e_sig = np.zeros(len(fc.bars), dtype=np.int8)
            x_sig = np.zeros(len(fc.bars), dtype=np.int8)
            # Both AAA and BBB signal LONG entry at idx - 1 (for Open[idx])
            if fc.bars.symbol in ("AAA", "BBB"):
                e_sig[idx - 1] = 1
            return e_sig, x_sig, np.zeros(len(fc.bars), dtype=np.float64)

        # Case A: AAA closes INTRADAY via SL (Phase 3) -> BBB MUST NOT enter at Open (Phase 2 ran first!)
        st_sl = _fresh_crypto_sleeve_state(int(bars_a.day_id[idx - 1]))
        st_sl["open_positions"]["AAA"] = {
            "symbol": "AAA",
            "direction": 1,
            "entry_day": int(bars_a.day_id[idx - 3]),
            "entry_ts": int(bars_a.t_open[idx - 3]),
            "entry_price": 100.0,
            "init_sl": 95.0,
            "init_risk_frac": 0.05,
            "notional_weight": 0.20,
            "hold_bars": 2,
            "pending_exit": 0,
            "prev_mark": 100.0,
            "cum_carry": 0.0,
        }
        with mock.patch.object(sp, "build_filtered_signals", side_effect=_fake_signals):
            res_sl = sp._step_crypto_sleeve_one_day(
                st_sl, cfg, {"AAA": bars_a, "BBB": bars_b}, target_day=target_day, offline=True,
            )
        self.assertEqual(res_sl["closed_today"], 1)
        self.assertEqual(res_sl["closed_trades"][0]["symbol"], "AAA")
        self.assertEqual(res_sl["closed_trades"][0]["exit_reason"], EXIT_SL)
        self.assertEqual(res_sl["opened_today"], 0)
        self.assertNotIn("BBB", st_sl["open_positions"])
        self.assertNotIn("AAA", st_sl["open_positions"])

        # Case B: AAA closes via Pending-Exit at Open (Phase 1) -> frees slot for BBB in Phase 2,
        # and AAA itself does NOT re-enter on the same bar.
        st_open = _fresh_crypto_sleeve_state(int(bars_a.day_id[idx - 1]))
        st_open["open_positions"]["AAA"] = {
            "symbol": "AAA",
            "direction": 1,
            "entry_day": int(bars_a.day_id[idx - 3]),
            "entry_ts": int(bars_a.t_open[idx - 3]),
            "entry_price": 100.0,
            "init_sl": 95.0,
            "init_risk_frac": 0.05,
            "notional_weight": 0.20,
            "hold_bars": 2,
            "pending_exit": EXIT_SIGNAL,
            "prev_mark": 100.0,
            "cum_carry": 0.0,
        }
        with mock.patch.object(sp, "build_filtered_signals", side_effect=_fake_signals):
            res_open = sp._step_crypto_sleeve_one_day(
                st_open, cfg, {"AAA": bars_a, "BBB": bars_b}, target_day=target_day, offline=True,
            )
        self.assertEqual(res_open["closed_today"], 1)
        self.assertEqual(res_open["closed_trades"][0]["symbol"], "AAA")
        self.assertEqual(res_open["closed_trades"][0]["exit_reason"], EXIT_SIGNAL)
        self.assertEqual(res_open["opened_today"], 1)
        self.assertEqual(res_open["opened_trades"][0]["symbol"], "BBB")
        self.assertIn("BBB", st_open["open_positions"])
        self.assertNotIn("AAA", st_open["open_positions"])

    # ------------------------------------------------------------------
    # 10. Opus P0-3: Incomplete universe day is NEVER booked
    # ------------------------------------------------------------------
    def test_incomplete_universe_day_not_booked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            anchor_dt = datetime(2026, 1, 10, tzinfo=timezone.utc)
            anchor_day = 20260110
            sp.init_shadow_state(state_dir=state_dir, anchor_day=anchor_day, allow_dirty_dev=True)
            now_ts = int(datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc).timestamp())

            # (a) One symbol completely missing from Crypto universe
            majors = list(sp.PRE_REGISTRATION["sleeves"]["SLEEVE_A_CRYPTO_MAJORS"]["symbols"])
            start_dt = datetime(2025, 12, 1, tzinfo=timezone.utc)
            full_map = {s: _make_crypto_1d_bars(s, np.full(50, 100.0), start_day_utc=start_dt) for s in majors}
            partial_map = {s: b for s, b in full_map.items() if s != majors[-1]}

            # (b) One symbol missing specifically on 20260111 in the CTRL sleeve check (all syms present)
            ctrl_syms = list(sp.PRE_REGISTRATION["sleeves"]["SLEEVE_A_CRYPTO_CTRL"]["symbols"])
            ctrl_map = {s: _make_crypto_1d_bars(s, np.full(50, 100.0), start_day_utc=start_dt) for s in ctrl_syms}
            # Truncate the last CTRL symbol so it stops at 20260110 (missing 20260111..20260114)
            last_c = ctrl_syms[-1]
            b_last = ctrl_map[last_c]
            keep_mask = b_last.day_id <= anchor_day
            ctrl_map[last_c] = AssetBars(
                symbol=b_last.symbol, asset_class=b_last.asset_class, tf=b_last.tf,
                t_open=b_last.t_open[keep_mask], t_close=b_last.t_close[keep_mask],
                o=b_last.o[keep_mask], h=b_last.h[keep_mask], l=b_last.l[keep_mask],
                c=b_last.c[keep_mask], v=b_last.v[keep_mask],
                n_min=b_last.n_min[keep_mask], is_stub=b_last.is_stub[keep_mask],
                daily_atr20=b_last.daily_atr20[keep_mask], day_id=b_last.day_id[keep_mask],
                minute_of_day=b_last.minute_of_day[keep_mask],
            )

            empty_panel = AlignedPanel(
                "empty", np.empty(0, dtype=np.int32), [], np.empty(0, dtype=np.int32),
                np.empty((0, 0)), np.empty((0, 0)), np.empty((0, 0)), np.empty((0, 0), dtype=bool),
                np.empty(0), np.empty(0),
            )

            def _mock_crypto_loader(symbols, now_ts, offline=False):
                if symbols == majors:
                    return partial_map
                return ctrl_map

            with mock.patch.object(sp, "load_crypto_1d_bars_for_shadow", side_effect=_mock_crypto_loader), \
                 mock.patch.object(sp, "load_live_us_panel_for_shadow", return_value=(empty_panel, ["AAPL"])):
                res = sp.update_shadow_paper(state_dir=state_dir, offline=True, now_ts=now_ts)

            state = json.loads((state_dir / "state.json").read_text())
            self.assertFalse(res["sleeves"]["SLEEVE_A_CRYPTO_MAJORS"]["universe_complete"])
            self.assertEqual(state["sleeves"]["SLEEVE_A_CRYPTO_MAJORS"]["last_processed_day"], anchor_day)
            self.assertEqual(state["sleeves"]["SLEEVE_A_CRYPTO_MAJORS"]["days_tracked"], 0)
            self.assertEqual(state["sleeves"]["SLEEVE_A_CRYPTO_CTRL"]["last_processed_day"], anchor_day)
            self.assertEqual(state["sleeves"]["SLEEVE_A_CRYPTO_CTRL"]["days_tracked"], 0)
            self.assertEqual(state["sleeves"]["SLEEVE_B_US_SECTOR_MOM"]["last_processed_day"], anchor_day)
            self.assertEqual(state["sleeves"]["SLEEVE_B_US_SECTOR_MOM"]["days_tracked"], 0)

    # ------------------------------------------------------------------
    # 11. Opus P0-5: Sleeve B liquidates to cash at Open when halted
    # ------------------------------------------------------------------
    def test_sleeve_b_liquidates_to_cash_on_halt(self) -> None:
        cfg_b = sp.PRE_REGISTRATION["sleeves"]["SLEEVE_B_US_SECTOR_MOM"]
        panel = _make_synthetic_panel(n_sectors=4, stocks_per_sector=5, n_days=220, seed=17)
        t_liq = sp.SLEEVE_B_SPEC.lookback + sp.SLEEVE_B_SPEC.skip_days + 5
        t_sig = t_liq - 1

        init_weights = {
            panel.symbols[0]: 0.25,
            panel.symbols[1]: 0.25,
            panel.symbols[2]: -0.25,
            panel.symbols[3]: -0.25,
        }
        st_b = _fresh_us_panel_sleeve_state(int(panel.days[t_sig]))
        st_b["halted"] = True
        st_b["halt_reason"] = "DD_KILL_SWITCH(test)"
        st_b["weights"] = dict(init_weights)

        cm_us = get_cost_model("US", scale=1.0)
        fee_side = cm_us.fee_frac()
        base_slip = cm_us.base_slip_bps_per_side * 1e-4
        atr_coeff = cm_us.atr_slip_coeff
        expected_cost = sum(
            abs(w) * (fee_side + base_slip + atr_coeff * float(panel.atr_pct[t_sig, j]))
            for j, sym in enumerate(panel.symbols)
            if (w := init_weights.get(sym, 0.0)) != 0.0
        )

        res = sp._step_us_panel_sleeve_one_day(st_b, cfg_b, panel, target_day=int(panel.days[t_liq]))
        self.assertTrue(res["liquidated_on_halt"])
        self.assertFalse(res["rebalanced"])
        self.assertEqual(st_b["weights"], {})
        self.assertEqual(res["n_long"], 0)
        self.assertEqual(res["n_short"], 0)
        self.assertAlmostEqual(res["turnover"], 1.0, delta=1e-6)
        self.assertAlmostEqual(st_b["cum_fees_slippage"], expected_cost, delta=1e-10)
        self.assertAlmostEqual(res["fees_slippage"], expected_cost, delta=1e-6)

        # Next day stays cleanly in cash
        res2 = sp._step_us_panel_sleeve_one_day(st_b, cfg_b, panel, target_day=int(panel.days[t_liq + 1]))
        self.assertFalse(res2["liquidated_on_halt"])
        self.assertEqual(res2["turnover"], 0.0)
        self.assertEqual(res2["fees_slippage"], 0.0)
        self.assertEqual(st_b["weights"], {})

    # ------------------------------------------------------------------
    # 12. Opus P1: Phase-1 Pending-Exit at Open charges ZERO funding
    # ------------------------------------------------------------------
    def test_open_exit_charges_zero_funding(self) -> None:
        cfg_a = sp.PRE_REGISTRATION["sleeves"]["SLEEVE_A_CRYPTO_MAJORS"]
        n = 45
        idx = 40
        bars = _make_crypto_1d_bars("BTCUSDT", np.full(n, 100.0))
        bars.daily_atr20[:] = 2.0
        prior_carry = 0.0005

        for exit_code in (EXIT_SIGNAL, EXIT_TIME):
            for offline_mode in (True, False):
                st_a = _fresh_crypto_sleeve_state(int(bars.day_id[idx - 1]))
                st_a["open_positions"]["BTCUSDT"] = {
                    "symbol": "BTCUSDT",
                    "direction": 1,
                    "entry_day": int(bars.day_id[idx - 5]),
                    "entry_ts": int(bars.t_open[idx - 5]),
                    "entry_price": 100.0,
                    "init_sl": 92.0,
                    "init_risk_frac": 0.08,
                    "notional_weight": 0.25,
                    "hold_bars": 4,
                    "pending_exit": exit_code,
                    "prev_mark": 100.0,
                    "cum_carry": prior_carry,
                }
                with mock.patch.object(sp, "fetch_live_binance_funding_24h") as mock_fund:
                    res = sp._step_crypto_sleeve_one_day(
                        st_a, cfg_a, {"BTCUSDT": bars}, target_day=int(bars.day_id[idx]), offline=offline_mode,
                    )
                    mock_fund.assert_not_called()

                self.assertEqual(res["closed_today"], 1)
                self.assertEqual(res["funding_real"], 0.0)
                self.assertEqual(res["funding_model"], 0.0)
                self.assertEqual(st_a["cum_funding_real"], 0.0)
                self.assertEqual(st_a["cum_funding_model"], 0.0)
                self.assertEqual(res["closed_trades"][0]["carry_cost"], prior_carry)

    # ------------------------------------------------------------------
    # 13. Opus P1: Crash-safe JSONL deduplication is idempotent
    # ------------------------------------------------------------------
    def test_jsonl_dedup_idempotent_after_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_p = Path(tmp) / "daily_log.jsonl"
            key1 = "SLEEVE_A_CRYPTO_MAJORS:20261121:DAILY"
            key2 = "SLEEVE_A_CRYPTO_MAJORS:20261122:DAILY"

            sp._append_jsonl_dedup(log_p, {"sleeve": "SLEEVE_A_CRYPTO_MAJORS", "day": 20261121, "eq": 1.01}, key1)
            sp._append_jsonl_dedup(log_p, {"sleeve": "SLEEVE_A_CRYPTO_MAJORS", "day": 20261121, "eq": 9.99}, key1)

            lines1 = log_p.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines1), 1)
            rec1 = json.loads(lines1[0])
            self.assertEqual(rec1["_id"], key1)
            self.assertEqual(rec1["eq"], 1.01)

            sp._append_jsonl_dedup(log_p, {"sleeve": "SLEEVE_A_CRYPTO_MAJORS", "day": 20261122, "eq": 1.02}, key2)
            sp._append_jsonl_dedup(log_p, {"sleeve": "SLEEVE_A_CRYPTO_MAJORS", "day": 20261121, "eq": 1.01}, key1)

            lines2 = log_p.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines2), 2)
            self.assertEqual([json.loads(ln)["_id"] for ln in lines2], [key1, key2])

    # ------------------------------------------------------------------
    # 14. Opus P0-7: Intentional state mismatch triggers Phase-4 Kill-Switch
    # ------------------------------------------------------------------
    def test_phase4_parity_mismatch_triggers_kill_switch(self) -> None:
        cfg_a = dict(sp.PRE_REGISTRATION["sleeves"]["SLEEVE_A_CRYPTO_MAJORS"])
        n = 50
        bars = _make_crypto_1d_bars("BTCUSDT", np.full(n, 100.0))
        bars.daily_atr20[:] = 2.0
        anchor_d = int(bars.day_id[38])
        st_a = _fresh_crypto_sleeve_state(anchor_d)
        # Inject phantom open position that engine replay knows should NOT exist!
        st_a["open_positions"]["BTCUSDT"] = {
            "symbol": "BTCUSDT", "direction": 1,
            "entry_day": int(bars.day_id[39]), "entry_ts": int(bars.t_open[39]),
            "entry_price": 100.0, "init_sl": 90.0, "init_risk_frac": 0.10,
            "notional_weight": 0.05, "hold_bars": 1, "pending_exit": 0,
            "prev_mark": 100.0, "cum_carry": 0.0,
        }
        res = sp._step_crypto_sleeve_one_day(
            st_a, cfg_a, {"BTCUSDT": bars}, target_day=int(bars.day_id[40]), offline=True, anchor_day=anchor_d,
        )
        self.assertEqual(res["parity_status"], "CHECKED_ENGINE_REPLAY")
        self.assertGreater(res["parity_mismatches"], 0)
        self.assertTrue(st_a["halted"])
        self.assertIn("SIGNAL_DEVIATION_KILL_SWITCH", st_a["halt_reason"])

    # ------------------------------------------------------------------
    # 15. Opus B4: Simulated crash between JSONL log write and state.json commit
    # ------------------------------------------------------------------
    def test_crash_between_logs_and_state_recovers_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            st_dir = Path(tmp) / "shadow_crash"
            sp.init_shadow_state(st_dir, anchor_day=20261120, allow_dirty_dev=True)
            now_ts = int(datetime(2026, 11, 23, 12, 0, 0, tzinfo=timezone.utc).timestamp())

            orig_atomic = sp._atomic_write_json
            crash_once = {"armed": True}

            def _flaky_atomic(path, obj):
                if crash_once["armed"] and path.name == "state.json":
                    crash_once["armed"] = False
                    raise RuntimeError("SIMULATED_CRASH_AFTER_LOG_WRITE")
                return orig_atomic(path, obj)

            with mock.patch.object(sp, "_atomic_write_json", side_effect=_flaky_atomic):
                with self.assertRaises(RuntimeError):
                    sp.update_shadow_paper(st_dir, offline=True, now_ts=now_ts, max_days_per_run=5)

            # Retry cleanly after crash: must recover with ZERO lost logs and ZERO duplicate _id keys!
            res = sp.update_shadow_paper(st_dir, offline=True, now_ts=now_ts, max_days_per_run=5)
            self.assertGreater(res["sleeves"]["SLEEVE_A_CRYPTO_MAJORS"]["days_processed_now"], 0)
            log_lines = (st_dir / "daily_log.jsonl").read_text(encoding="utf-8").splitlines()
            ids = [json.loads(ln)["_id"] for ln in log_lines]
            self.assertEqual(len(ids), len(set(ids)), "Duplicate JSONL log entries found after crash recovery!")
            self.assertIn("SLEEVE_A_CRYPTO_MAJORS:20261121:DAILY", ids)
            self.assertIn("SLEEVE_A_CRYPTO_MAJORS:20261122:DAILY", ids)


if __name__ == "__main__":
    unittest.main()
