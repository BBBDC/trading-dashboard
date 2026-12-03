#!/usr/bin/env python3
"""
backtest_audit/run_us_parquet_study.py
======================================
Kausale Einzel-Indikator-Studie auf dem neuen Alpaca US-Parquet-Lake (Phase 3):
- Koerbe:
    * US_ETF_1h  (10 Makro-ETFs, 1h RTH, 10 bp RT)
    * US_TECH_1h (12 US-Tech/Large-Caps, 1h RTH, 10 bp RT)
    * US_TECH_1d (12 US-Tech/Large-Caps, 1d RTH, 10 bp RT)
- Zeitfenster:
    * IS+Val: 2020-08-01 .. 2023-12-31
    * Holdout (2024-01-01 .. 2026-12-31) bleibt gesperrt!
- 12 Einzel-Indikatoren x 3 Koerbe = 36 Tests mit Datum-geclusterter t-Stat & BH-FDR.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.degencoder_ablation import AUDIT_CACHE_DIR, ETF_UNIVERSE, apply_bh_fdr
from backtest_audit.run_single_indicator_study import (
    ALL_INDICATORS,
    compute_all_single_signals,
    run_causality_unit_test,
    simulate_single_indicator,
)

LAKE_DIR = BASE_DIR / "knowledge_base" / "parquet_lake"
US_TECH_UNIVERSE = ["NVDA", "AAPL", "MSFT", "AMZN", "META", "GOOGL", "TSLA", "AVGO", "AMD", "CRWD", "PLTR", "NFLX"]


def load_us_parquet_bars(symbol: str, tf: str) -> List[Dict[str, Any]]:
    p = LAKE_DIR / f"us_{tf}" / symbol / "data.parquet"
    if not p.exists():
        return []
    con = duckdb.connect(database=":memory:")
    try:
        rows = con.execute(f"SELECT t, o, h, l, c, v FROM read_parquet('{p}') ORDER BY t ASC").fetchall()
        return [{"t": int(r[0]), "o": float(r[1]), "h": float(r[2]), "l": float(r[3]), "c": float(r[4]), "v": float(r[5])} for r in rows]
    finally:
        con.close()


def main() -> None:
    t_start = int(datetime(2020, 8, 1, tzinfo=timezone.utc).timestamp())
    t_end = int(datetime(2023, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())

    baskets = [
        ("US_ETF_1h", ETF_UNIVERSE, "1h", 0.0010),
        ("US_TECH_1h", US_TECH_UNIVERSE, "1h", 0.0010),
        ("US_TECH_1d", US_TECH_UNIVERSE, "1d", 0.0010),
    ]

    all_rows: List[Dict[str, Any]] = []
    causality_checked = False

    for b_name, syms, tf, cost_rt in baskets:
        bars_by_sym = {s: load_us_parquet_bars(s, tf) for s in syms}
        if not causality_checked and "SPY" in bars_by_sym and len(bars_by_sym["SPY"]) >= 320:
            run_causality_unit_test(bars_by_sym["SPY"])
            causality_checked = True
        sigs_by_sym = {s: compute_all_single_signals(bars) for s, bars in bars_by_sym.items()}

        for ind in ALL_INDICATORS:
            m1 = simulate_single_indicator(bars_by_sym, sigs_by_sym, ind, t_start, t_end, cost_rt)
            m2 = simulate_single_indicator(bars_by_sym, sigs_by_sym, ind, t_start, t_end, cost_rt * 2.0)
            all_rows.append({
                "basket": b_name,
                "tf": tf,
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

    ranked = sorted(all_rows, key=lambda x: (x["exp_r"] if x["trades"] >= 50 else -99.0), reverse=True)
    print("\n=== US PARQUET SINGLE INDICATOR STUDY (36 Tests, IS+Val 2020-08..2023-12, Holdout 2024+ gesperrt) ===")
    for r in ranked[:15]:
        print(
            f"  {r['basket']:10s} | {r['indicator']:18s} | tr={r['trades']:4d} WR={r['wr']:4.1f}% "
            f"PF={r['pf']:5.3f} E[R]={r['exp_r']:+6.3f} (2x={r['exp_r_2x_cost']:+6.3f}) "
            f"t_cl={r['t_clustered']:+5.2f} q_FDR={r['q_fdr']:.4f} | GATE={r['gate_pass']}"
        )

    passed = [r for r in all_rows if r["gate_pass"]]
    print(f"\nAnzahl Gate-Passer: {len(passed)} / {len(all_rows)}")

    out_p = AUDIT_CACHE_DIR / "us_parquet_single_indicator_is_val.json"
    out_p.write_text(
        json.dumps({"total_tests": len(all_rows), "gate_passers": passed, "results": all_rows}, indent=2),
        encoding="utf-8",
    )
    print(f"Gespeichert: {out_p}")


if __name__ == "__main__":
    main()
