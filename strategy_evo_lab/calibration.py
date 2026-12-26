"""
calibration.py
==============
Mandatory Lab Calibration Suite (Opus v2.0 P0-7 & §6.9) run BEFORE real strategy evolution:
1. Negative Control (Block-Permuted Cross-Asset Correlated Null Data):
   Reconstructs synthetic OHLCV series by block-permuting synchronized multi-asset daily returns
   (preserving cross-asset correlation & volatility clustering while destroying temporal predictability!)
   and verifies that the full search + gates produce <= 5% Stage-A false positives!
2. Positive Control (Synthetic Planted Edge):
   Plants a clean, causal, known signal edge (e.g. momentum/breakout drift with target Sharpe ~1.5)
   into realistic correlated OHLCV data and verifies that the lab detects it (power >= 50%),
   proving the gates are not impossibly tight!
3. Baseline-First Gate (Opus "Reihenfolge Schritt 5"):
   Evaluates all Gen-0 default families (0 filters) against the Circular-Shift Placebo
   and reports which families genuinely beat random timing before launching full evolution.
"""

from __future__ import annotations

import math
from typing import Dict, List, Tuple

import numpy as np

from .config import ExperimentSchedule, get_cost_model, get_equal_sector_weights
from .data_loader import AssetBars, MarketBundle
from .evolution import evaluate_genome_on_window, run_circular_shift_placebo, run_nested_wfa_experiment
from .genome import StrategyGenome, default_seed_genomes
from .indicators import atr_wilder_np
from .strategies import FeatureCache


def generate_block_permuted_null_bundle(
    real_bundle: MarketBundle,
    seed: int,
    block_len: int = 20,
) -> MarketBundle:
    """
    Create a cross-asset correlated NULL MarketBundle by synchronized block-permuting
    log-returns (preserving exact cross-asset correlations, intraday range ratios, and
    volatility clustering, while destroying multi-block autocorrelation / directional edge).
    """
    rng = np.random.default_rng(seed)
    syms = sorted(real_bundle.assets.keys())
    # Synchronize block permutation on the FULL master timeline (longest asset, e.g. BTC 2017-2022)
    # while keeping each asset's original bar count/availability!
    max_len = max(len(real_bundle.assets[s]) for s in syms)
    n_blocks = int(math.ceil(max_len / float(block_len)))
    starts = rng.integers(1, max(2, max_len - block_len), size=n_blocks)
    master_perm = np.concatenate([np.arange(st, min(max_len, st + block_len)) for st in starts])[:max_len]
    master_flips = np.concatenate([
        np.full(min(block_len, max_len - k * block_len), 1.0 if rng.random() < 0.5 else -1.0)
        for k in range(n_blocks)
    ])[:max_len]

    new_assets: Dict[str, AssetBars] = {}
    for sym in syms:
        b = real_bundle.assets[sym]
        n = len(b)
        # Map master_perm tail indices modulo asset length so concurrent dates stay synchronized
        perm_idx = master_perm[max_len - n:] % n
        sign_flips = master_flips[max_len - n:]

        o0, h0, l0, c0, v0 = b.o, b.h, b.l, b.c, b.v

        # Extract close-to-close log returns and bar OHLC relative shapes
        prev_c = np.empty(n, dtype=np.float64)
        prev_c[0] = o0[0]
        prev_c[1:] = c0[:-1]
        log_ret = np.log(np.maximum(c0, 1e-9) / np.maximum(prev_c, 1e-9))
        gap_log = np.log(np.maximum(o0, 1e-9) / np.maximum(prev_c, 1e-9))
        hi_wick = np.log(np.maximum(h0, np.maximum(o0, c0)) / np.maximum(np.maximum(o0, c0), 1e-9))
        lo_wick = np.log(np.minimum(l0, np.minimum(o0, c0)) / np.maximum(np.minimum(o0, c0), 1e-9))

        p_ret = log_ret[perm_idx] * sign_flips
        p_gap = gap_log[perm_idx] * sign_flips
        p_hi = np.abs(hi_wick[perm_idx])
        p_lo = -np.abs(lo_wick[perm_idx])
        p_vol = v0[perm_idx]

        # Reconstruct synthetic OHLC starting at 100.0
        c_syn = 100.0 * np.exp(np.cumsum(p_ret))
        prev_syn = np.empty(n, dtype=np.float64)
        prev_syn[0] = 100.0
        prev_syn[1:] = c_syn[:-1]
        o_syn = prev_syn * np.exp(p_gap)
        hi_base = np.maximum(o_syn, c_syn)
        lo_base = np.minimum(o_syn, c_syn)
        h_syn = hi_base * np.exp(p_hi)
        l_syn = lo_base * np.exp(p_lo)
        datr = atr_wilder_np(h_syn, l_syn, c_syn, 20)

        new_assets[sym] = AssetBars(
            symbol=sym,
            asset_class=b.asset_class,
            tf=b.tf,
            t_open=b.t_open.copy(),
            t_close=b.t_close.copy(),
            o=o_syn, h=h_syn, l=l_syn, c=c_syn, v=p_vol,
            n_min=b.n_min.copy(),
            is_stub=b.is_stub.copy(),
            daily_atr20=datr,
            day_id=b.day_id.copy(),
            minute_of_day=b.minute_of_day.copy(),
        )

    return MarketBundle(
        bundle_id=f"{real_bundle.bundle_id}_NULL_{seed}",
        asset_class=real_bundle.asset_class,
        tf=real_bundle.tf,
        assets=new_assets,
        weights=get_equal_sector_weights(list(new_assets.keys())),
        rf_daily={k: 0.0 for k in real_bundle.rf_daily},
        max_ts_enforced=real_bundle.max_ts_enforced,
        data_sha256=f"null_{seed}",
    )


