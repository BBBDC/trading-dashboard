#!/usr/bin/env python3
"""
backtest_audit/run_crypto_trend_holdout.py
==========================================
Teil 1: Einmalige Holdout-Pruefung (2023-01-01 .. 2026-12-31) gemaess
knowledge_base/CRYPTO_TREND_HOLDOUT_PREREGISTRATION.md fuer:
  1. CRYPTO_1d | BL_Donchian_20  (MC p95 DD Limit: 15.14 R)
  2. CRYPTO_8h | BL_WMA233_Trend (MC p95 DD Limit: 16.94 R)

Inklusive:
- Long- vs. Short-Zerlegung
- Naive Trend-Beta-Baseline (Close > WMA233 Long-Filter)
- 1x (20 bp) und 2x (40 bp) Kosten-Stresstest
- Datum-geclusterter t-Statistik + Stationary Block-Bootstrap
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.degencoder_ablation import AUDIT_CACHE_DIR
from backtest_audit.indicators import atr_wilder
from backtest_audit.monte_carlo_bootstrap import max_drawdown_r, stationary_block_bootstrap
from backtest_audit.run_single_indicator_study import _wma_series, compute_all_single_signals
from data_lake.timeframe_aggregator import load_parquet_bars

CRYPTO_UNIVERSE = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]


def simulate_with_details(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    sigs_by_sym: Dict[str, List[int]],
    start_ts: int,
    end_ts: int,
    cost_rt_frac: float,
) -> Tuple[List[Tuple[int, int, float]], Dict[str, Any]]:
    """Return chronological (exit_ts, dir, net_r) trades + summary metrics."""
    events: List[Tuple[int, int, int, float]] = []  # (exit_ts, entry_day, dir, net_r)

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
        sig_arr = sigs_by_sym[sym]

        pos_dir = 0
        entry_p = sl = tp1 = tp2 = init_risk = 0.0
        entry_day = 0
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
                        events.append((bt, entry_day, 1, gross_r - (entry_p * cost_rt_frac) / init_risk))
                        pos_dir = 0
                        continue
                    if h_p >= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        events.append((bt, entry_day, 1, gross_r - (entry_p * cost_rt_frac) / init_risk))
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
                        events.append((bt, entry_day, -1, gross_r - (entry_p * cost_rt_frac) / init_risk))
                        pos_dir = 0
                        continue
                    if l_p <= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        events.append((bt, entry_day, -1, gross_r - (entry_p * cost_rt_frac) / init_risk))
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
                    entry_day = bt // 86400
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
    r_list = [e[3] for e in events]
    m = len(r_list)
    if m < 5:
        return [], {"trades": m}

    wins = [r for r in r_list if r > 0]
    losses = [r for r in r_list if r < 0]
    gw, gl = sum(wins), -sum(losses)
    pf = (gw / gl) if gl > 1e-12 else 99.0
    mean_r = sum(r_list) / m

    by_day: Dict[int, List[float]] = {}
    for _, d, _, r in events:
        by_day.setdefault(d, []).append(r)
    g = len(by_day)
    cluster_var = sum((sum(x - mean_r for x in rs)) ** 2 for rs in by_day.values())
    se_cl = math.sqrt((g / max(1, g - 1)) * cluster_var) / m
    t_cl = (mean_r / se_cl) if se_cl > 1e-12 else 0.0

    long_r = [e[3] for e in events if e[2] == 1]
    short_r = [e[3] for e in events if e[2] == -1]
    bb = stationary_block_bootstrap(r_list, n_boot=2000, mean_block=10.0, seed=42)

    return [(e[0], e[2], e[3]) for e in events], {
        "trades": m,
        "wr": round(len(wins) / m * 100.0, 1),
        "pf": round(pf, 3),
        "exp_r": round(mean_r, 4),
        "total_r": round(sum(r_list), 2),
        "max_dd_r": round(max_drawdown_r(r_list), 2),
        "t_clustered": round(t_cl, 2),
        "boot_p": bb["boot_p_value"],
        "boot_ci95": bb["boot_exp_r_ci95"],
        "long_trades": len(long_r),
        "long_total_r": round(sum(long_r), 2),
        "short_trades": len(short_r),
        "short_total_r": round(sum(short_r), 2),
    }


def build_naive_beta_signals(bars_by_sym: Dict[str, List[Dict[str, Any]]]) -> Dict[str, List[int]]:
    """Naive Trend-Beta Benchmark: Long whenever Close > WMA233 (same exit/flat rules)."""
    out: Dict[str, List[int]] = {}
    for sym, bars in bars_by_sym.items():
        c = [float(b["c"]) for b in bars]
        wma233 = _wma_series(c, 233)
        arr = [0] * len(bars)
        for t in range(233, len(bars)):
            if wma233[t] is not None and c[t] > wma233[t]:
                arr[t] = 1
        out[sym] = arr
    return out


def main() -> None:
    t_start = int(datetime(2023, 1, 1, tzinfo=timezone.utc).timestamp())
    t_end = int(datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())

    specs = [
        ("CRYPTO_1d", "1d", "BL_Donchian_20", 15.14),
        ("CRYPTO_8h", "8h", "BL_WMA233_Trend", 16.94),
    ]

    results: List[Dict[str, Any]] = []
    print("=== EINMALIGER KRYPTO-HOLDOUT (2023-01-01 .. 2026-11-28, Pre-Registered) ===")

    for label, tf, ind, dd_limit in specs:
        bars_by_sym = {s: load_parquet_bars(s, tf, complete_only=True) for s in CRYPTO_UNIVERSE}
        sigs_by_sym = {s: compute_all_single_signals(bars)[ind] for s, bars in bars_by_sym.items()}
        beta_sigs = build_naive_beta_signals(bars_by_sym)

        _, m1 = simulate_with_details(bars_by_sym, sigs_by_sym, t_start, t_end, 0.0020)
        _, m2 = simulate_with_details(bars_by_sym, sigs_by_sym, t_start, t_end, 0.0040)
        _, m_beta = simulate_with_details(bars_by_sym, beta_sigs, t_start, t_end, 0.0020)

        go = bool(
            m1.get("trades", 0) >= 40
            and m1.get("exp_r", 0.0) > 0.0
            and m2.get("exp_r", 0.0) > 0.0
            and m1.get("pf", 0.0) >= 1.20
            and (m1.get("t_clustered", 0.0) >= 1.65 or m1.get("boot_p", 1.0) < 0.05)
            and m1.get("max_dd_r", 999.0) <= dd_limit
        )

        rec = {
            "basket": label,
            "tf": tf,
            "indicator": ind,
            "dd_limit_mc_p95": dd_limit,
            "holdout_1x": m1,
            "holdout_2x_exp_r": m2.get("exp_r", 0.0),
            "naive_beta_benchmark": m_beta,
            "GO": go,
        }
        results.append(rec)

        print(f"\n[{label} | {ind}] -> GO={go}")
        print(
            f"  1x (20bp): tr={m1.get('trades')} WR={m1.get('wr')}% PF={m1.get('pf')} "
            f"E[R]={m1.get('exp_r'):+.4f} Tot={m1.get('total_r'):+.2f}R DD={m1.get('max_dd_r')}R (Limit {dd_limit}R) "
            f"t_cl={m1.get('t_clustered'):+.2f} Boot_p={m1.get('boot_p')}"
        )
        print(f"  2x (40bp): E[R]={m2.get('exp_r'):+.4f}")
        print(f"  Long/Short: Long={m1.get('long_trades')} ({m1.get('long_total_r'):+.2f}R) | Short={m1.get('short_trades')} ({m1.get('short_total_r'):+.2f}R)")
        print(f"  Beta-Bench (Close>WMA233 Long): tr={m_beta.get('trades')} PF={m_beta.get('pf')} E[R]={m_beta.get('exp_r'):+.4f} Tot={m_beta.get('total_r'):+.2f}R DD={m_beta.get('max_dd_r')}R")

    out_p = AUDIT_CACHE_DIR / "crypto_trend_holdout_report.json"
    out_p.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nGespeichert: {out_p}")


if __name__ == "__main__":
    main()
