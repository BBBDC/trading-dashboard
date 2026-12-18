#!/usr/bin/env python3
"""
backtest_audit/compute_portfolio_correlation.py
===============================================
Berechnet die 10x10-Korrelationsmatrix der taeglichen R-Renditen (Holdout 2023-2026)
fuer alle 10 Holdout-Gewinner und speichert das konsolidierte Portfolio-Dossier.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.degencoder_ablation import AUDIT_CACHE_DIR
from backtest_audit.run_opus_batch2 import simulate_batch2_strategy
from backtest_audit.run_opus_batch3 import simulate_batch3_strategy
from backtest_audit.run_opus_batch4 import simulate_batch4_strategy
from backtest_audit.run_opus_batch5 import simulate_batch5_strategy
from backtest_audit.run_opus_holdout_and_iteration import TS_2023_01, TS_NOW, simulate_detailed_trades
from backtest_audit.run_opus_strategy_lab import CRYPTO_5
from data_lake.timeframe_aggregator import load_parquet_bars


def daily_map(trades: List[Dict[str, Any]]) -> Dict[int, float]:
    m: Dict[int, float] = {}
    for t in trades:
        m[t["day"]] = m.get(t["day"], 0.0) + t["r"]
    return m


def pearson(m1: Dict[int, float], m2: Dict[int, float]) -> float:
    days = sorted(set(m1.keys()) | set(m2.keys()))
    if len(days) < 10:
        return 0.0
    x = [m1.get(d, 0.0) for d in days]
    y = [m2.get(d, 0.0) for d in days]
    mx = sum(x) / len(x)
    my = sum(y) / len(y)
    cov = sum((a - mx) * (b - my) for a, b in zip(x, y))
    sx = math.sqrt(sum((a - mx) ** 2 for a in x))
    sy = math.sqrt(sum((b - my) ** 2 for b in y))
    return round(cov / (sx * sy), 3) if (sx > 1e-12 and sy > 1e-12) else 0.0


def main() -> None:
    c4 = {s: load_parquet_bars(s, "4h") for s in CRYPTO_5}
    c8 = {s: load_parquet_bars(s, "8h") for s in CRYPTO_5}

    winners = [
        ("STRAT_01", lambda: simulate_detailed_trades(c4, "STRAT_01", TS_2023_01, TS_NOW, 0.0020, 1.0)),
        ("STRAT_16", lambda: simulate_batch2_strategy(c8, "STRAT_16", "LONG", TS_2023_01, TS_NOW, 0.0020, 1.0)[0]),
        ("STRAT_23", lambda: simulate_batch3_strategy(c8, "STRAT_23", "LONG", TS_2023_01, TS_NOW, 0.0020, 1.0)[0]),
        ("STRAT_32", lambda: simulate_batch3_strategy(c4, "STRAT_32", "LONG", TS_2023_01, TS_NOW, 0.0020, 1.0)[0]),
        ("STRAT_42", lambda: simulate_batch4_strategy(c4, c4, "STRAT_42", "LONG", TS_2023_01, TS_NOW, 0.0020, 1.0)[0]),
        ("STRAT_43", lambda: simulate_batch4_strategy(c8, c4, "STRAT_43", "LONG", TS_2023_01, TS_NOW, 0.0020, 1.0)[0]),
        ("STRAT_60", lambda: simulate_batch5_strategy(c8, "STRAT_60", TS_2023_01, TS_NOW, 0.0020, 1.0)[0]),
        ("STRAT_61", lambda: simulate_batch5_strategy(c4, "STRAT_61", TS_2023_01, TS_NOW, 0.0020, 1.0)[0]),
        ("STRAT_69", lambda: simulate_batch5_strategy(c4, "STRAT_69", TS_2023_01, TS_NOW, 0.0020, 1.0)[0]),
        ("STRAT_74", lambda: simulate_batch5_strategy(c8, "STRAT_74", TS_2023_01, TS_NOW, 0.0020, 1.0)[0]),
    ]

    dmaps = {sid: daily_map(fn()) for sid, fn in winners}
    ids = [sid for sid, _ in winners]
    matrix = {s1: {s2: pearson(dmaps[s1], dmaps[s2]) for s2 in ids} for s1 in ids}

    avg_corr = {}
    for s1 in ids:
        others = [abs(matrix[s1][s2]) for s2 in ids if s2 != s1]
        avg_corr[s1] = round(sum(others) / len(others), 3)

    out_p = AUDIT_CACHE_DIR / "portfolio_10_correlation.json"
    out_p.write_text(json.dumps({"ids": ids, "correlation_matrix": matrix, "avg_abs_corr": avg_corr}, indent=2), encoding="utf-8")
    print("Avg |corr| per strategy:", avg_corr)


if __name__ == "__main__":
    main()