def generate_planted_edge_bundle(
    real_bundle: MarketBundle,
    seed: int,
    drift_per_bar_sigma: float = 0.22,
    persist_bars: int = 8,
) -> MarketBundle:
    """
    Positive Control (Opus §6.9):
    Starts from a cross-asset null bundle and plants a genuine, strictly causal breakout/momentum edge:
    whenever price makes a fresh 20-bar high (or low), the NEXT `persist_bars` bars experience a subtle
    continuation drift of `+/- drift_per_bar_sigma * daily_vol`, yielding an achievable strategy Sharpe ~1.5-2.0!
    """
    null_b = generate_block_permuted_null_bundle(real_bundle, seed=seed, block_len=20)
    rng = np.random.default_rng(seed + 99991)
    planted_assets: Dict[str, AssetBars] = {}

    for sym, b in null_b.assets.items():
        n = len(b)
        o_new = np.empty(n, dtype=np.float64)
        h_new = np.empty(n, dtype=np.float64)
        l_new = np.empty(n, dtype=np.float64)
        c_new = np.empty(n, dtype=np.float64)

        # Extract base log returns & relative wicks from null series
        prev_c = np.empty(n, dtype=np.float64)
        prev_c[0] = b.o[0]
        prev_c[1:] = b.c[:-1]
        base_ret = np.log(np.maximum(b.c, 1e-9) / np.maximum(prev_c, 1e-9))
        base_vol = float(np.std(base_ret)) if n > 10 else 0.015
        hi_r = np.maximum(0.0, np.log(np.maximum(b.h, np.maximum(b.o, b.c)) / np.maximum(np.maximum(b.o, b.c), 1e-9)))
        lo_r = np.minimum(0.0, np.log(np.minimum(b.l, np.minimum(b.o, b.c)) / np.maximum(np.minimum(b.o, b.c), 1e-9)))

        c_cur = 100.0
        regime_dir = 0
        regime_rem = 0
        for i in range(n):
            drift = 0.0
            if regime_rem > 0:
                drift = regime_dir * drift_per_bar_sigma * base_vol
                regime_rem -= 1
            r_i = base_ret[i] + drift
            o_i = c_cur * math.exp(0.15 * drift)
            c_next = c_cur * math.exp(r_i)
            hi_base = max(o_i, c_next)
            lo_base = min(o_i, c_next)
            o_new[i] = o_i
            c_new[i] = c_next
            h_new[i] = hi_base * math.exp(hi_r[i])
            l_new[i] = lo_base * math.exp(lo_r[i])
            c_cur = c_next

            # Strictly causal trigger AFTER bar i closes -> affects bars i+1 .. i+persist_bars!
            if i >= 20 and regime_rem == 0:
                ph = float(np.max(h_new[i - 20:i]))
                pl = float(np.min(l_new[i - 20:i]))
                if c_new[i] > ph:
                    regime_dir = 1
                    regime_rem = persist_bars
                elif c_new[i] < pl:
                    regime_dir = -1
                    regime_rem = persist_bars

        datr = atr_wilder_np(h_new, l_new, c_new, 20)
        planted_assets[sym] = AssetBars(
            symbol=sym, asset_class=b.asset_class, tf=b.tf,
            t_open=b.t_open.copy(), t_close=b.t_close.copy(),
            o=o_new, h=h_new, l=l_new, c=c_new, v=b.v.copy(),
            n_min=b.n_min.copy(), is_stub=b.is_stub.copy(),
            daily_atr20=datr, day_id=b.day_id.copy(), minute_of_day=b.minute_of_day.copy(),
        )

    return MarketBundle(
        bundle_id=f"{real_bundle.bundle_id}_PLANTED_{seed}",
        asset_class=real_bundle.asset_class,
        tf=real_bundle.tf,
        assets=planted_assets,
        weights=get_equal_sector_weights(list(planted_assets.keys())),
        rf_daily={k: 0.0 for k in real_bundle.rf_daily},
        max_ts_enforced=real_bundle.max_ts_enforced,
        data_sha256=f"planted_{seed}",
    )


