#!/usr/bin/env python3
"""
p1_crypto_breadth.py
====================
Opus Round-2 Priority P1:
1. Frozen Crypto Breadth Test on 25-30 previously UNUSED coins (EXCLUDING BTC, ETH, BNB, XRP, SOL!),
   explicitly including fallen former Top-20/30 coins (anti-survivorship control) with ZERO evolution!
   Evaluates FROZEN F01_1D and F03_1D on 2018-2022, 2023-2026, and Full 2018-2026 at 1x, 1.5x, 2x costs,
   with separate Long/Short SR_alpha, Survivors vs. Fallen-Coins split, and exact 500-shift Placebo!
2. Pre-registered Equal-Risk `1d + 4h` Ensemble on the 5 Majors with exact daily return correlation.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

from .config import (
    CRYPTO_5_SYMBOLS,
    LAB_DIR,
    RESULTS_DIR,
    SCHEDULES,
    get_cost_model,
    utc_ts,
)
from .data_loader import AssetBars, MarketBundle, _compute_calendar_fields, _hash_assets, build_market_bundle, load_irx_daily_rf
from .evolution import evaluate_genome_on_window, run_circular_shift_placebo
from .genome import StrategyGenome
from .indicators import atr_wilder_np
from .metrics import annualized_sharpe, compute_alpha_returns, max_drawdown_from_returns
from .strategies import FeatureCache

BREADTH_DATA_DIR = LAB_DIR / "data" / "crypto_breadth_1d"

# 30 previously UNUSED Binance USDT pairs (STRICTLY disjoint from BTC, ETH, BNB, XRP, SOL)
# Explicitly balanced between legacy/fallen former Top-25 coins and 2020-21 cycle majors!
LEGACY_FALLEN_COINS = [
    "LTCUSDT", "ADAUSDT", "TRXUSDT", "XLMUSDT", "ETCUSDT",
    "NEOUSDT", "IOTAUSDT", "QTUMUSDT", "VETUSDT", "ONTUSDT",
    "ZILUSDT", "ZECUSDT", "DASHUSDT", "BATUSDT", "BCHUSDT",
    "ALGOUSDT", "ATOMUSDT", "FILUSDT", "ICPUSDT", "EOSUSDT",
]
CYCLE_MAJOR_COINS = [
    "LINKUSDT", "DOGEUSDT", "DOTUSDT", "AVAXUSDT", "UNIUSDT",
    "AAVEUSDT", "NEARUSDT", "SANDUSDT", "MANAUSDT", "CRVUSDT",
]
UNUSED_CRYPTO_UNIVERSE = LEGACY_FALLEN_COINS + CYCLE_MAJOR_COINS

# EXACT FROZEN Round-1 Genomes (ZERO re-optimization!)
FROZEN_F01_1D = StrategyGenome(
    family="F01_DONCHIAN_BREAKOUT", horizon="SHORT_HOLD",
    p1_idx=2, p2_idx=1, sl_idx=3, exit_mode=2, exit_param_idx=0, filters=(),
)  # p1=30, p2=0.25, SL=1.5x DailyATR, SIGNAL_EXIT, 0 filters

FROZEN_F03_1D = StrategyGenome(
    family="F03_VOL_SQUEEZE_BREAK", horizon="SHORT_HOLD",
    p1_idx=2, p2_idx=1, sl_idx=2, exit_mode=0, exit_param_idx=1, filters=(),
)  # p1=30, p2=1.0, SL=1.0x DailyATR, ATR_TRAIL 1.5x, 0 filters (Gen-0 & 3/3 Outer-Fold winner)

FROZEN_F01_4H = StrategyGenome(
    family="F01_DONCHIAN_BREAKOUT", horizon="SWING_HOLD",
    p1_idx=2, p2_idx=0, sl_idx=2, exit_mode=2, exit_param_idx=0, filters=(),
)  # p1=30, p2=0.0, SL=1.0x DailyATR, SIGNAL_EXIT, 0 filters


def _fetch_binance_1d(symbol: str, start_ms: int, end_ms: int) -> Optional[pd.DataFrame]:
    url = "https://api.binance.com/api/v3/klines"
    rows = []
    cur = start_ms
    while cur < end_ms:
        r = requests.get(
            url,
            params={"symbol": symbol, "interval": "1d", "startTime": cur, "endTime": end_ms, "limit": 1000},
            timeout=20,
        )
        if r.status_code == 400:
            # Symbol may be delisted/unavailable on spot REST
            return None
        r.raise_for_status()
        batch = r.json()
        if not batch:
            break
        rows.extend(batch)
        last_open = int(batch[-1][0])
        if last_open <= cur or len(batch) < 1000:
            break
        cur = last_open + 86400 * 1000
        time.sleep(0.08)

    if not rows:
        return None
    df = pd.DataFrame({
        "t_open": [int(x[0]) // 1000 for x in rows],
        "o": [float(x[1]) for x in rows],
        "h": [float(x[2]) for x in rows],
        "l": [float(x[3]) for x in rows],
        "c": [float(x[4]) for x in rows],
        "v": [float(x[5]) for x in rows],
    })
    df = df.sort_values("t_open").drop_duplicates("t_open").reset_index(drop=True)
    return df


def load_or_download_breadth_bundle() -> Tuple[MarketBundle, List[str]]:
    BREADTH_DATA_DIR.mkdir(parents=True, exist_ok=True)
    start_ms = utc_ts("2017-08-01") * 1000
    end_ms = utc_ts("2026-11-28", True) * 1000

    assets: Dict[str, AssetBars] = {}
    unavailable: List[str] = []

    for sym in UNUSED_CRYPTO_UNIVERSE:
        assert sym not in CRYPTO_5_SYMBOLS, f"Leak: {sym} was in Round-1 Crypto-5!"
        p = BREADTH_DATA_DIR / f"{sym}.parquet"
        if p.exists():
            df = pd.read_parquet(p)
        else:
            df = _fetch_binance_1d(sym, start_ms, end_ms)
            if df is None or len(df) < 365:
                unavailable.append(sym)
                continue
            df.to_parquet(p, index=False, compression="zstd")

        if len(df) < 365:
            unavailable.append(sym)
            continue
        t_open = df["t_open"].to_numpy(dtype=np.int64)
        t_close = t_open + 86400
        o = df["o"].to_numpy(dtype=np.float64)
        h = df["h"].to_numpy(dtype=np.float64)
        l = df["l"].to_numpy(dtype=np.float64)
        c = df["c"].to_numpy(dtype=np.float64)
        v = df["v"].to_numpy(dtype=np.float64)
        datr = atr_wilder_np(h, l, c, 20)
        day_id, mod = _compute_calendar_fields(t_open, "CRYPTO")
        assets[sym] = AssetBars(
            symbol=sym, asset_class="CRYPTO", tf="1d",
            t_open=t_open, t_close=t_close, o=o, h=h, l=l, c=c, v=v,
            n_min=np.full(len(c), 1440, dtype=np.int32),
            is_stub=np.zeros(len(c), dtype=bool),
            daily_atr20=datr, day_id=day_id, minute_of_day=mod,
        )

    n = max(1, len(assets))
    weights = {s: 1.0 / n for s in assets}
    bundle = MarketBundle(
        bundle_id="CRYPTO_BREADTH_UNUSED_1D",
        asset_class="CRYPTO",
        tf="1d",
        assets=assets,
        weights=weights,
        rf_daily=load_irx_daily_rf(annual_days=365.0),
        max_ts_enforced=utc_ts("2026-11-28", True),
        data_sha256=_hash_assets(assets),
    )
    return bundle, unavailable


def run_p1_breadth_and_ensemble() -> Dict:
    t0 = time.time()
    bundle, unavailable = load_or_download_breadth_bundle()
    fc = {sym: FeatureCache(b) for sym, b in bundle.assets.items()}

    windows = {
        "W1_2018_2022": (utc_ts("2018-01-01"), utc_ts("2022-12-31", True)),
        "W2_2023_2026": (utc_ts("2023-01-01"), utc_ts("2026-11-28", True)),
        "FULL_2018_2026": (utc_ts("2018-01-01"), utc_ts("2026-11-28", True)),
    }

    breadth_results: Dict[str, Dict] = {}
    for label, g in [("F01_DONCHIAN_1D_FROZEN", FROZEN_F01_1D), ("F03_VOL_SQUEEZE_1D_FROZEN", FROZEN_F03_1D)]:
        strat_res = {"genome": g.to_dict(), "windows": {}}
        for wname, (ts0, ts1) in windows.items():
            ev1 = evaluate_genome_on_window(bundle, fc, g, ts0, ts1, cost_scale=1.0, compute_dir_sr=True)
            ev15 = evaluate_genome_on_window(bundle, fc, g, ts0, ts1, cost_scale=1.5)
            ev2 = evaluate_genome_on_window(bundle, fc, g, ts0, ts1, cost_scale=2.0)

            # Per-coin positive rate + Legacy/Fallen vs Cycle-Major breakdown
            per_sym_er = {}
            for sym, trs in ev1["sim"].per_asset_trades.items():
                if trs:
                    per_sym_er[sym] = float(np.mean([t.net_r for t in trs]))
            pos_coins = sum(1 for v in per_sym_er.values() if v > 0.0)
            legacy_ers = [v for s, v in per_sym_er.items() if s in LEGACY_FALLEN_COINS]
            cycle_ers = [v for s, v in per_sym_er.items() if s in CYCLE_MAJOR_COINS]

            entry = {
                "sr_alpha_1x": round(ev1["sr_alpha"], 4),
                "long_sr_alpha_1x": ev1.get("long_sr_alpha", 0.0),
                "short_sr_alpha_1x": ev1.get("short_sr_alpha", 0.0),
                "sr_excess_1x": round(ev1["sr_excess"], 4),
                "max_dd_1x": round(ev1["max_dd"], 4),
                "e_r_1x": round(ev1["e_r"], 4),
                "sr_alpha_15x": round(ev15["sr_alpha"], 4),
                "e_r_15x": round(ev15["e_r"], 4),
                "sr_alpha_2x": round(ev2["sr_alpha"], 4),
                "e_r_2x": round(ev2["e_r"], 4),
                "trades_exec": ev1["n_trades_exec"],
                "episodes_exec": ev1["n_episodes_exec"],
                "coins_traded": len(per_sym_er),
                "coins_positive": pos_coins,
                "pct_coins_positive": round(pos_coins / max(1, len(per_sym_er)), 3),
                "median_coin_er": round(float(np.median(list(per_sym_er.values()))) if per_sym_er else 0.0, 4),
                "legacy_fallen_median_er": round(float(np.median(legacy_ers)) if legacy_ers else 0.0, 4),
                "cycle_major_median_er": round(float(np.median(cycle_ers)) if cycle_ers else 0.0, 4),
                "breakdown_1x": ev1["breakdown"],
            }
            # Exact valid Circular-Shift Placebo on FULL_2018_2026 (ZERO evolution on these coins!)
            if wname == "FULL_2018_2026":
                plac = run_circular_shift_placebo(
                    bundle, fc, g, ts0, ts1,
                    cost_model=get_cost_model("CRYPTO", scale=1.0),
                    fixed_beta=ev1["beta"], n_shifts=300, seed=7771 if "F01" in label else 7772,
                )
                entry["placebo_exact_300"] = plac
            strat_res["windows"][wname] = entry
        breadth_results[label] = strat_res

    # Part 2: Pre-registered Equal-Risk 1d + 4h Ensemble on the 5 Majors (descriptive check + daily correlation)
    b1d = build_market_bundle("CR1D_ALL", CRYPTO_5_SYMBOLS, "CRYPTO", "1d", max_ts=utc_ts("2026-11-28", True))
    b4h = build_market_bundle("CR4H_ALL", CRYPTO_5_SYMBOLS, "CRYPTO", "4h", max_ts=utc_ts("2026-11-28", True))
    fc1d = {s: FeatureCache(b) for s, b in b1d.assets.items()}
    fc4h = {s: FeatureCache(b) for s, b in b4h.assets.items()}

    ens_report = {}
    for wname, (ts0, ts1) in windows.items():
        e1d = evaluate_genome_on_window(b1d, fc1d, FROZEN_F01_1D, ts0, ts1, cost_scale=1.0)
        e4h = evaluate_genome_on_window(b4h, fc4h, FROZEN_F01_4H, ts0, ts1, cost_scale=1.0)
        e1d_f3 = evaluate_genome_on_window(b1d, fc1d, FROZEN_F03_1D, ts0, ts1, cost_scale=1.0)

        # Align daily alpha arrays on common days
        common = np.intersect1d(e1d["sim"].days, e4h["sim"].days)
        i1 = np.searchsorted(e1d["sim"].days, common)
        i4 = np.searchsorted(e4h["sim"].days, common)
        a1 = e1d["alpha"][i1]
        a4 = e4h["alpha"][i4]
        n1 = e1d["sim"].daily_net_ret[i1]
        n4 = e4h["sim"].daily_net_ret[i4]

        # Volatility-equalized (equal-risk) 50/50 ensemble
        s1 = max(1e-9, float(np.std(a1, ddof=1)))
        s4 = max(1e-9, float(np.std(a4, ddof=1)))
        w1 = (1.0 / s1) / ((1.0 / s1) + (1.0 / s4))
        w4 = 1.0 - w1
        a_ens = w1 * a1 + w4 * a4
        n_ens = w1 * n1 + w4 * n4
        corr_1d_4h = float(np.corrcoef(a1, a4)[0, 1]) if len(common) > 10 else 0.0

        # Also check correlation between F01_1D and F03_1D
        c13 = np.intersect1d(e1d["sim"].days, e1d_f3["sim"].days)
        a1_c = e1d["alpha"][np.searchsorted(e1d["sim"].days, c13)]
        a3_c = e1d_f3["alpha"][np.searchsorted(e1d_f3["sim"].days, c13)]
        corr_f01_f03 = float(np.corrcoef(a1_c, a3_c)[0, 1]) if len(c13) > 10 else 0.0
        a_13_ens = 0.5 * a1_c + 0.5 * a3_c

        ens_report[wname] = {
            "corr_f01_1d_vs_4h": round(corr_1d_4h, 4),
            "sr_alpha_f01_1d": round(annualized_sharpe(a1, 365.0), 4),
            "sr_alpha_f01_4h": round(annualized_sharpe(a4, 365.0), 4),
            "sr_alpha_eqrisk_1d_4h": round(annualized_sharpe(a_ens, 365.0), 4),
            "max_dd_eqrisk_1d_4h": round(max_drawdown_from_returns(n_ens), 4),
            "corr_f01_1d_vs_f03_1d": round(corr_f01_f03, 4),
            "sr_alpha_f03_1d": round(annualized_sharpe(a3_c, 365.0), 4),
            "sr_alpha_50_50_f01_f03_1d": round(annualized_sharpe(a_13_ens, 365.0), 4),
        }

    out = {
        "task": "P1_CRYPTO_BREADTH_AND_ENSEMBLE",
        "unused_coins_loaded": sorted(bundle.assets.keys()),
        "n_unused_coins": len(bundle.assets),
        "unavailable_or_delisted": unavailable,
        "data_sha256": bundle.data_sha256,
        "breadth_results": breadth_results,
        "majors_ensemble_descriptive": ens_report,
        "elapsed_sec": round(time.time() - t0, 2),
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_p = RESULTS_DIR / "p1_crypto_breadth.json"
    out_p.write_text(json.dumps(out, indent=2))
    return out


if __name__ == "__main__":
    res = run_p1_breadth_and_ensemble()
    print(json.dumps({k: v for k, v in res.items() if k != "unused_coins_loaded"}, indent=2))
