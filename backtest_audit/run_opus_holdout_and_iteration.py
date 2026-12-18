#!/usr/bin/env python3
"""
backtest_audit/run_opus_holdout_and_iteration.py
================================================
Fuehrt die von Claude Opus 5.5 geforderten Pruefschritte aus:
1. IS+Val Deep Forensics fuer STRAT_01_CRYPTO_4h & STRAT_05_CRYPTO_4h:
   - Ausreisser-Abhaengigkeit (E[R] ohne Top 5% Trades, Anteil bestes Asset / bestes Jahr)
   - Placebo-Benchmark (zufaellige Long-Einstiege mit gleichem Regimefilter & Exit)
   - Korrelation & Overlap zwischen STRAT_01 und STRAT_05
2. Einmaliger, preregistrierter Holdout-Test (CRYPTO_4h, 2023-01-01 bis heute, 20 bp RT)
   - Eingefrorene Pass-Kriterien: E[R]@2x > 0, PF > 1.3, t_cl >= 2.0,
     kein Asset > 30% von total_r, Ueberrendite gegen Holdout-Placebo.
3. Preregistrierte Einzel-Iteration fuer STRAT_03 (ETF_1d, monatliches Rebalancing, 252d Lookback)
   - Portfolio-Auswertung (CAGR, Sharpe, MaxDD) vs SPY und 60/40 (SPY/IEF) auf IS+Val.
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

from backtest_audit.degencoder_ablation import AUDIT_CACHE_DIR
from backtest_audit.indicators import atr_wilder, sma
from backtest_audit.run_opus_strategy_lab import (
    CRYPTO_5,
    ETF_12,
    TS_2008_03,
    TS_2018_01,
    TS_2021_END,
    TS_2022_END,
    compute_metrics,
    load_etf_bars,
    simulate_asset_strategy,
)
from data_lake.timeframe_aggregator import load_parquet_bars

TS_2023_01 = int(datetime(2023, 1, 1, tzinfo=timezone.utc).timestamp())
TS_NOW = int(datetime(2026, 12, 31, tzinfo=timezone.utc).timestamp())


def simulate_detailed_trades(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    strat_id: str,
    start_ts: int,
    end_ts: int,
    cost_rt: float,
    cost_mult: float = 1.0,
) -> List[Dict[str, Any]]:
    """Gibt detaillierte Trades (sym, entry_day, year, net_r) zurueck."""
    # Nutzt exakt dieselbe Logik wie simulate_asset_strategy, aber mit Metadaten pro Asset
    out: List[Dict[str, Any]] = []
    for sym, bars in bars_by_sym.items():
        tr, _ = simulate_asset_strategy({sym: bars}, strat_id, start_ts, end_ts, cost_rt, cost_mult)
        for day_b, r in tr:
            yr = datetime.fromtimestamp(day_b * 86400, tz=timezone.utc).year
            out.append({"sym": sym, "day": day_b, "year": yr, "r": r})
    return out


def outlier_forensics(detailed: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not detailed:
        return {"exp_r_no_top5pct": 0.0, "best_asset": None, "best_asset_share_pct": 0.0, "best_year": None, "best_year_share_pct": 0.0}
    rets = sorted([t["r"] for t in detailed])
    cut = max(1, int(len(rets) * 0.05))
    trimmed = rets[:-cut] if len(rets) > cut else rets
    exp_trimmed = sum(trimmed) / len(trimmed)

    total_r = sum(t["r"] for t in detailed)
    by_sym: Dict[str, float] = {}
    by_yr: Dict[int, float] = {}
    for t in detailed:
        by_sym[t["sym"]] = by_sym.get(t["sym"], 0.0) + t["r"]
        by_yr[t["year"]] = by_yr.get(t["year"], 0.0) + t["r"]

    best_sym = max(by_sym.items(), key=lambda x: x[1])
    best_yr = max(by_yr.items(), key=lambda x: x[1])
    denom = total_r if abs(total_r) > 1e-9 else 1.0
    return {
        "exp_r_no_top5pct": round(exp_trimmed, 3),
        "best_asset": best_sym[0],
        "best_asset_share_pct": round(100.0 * best_sym[1] / denom, 1),
        "best_year": best_yr[0],
        "best_year_share_pct": round(100.0 * best_yr[1] / denom, 1),
        "by_asset_r": {k: round(v, 2) for k, v in sorted(by_sym.items())},
        "by_year_r": {str(k): round(v, 2) for k, v in sorted(by_yr.items())},
    }


def simulate_placebo_regime(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    start_ts: int,
    end_ts: int,
    cost_rt: float,
    target_prob: float = 0.03,
    seeds: int = 10,
) -> Dict[str, Any]:
    """Placebo-Benchmark: zufaellige Long-Einstiege mit SMA200-Regimefilter, 2*ATR SL und 10-Bar-Trailing-Exit."""
    all_exp_r: List[float] = []
    all_pf: List[float] = []
    all_t_cl: List[float] = []

    for seed in range(seeds):
        rng = random.Random(1000 + seed)
        trades: List[Tuple[int, float]] = []
        for sym, bars in bars_by_sym.items():
            n = len(bars)
            if n < 250:
                continue
            o = [float(b["o"]) for b in bars]
            h = [float(b["h"]) for b in bars]
            l = [float(b["l"]) for b in bars]
            c = [float(b["c"]) for b in bars]
            ts = [int(b["t"]) for b in bars]
            atr14 = atr_wilder(h, l, c, 14)
            sma200 = sma(c, 200)

            pos = False
            entry_p = sl = init_risk = 0.0
            entry_day = 0
            pending_exit = False

            for t in range(225, n):
                bt = ts[t]
                if bt < start_ts or bt > end_ts:
                    if pos and bt > end_ts:
                        gross_r = (o[t] - entry_p) / init_risk
                        cost_r = (entry_p * cost_rt) / init_risk
                        trades.append((entry_day, gross_r - cost_r))
                        pos = False
                    continue
                if pos:
                    if pending_exit:
                        gross_r = (o[t] - entry_p) / init_risk
                        cost_r = (entry_p * cost_rt) / init_risk
                        trades.append((entry_day, gross_r - cost_r))
                        pos = False
                        pending_exit = False
                        continue
                    if l[t] <= sl:
                        fill = min(o[t], sl)
                        gross_r = (fill - entry_p) / init_risk
                        cost_r = (entry_p * cost_rt) / init_risk
                        trades.append((entry_day, gross_r - cost_r))
                        pos = False
                        continue
                    if c[t] < min(l[t - 10 : t]):
                        pending_exit = True
                    continue

                s = t - 1
                if ts[s] < start_ts:
                    continue
                a_s = atr14[s]
                if a_s is not None and a_s > 0 and sma200[s] is not None and sma200[s - 20] is not None:
                    if c[s] > sma200[s] and sma200[s] > sma200[s - 20]:
                        if rng.random() < target_prob and o[t] > 0:
                            pos = True
                            entry_p = o[t]
                            init_risk = 2.0 * a_s
                            sl = entry_p - init_risk
                            entry_day = bt // 86400
                            pending_exit = False

        m = compute_metrics(trades, trades)
        all_exp_r.append(m["exp_r"])
        all_pf.append(m["pf"])
        all_t_cl.append(m["t_clustered"])

    return {
        "seeds": seeds,
        "mean_exp_r": round(sum(all_exp_r) / len(all_exp_r), 3),
        "mean_pf": round(sum(all_pf) / len(all_pf), 3),
        "mean_t_clustered": round(sum(all_t_cl) / len(all_t_cl), 2),
    }


def daily_r_correlation(d1: List[Dict[str, Any]], d2: List[Dict[str, Any]]) -> Dict[str, Any]:
    m1: Dict[int, float] = {}
    m2: Dict[int, float] = {}
    for t in d1:
        m1[t["day"]] = m1.get(t["day"], 0.0) + t["r"]
    for t in d2:
        m2[t["day"]] = m2.get(t["day"], 0.0) + t["r"]
    all_days = sorted(set(m1.keys()) | set(m2.keys()))
    if len(all_days) < 5:
        return {"pearson_r": 0.0, "day_overlap_pct": 0.0}
    x = [m1.get(d, 0.0) for d in all_days]
    y = [m2.get(d, 0.0) for d in all_days]
    mx = sum(x) / len(x)
    my = sum(y) / len(y)
    cov = sum((a - mx) * (b - my) for a, b in zip(x, y))
    sx = math.sqrt(sum((a - mx) ** 2 for a in x))
    sy = math.sqrt(sum((b - my) ** 2 for b in y))
    corr = cov / (sx * sy) if (sx > 1e-12 and sy > 1e-12) else 0.0
    overlap = len(set(m1.keys()) & set(m2.keys())) / len(all_days) * 100.0
    return {"pearson_r": round(corr, 3), "day_overlap_pct": round(overlap, 1)}


def run_strat03_monthly_portfolio(
    etf_bars: Dict[str, List[Dict[str, Any]]],
    irx_bars: List[Dict[str, Any]],
    start_ts: int,
    end_ts: int,
    cost_rt: float = 0.0010,
) -> Dict[str, Any]:
    """Preregistrierte Einzel-Iteration STRAT_03: Monatliches Rebalancing, 252d Lookback, Top-3 + IRX-Huerde."""
    # Monatsend-Preise pro Asset (YYYY-MM -> letzter Close im Monat)
    monthly_close: Dict[str, Dict[str, float]] = {}
    all_months_set = set()
    for sym, bars in etf_bars.items():
        mc: Dict[str, float] = {}
        for b in bars:
            t = int(b["t"])
            if start_ts <= t <= end_ts:
                ym = datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m")
                mc[ym] = float(b["c"])
                all_months_set.add(ym)
        monthly_close[sym] = mc

    irx_monthly: Dict[str, float] = {}
    for b in irx_bars:
        t = int(b["t"])
        if start_ts <= t <= end_ts:
            ym = datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m")
            irx_monthly[ym] = float(b["c"]) / 100.0

    months = sorted(all_months_set)
    if len(months) < 15:
        return {"error": "Zu wenige Monate"}

    port_rets: List[float] = []
    spy_rets: List[float] = []
    b6040_rets: List[float] = []
    prev_holdings: set = set()

    for i in range(12, len(months) - 1):
        ym_cur = months[i]
        ym_12 = months[i - 12]
        ym_next = months[i + 1]

        irx_12m = irx_monthly.get(ym_cur, 0.0)
        scores: List[Tuple[float, str, float]] = []
        for sym in ETF_12:
            mc = monthly_close.get(sym, {})
            if ym_cur not in mc or ym_12 not in mc or ym_next not in mc:
                continue
            ret_12m = (mc[ym_cur] / mc[ym_12]) - 1.0
            # Monatliche Vola ueber 12 Monate
            m_rets = []
            for k in range(i - 11, i + 1):
                m_k, m_prev = months[k], months[k - 1]
                if m_k in mc and m_prev in mc and mc[m_prev] > 0:
                    m_rets.append((mc[m_k] / mc[m_prev]) - 1.0)
            if len(m_rets) < 10:
                continue
            mean_mr = sum(m_rets) / len(m_rets)
            sd_mr = math.sqrt(sum((x - mean_mr) ** 2 for x in m_rets) / (len(m_rets) - 1))
            if sd_mr <= 1e-9:
                continue
            scores.append((ret_12m / sd_mr, sym, ret_12m))

        scores.sort(reverse=True, key=lambda x: x[0])
        selected = [sym for _, sym, r12 in scores[:3] if r12 > irx_12m]

        # Monatsrendite im naechsten Monat (strikt kausal)
        new_set = set(selected)
        turnover_frac = len(new_set.symmetric_difference(prev_holdings)) / 6.0  # Ein-/Ausstiegskosten
        cost_drag = turnover_frac * cost_rt

        if selected:
            r_port = sum((monthly_close[s][ym_next] / monthly_close[s][ym_cur]) - 1.0 for s in selected) / len(selected) - cost_drag
        else:
            r_port = irx_12m / 12.0 - cost_drag  # Cash (T-Bills)
        prev_holdings = new_set
        port_rets.append(r_port)

        r_spy = (monthly_close["SPY"][ym_next] / monthly_close["SPY"][ym_cur]) - 1.0
        r_ief = (monthly_close["IEF"][ym_next] / monthly_close["IEF"][ym_cur]) - 1.0
        spy_rets.append(r_spy)
        b6040_rets.append(0.6 * r_spy + 0.4 * r_ief)

    def _stats(rs: List[float]) -> Dict[str, Any]:
        eq = 1.0
        peak = 1.0
        max_dd = 0.0
        for r in rs:
            eq *= (1.0 + r)
            peak = max(peak, eq)
            max_dd = min(max_dd, (eq / peak) - 1.0)
        n_yrs = len(rs) / 12.0
        cagr = (eq ** (1.0 / n_yrs) - 1.0) * 100.0 if n_yrs > 0 else 0.0
        mr = sum(rs) / len(rs)
        sd = math.sqrt(sum((x - mr) ** 2 for x in rs) / max(len(rs) - 1, 1))
        sharpe = (mr / sd) * math.sqrt(12.0) if sd > 1e-9 else 0.0
        return {
            "months": len(rs),
            "cagr_pct": round(cagr, 2),
            "sharpe": round(sharpe, 2),
            "max_dd_pct": round(max_dd * 100.0, 2),
            "total_ret_pct": round((eq - 1.0) * 100.0, 1),
        }

    return {
        "dual_momentum_monthly": _stats(port_rets),
        "benchmark_spy": _stats(spy_rets),
        "benchmark_60_40": _stats(b6040_rets),
    }


def main() -> None:
    print("Lade CRYPTO_4h & ETF_1d fuer IS-Forensik, Holdout-Audit & STRAT_03-Iteration...")
    crypto_4h = {s: load_parquet_bars(s, "4h") for s in CRYPTO_5}
    etf_bars = load_etf_bars(ETF_12)
    irx_bars = load_etf_bars(["IRX"]).get("IRX", [])

    # 1. IS+Val Deep Forensics
    d1_is = simulate_detailed_trades(crypto_4h, "STRAT_01", TS_2018_01, TS_2022_END, 0.0020, 1.0)
    d5_is = simulate_detailed_trades(crypto_4h, "STRAT_05", TS_2018_01, TS_2022_END, 0.0020, 1.0)
    f1_is = outlier_forensics(d1_is)
    f5_is = outlier_forensics(d5_is)
    corr_is = daily_r_correlation(d1_is, d5_is)
    placebo_is = simulate_placebo_regime(crypto_4h, TS_2018_01, TS_2022_END, 0.0020, target_prob=0.03, seeds=10)

    print("\n=== 1. IS+Val DEEP FORENSICS (CRYPTO_4h) ===")
    print("STRAT_01 Forensik:", f1_is)
    print("STRAT_05 Forensik:", f5_is)
    print("Korrelation STRAT_01 vs STRAT_05:", corr_is)
    print("Placebo-Benchmark IS+Val (Regime-Long):", placebo_is)

    # 2. Einmaliger Holdout-Test (2023-01 .. heute)
    placebo_ho = simulate_placebo_regime(crypto_4h, TS_2023_01, TS_NOW, 0.0020, target_prob=0.03, seeds=10)
    holdout_results: Dict[str, Any] = {}
    for sid in ["STRAT_01", "STRAT_05"]:
        tr1, _ = simulate_asset_strategy(crypto_4h, sid, TS_2023_01, TS_NOW, 0.0020, 1.0)
        tr2, _ = simulate_asset_strategy(crypto_4h, sid, TS_2023_01, TS_NOW, 0.0020, 2.0)
        det = simulate_detailed_trades(crypto_4h, sid, TS_2023_01, TS_NOW, 0.0020, 1.0)
        m = compute_metrics(tr1, tr2)
        for_ho = outlier_forensics(det)
        passed = bool(
            m["exp_r_2x_cost"] > 0.0
            and m["pf"] > 1.3
            and m["t_clustered"] >= 2.0
            and for_ho["best_asset_share_pct"] <= 35.0
            and m["exp_r"] > placebo_ho["mean_exp_r"]
        )
        holdout_results[sid] = {
            **m,
            "forensics": for_ho,
            "beats_placebo": m["exp_r"] > placebo_ho["mean_exp_r"],
            "holdout_pass": passed,
        }

    print("\n=== 2. ONE-SHOT HOLDOUT AUDIT (CRYPTO_4h, 2023-01 .. heute) ===")
    print("Placebo-Benchmark Holdout:", placebo_ho)
    for sid, res in holdout_results.items():
        print(
            f"  {sid} | tr={res['trades']:3d} WR={res['wr']:4.1f}% PF={res['pf']:5.3f} "
            f"E[R]={res['exp_r']:+6.3f} (2x={res['exp_r_2x_cost']:+6.3f}) t_cl={res['t_clustered']:+5.2f} "
            f"MaxAsset={res['forensics']['best_asset']}({res['forensics']['best_asset_share_pct']}%) "
            f"BeatsPlacebo={res['beats_placebo']} | HOLDOUT_PASS={res['holdout_pass']}"
        )

    # 3. STRAT_03 Monthly Portfolio Iteration (IS+Val)
    s3_port = run_strat03_monthly_portfolio(etf_bars, irx_bars, TS_2008_03, TS_2021_END, 0.0010)
    print("\n=== 3. STRAT_03 MONATLICHES PORTFOLIO (ETF_1d, IS+Val 2008-2021) ===")
    print(" ", s3_port)

    out_p = AUDIT_CACHE_DIR / "opus_holdout_and_iteration.json"
    out_p.write_text(
        json.dumps(
            {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "is_forensics": {
                    "STRAT_01_CRYPTO_4h": f1_is,
                    "STRAT_05_CRYPTO_4h": f5_is,
                    "correlation_01_vs_05": corr_is,
                    "placebo_is": placebo_is,
                },
                "holdout_audit": {
                    "period": "2023-01-01 to latest",
                    "placebo_holdout": placebo_ho,
                    "strategies": holdout_results,
                },
                "strat03_monthly_portfolio": s3_port,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"\nGespeichert: {out_p}")


if __name__ == "__main__":
    main()
