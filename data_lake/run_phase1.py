#!/usr/bin/env python3
"""
run_phase1.py
=============
Phase 1 Runner:
1. Downloads & SHA-256 verifies Binance Spot 1m data (2017 -> now) for 5 majors.
2. Aggregates into 5m, 15m, 30m, 1h, 4h, 8h, 1d, 1w Parquet files (UTC-aligned).
3. Cross-validates aggregated 1d & 4h bars against existing backtest_cache JSONs.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import duckdb

from data_lake.binance_1m_downloader import DEFAULT_SYMBOLS, LAKE_DIR, sync_symbol_1m
from data_lake.timeframe_aggregator import TF_SECONDS, aggregate_all_for_symbol


def validate_against_json_cache(symbol: str, tf: str) -> dict:
    json_path = BASE_DIR / "knowledge_base" / "backtest_cache" / f"binance_{symbol}_{tf}.json"
    pq_path = LAKE_DIR / tf / symbol / "data.parquet"
    if not json_path.exists() or not pq_path.exists():
        return {"status": "SKIP", "reason": "missing file"}

    with open(json_path, "r", encoding="utf-8") as f:
        cache_bars = json.load(f)
    cache_map = {int(b["t"]): b for b in cache_bars if isinstance(b, dict) and "t" in b}

    con = duckdb.connect(database=":memory:")
    try:
        rows = con.execute(
            f"SELECT t, o, h, l, c, is_complete FROM read_parquet('{pq_path}') WHERE is_complete = TRUE"
        ).fetchall()
    finally:
        con.close()

    matched = 0
    mismatches = 0
    max_rel_diff = 0.0
    for t, o, h, l, c, _ in rows:
        cb = cache_map.get(int(t))
        if not cb:
            continue
        matched += 1
        for k, val in (("o", o), ("h", h), ("l", l), ("c", c)):
            cval = float(cb[k])
            rel = abs(val - cval) / max(abs(cval), 1e-12)
            if rel > max_rel_diff:
                max_rel_diff = rel
            if rel > 1e-6:
                mismatches += 1
                break

    return {
        "status": "OK" if mismatches == 0 and matched > 0 else "WARN",
        "matched_complete_bars": matched,
        "mismatches": mismatches,
        "max_rel_diff": round(max_rel_diff, 10),
    }


def main() -> None:
    print("🚀 Phase 1 Data Lake Sync gestartet (5 Krypto-Majors, 1m -> alle Timeframes)")
    for sym, start_ym in DEFAULT_SYMBOLS.items():
        print(f"\n=== {sym} (ab {start_ym}) ===")
        st = sync_symbol_1m(sym, start_ym)
        print(f"  1m Sync: +{st['new_months']} Monate, +{st['new_days']} Tage ({st['skipped']} übersprungen)")

        counts = aggregate_all_for_symbol(sym, list(TF_SECONDS.keys()))
        print("  Aggregation: " + ", ".join(f"{tf}={c:,}" for tf, c in counts.items()))

        for tf in ("1d", "4h"):
            val = validate_against_json_cache(sym, tf)
            print(f"  Validierung vs. Cache ({tf}): {val}")

    print("\n✅ Phase 1 abgeschlossen!")


if __name__ == "__main__":
    main()
