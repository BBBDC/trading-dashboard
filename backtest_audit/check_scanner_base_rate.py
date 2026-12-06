#!/usr/bin/env python3
"""
backtest_audit/check_scanner_base_rate.py
=========================================
Misst die historische Basisrate der 7-fachen UND-Kette aus market_evaluator.py
(long_cand_valid / short_cand_valid) sowie der Beinahe-Signale (genau 1 fehlende Bedingung):
1. 10 Makro-ETFs (1d, 2008-2026, audit_cache)
2. 37 S&P-500 Aktien (1d, 2006-2026, sp500_1d)
3. 5 Krypto-Majors (4h + 1d Multi-TF, 2018-2026, parquet_lake)

Ziel (Opus-Audit): Pruefen, ob < ~5 Signale/Jahr herauskommen (Konstruktionsfehler)
oder eine realistische Basisrate im historischen Regime vorliegt.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.degencoder_ablation import AUDIT_CACHE_DIR, ETF_UNIVERSE, compute_causal_block_signals
from backtest_audit.indicators import rsi_wilder
from backtest_audit.run_sp500_diversified_study import SP500_37
from backtest_audit.run_sp500_rsi14_longterm import fetch_yahoo_adj_1d
from data_lake.timeframe_aggregator import load_parquet_bars
from degencoder_engine import calculate_degencoder_bands, calculate_ema


def evaluate_base_rate_series(bars_1d: List[Dict[str, Any]], bars_4h: List[Dict[str, Any]] | None = None) -> Dict[str, Any]:
    """Evaluate causal 7-gate condition pass/near-miss counts over bars_1d (with optional 4h alignment)."""
    n = len(bars_1d)
    if n < 260:
        return {"bars": n, "years": 0.0, "full_signals": 0, "near_misses": 0, "blockers": {}}

    c_1d = [float(b["c"]) for b in bars_1d]
    ema233_1d = calculate_ema(c_1d, 233)
    bands_1d = calculate_degencoder_bands(bars_1d).get("series", {})
    rfe_low = bands_1d.get("rfe_lower", [None] * n)
    rfe_up = bands_1d.get("rfe_upper", [None] * n)
    up_band = bands_1d.get("upper_band", [None] * n)
    low_band = bands_1d.get("lower_band", [None] * n)
    l_1d = [float(b["l"]) for b in bars_1d]
    h_1d = [float(b["h"]) for b in bars_1d]
    rsi_1d = rsi_wilder(c_1d, 14)

    sigs_1d = compute_causal_block_signals(bars_1d)

    # Map latest closed 4h RSI & signals if 4h bars provided
    rsi_4h_by_ts: Dict[int, float] = {}
    sig_4h_by_day: Dict[int, Dict[str, int]] = {}
    if bars_4h and len(bars_4h) > 50:
        c_4h = [float(b["c"]) for b in bars_4h]
        r_4h = rsi_wilder(c_4h, 14)
        s_4h = compute_causal_block_signals(bars_4h)
        for i, b in enumerate(bars_4h):
            day = int(b["t"]) // 86400
            if r_4h[i] is not None:
                rsi_4h_by_ts[day] = float(r_4h[i])
            dm = sig_4h_by_day.setdefault(day, {"B1": 0, "B2": 0, "B3": 0, "B4": 0, "B5": 0})
            for k, blk in (("B1", "B1_BandSig"), ("B2", "B2_FVG"), ("B3", "B3_OB"), ("B4", "B4_VSA"), ("B5", "B5_RSIDiv")):
                if s_4h[blk][i] != 0:
                    dm[k] = s_4h[blk][i]

    full_episodes = 0
    full_bars = 0
    near_miss_episodes = 0
    prev_full = False
    prev_nm = False
    all_blockers: Dict[str, int] = {}
    single_blockers: Dict[str, int] = {}

    for t in range(250, n):
        e233 = ema233_1d[t]
        if e233 is None:
            continue
        macro_bull = c_1d[t] >= e233
        macro_bear = not macro_bull

        day = int(bars_1d[t]["t"]) // 86400
        s4 = sig_4h_by_day.get(day, {})

        # Zone score Z (max 30)
        z_bull = 0
        z_bear = 0
        in_buy_pocket = (rfe_low[t] is not None and l_1d[t] <= rfe_low[t])
        in_sell_pocket = (rfe_up[t] is not None and h_1d[t] >= rfe_up[t])
        if in_buy_pocket:
            z_bull += 25
        if in_sell_pocket:
            z_bear += 25
        if sigs_1d["B3_OB"][t] == 1 or s4.get("B3") == 1:
            z_bull += 20
        elif sigs_1d["B3_OB"][t] == -1 or s4.get("B3") == -1:
            z_bear += 20
        if sigs_1d["B6_GoldPkt"][t] == 1:
            z_bull += 15
        if sigs_1d["B2_FVG"][t] == 1 or s4.get("B2") == 1:
            z_bull += 10
        elif sigs_1d["B2_FVG"][t] == -1 or s4.get("B2") == -1:
            z_bear += 10
        overbought = bool(up_band[t] is not None and c_1d[t] > up_band[t])
        oversold = bool(low_band[t] is not None and c_1d[t] < low_band[t])
        if oversold:
            z_bull += 10
        elif overbought:
            z_bear += 10
        z_bull = min(30, z_bull)
        z_bear = min(30, z_bear)

        # Trigger score T (max 40)
        t_bull = 0
        t_bear = 0
        has_buy_trig = False
        has_sell_trig = False
        if sigs_1d["B1_BandSig"][t] == 1 or s4.get("B1") == 1:
            t_bull += 30
            has_buy_trig = True
        elif sigs_1d["B1_BandSig"][t] == -1 or s4.get("B1") == -1:
            t_bear += 30
            has_sell_trig = True
        if sigs_1d["B5_RSIDiv"][t] == 1 or s4.get("B5") == 1:
            t_bull += 20
            has_buy_trig = True
        elif sigs_1d["B5_RSIDiv"][t] == -1 or s4.get("B5") == -1:
            t_bear += 20
            has_sell_trig = True
        if (sigs_1d["B4_VSA"][t] == 1 or s4.get("B4") == 1) and z_bull > 0 and macro_bull:
            t_bull += 20
            has_buy_trig = True
        elif (sigs_1d["B4_VSA"][t] == -1 or s4.get("B4") == -1) and z_bear > 0 and macro_bear:
            t_bear += 15
            has_sell_trig = True
        r_curr = rsi_4h_by_ts.get(day, float(rsi_1d[t]) if rsi_1d[t] is not None else 50.0)
        if r_curr < 30.0:
            t_bull += 10
        elif r_curr > 70.0:
            t_bear += 10
        t_bull = min(40, t_bull)
        t_bear = min(40, t_bear)

        bull_conf = bool(z_bull >= 15 and t_bull >= 20)
        bear_conf = bool(z_bear >= 15 and t_bear >= 20)
        bull_pts = round((z_bull + t_bull + (15 if bull_conf else 0) + (25 if macro_bull else 0)) * (1.15 if macro_bull else 0.85))
        bear_pts = round((z_bear + t_bear + (15 if bear_conf else 0) + (25 if macro_bear else 0)) * (1.15 if macro_bear else 0.75))

        trig_lock_bull = not (has_buy_trig or t_bull >= 20)
        trig_lock_bear = not (has_sell_trig or t_bear >= 20)

        b_miss: List[str] = []
        if not macro_bull:
            b_miss.append("Makro bearish")
        if not (z_bull >= 15 or in_buy_pocket):
            b_miss.append("keine Zone")
        if trig_lock_bull:
            b_miss.append("kein Trigger")
        if not (r_curr <= 65.0):
            b_miss.append("RSI > 65")
        if overbought:
            b_miss.append("Overbought")
        if "Makro bearish" not in b_miss and "kein Trigger" not in b_miss:
            if not (bull_pts >= 65 and bull_pts > bear_pts + 20):
                b_miss.append("Gegenkraft / Punkte")

        s_miss: List[str] = []
        if not macro_bear:
            s_miss.append("Makro bullish")
        if not (z_bear >= 15 or in_sell_pocket):
            s_miss.append("keine Zone")
        if trig_lock_bear:
            s_miss.append("kein Trigger")
        if not (r_curr >= 35.0):
            s_miss.append("RSI < 35")
        if oversold:
            s_miss.append("Oversold")
        if "Makro bullish" not in s_miss and "kein Trigger" not in s_miss:
            if not (bear_pts >= 65 and bear_pts > bull_pts + 20):
                s_miss.append("Gegenkraft / Punkte")

        is_full = (not b_miss) or (not s_miss)
        if is_full:
            full_bars += 1
            if not prev_full:
                full_episodes += 1
            prev_full = True
            prev_nm = False
        else:
            prev_full = False
            if len(b_miss) < len(s_miss) or (len(b_miss) == len(s_miss) and bull_pts >= bear_pts):
                best = b_miss
                c_pts, o_pts = bull_pts, bear_pts
            else:
                best = s_miss
                c_pts, o_pts = bear_pts, bull_pts
            is_nm = (len(best) == 1 and c_pts >= 50 and c_pts > o_pts)
            if is_nm and not prev_nm:
                near_miss_episodes += 1
            prev_nm = is_nm
            for cond in best:
                all_blockers[cond] = all_blockers.get(cond, 0) + 1
            if len(best) == 1:
                single_blockers[best[0]] = single_blockers.get(best[0], 0) + 1

    span_years = (int(bars_1d[-1]["t"]) - int(bars_1d[250]["t"])) / (365.25 * 86400)
    return {
        "bars": n - 250,
        "years": round(span_years, 2),
        "full_episodes": full_episodes,
        "full_bars": full_bars,
        "near_miss_episodes": near_miss_episodes,
        "all_blockers": all_blockers,
        "single_blockers": single_blockers,
    }


def _aggregate_basket(name: str, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    tot_ep = sum(x["full_episodes"] for x in items)
    tot_bars = sum(x["full_bars"] for x in items)
    tot_nm = sum(x["near_miss_episodes"] for x in items)
    avg_yrs = sum(x["years"] for x in items) / max(1, len(items))
    blk_all: Dict[str, int] = {}
    blk_sgl: Dict[str, int] = {}
    for x in items:
        for k, v in x["all_blockers"].items():
            blk_all[k] = blk_all.get(k, 0) + v
        for k, v in x["single_blockers"].items():
            blk_sgl[k] = blk_sgl.get(k, 0) + v
    ep_per_yr = round(tot_ep / max(0.1, avg_yrs), 2)
    nm_per_yr = round(tot_nm / max(0.1, avg_yrs), 2)
    return {
        "basket": name,
        "assets": len(items),
        "avg_years": round(avg_yrs, 2),
        "full_episodes": tot_ep,
        "full_bars": tot_bars,
        "episodes_per_year_basket": ep_per_yr,
        "near_miss_episodes": tot_nm,
        "near_miss_episodes_per_year": nm_per_yr,
        "top_all_blockers": dict(sorted(blk_all.items(), key=lambda kv: -kv[1])),
        "top_single_blockers": dict(sorted(blk_sgl.items(), key=lambda kv: -kv[1])),
    }


def main() -> None:
    print("=== HISTORISCHE BASISRATE DER 7-FACHEN SCANNER-UND-KETTE ===")
    report: List[Dict[str, Any]] = []

    etf_res = [
        evaluate_base_rate_series(json.loads((AUDIT_CACHE_DIR / f"{s}_1d.json").read_text(encoding="utf-8")))
        for s in ETF_UNIVERSE
    ]
    r_etf = _aggregate_basket("ETF_10 (1D, 2008-2026)", etf_res)
    report.append(r_etf)

    sp_res = [evaluate_base_rate_series(fetch_yahoo_adj_1d(s)) for s in SP500_37]
    r_sp = _aggregate_basket("SP500_37 (1D, 2006-2026)", sp_res)
    report.append(r_sp)

    cry_coins = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]
    cry_res = [
        evaluate_base_rate_series(
            load_parquet_bars(s, "1d", complete_only=True),
            load_parquet_bars(s, "4h", complete_only=True),
        )
        for s in cry_coins
    ]
    r_cry = _aggregate_basket("CRYPTO_5 (1D+4h, 2018-2026)", cry_res)
    report.append(r_cry)

    tot_yr = sum(x["episodes_per_year_basket"] for x in report)
    for r in report:
        print(
            f"  {r['basket']:28s} | Episoden={r['full_episodes']:3d} ({r['episodes_per_year_basket']:5.2f}/Jahr, Bars={r['full_bars']}) | "
            f"Beinahe-Ep={r['near_miss_episodes']:4d} ({r['near_miss_episodes_per_year']:6.2f}/Jahr) | Single-Blocker={list(r['top_single_blockers'].items())[:3]}"
        )
    print(f"Summe ueber alle {sum(x['assets'] for x in report)} Test-Assets: {tot_yr:.2f} unabhaengige Full-Episoden / Jahr")

    out_p = AUDIT_CACHE_DIR / "scanner_base_rate_report.json"
    out_p.write_text(json.dumps({"baskets": report, "combined_episodes_per_year": round(tot_yr, 2)}, indent=2), encoding="utf-8")
    print(f"Gespeichert: {out_p}")


if __name__ == "__main__":
    main()
