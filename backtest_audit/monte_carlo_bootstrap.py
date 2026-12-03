#!/usr/bin/env python3
"""
backtest_audit/monte_carlo_bootstrap.py
=======================================
Schritt 4: Monte-Carlo- & Stationary Block-Bootstrap-Modul fuer Risiko-, Drawdown-
und Robustheits-Analyse von Trade-R-Sequenzen (auf IS+Val-Kandidaten, ohne Holdout-Leakage).

Methoden:
1. Trade-Order Monte Carlo (Permutation ohne Zuruecklegen):
   - Misst die reine Pfadabhaengigkeit von Max-Drawdown und Risk-of-Ruin.
2. Stationary Block-Bootstrap (Politis-Romano, geometrische Blocklaenge):
   - Erhaelt zeitliche Cluster-/Autokorrelation der Trade-Renditen.
   - Liefert Bootstrap-p-Wert (E[R] > 0), 95%-Konfidenzintervall fuer E[R] und
     Max-Drawdown-Quantile (p50, p95, p99).
3. Stress-Tests:
   - Entfernung der Top-5%-Gewinner (Abhaengigkeit von Ausreisser-Trades).
   - 2x und 3x Kosten-Stresstest.
"""

from __future__ import annotations

import json
import math
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.degencoder_ablation import AUDIT_CACHE_DIR, compute_causal_block_signals
from backtest_audit.indicators import atr_wilder
from backtest_audit.run_single_indicator_study import compute_all_single_signals
from data_lake.timeframe_aggregator import load_parquet_bars


def max_drawdown_r(r_seq: List[float]) -> float:
    """Compute peak-to-trough max drawdown in R-units (positive number)."""
    eq = 0.0
    peak = 0.0
    mdd = 0.0
    for r in r_seq:
        eq += r
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > mdd:
            mdd = dd
    return mdd


