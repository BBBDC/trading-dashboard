#!/usr/bin/env python3
"""
backtest_audit/run_single_indicator_study.py
============================================
Schritt 2: Kausale Einzel-Indikator- & Multi-Timeframe-Studie (IS+Val, Holdout gesperrt).
Fuehrt die Idee aus indicator_predictive_deepdive.py in das strenge Ablations-Framework:

- 12 Einzel-Indikatoren (6 degencoder-Bausteine B1..B6 + 6 klassische Baselines), keine Kombinationen.
- Gepoolte Koerbe statt Einzel-Asset-Cherry-Picking:
    * Korb A: 10 US-ETFs auf 1D (IS+Val: 2008-03 .. 2021-12, 10 bp RT)
    * Korb B: 5 Krypto-Majors aus dem neuen Parquet-Lake auf 1h, 4h, 8h, 1d, 1w
              (IS+Val: 2018-01 .. 2022-12, 20 bp RT)
- Strikte Bar-by-Bar-Kausalitaet (Anti-Lookahead Unit-Test) + Entry zum Open(t+1).
- Konservativ SL vor TP1/TP2 + 1x und 2x Kosten-Stresstest.
- Datum-geclusterte t-Statistik (gegen zeitliche Korrelation bei Krypto) + Benjamini-Hochberg FDR
  ueber alle 72 Tests.
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.degencoder_ablation import (
    AUDIT_CACHE_DIR,
    BLOCKS,
    ETF_UNIVERSE,
    apply_bh_fdr,
    compute_causal_block_signals,
)
from backtest_audit.indicators import atr_wilder, rsi_wilder, sma
from degencoder_engine import calculate_ema as ema
from data_lake.timeframe_aggregator import load_parquet_bars

CRYPTO_LAKE_UNIVERSE = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]
CRYPTO_TFS = ["1h", "4h", "8h", "1d", "1w"]

BASELINES = [
    "BL_SMA200_Cross",
    "BL_WMA233_Trend",
    "BL_EMA21_55_Cross",
    "BL_Donchian_20",
    "BL_RSI14_MeanRev",
    "BL_BB20_2_Rev",
]
ALL_INDICATORS = BLOCKS + BASELINES


def _wma_series(series: List[float], length: int) -> List[Optional[float]]:
    n = len(series)
    out: List[Optional[float]] = [None] * n
    if n < length or length <= 0:
        return out
    denom = length * (length + 1) / 2.0
    weights = list(range(1, length + 1))
    for i in range(length - 1, n):
        window = series[i - length + 1 : i + 1]
        out[i] = sum(w * v for w, v in zip(weights, window)) / denom
    return out


def compute_baseline_signals(bars: List[Dict[str, Any]]) -> Dict[str, List[int]]:
    """Berechnet 6 strikt kausale Einzel-Indikator-Baselines (+1 LONG, -1 SHORT, 0 NEUTRAL)."""
    n = len(bars)
    out = {b: [0] * n for b in BASELINES}
    if n < 240:
        return out

    h = [float(b["h"]) for b in bars]
    l = [float(b["l"]) for b in bars]
    c = [float(b["c"]) for b in bars]

    sma200 = sma(c, 200)
    wma233 = _wma_series(c, 233)
    ema21 = ema(c, 21)
    ema55 = ema(c, 55)
    rsi14 = rsi_wilder(c, 14)
    sma20 = sma(c, 20)

    for t in range(234, n):
        # 1. SMA200 Cross
        if sma200[t] is not None and sma200[t - 1] is not None:
            if c[t] > sma200[t] and c[t - 1] <= sma200[t - 1]:
                out["BL_SMA200_Cross"][t] = 1
            elif c[t] < sma200[t] and c[t - 1] >= sma200[t - 1]:
                out["BL_SMA200_Cross"][t] = -1

        # 2. WMA233 Trend Cross (identische Trend-Basis wie degencoder RFE)
        if wma233[t] is not None and wma233[t - 1] is not None:
            if c[t] > wma233[t] and c[t - 1] <= wma233[t - 1]:
                out["BL_WMA233_Trend"][t] = 1
            elif c[t] < wma233[t] and c[t - 1] >= wma233[t - 1]:
                out["BL_WMA233_Trend"][t] = -1

        # 3. EMA 21/55 Cross
        if ema21[t] is not None and ema55[t] is not None and ema21[t - 1] is not None and ema55[t - 1] is not None:
            if ema21[t] > ema55[t] and ema21[t - 1] <= ema55[t - 1]:
                out["BL_EMA21_55_Cross"][t] = 1
            elif ema21[t] < ema55[t] and ema21[t - 1] >= ema55[t - 1]:
                out["BL_EMA21_55_Cross"][t] = -1

        # 4. Donchian 20 Breakout (Strict causal: High/Low der vorherigen 20 Kerzen [t-20 .. t-1])
        hi20 = max(h[t - 20 : t])
        lo20 = min(l[t - 20 : t])
        if c[t] > hi20:
            out["BL_Donchian_20"][t] = 1
        elif c[t] < lo20:
            out["BL_Donchian_20"][t] = -1

        # 5. RSI(14) Mean-Reversion Turn
        if rsi14[t] is not None and rsi14[t - 1] is not None:
            if rsi14[t - 1] < 30.0 and rsi14[t] >= 30.0:
                out["BL_RSI14_MeanRev"][t] = 1
            elif rsi14[t - 1] > 70.0 and rsi14[t] <= 70.0:
                out["BL_RSI14_MeanRev"][t] = -1

        # 6. Bollinger(20, 2.0) Mean-Reversion Re-Entry
        if sma20[t] is not None and sma20[t - 1] is not None:
            win = c[t - 19 : t + 1]
            mu = sma20[t]
            sd = math.sqrt(sum((x - mu) ** 2 for x in win) / 20.0)
            win_prev = c[t - 20 : t]
            mu_p = sma20[t - 1]
            sd_p = math.sqrt(sum((x - mu_p) ** 2 for x in win_prev) / 20.0)
            if c[t - 1] < (mu_p - 2.0 * sd_p) and c[t] >= (mu - 2.0 * sd):
                out["BL_BB20_2_Rev"][t] = 1
            elif c[t - 1] > (mu_p + 2.0 * sd_p) and c[t] <= (mu + 2.0 * sd):
                out["BL_BB20_2_Rev"][t] = -1

    return out


def compute_all_single_signals(bars: List[Dict[str, Any]]) -> Dict[str, List[int]]:
    sigs = compute_causal_block_signals(bars)
    sigs.update(compute_baseline_signals(bars))
    return sigs


def simulate_single_indicator(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    sigs_by_sym: Dict[str, Dict[str, List[int]]],
    ind_name: str,
    start_ts: int,
    end_ts: int,
    cost_rt_frac: float,
) -> Dict[str, Any]:
    """Simuliert einen Einzel-Indikator ueber alle Assets im Korb mit Datum-geclusterter t-Stat."""
    trades: List[Tuple[int, float]] = []  # (entry_day_bucket, net_r)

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
        sig_arr = sigs_by_sym[sym][ind_name]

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
                        cost_r = (entry_p * cost_rt_frac) / init_risk
                        trades.append((entry_day, gross_r - cost_r))
                        pos_dir = 0
                        continue
                    if h_p >= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        cost_r = (entry_p * cost_rt_frac) / init_risk
                        trades.append((entry_day, gross_r - cost_r))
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
                        cost_r = (entry_p * cost_rt_frac) / init_risk
                        trades.append((entry_day, gross_r - cost_r))
                        pos_dir = 0
                        continue
                    if l_p <= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        cost_r = (entry_p * cost_rt_frac) / init_risk
                        trades.append((entry_day, gross_r - cost_r))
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

    m = len(trades)
    if m < 5:
        return {
            "trades": m, "wr": 0.0, "pf": 0.0, "exp_r": 0.0,
            "total_r": 0.0, "t_stat": 0.0, "t_clustered": 0.0, "p_val": 1.0,
        }

    r_list = [r for _, r in trades]
    wins = [r for r in r_list if r > 0]
    losses = [r for r in r_list if r < 0]
    gw, gl = sum(wins), -sum(losses)
    pf = (gw / gl) if gl > 1e-12 else 99.0
    mean_r = sum(r_list) / m
    sd_r = math.sqrt(sum((r - mean_r) ** 2 for r in r_list) / (m - 1))
    t_stat = (mean_r / (sd_r / math.sqrt(m))) if sd_r > 1e-12 else 0.0

    # Cluster-robuste t-Statistik nach Einstiegs-Tag (verhindert Scheinsignifikanz bei gleichzeitigen Krypto-Signalen)
    by_day: Dict[int, List[float]] = {}
    for d, r in trades:
        by_day.setdefault(d, []).append(r)
    g_count = len(by_day)
    if g_count >= 5:
        cluster_var = sum((sum(r - mean_r for r in rs)) ** 2 for rs in by_day.values())
        # Small-sample cluster correction
        se_cluster = math.sqrt((g_count / (g_count - 1)) * cluster_var) / m
        t_clustered = (mean_r / se_cluster) if se_cluster > 1e-12 else 0.0
    else:
        t_clustered = t_stat

    # Konservativer p-Wert basiert auf t_clustered (einseitig)
    p_val = 0.5 * math.erfc(t_clustered / math.sqrt(2.0))
    return {
        "trades": m,
        "wr": round(len(wins) / m * 100.0, 1),
        "pf": round(pf, 3),
        "exp_r": round(mean_r, 3),
        "total_r": round(sum(r_list), 2),
        "t_stat": round(t_stat, 2),
        "t_clustered": round(t_clustered, 2),
        "p_val": round(p_val, 6),
    }


def run_causality_unit_test(bars: List[Dict[str, Any]]) -> None:
    sample = bars[:320]
    full_sigs = compute_all_single_signals(sample)
    for t_cut in (280, 300, 315):
        trunc_sigs = compute_all_single_signals(sample[: t_cut + 1])
        for name in ALL_INDICATORS:
            assert trunc_sigs[name][t_cut] == full_sigs[name][t_cut], f"Lookahead in {name} at bar {t_cut}!"
    print("CAUSALITY_UNIT_TEST_OK (0 Lookahead ueber alle 12 Einzel-Indikatoren)")


def main() -> None:
    all_rows: List[Dict[str, Any]] = []

    # 1. Korb A: 10 US-ETFs (1D, IS+Val 2008-03-01 .. 2021-12-31)
    etf_bars = {s: json.loads((AUDIT_CACHE_DIR / f"{s}_1d.json").read_text(encoding="utf-8")) for s in ETF_UNIVERSE}
    run_causality_unit_test(etf_bars["SPY"])

    t_etf_start = int(datetime(2008, 3, 1, tzinfo=timezone.utc).timestamp())
    t_etf_end = int(datetime(2021, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())
    etf_sigs = {s: compute_all_single_signals(bars) for s, bars in etf_bars.items()}
    for ind in ALL_INDICATORS:
        m1 = simulate_single_indicator(etf_bars, etf_sigs, ind, t_etf_start, t_etf_end, 0.0010)
        m2 = simulate_single_indicator(etf_bars, etf_sigs, ind, t_etf_start, t_etf_end, 0.0020)
        all_rows.append({
            "basket": "ETF_1D",
            "tf": "1d",
            "indicator": ind,
            **m1,
            "exp_r_2x_cost": m2["exp_r"],
        })

    # 2. Korb B: 5 Krypto-Majors aus dem Parquet-Lake (IS+Val 2018-01-01 .. 2022-12-31)
    t_cry_start = int(datetime(2018, 1, 1, tzinfo=timezone.utc).timestamp())
    t_cry_end = int(datetime(2022, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())

    for tf in CRYPTO_TFS:
        cry_bars = {s: load_parquet_bars(s, tf, complete_only=True) for s in CRYPTO_LAKE_UNIVERSE}
        cry_sigs = {s: compute_all_single_signals(bars) for s, bars in cry_bars.items()}
        for ind in ALL_INDICATORS:
            m1 = simulate_single_indicator(cry_bars, cry_sigs, ind, t_cry_start, t_cry_end, 0.0020)
            m2 = simulate_single_indicator(cry_bars, cry_sigs, ind, t_cry_start, t_cry_end, 0.0040)
            all_rows.append({
                "basket": f"CRYPTO_{tf}",
                "tf": tf,
                "indicator": ind,
                **m1,
                "exp_r_2x_cost": m2["exp_r"],
            })

    # Benjamini-Hochberg FDR ueber alle 72 Tests gemeinsam
    apply_bh_fdr(all_rows)
    for r in all_rows:
        r["gate_pass"] = bool(
            r["trades"] >= 100
            and r["pf"] >= 1.25
            and r["exp_r"] >= 0.12
            and r["exp_r_2x_cost"] > 0.0
            and r["q_fdr"] < 0.05
        )

    ranked = sorted(all_rows, key=lambda x: (x["exp_r"] if x["trades"] >= 100 else -99.0), reverse=True)
    print(f"\n=== SINGLE INDICATOR STUDY (72 Tests, IS+Val, Holdout gesperrt) ===")
    print("Top 15 nach E[R] (min. 100 Trades):")
    for r in ranked[:15]:
        print(
            f"  {r['basket']:10s} | {r['indicator']:18s} | tr={r['trades']:4d} WR={r['wr']:4.1f}% "
            f"PF={r['pf']:5.3f} E[R]={r['exp_r']:+6.3f} (2x={r['exp_r_2x_cost']:+6.3f}) "
            f"t_cl={r['t_clustered']:+5.2f} q_FDR={r['q_fdr']:.4f} | GATE={r['gate_pass']}"
        )

    passed = [r for r in all_rows if r["gate_pass"]]
    print(f"\nAnzahl Gate-Passer (q_FDR < 0.05, N>=100, PF>=1.25, E[R]>=0.12, 2x>0): {len(passed)} / {len(all_rows)}")

    out_p = AUDIT_CACHE_DIR / "single_indicator_study_is_val.json"
    out_p.write_text(
        json.dumps({"total_tests": len(all_rows), "gate_passers": passed, "results": all_rows}, indent=2),
        encoding="utf-8",
    )
    print(f"Gespeichert: {out_p}")


if __name__ == "__main__":
    main()
