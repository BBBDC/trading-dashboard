"""
Comprehensive, strict unit test suite for strategy_evo_lab v2.0 (Opus Audit §6.9 & §6.11).

Run with:
    /home/admin/trading/.venv/bin/python -m unittest discover -s /home/admin/trading/strategy_evo_lab/tests -v
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from strategy_evo_lab.colab_dispatcher import load_bundle_npz, save_bundle_npz
from strategy_evo_lab.config import (
    SCHEDULES,
    US_30_SYMBOLS,
    get_cost_model,
    get_equal_sector_weights,
)
from strategy_evo_lab.data_loader import AssetBars, MarketBundle, build_market_bundle
from strategy_evo_lab.engine import (
    EXIT_MTM,
    EXIT_SL,
    EXIT_TP,
    EXIT_TRAIL,
    TradeRecord,
    reference_simulate_asset,
    simulate_asset,
)
from strategy_evo_lab.evolution import run_map_elites_fold
from strategy_evo_lab.genome import FAMILY_GRIDS, StrategyGenome
from strategy_evo_lab.indicators import (
    adx_wilder_np,
    align_htf_by_close_time,
    atr_wilder_np,
    ema_np,
    rolling_max_prev_np,
    rolling_median_np,
    rolling_min_prev_np,
    rolling_percentile_rank_np,
    rolling_std_np,
    rsi_wilder_np,
    sma_np,
    sma_safe,
    true_range_np,
)
from strategy_evo_lab.metrics import Episode, cluster_episodes, random_thinning_test
from strategy_evo_lab.strategies import (
    FAMILIES_ALL,
    FAMILIES_SWING,
    FILTER_MENU,
    FeatureCache,
    build_filtered_signals,
    compute_filter_mask,
    compute_raw_family_signals,
)


def _make_synthetic_bars(
    symbol: str = "SYNTH",
    asset_class: str = "US",
    tf: str = "1h",
    n: int = 400,
    seed: int = 42,
    start_ts: int = 1_577_836_800,  # 2020-01-01 00:00:00 UTC
    bar_sec: int = 3600,
    bars_per_day: int = 6,
    base_price: float = 100.0,
) -> AssetBars:
    """Create realistic synthetic OHLCV bars with valid intraday NY-like minute_of_day."""
    rng = np.random.default_rng(seed)
    rets = rng.normal(0.0002, 0.015, size=n)
    c = base_price * np.exp(np.cumsum(rets))
    o = np.empty(n, dtype=np.float64)
    o[0] = base_price
    o[1:] = c[:-1] * (1.0 + rng.normal(0.0, 0.003, size=n - 1))
    spread = np.abs(rng.normal(0.008, 0.004, size=n)) * np.maximum(o, c)
    h = np.maximum(o, c) + spread
    l = np.maximum(0.01, np.minimum(o, c) - spread)
    v = rng.uniform(1000.0, 10000.0, size=n)

    t_open = np.arange(n, dtype=np.int64) * bar_sec + start_ts
    t_close = t_open + bar_sec
    n_min = np.full(n, max(1, bar_sec // 60), dtype=np.int32)
    is_stub = np.zeros(n, dtype=bool)
    daily_atr20 = atr_wilder_np(h, l, c, 20)

    # Deterministic calendar fields
    day_id = np.empty(n, dtype=np.int32)
    mod = np.empty(n, dtype=np.int32)
    for i in range(n):
        d_idx = i // bars_per_day
        b_in_day = i % bars_per_day
        dt = datetime.fromtimestamp(start_ts + d_idx * 86400, tz=timezone.utc)
        day_id[i] = dt.year * 10000 + dt.month * 100 + dt.day
        mod[i] = 570 + b_in_day * max(1, bar_sec // 60)  # Starts 09:30 (570 min)

    return AssetBars(
        symbol=symbol,
        asset_class=asset_class,
        tf=tf,
        t_open=t_open,
        t_close=t_close,
        o=o,
        h=h,
        l=l,
        c=c,
        v=v,
        n_min=n_min,
        is_stub=is_stub,
        daily_atr20=daily_atr20,
        day_id=day_id,
        minute_of_day=mod,
    )


def _make_manual_bars(
    o: list[float],
    h: list[float],
    l: list[float],
    c: list[float],
    daily_atr: list[float],
    asset_class: str = "US",
    tf: str = "1d",
    bar_sec: int = 86400,
    start_ts: int = 1_577_836_800,
    mod: list[int] | None = None,
) -> AssetBars:
    n = len(c)
    t_open = np.arange(n, dtype=np.int64) * bar_sec + start_ts
    t_close = t_open + bar_sec
    day_id = np.empty(n, dtype=np.int32)
    for i in range(n):
        dt = datetime.fromtimestamp(int(t_open[i]), tz=timezone.utc)
        day_id[i] = dt.year * 10000 + dt.month * 100 + dt.day
    mod_arr = (
        np.array(mod, dtype=np.int32)
        if mod is not None
        else np.full(n, 600, dtype=np.int32)
    )
    return AssetBars(
        symbol="MANUAL",
        asset_class=asset_class,
        tf=tf,
        t_open=t_open,
        t_close=t_close,
        o=np.array(o, dtype=np.float64),
        h=np.array(h, dtype=np.float64),
        l=np.array(l, dtype=np.float64),
        c=np.array(c, dtype=np.float64),
        v=np.full(n, 1000.0, dtype=np.float64),
        n_min=np.full(n, max(1, bar_sec // 60), dtype=np.int32),
        is_stub=np.zeros(n, dtype=bool),
        daily_atr20=np.array(daily_atr, dtype=np.float64),
        day_id=day_id,
        minute_of_day=mod_arr,
    )


def _make_synthetic_bundle(
    n_assets: int = 6,
    n_bars: int = 500,
    seed: int = 7,
    asset_class: str = "US",
    tf: str = "1d",
) -> MarketBundle:
    symbols = US_30_SYMBOLS[:n_assets]
    bar_sec = 86400 if tf == "1d" else 3600
    bpd = 1 if tf == "1d" else 6
    assets = {
        sym: _make_synthetic_bars(
            symbol=sym,
            asset_class=asset_class,
            tf=tf,
            n=n_bars,
            seed=seed + idx * 17,
            start_ts=1_514_764_800,  # 2018-01-01 UTC
            bar_sec=bar_sec,
            bars_per_day=bpd,
        )
        for idx, sym in enumerate(symbols)
    }
    max_ts = int(max(b.t_close[-1] for b in assets.values()))
    return MarketBundle(
        bundle_id="SYNTH_BUNDLE",
        asset_class=asset_class,
        tf=tf,
        assets=assets,
        weights=get_equal_sector_weights(symbols),
        rf_daily={20180101: 0.02 / 252.0, 20190101: 0.025 / 252.0},
        max_ts_enforced=max_ts,
        data_sha256="deadbeef01234567",
    )


def _zero_cost_model(asset_class: str = "US"):
    return get_cost_model(asset_class, scale=1.0). __class__(
        name="zero",
        fee_bps_per_side=0.0,
        base_slip_bps_per_side=0.0,
        atr_slip_coeff=0.0,
        stop_extra_bps=0.0,
        long_carry_bps_per_8h=0.0,
        short_carry_bps_per_8h=0.0,
        short_borrow_pa=0.0,
        cost_scale=1.0,
    )


class TestStrategyEvoLabCore(unittest.TestCase):
    # ------------------------------------------------------------------
    # 1. Lookahead Poison Test (all indicators, families & filters)
    # ------------------------------------------------------------------
    def test_lookahead_poison_all_families(self) -> None:
        base = _make_synthetic_bars(symbol="POISON", n=450, seed=101, bar_sec=3600, bars_per_day=6)
        cut_t = 260

        # Poison every OHLCV & daily_atr20 bar strictly AFTER cut_t by alternating x10 / /10
        o_p, h_p, l_p, c_p, v_p = base.o.copy(), base.h.copy(), base.l.copy(), base.c.copy(), base.v.copy()
        datr_p = base.daily_atr20.copy()
        mult = np.where(np.arange(len(c_p) - cut_t - 1) % 2 == 0, 10.0, 0.1)
        o_p[cut_t + 1 :] *= mult
        h_p[cut_t + 1 :] *= mult
        l_p[cut_t + 1 :] *= mult
        c_p[cut_t + 1 :] *= mult
        v_p[cut_t + 1 :] *= mult
        datr_p[cut_t + 1 :] *= mult

        poisoned = AssetBars(
            symbol=base.symbol,
            asset_class=base.asset_class,
            tf=base.tf,
            t_open=base.t_open.copy(),
            t_close=base.t_close.copy(),
            o=o_p, h=h_p, l=l_p, c=c_p, v=v_p,
            n_min=base.n_min.copy(),
            is_stub=base.is_stub.copy(),
            daily_atr20=datr_p,
            day_id=base.day_id.copy(),
            minute_of_day=base.minute_of_day.copy(),
        )

        # (a) All standalone indicators must be bit-identical on [0..cut_t]
        sl = slice(0, cut_t + 1)
        ind_checks = {
            "sma_np": (sma_np(base.c, 20), sma_np(poisoned.c, 20)),
            "sma_safe": (sma_safe(base.c, 20), sma_safe(poisoned.c, 20)),
            "ema_np": (ema_np(base.c, 50), ema_np(poisoned.c, 50)),
            "true_range_np": (true_range_np(base.h, base.l, base.c), true_range_np(poisoned.h, poisoned.l, poisoned.c)),
            "atr_wilder_np": (atr_wilder_np(base.h, base.l, base.c, 14), atr_wilder_np(poisoned.h, poisoned.l, poisoned.c, 14)),
            "rsi_wilder_np": (rsi_wilder_np(base.c, 14), rsi_wilder_np(poisoned.c, 14)),
            "adx_wilder_np": (adx_wilder_np(base.h, base.l, base.c, 14), adx_wilder_np(poisoned.h, poisoned.l, poisoned.c, 14)),
            "rolling_max_prev_np": (rolling_max_prev_np(base.h, 20), rolling_max_prev_np(poisoned.h, 20)),
            "rolling_min_prev_np": (rolling_min_prev_np(base.l, 20), rolling_min_prev_np(poisoned.l, 20)),
            "rolling_std_np": (rolling_std_np(base.c, 20), rolling_std_np(poisoned.c, 20)),
            "rolling_median_np": (rolling_median_np(base.v, 20), rolling_median_np(poisoned.v, 20)),
            "rolling_pct_rank": (rolling_percentile_rank_np(base.daily_atr20 / base.c, 100), rolling_percentile_rank_np(poisoned.daily_atr20 / poisoned.c, 100)),
        }
        for name, (a_ref, a_poi) in ind_checks.items():
            self.assertTrue(
                np.array_equal(a_ref[sl], a_poi[sl], equal_nan=True),
                f"Lookahead leak detected in indicator {name}",
            )

        # (b) All strategy families (8 evolved + baseline F02_EMA_CROSS_BASE)
        fc_ref = FeatureCache(base)
        fc_poi = FeatureCache(poisoned)
        all_families = list(FAMILIES_ALL) + ["F02_EMA_CROSS_BASE"]
        for fam in all_families:
            g1, g2 = FAMILY_GRIDS[fam]
            p1, p2 = g1[len(g1) // 2], g2[len(g2) // 2]
            e_ref, x_ref = compute_raw_family_signals(fc_ref, fam, p1, p2)
            e_poi, x_poi = compute_raw_family_signals(fc_poi, fam, p1, p2)
            self.assertTrue(
                np.array_equal(e_ref[sl], e_poi[sl]),
                f"Lookahead leak in entry_sig for family {fam}",
            )
            self.assertTrue(
                np.array_equal(x_ref[sl], x_poi[sl]),
                f"Lookahead leak in exit_sig for family {fam}",
            )

            # Also verify every single filter mask & filtered signal path
            dummy_raw = np.where((np.arange(len(base.c)) % 2) == 0, 1, -1).astype(np.int8)
            for fname in FILTER_MENU:
                m_ref = compute_filter_mask(fc_ref, fname, dummy_raw)
                m_poi = compute_filter_mask(fc_poi, fname, dummy_raw)
                self.assertTrue(
                    np.array_equal(m_ref[sl], m_poi[sl]),
                    f"Lookahead leak in filter {fname}",
                )
            ef_ref, xf_ref, _ = build_filtered_signals(fc_ref, fam, p1, p2, ("ADX_TREND", "RVOL_CONFIRM"))
            ef_poi, xf_poi, _ = build_filtered_signals(fc_poi, fam, p1, p2, ("ADX_TREND", "RVOL_CONFIRM"))
            self.assertTrue(np.array_equal(ef_ref[sl], ef_poi[sl]), f"Filtered entry leak for {fam}")
            self.assertTrue(np.array_equal(xf_ref[sl], xf_poi[sl]), f"Filtered exit leak for {fam}")

    # ------------------------------------------------------------------
    # 2. HTF Close-Time Alignment Test
    # ------------------------------------------------------------------
    def test_htf_join_uses_close_time(self) -> None:
        htf_t_close = np.array([1000, 2000, 3000], dtype=np.int64)
        htf_values = np.array([10.0, 20.0, 30.0], dtype=np.float64)
        ltf_t_close = np.array([500, 999, 1000, 1001, 1999, 2000, 2500, 2999, 3000, 5000], dtype=np.int64)

        aligned = align_htf_by_close_time(ltf_t_close, htf_t_close, htf_values)
        expected = np.array([np.nan, np.nan, 10.0, 10.0, 10.0, 20.0, 20.0, 20.0, 30.0, 30.0], dtype=np.float64)

        self.assertTrue(
            np.array_equal(aligned, expected, equal_nan=True),
            f"Expected {expected}, got {aligned}",
        )

    # ------------------------------------------------------------------
    # 3. Stop-Loss Active on Entry Bar (+ Gap-Through Fill)
    # ------------------------------------------------------------------
    def test_stop_active_on_entry_bar(self) -> None:
        cm = get_cost_model("US", scale=1.0)
        # (a) LONG stopped on entry bar itself (bar 1)
        bars_l = _make_manual_bars(
            o=[100.0, 100.0, 105.0, 106.0],
            h=[101.0, 102.0, 106.0, 107.0],
            l=[99.0, 94.0, 104.0, 105.0],   # bar 1 low=94 pierces init_sl (~95.02)
            c=[100.0, 101.0, 105.5, 106.0],
            daily_atr=[5.0, 5.0, 5.0, 5.0],
        )
        esig_l = np.array([1, 0, 0, 0], dtype=np.int8)
        xsig = np.zeros(4, dtype=np.int8)
        res_l = simulate_asset(
            bars_l, esig_l, xsig, cm,
            sl_atr_mult=1.0, exit_mode=1, exit_param=3.0, max_hold=10,
            eval_start_ts=int(bars_l.t_open[0]), eval_end_ts=int(bars_l.t_close[-1]),
            min_sl_cost_mult=1.0,
        )
        self.assertEqual(len(res_l.trades), 1)
        tl = res_l.trades[0]
        self.assertEqual(tl.entry_idx, 1)
        self.assertEqual(tl.exit_idx, 1)
        self.assertEqual(tl.exit_reason, EXIT_SL)
        expected_slip_stop = cm.exit_slip_frac(5.0 / 101.0, is_stop=True)
        self.assertAlmostEqual(tl.exit_price, tl.init_sl * (1.0 - expected_slip_stop), places=9)

        # (b) SHORT stopped on entry bar itself (bar 1)
        bars_s = _make_manual_bars(
            o=[100.0, 100.0, 95.0, 94.0],
            h=[101.0, 107.0, 96.0, 95.0],   # bar 1 high=107 pierces init_sl (~104.98)
            l=[99.0, 98.0, 94.0, 93.0],
            c=[100.0, 99.0, 95.0, 94.0],
            daily_atr=[5.0, 5.0, 5.0, 5.0],
        )
        esig_s = np.array([-1, 0, 0, 0], dtype=np.int8)
        res_s = simulate_asset(
            bars_s, esig_s, xsig, cm,
            sl_atr_mult=1.0, exit_mode=1, exit_param=3.0, max_hold=10,
            eval_start_ts=int(bars_s.t_open[0]), eval_end_ts=int(bars_s.t_close[-1]),
            min_sl_cost_mult=1.0,
        )
        self.assertEqual(len(res_s.trades), 1)
        ts = res_s.trades[0]
        self.assertEqual(ts.entry_idx, 1)
        self.assertEqual(ts.exit_idx, 1)
        self.assertEqual(ts.exit_reason, EXIT_SL)
        expected_slip_stop_s = cm.exit_slip_frac(5.0 / 99.0, is_stop=True)
        self.assertAlmostEqual(ts.exit_price, ts.init_sl * (1.0 + expected_slip_stop_s), places=9)

        # (c) Gap-through fill on next bar (Open gaps strictly beyond SL)
        bars_gap = _make_manual_bars(
            o=[100.0, 100.0, 88.0, 90.0],   # bar 2 opens at 88 << init_sl (~95)
            h=[101.0, 101.0, 91.0, 92.0],
            l=[99.0, 99.0, 87.0, 89.0],
            c=[100.0, 100.0, 90.0, 91.0],
            daily_atr=[5.0, 5.0, 5.0, 5.0],
        )
        res_gap = simulate_asset(
            bars_gap, esig_l, xsig, cm,
            sl_atr_mult=1.0, exit_mode=1, exit_param=3.0, max_hold=10,
            eval_start_ts=int(bars_gap.t_open[0]), eval_end_ts=int(bars_gap.t_close[-1]),
            min_sl_cost_mult=1.0,
        )
        self.assertEqual(len(res_gap.trades), 1)
        tg = res_gap.trades[0]
        self.assertEqual(tg.entry_idx, 1)
        self.assertEqual(tg.exit_idx, 2)
        self.assertEqual(tg.exit_reason, EXIT_SL)
        gap_slip = cm.exit_slip_frac(5.0 / 90.0, is_stop=True)
        self.assertAlmostEqual(tg.exit_price, 88.0 * (1.0 - gap_slip), places=9)

    # ------------------------------------------------------------------
    # 4. Intrabar SL before TP + Ambiguous Count + Strict TP Pierce (no gap bonus)
    # ------------------------------------------------------------------
    def test_intrabar_sl_before_tp_and_strict_tp_pierce(self) -> None:
        cm = _zero_cost_model("US")
        xsig = np.zeros(5, dtype=np.int8)

        # (a) Both SL (95) and TP (110) hit on entry bar 1 -> SL wins, ambiguous_bars == 1
        bars_ambig = _make_manual_bars(
            o=[100.0, 100.0, 102.0, 103.0, 104.0],
            h=[101.0, 115.0, 103.0, 104.0, 105.0],
            l=[99.0, 90.0, 101.0, 102.0, 103.0],
            c=[100.0, 101.0, 102.0, 103.0, 104.0],
            daily_atr=[5.0] * 5,
        )
        esig_l = np.array([1, 0, 0, 0, 0], dtype=np.int8)
        res_a = simulate_asset(
            bars_ambig, esig_l, xsig, cm,
            sl_atr_mult=1.0, exit_mode=1, exit_param=2.0, max_hold=10,
            eval_start_ts=int(bars_ambig.t_open[0]), eval_end_ts=int(bars_ambig.t_close[-1]),
            min_sl_cost_mult=0.0,
        )
        self.assertEqual(res_a.ambiguous_bars, 1)
        self.assertEqual(len(res_a.trades), 1)
        self.assertEqual(res_a.trades[0].exit_reason, EXIT_SL)
        self.assertTrue(res_a.trades[0].ambiguous_bar)
        self.assertAlmostEqual(res_a.trades[0].exit_price, 95.0, places=9)

        # (b) Exact touch H == TP (110.0) must NOT fill; bar 2 gaps to O=114, H=120 -> fill EXACT TP=110.0 (no gap bonus!)
        bars_tp = _make_manual_bars(
            o=[100.0, 100.0, 114.0, 115.0, 116.0],
            h=[101.0, 110.0, 120.0, 116.0, 117.0],  # bar 1 exact touch 110.0; bar 2 opens 114 > TP
            l=[99.0, 98.0, 113.0, 114.0, 115.0],
            c=[100.0, 105.0, 118.0, 115.0, 116.0],
            daily_atr=[5.0] * 5,
        )
        res_tp = simulate_asset(
            bars_tp, esig_l, xsig, cm,
            sl_atr_mult=1.0, exit_mode=1, exit_param=2.0, max_hold=10,
            eval_start_ts=int(bars_tp.t_open[0]), eval_end_ts=int(bars_tp.t_close[-1]),
            min_sl_cost_mult=0.0,
        )
        self.assertEqual(res_tp.ambiguous_bars, 0)
        self.assertEqual(len(res_tp.trades), 1)
        t_tp = res_tp.trades[0]
        self.assertEqual(t_tp.entry_idx, 1)
        self.assertEqual(t_tp.exit_idx, 2)  # NOT bar 1!
        self.assertEqual(t_tp.exit_reason, EXIT_TP)
        self.assertAlmostEqual(t_tp.exit_price, 110.0, places=9)  # No gap bonus (not 114.0)!

        # (c) SHORT strict pierce: exact touch L == TP (90.0) must NOT fill; bar 2 gaps down to O=85 -> fill EXACT 90.0
        bars_tp_s = _make_manual_bars(
            o=[100.0, 100.0, 85.0, 84.0, 83.0],
            h=[101.0, 102.0, 86.0, 85.0, 84.0],
            l=[99.0, 90.0, 80.0, 83.0, 82.0],
            c=[100.0, 95.0, 82.0, 84.0, 83.0],
            daily_atr=[5.0] * 5,
        )
        esig_s = np.array([-1, 0, 0, 0, 0], dtype=np.int8)
        res_tp_s = simulate_asset(
            bars_tp_s, esig_s, xsig, cm,
            sl_atr_mult=1.0, exit_mode=1, exit_param=2.0, max_hold=10,
            eval_start_ts=int(bars_tp_s.t_open[0]), eval_end_ts=int(bars_tp_s.t_close[-1]),
            min_sl_cost_mult=0.0,
        )
        self.assertEqual(len(res_tp_s.trades), 1)
        self.assertEqual(res_tp_s.trades[0].exit_idx, 2)
        self.assertEqual(res_tp_s.trades[0].exit_reason, EXIT_TP)
        self.assertAlmostEqual(res_tp_s.trades[0].exit_price, 90.0, places=9)

    # ------------------------------------------------------------------
    # 5. Open Trades Marked-to-Market at Fold End
    # ------------------------------------------------------------------
    def test_open_trades_marked_at_fold_end(self) -> None:
        cm = get_cost_model("US", scale=1.0)
        bars = _make_manual_bars(
            o=[100.0, 100.0, 101.0, 102.0, 103.0],
            h=[101.0, 102.0, 103.0, 104.0, 105.0],
            l=[99.0, 99.0, 100.0, 101.0, 102.0],
            c=[100.0, 101.0, 102.0, 103.0, 104.5],
            daily_atr=[5.0] * 5,
        )
        esig = np.array([1, 0, 0, 0, 0], dtype=np.int8)
        xsig = np.zeros(5, dtype=np.int8)
        res = simulate_asset(
            bars, esig, xsig, cm,
            sl_atr_mult=1.0, exit_mode=1, exit_param=4.0, max_hold=50,
            eval_start_ts=int(bars.t_open[0]), eval_end_ts=int(bars.t_close[-1]),
            min_sl_cost_mult=1.0,
        )
        self.assertEqual(len(res.trades), 1)
        tr = res.trades[0]
        self.assertEqual(tr.exit_idx, 4)
        self.assertEqual(tr.exit_reason, EXIT_MTM)
        exp_slip = cm.exit_slip_frac(5.0 / 104.5, is_stop=False)
        self.assertAlmostEqual(tr.exit_price, 104.5 * (1.0 - exp_slip), places=9)

    # ------------------------------------------------------------------
    # 6. Episode Clustering (Re-entry < 3 bars gap -> 1 Episode)
    # ------------------------------------------------------------------
    def test_reentry_counts_as_one_episode(self) -> None:
        def _tr(sym: str, d: int, ei: int, xi: int, nr: float) -> TradeRecord:
            return TradeRecord(
                symbol=sym, sector="TECH", direction=d,
                entry_idx=ei, exit_idx=xi,
                entry_ts=ei * 86400, exit_ts=(xi + 1) * 86400,
                entry_day=20200101 + ei, exit_day=20200101 + xi,
                entry_price=100.0, exit_price=101.0,
                init_sl=95.0, init_risk_frac=0.05,
                gross_ret=0.01, fee_cost_frac=0.001, carry_cost_frac=0.0,
                net_ret=0.009, net_r=nr, hold_bars=xi - ei + 1,
                exit_reason=EXIT_TP, ambiguous_bar=False,
            )

        trades = [
            _tr("AAPL", 1, 10, 12, 0.5),
            _tr("AAPL", 1, 14, 16, 0.7),   # gap = 14 - 12 = 2 < 3 -> MERGE with first
            _tr("AAPL", 1, 19, 21, 0.3),   # gap = 19 - 16 = 3 >= 3 -> NEW episode
            _tr("AAPL", -1, 22, 24, -0.4), # gap = 1 < 3 but OPPOSITE direction -> NEW episode
            _tr("MSFT", 1, 11, 13, 0.2),   # DIFFERENT symbol -> NEW episode
        ]
        eps = cluster_episodes(trades, cooldown_bars=3)
        self.assertEqual(len(eps), 4)
        aapl_eps = sorted([e for e in eps if e.symbol == "AAPL"], key=lambda e: e.entry_idx)
        self.assertEqual(len(aapl_eps), 3)
        self.assertEqual(aapl_eps[0].n_trades, 2)
        self.assertAlmostEqual(aapl_eps[0].net_r, 1.2, places=9)
        self.assertEqual(aapl_eps[0].entry_idx, 10)
        self.assertEqual(aapl_eps[0].exit_idx, 16)
        self.assertEqual(aapl_eps[1].n_trades, 1)
        self.assertEqual(aapl_eps[2].direction, -1)

    # ------------------------------------------------------------------
    # 7. Crypto Funding Sign & US Short Borrow Fee
    # ------------------------------------------------------------------
    def test_funding_sign_long_pays_and_short_borrow(self) -> None:
        # Crypto Perp carry model
        cm_c_base = get_cost_model("CRYPTO", scale=1.0)
        cm_c_15 = get_cost_model("CRYPTO", scale=1.5)
        cm_c_2x = get_cost_model("CRYPTO", scale=2.0)

        # Base: 24h = 3 * 8h -> Long pays 3bp, Short pays 0
        self.assertAlmostEqual(cm_c_base.carry_cost_frac(+1, 86400.0), 3.0 * 1e-4, places=12)
        self.assertAlmostEqual(cm_c_base.carry_cost_frac(-1, 86400.0), 0.0, places=12)
        # 1.5x: Long pays 1.5bp/8h, Short pays 0.5bp/8h
        self.assertAlmostEqual(cm_c_15.carry_cost_frac(+1, 28800.0), 1.5 * 1e-4, places=12)
        self.assertAlmostEqual(cm_c_15.carry_cost_frac(-1, 28800.0), 0.5 * 1e-4, places=12)
        # Stress 2x: Long pays 3bp/8h, Short pays 1bp/8h
        self.assertAlmostEqual(cm_c_2x.carry_cost_frac(+1, 28800.0), 3.0 * 1e-4, places=12)
        self.assertAlmostEqual(cm_c_2x.carry_cost_frac(-1, 28800.0), 1.0 * 1e-4, places=12)

        # US Short Borrow fee model (1% p.a. base, 3% p.a. at 2x stress)
        cm_u_base = get_cost_model("US", scale=1.0)
        cm_u_2x = get_cost_model("US", scale=2.0)
        self.assertAlmostEqual(cm_u_base.carry_cost_frac(+1, 365 * 86400.0), 0.0, places=12)
        self.assertAlmostEqual(cm_u_base.carry_cost_frac(-1, 365 * 86400.0), 0.01, places=12)
        self.assertAlmostEqual(cm_u_2x.carry_cost_frac(+1, 365 * 86400.0), 0.0, places=12)
        self.assertAlmostEqual(cm_u_2x.carry_cost_frac(-1, 365 * 86400.0), 0.03, places=12)

        # Verify inside actual engine execution for Crypto & US
        bars_c = _make_manual_bars(
            o=[100.0] * 5, h=[101.0] * 5, l=[99.0] * 5, c=[100.0] * 5,
            daily_atr=[10.0] * 5, asset_class="CRYPTO", tf="8h", bar_sec=28800,
        )
        res_cl = simulate_asset(
            bars_c, np.array([1, 0, 0, 0, 0], dtype=np.int8), np.zeros(5, dtype=np.int8),
            cm_c_2x, sl_atr_mult=1.0, exit_mode=2, exit_param=1.0, max_hold=20,
            eval_start_ts=int(bars_c.t_open[0]), eval_end_ts=int(bars_c.t_close[-1]), min_sl_cost_mult=0.0,
        )
        res_cs = simulate_asset(
            bars_c, np.array([-1, 0, 0, 0, 0], dtype=np.int8), np.zeros(5, dtype=np.int8),
            cm_c_2x, sl_atr_mult=1.0, exit_mode=2, exit_param=1.0, max_hold=20,
            eval_start_ts=int(bars_c.t_open[0]), eval_end_ts=int(bars_c.t_close[-1]), min_sl_cost_mult=0.0,
        )
        hold_c = float(bars_c.t_close[4] - bars_c.t_open[1])  # 4 * 8h
        self.assertAlmostEqual(res_cl.trades[0].carry_cost_frac, cm_c_2x.carry_cost_frac(+1, hold_c), places=12)
        self.assertAlmostEqual(res_cs.trades[0].carry_cost_frac, cm_c_2x.carry_cost_frac(-1, hold_c), places=12)

        bars_u = _make_manual_bars(
            o=[100.0] * 12, h=[101.0] * 12, l=[99.0] * 12, c=[100.0] * 12,
            daily_atr=[10.0] * 12, asset_class="US", tf="1d", bar_sec=86400,
        )
        res_us_l = simulate_asset(
            bars_u, np.array([1] + [0] * 11, dtype=np.int8), np.zeros(12, dtype=np.int8),
            cm_u_base, sl_atr_mult=1.0, exit_mode=2, exit_param=1.0, max_hold=50,
            eval_start_ts=int(bars_u.t_open[0]), eval_end_ts=int(bars_u.t_close[-1]), min_sl_cost_mult=0.0,
        )
        res_us_s = simulate_asset(
            bars_u, np.array([-1] + [0] * 11, dtype=np.int8), np.zeros(12, dtype=np.int8),
            cm_u_base, sl_atr_mult=1.0, exit_mode=2, exit_param=1.0, max_hold=50,
            eval_start_ts=int(bars_u.t_open[0]), eval_end_ts=int(bars_u.t_close[-1]), min_sl_cost_mult=0.0,
        )
        hold_u = float(bars_u.t_close[11] - bars_u.t_open[1])
        self.assertEqual(res_us_l.trades[0].carry_cost_frac, 0.0)
        self.assertAlmostEqual(res_us_s.trades[0].carry_cost_frac, cm_u_base.carry_cost_frac(-1, hold_u), places=12)

    # ------------------------------------------------------------------
    # 8. Engine Kernel Parity vs Independent Pure-Python Reference Engine
    # ------------------------------------------------------------------
    def test_engine_parity_vs_reference(self) -> None:
        rng = np.random.default_rng(2026)
        n = 350
        exit_params = {0: 1.5, 1: 2.0, 2: 1.0, 3: 2.0}

        for asset_class, tf, bar_sec, eod_min in [
            ("US", "1d", 86400, 0),
            ("US", "1h", 3600, 930),
            ("CRYPTO", "4h", 14400, 0),
        ]:
            bars = _make_synthetic_bars(
                symbol="PARITY", asset_class=asset_class, tf=tf,
                n=n, seed=77 if asset_class == "US" else 88, bar_sec=bar_sec,
                bars_per_day=1 if tf == "1d" else 6,
            )
            cm = get_cost_model(asset_class, scale=1.5)
            e_sig = rng.choice(np.array([-1, 0, 0, 0, 0, 1], dtype=np.int8), size=n)
            x_sig = rng.choice(np.array([-1, 0, 0, 0, 0, 0, 1, 2], dtype=np.int8), size=n)

            for em in (0, 1, 2, 3):
                ep = exit_params[em]
                k_res = simulate_asset(
                    bars, e_sig, x_sig, cm,
                    sl_atr_mult=1.0, exit_mode=em, exit_param=ep, max_hold=12,
                    eval_start_ts=int(bars.t_open[25]), eval_end_ts=int(bars.t_close[-1]),
                    eod_flat_min=eod_min,
                )
                r_trades = reference_simulate_asset(
                    bars, e_sig, x_sig, cm,
                    sl_atr_mult=1.0, exit_mode=em, exit_param=ep, max_hold=12,
                    eval_start_ts=int(bars.t_open[25]), eval_end_ts=int(bars.t_close[-1]),
                    eod_flat_min=eod_min,
                )
                self.assertEqual(
                    len(k_res.trades), len(r_trades),
                    f"Trade count mismatch ({asset_class}/{tf}/mode={em}): kernel={len(k_res.trades)} ref={len(r_trades)}",
                )
                self.assertGreater(len(r_trades), 0, f"Expected trades in parity test ({asset_class}/{tf}/mode={em})")

                for kt, rt in zip(k_res.trades, r_trades):
                    self.assertEqual(kt.direction, rt.direction)
                    self.assertEqual(kt.entry_idx, rt.entry_idx)
                    self.assertEqual(kt.exit_idx, rt.exit_idx)
                    self.assertEqual(kt.exit_reason, rt.exit_reason)
                    self.assertEqual(kt.ambiguous_bar, rt.ambiguous_bar)
                    self.assertEqual(kt.hold_bars, rt.hold_bars)
                    self.assertAlmostEqual(kt.entry_price, rt.entry_price, delta=1e-9)
                    self.assertAlmostEqual(kt.exit_price, rt.exit_price, delta=1e-9)
                    self.assertAlmostEqual(kt.init_sl, rt.init_sl, delta=1e-9)
                    self.assertAlmostEqual(kt.gross_ret, rt.gross_ret, delta=1e-9)
                    self.assertAlmostEqual(kt.fee_cost_frac, rt.fee_cost_frac, delta=1e-9)
                    self.assertAlmostEqual(kt.carry_cost_frac, rt.carry_cost_frac, delta=1e-9)
                    self.assertAlmostEqual(kt.net_ret, rt.net_ret, delta=1e-9)
                    self.assertAlmostEqual(kt.net_r, rt.net_r, delta=1e-9)

    # ------------------------------------------------------------------
    # 9. Physical Holdout Firewall on Real Local US_1D Data
    # ------------------------------------------------------------------
    def test_bundle_contains_no_holdout_rows(self) -> None:
        sched = SCHEDULES["US_1D"]
        bundle = build_market_bundle(
            bundle_id="TEST_US1D_Z1",
            symbols=US_30_SYMBOLS,
            asset_class="US",
            tf="1d",
            min_ts=None,
            max_ts=sched.zone1_end_ts,
        )
        self.assertGreater(len(bundle.assets), 0, "Expected real local US_1D assets to load")
        self.assertEqual(bundle.max_ts_enforced, sched.zone1_end_ts)
        for sym, bars in bundle.assets.items():
            self.assertGreater(len(bars), 0, f"Asset {sym} unexpectedly empty")
            self.assertTrue(
                bool(np.all(bars.t_close <= sched.zone1_end_ts)),
                f"Holdout leak in {sym}: max t_close={int(bars.t_close.max())} > {sched.zone1_end_ts}",
            )

    # ------------------------------------------------------------------
    # 10. Genome Complexity Caps & Deterministic MAP-Elites Execution
    # ------------------------------------------------------------------
    def test_genome_complexity_cap_and_determinism(self) -> None:
        # Normal family allows max 2 filters
        g_ok = StrategyGenome("F01_DONCHIAN_BREAKOUT", "SHORT_HOLD", 1, 0, 2, 0, 1, ("TREND_ALIGN", "RVOL_CONFIRM"))
        self.assertEqual(g_ok.filters, ("RVOL_CONFIRM", "TREND_ALIGN"))  # canonical sorted
        self.assertEqual(g_ok.effective_n_filters, 2)

        with self.assertRaises(ValueError):
            StrategyGenome(
                "F01_DONCHIAN_BREAKOUT", "SHORT_HOLD", 1, 0, 2, 0, 1,
                ("TREND_ALIGN", "RVOL_CONFIRM", "VOL_MID_HIGH"),
            )

        # F06_TREND_PULLBACK counts built-in trend gate as 1 slot -> max 1 extra filter, no TREND_ALIGN
        g_f06 = StrategyGenome("F06_TREND_PULLBACK", "SHORT_HOLD", 1, 1, 2, 0, 1, ("RVOL_CONFIRM",))
        self.assertEqual(g_f06.effective_n_filters, 2)
        with self.assertRaises(ValueError):
            StrategyGenome("F06_TREND_PULLBACK", "SHORT_HOLD", 1, 1, 2, 0, 1, ("RVOL_CONFIRM", "VOL_MID_HIGH"))
        with self.assertRaises(ValueError):
            StrategyGenome("F06_TREND_PULLBACK", "SHORT_HOLD", 1, 1, 2, 0, 1, ("TREND_ALIGN",))

        # Contradictory ADX filters disallowed
        with self.assertRaises(ValueError):
            StrategyGenome("F01_DONCHIAN_BREAKOUT", "SHORT_HOLD", 1, 0, 2, 0, 1, ("ADX_TREND", "ADX_RANGE"))

        # Determinism: two MAP-Elites runs with identical run_id produce bit-identical results
        bundle = _make_synthetic_bundle(n_assets=4, n_bars=400, seed=123, asset_class="US", tf="1d")
        fcs = {sym: FeatureCache(b) for sym, b in bundle.assets.items()}
        start_ts = int(min(b.t_open[60] for b in bundle.assets.values()))
        end_ts = int(min(b.t_close[-1] for b in bundle.assets.values()))
        fams = FAMILIES_SWING[:3]

        arch1, ev1, ch1 = run_map_elites_fold(
            bundle, fcs, fams, start_ts, end_ts,
            run_id="DET_TEST_RUN_42", max_unique_genomes=60,
            n_generations=3, children_per_gen=8, n_thinning_draws=100,
        )
        arch2, ev2, ch2 = run_map_elites_fold(
            bundle, fcs, fams, start_ts, end_ts,
            run_id="DET_TEST_RUN_42", max_unique_genomes=60,
            n_generations=3, children_per_gen=8, n_thinning_draws=100,
        )
        self.assertEqual(ev1.n_unique_evaluated, ev2.n_unique_evaluated)
        self.assertEqual(ev1.trial_order, ev2.trial_order)
        self.assertEqual(sorted(arch1.keys()), sorted(arch2.keys()))
        if ch1 is None:
            self.assertIsNone(ch2)
        else:
            self.assertEqual(ch1.genome.genome_hash, ch2.genome.genome_hash)
            self.assertEqual(ch1.fitness, ch2.fitness)
            self.assertTrue(ch1.feasibility.is_feasible and ch1.plateau_median_sr > 0.0)
        for cell in arch1:
            self.assertEqual(arch1[cell].genome.genome_hash, arch2[cell].genome.genome_hash)
            self.assertEqual(arch1[cell].fitness, arch2[cell].fitness)
            self.assertEqual(arch1[cell].sr_alpha_15x, arch2[cell].sr_alpha_15x)

    # ------------------------------------------------------------------
    # 11a. Random-Thinning Gate
    # ------------------------------------------------------------------
    def test_random_thinning_rejects_noisy_filter(self) -> None:
        rng = np.random.default_rng(999)
        parent_eps = [
            Episode(
                symbol="AAPL", direction=1,
                entry_day=20200101 + i, exit_day=20200102 + i,
                entry_idx=i * 2, exit_idx=i * 2 + 1,
                net_r=float(rng.normal(0.10, 1.0)),
                net_ret=0.0, n_trades=1,
            )
            for i in range(200)
        ]

        # (a) Uninformative noisy filter (keeps ~50% with mean <= parent mean) -> rejected
        avg_r = float(np.mean([e.net_r for e in parent_eps]))
        noisy_child = [e for i, e in enumerate(parent_eps) if i % 2 == 0]
        # Shift net_r slightly if needed? Better: verify a random subset near median fails
        if float(np.mean([e.net_r for e in noisy_child])) > avg_r:
            noisy_child = [e for i, e in enumerate(parent_eps) if i % 2 == 1]
        passed_n, q_n, _, _ = random_thinning_test(parent_eps, noisy_child, seed=42, n_draws=1000)
        self.assertFalse(passed_n, "Noisy filter with average E[R] should be rejected by Random-Thinning Gate")
        self.assertGreaterEqual(q_n, 0.40)

        # (b) Over-filtering (q < 0.40) -> strictly rejected even if mean E[R] is huge
        top_sorted = sorted(parent_eps, key=lambda e: e.net_r, reverse=True)
        sparse_child = top_sorted[:50]  # q = 0.25 < 0.40
        passed_s, q_s, _, _ = random_thinning_test(parent_eps, sparse_child, seed=42, n_draws=500)
        self.assertFalse(passed_s)
        self.assertLess(q_s, 0.40)

        # (c) Truly informative filter keeping best 55% -> passes
        strong_child = top_sorted[:110]
        passed_ok, q_ok, ch_er, p95_er = random_thinning_test(parent_eps, strong_child, seed=42, n_draws=1000)
        self.assertTrue(passed_ok, f"Strong filter should pass (er={ch_er:.3f}, p95={p95_er:.3f}, q={q_ok:.2f})")

    # ------------------------------------------------------------------
    # 11b. Colab .npz Roundtrip (lossless float64 + metadata)
    # ------------------------------------------------------------------
    def test_colab_npz_roundtrip(self) -> None:
        orig = _make_synthetic_bundle(n_assets=3, n_bars=120, seed=555, asset_class="CRYPTO", tf="4h")
        # Inject an explicit NaN and True is_stub to verify exact preservation
        first_sym = sorted(orig.assets.keys())[0]
        orig.assets[first_sym].daily_atr20[5] = np.nan
        orig.assets[first_sym].is_stub[10] = True

        with tempfile.TemporaryDirectory() as tmp:
            npz_path = Path(tmp) / "roundtrip.npz"
            save_bundle_npz(orig, npz_path)
            loaded = load_bundle_npz(npz_path)

        self.assertEqual(loaded.bundle_id, orig.bundle_id)
        self.assertEqual(loaded.asset_class, orig.asset_class)
        self.assertEqual(loaded.tf, orig.tf)
        self.assertEqual(loaded.weights, orig.weights)
        self.assertEqual(loaded.rf_daily, orig.rf_daily)
        self.assertEqual(loaded.max_ts_enforced, orig.max_ts_enforced)
        self.assertEqual(loaded.data_sha256, orig.data_sha256)
        self.assertEqual(sorted(loaded.assets.keys()), sorted(orig.assets.keys()))

        for sym in orig.assets:
            a, b = orig.assets[sym], loaded.assets[sym]
            self.assertEqual(a.symbol, b.symbol)
            self.assertEqual(a.asset_class, b.asset_class)
            self.assertEqual(a.tf, b.tf)
            for field in ("t_open", "t_close", "o", "h", "l", "c", "v", "n_min", "is_stub", "daily_atr20", "day_id", "minute_of_day"):
                arr_a = getattr(a, field)
                arr_b = getattr(b, field)
                self.assertEqual(arr_a.dtype, arr_b.dtype, f"dtype mismatch for {sym}.{field}")
                self.assertTrue(
                    np.array_equal(arr_a, arr_b, equal_nan=True),
                    f"value mismatch for {sym}.{field}",
                )

    # ------------------------------------------------------------------
    # 13. Daily Leg Attribution Additivity (Opus Audit Runde 2 §0 Blocker)
    # ------------------------------------------------------------------
    def test_daily_leg_attribution_additivity(self) -> None:
        from strategy_evo_lab.evolution import evaluate_genome_on_window
        from strategy_evo_lab.genome import StrategyGenome

        bundle = _make_synthetic_bundle(n_assets=4, n_bars=400, seed=77, asset_class="CRYPTO", tf="1d")
        fcs = {sym: FeatureCache(b) for sym, b in bundle.assets.items()}
        start_ts = int(min(b.t_open[50] for b in bundle.assets.values()))
        end_ts = int(min(b.t_close[-1] for b in bundle.assets.values()))
        g = StrategyGenome("F01_DONCHIAN_BREAKOUT", "SHORT_HOLD", 1, 0, 2, 2, 0, ())
        res = evaluate_genome_on_window(bundle, fcs, g, start_ts, end_ts, cost_scale=1.0, compute_dir_sr=True)
        self.assertLess(res["leg_additivity_err"], 1e-12, "Daily Long + Short alpha must sum to Total alpha!")


if __name__ == "__main__":
    unittest.main()