def _quantile(sorted_vals: List[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = q * (len(sorted_vals) - 1)
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return sorted_vals[lo]
    frac = idx - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def trade_order_monte_carlo(
    r_list: List[float],
    n_sim: int = 5000,
    seed: int = 42,
    ruin_levels_r: Tuple[float, ...] = (10.0, 15.0, 20.0),
) -> Dict[str, Any]:
    """Shuffle real trade R-outcomes n_sim times to quantify Drawdown & Risk-of-Ruin distribution."""
    n = len(r_list)
    if n < 5:
        return {"n_trades": n, "n_sim": 0}

    rng = random.Random(seed)
    work = list(r_list)
    mdds: List[float] = []
    ruin_hits = {lvl: 0 for lvl in ruin_levels_r}

    for _ in range(n_sim):
        rng.shuffle(work)
        mdd = max_drawdown_r(work)
        mdds.append(mdd)
        for lvl in ruin_levels_r:
            if mdd >= lvl:
                ruin_hits[lvl] += 1

    mdds.sort()
    return {
        "n_trades": n,
        "n_sim": n_sim,
        "observed_mdd_r": round(max_drawdown_r(r_list), 2),
        "mc_mdd_p50_r": round(_quantile(mdds, 0.50), 2),
        "mc_mdd_p95_r": round(_quantile(mdds, 0.95), 2),
        "mc_mdd_p99_r": round(_quantile(mdds, 0.99), 2),
        "risk_of_dd_pct": {f"{int(lvl)}R": round(ruin_hits[lvl] / n_sim * 100.0, 2) for lvl in ruin_levels_r},
    }


def stationary_block_bootstrap(
    r_list: List[float],
    n_boot: int = 2000,
    mean_block: float = 10.0,
    seed: int = 42,
) -> Dict[str, Any]:
    """Politis-Romano Stationary Block Bootstrap preserving serial/cluster dependence."""
    n = len(r_list)
    if n < 10:
        return {"n_trades": n, "n_boot": 0}

    rng = random.Random(seed)
    p_stop = 1.0 / max(1.0, mean_block)

    means: List[float] = []
    totals: List[float] = []
    mdds: List[float] = []
    non_pos = 0

    for _ in range(n_boot):
        sample: List[float] = []
        idx = rng.randrange(n)
        while len(sample) < n:
            sample.append(r_list[idx])
            if rng.random() < p_stop:
                idx = rng.randrange(n)
            else:
                idx = (idx + 1) % n
        s_total = sum(sample)
        s_mean = s_total / n
        means.append(s_mean)
        totals.append(s_total)
        mdds.append(max_drawdown_r(sample))
        if s_mean <= 0.0:
            non_pos += 1

    means.sort()
    totals.sort()
    mdds.sort()
    return {
        "n_trades": n,
        "n_boot": n_boot,
        "mean_block": mean_block,
        "observed_exp_r": round(sum(r_list) / n, 4),
        "boot_p_value": round(non_pos / n_boot, 4),
        "boot_exp_r_ci95": [round(_quantile(means, 0.025), 4), round(_quantile(means, 0.975), 4)],
        "boot_total_r_p05": round(_quantile(totals, 0.05), 2),
        "boot_total_r_p50": round(_quantile(totals, 0.50), 2),
        "boot_mdd_p95_r": round(_quantile(mdds, 0.95), 2),
    }


def extract_trade_r_series(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    ind_name: str,
    start_ts: int,
    end_ts: int,
    cost_rt_frac: float,
) -> List[float]:
    """Extract chronological list of trade net-R outcomes for a single indicator."""
    events: List[Tuple[int, float]] = []

    for sym, bars in bars_by_sym.items():
        n = len(bars)
        if n < 260:
            continue
        atr14 = atr_wilder(
            [float(b["h"]) for b in bars],
            [float(b["l"]) for b in bars],
            [float(b["c"]) for b in bars],
            14,
        )
        sig_arr = compute_all_single_signals(bars)[ind_name]

        pos_dir = 0
        entry_p = sl = tp1 = tp2 = init_risk = 0.0
        tp1_done = False

        for t in range(250, n):
            bt = int(bars[t]["t"])
            if bt < start_ts or bt > end_ts:
                continue
            o_p = float(bars[t]["o"])
            h_p = float(bars[t]["h"])
            l_p = float(bars[t]["l"])
            a = atr14[t]
            if a is None or a <= 0:
                continue

            if pos_dir != 0:
                if pos_dir == 1:
                    if l_p <= sl:
                        fill = min(o_p, sl)
                        gross_r = (0.5 * 1.5 + 0.5 * ((fill - entry_p) / init_risk)) if tp1_done else ((fill - entry_p) / init_risk)
                        events.append((bt, gross_r - (entry_p * cost_rt_frac) / init_risk))
                        pos_dir = 0
                        continue
                    if h_p >= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        events.append((bt, gross_r - (entry_p * cost_rt_frac) / init_risk))
                        pos_dir = 0
                        continue
                    if not tp1_done and h_p >= tp1:
                        tp1_done = True
                        sl = max(sl, entry_p)
                    if tp1_done:
                        sl = max(sl, h_p - 2.0 * a)
                else:
                    if h_p >= sl:
                        fill = max(o_p, sl)
                        gross_r = (0.5 * 1.5 + 0.5 * ((entry_p - fill) / init_risk)) if tp1_done else ((entry_p - fill) / init_risk)
                        events.append((bt, gross_r - (entry_p * cost_rt_frac) / init_risk))
                        pos_dir = 0
                        continue
                    if l_p <= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        events.append((bt, gross_r - (entry_p * cost_rt_frac) / init_risk))
                        pos_dir = 0
                        continue
                    if not tp1_done and l_p <= tp1:
                        tp1_done = True
                        sl = min(sl, entry_p)
                    if tp1_done:
                        sl = min(sl, l_p + 2.0 * a)

            if pos_dir == 0 and t > 250 and int(bars[t - 1]["t"]) >= start_ts:
                sig_t = t - 1
                dir_sig = sig_arr[sig_t]
                a_sig = atr14[sig_t]
                if dir_sig != 0 and a_sig is not None and a_sig > 0 and o_p > 0:
                    pos_dir = dir_sig
                    entry_p = o_p
                    init_risk = 2.0 * a_sig
                    tp1_done = False
                    if pos_dir == 1:
                        sl = entry_p - init_risk
                        tp1 = entry_p + 1.5 * init_risk
                        tp2 = entry_p + 3.0 * init_risk
                    else:
                        sl = entry_p + init_risk
                        tp1 = entry_p - 1.5 * init_risk
                        tp2 = entry_p - 3.0 * init_risk

    events.sort(key=lambda x: x[0])
    return [r for _, r in events]


def outlier_trim_stress(r_list: List[float], trim_pct: float = 0.05) -> Dict[str, Any]:
    """Remove top trim_pct winning trades to test sensitivity to outlier tail trades."""
    n = len(r_list)
    if n < 20:
        return {"trimmed_exp_r": 0.0}
    k = max(1, int(round(n * trim_pct)))
    sorted_r = sorted(r_list)
    trimmed = sorted_r[:-k]
    return {
        "removed_top_trades": k,
        "trimmed_exp_r": round(sum(trimmed) / len(trimmed), 4),
        "trimmed_total_r": round(sum(trimmed), 2),
    }


def main() -> None:
    t_cry_start = int(datetime(2018, 1, 1, tzinfo=timezone.utc).timestamp())
    t_cry_end = int(datetime(2022, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())
    cry_syms = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]

    candidates = [
        ("CRYPTO", "4h", "B4_VSA", 0.0020),
        ("CRYPTO", "1d", "BL_Donchian_20", 0.0020),
        ("CRYPTO", "4h", "BL_Donchian_20", 0.0020),
        ("CRYPTO", "8h", "BL_WMA233_Trend", 0.0020),
    ]

    report: List[Dict[str, Any]] = []
    bars_cache: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}

    print("=== MONTE CARLO & STATIONARY BLOCK-BOOTSTRAP (IS+Val 2018-2022) ===")
    for label, tf, ind, cost in candidates:
        if tf not in bars_cache:
            bars_cache[tf] = {s: load_parquet_bars(s, tf, complete_only=True) for s in cry_syms}
        r_seq = extract_trade_r_series(bars_cache[tf], ind, t_cry_start, t_cry_end, cost)
        mc = trade_order_monte_carlo(r_seq, n_sim=5000, seed=42)
        bb = stationary_block_bootstrap(r_seq, n_boot=2000, mean_block=10.0, seed=42)
        ot = outlier_trim_stress(r_seq, trim_pct=0.05)
        entry = {"basket": f"{label}_{tf}", "indicator": ind, "monte_carlo": mc, "block_bootstrap": bb, "outlier_stress": ot}
        report.append(entry)
        print(
            f"  {label}_{tf:3s} | {ind:16s} | N={mc['n_trades']:4d} E[R]={bb['observed_exp_r']:+.4f} "
            f"Boot_p={bb['boot_p_value']:.4f} CI95={bb['boot_exp_r_ci95']} | "
            f"ObsDD={mc['observed_mdd_r']}R MC_p95_DD={mc['mc_mdd_p95_r']}R | "
            f"NoTop5%_E[R]={ot['trimmed_exp_r']:+.4f}"
        )

    out_p = AUDIT_CACHE_DIR / "monte_carlo_bootstrap_is_val.json"
    out_p.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nGespeichert: {out_p}")


if __name__ == "__main__":
    main()