def run_baseline_screen(
    bundle_zone1: MarketBundle,
    schedule: ExperimentSchedule,
    families: List[str],
    n_placebo_shifts: int = 300,
) -> List[Dict]:
    """
    Opus Step 5 (Baseline-First Gate):
    Evaluates all zero-filter default seeds against the Circular-Shift Placebo BEFORE evolution!
    """
    fc = {sym: FeatureCache(bars) for sym, bars in bundle_zone1.assets.items()}
    cm_1x = get_cost_model(bundle_zone1.asset_class, scale=1.0)
    results: List[Dict] = []

    for g in default_seed_genomes(families):
        ev_1x = evaluate_genome_on_window(
            bundle_zone1, fc, g, schedule.zone1_start_ts, schedule.zone1_end_ts, cost_scale=1.0
        )
        ev_2x = evaluate_genome_on_window(
            bundle_zone1, fc, g, schedule.zone1_start_ts, schedule.zone1_end_ts, cost_scale=2.0, fixed_beta=ev_1x["beta"]
        )
        plac = run_circular_shift_placebo(
            bundle_zone1, fc, g, schedule.zone1_start_ts, schedule.zone1_end_ts,
            cost_model=cm_1x, fixed_beta=ev_1x["beta"],
            n_shifts=n_placebo_shifts, seed=42 + abs(hash(g.genome_hash)) % 100000,
        )
        results.append({
            "family": g.family,
            "horizon": g.horizon,
            "genome": g.to_dict(),
            "sr_alpha_1x": round(ev_1x["sr_alpha"], 4),
            "sr_excess_1x": round(ev_1x["sr_excess"], 4),
            "e_r_1x": round(ev_1x["e_r"], 4),
            "e_r_2x": round(ev_2x["e_r"], 4),
            "max_dd_1x": round(ev_1x["max_dd"], 4),
            "trades_exec": ev_1x["n_trades_exec"],
            "episodes_exec": ev_1x["n_episodes_exec"],
            "placebo_p95": round(plac["placebo_p95_sr"], 4),
            "placebo_p_value": round(plac["placebo_p_value"], 4),
            "beats_placebo": plac["passed_g3"],
            "breakdown": ev_1x["breakdown"],
        })

    results.sort(key=lambda r: r["sr_alpha_1x"], reverse=True)
    return results
