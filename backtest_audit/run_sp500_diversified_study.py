#!/usr/bin/env python3
"""
backtest_audit/run_sp500_diversified_study.py
=============================================
Teil 2: Diversifizierte 37-Aktien S&P-500 Sektor-Studie auf dem Alpaca US-Parquet-Lake:
- 12 US-Tech + 25 Sektorfuehrer (Financials, Healthcare, Energy, Industrials, Consumer, Utilities, Materials)
- Trendfolge (Donchian_20, SMA200_Cross, WMA233_Trend, EMA21_55_Cross) vs.
  Mean-Reversion (RSI14_MeanRev, BB20_2_Rev) + B4_VSA auf 1h & 1d (RTH).
- IS+Val: 2020-08-01 .. 2023-12-31 (Holdout 2024+ bleibt gesperrt!)
- Inklusive Long-Only vs. Long & Short sowie SPY-Benchmark im selben Zeitraum.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.degencoder_ablation import AUDIT_CACHE_DIR, apply_bh_fdr
from backtest_audit.run_single_indicator_study import (
    compute_all_single_signals,
    simulate_single_indicator,
)
from backtest_audit.run_us_parquet_study import US_TECH_UNIVERSE, load_us_parquet_bars

SP500_LEADERS_25 = [
    "JPM", "V", "MA", "BAC", "GS",
    "UNH", "JNJ", "LLY", "PFE",
    "XOM", "CVX",
    "CAT", "HON", "GE",
    "WMT", "COST", "PG", "KO", "PEP", "HD", "DIS",
    "NEE", "LIN", "ORCL", "CRM",
]
SP500_37 = US_TECH_UNIVERSE + SP500_LEADERS_25
TEST_INDICATORS = [
    "BL_Donchian_20",
    "BL_SMA200_Cross",
    "BL_WMA233_Trend",
    "BL_EMA21_55_Cross",
    "BL_RSI14_MeanRev",
    "BL_BB20_2_Rev",
    "B4_VSA",
]


def spy_buy_and_hold(start_ts: int, end_ts: int) -> Dict[str, Any]:
    bars = [b for b in load_us_parquet_bars("SPY", "1d") if start_ts <= int(b["t"]) <= end_ts]
    if len(bars) < 2:
        return {}
    ret = (bars[-1]["c"] / bars[0]["o"] - 1.0) * 100.0
    peak = bars[0]["c"]
    mdd = 0.0
    for b in bars:
        if b["c"] > peak:
            peak = b["c"]
        dd = (peak - b["c"]) / peak * 100.0
        if dd > mdd:
            mdd = dd
    return {"spy_total_return_pct": round(ret, 2), "spy_max_dd_pct": round(mdd, 2), "days": len(bars)}


def main() -> None:
    t_start = int(datetime(2020, 8, 1, tzinfo=timezone.utc).timestamp())
    t_end = int(datetime(2023, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())

    spy_bench = spy_buy_and_hold(t_start, t_end)
    print(f"SPY Benchmark (IS+Val 2020-08..2023-12): {spy_bench}")

    all_rows: List[Dict[str, Any]] = []
    for tf in ("1d", "1h"):
        bars_by_sym = {s: load_us_parquet_bars(s, tf) for s in SP500_37}
        sigs_full = {s: compute_all_single_signals(bars) for s, bars in bars_by_sym.items()}

        for mode, long_only in (("Long&Short", False), ("LongOnly", True)):
            for ind in TEST_INDICATORS:
                if long_only:
                    sigs_mod = {
                        s: {ind: [v if v == 1 else 0 for v in sigs_full[s][ind]]}
                        for s in bars_by_sym
                    }
                else:
                    sigs_mod = sigs_full

                m1 = simulate_single_indicator(bars_by_sym, sigs_mod, ind, t_start, t_end, 0.0010)
                m2 = simulate_single_indicator(bars_by_sym, sigs_mod, ind, t_start, t_end, 0.0020)
                all_rows.append({
                    "basket": f"SP500_37_{tf}",
                    "tf": tf,
                    "mode": mode,
                    "indicator": ind,
                    **m1,
                    "exp_r_2x_cost": m2["exp_r"],
                })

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
    print("\n=== SP500_37 DIVERSIFIED STUDY (28 Tests, IS+Val 2020-08..2023-12, Holdout 2024+ gesperrt) ===")
    for r in ranked[:12]:
        print(
            f"  {r['basket']:12s} | {r['mode']:10s} | {r['indicator']:18s} | tr={r['trades']:4d} "
            f"WR={r['wr']:4.1f}% PF={r['pf']:5.3f} E[R]={r['exp_r']:+6.3f} (2x={r['exp_r_2x_cost']:+6.3f}) "
            f"t_cl={r['t_clustered']:+5.2f} q_FDR={r['q_fdr']:.4f} | GATE={r['gate_pass']}"
        )

    passed = [r for r in all_rows if r["gate_pass"]]
    print(f"\nAnzahl Gate-Passer: {len(passed)} / {len(all_rows)}")

    out_p = AUDIT_CACHE_DIR / "sp500_37_diversified_is_val.json"
    out_p.write_text(
        json.dumps({"spy_benchmark": spy_bench, "total_tests": len(all_rows), "gate_passers": passed, "results": all_rows}, indent=2),
        encoding="utf-8",
    )
    print(f"Gespeichert: {out_p}")


if __name__ == "__main__":
    main()
