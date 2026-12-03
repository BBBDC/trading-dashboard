#!/usr/bin/env python3
"""
timeframe_aggregator.py
=======================
Timestamp-aligned (UTC) OHLCV aggregator from 1m Parquet files using DuckDB.
Writes pre-aggregated Parquet files to knowledge_base/parquet_lake/{tf}/{SYMBOL}/data.parquet.

Key guarantees:
- Strict UTC timestamp bucketing (never index-chunking): gaps never shift later candles.
- Tracks bar_count and is_complete (bar_count == expected_bars) without forward-filling missing minutes.
- Weekly (1w) buckets align to Monday 00:00 UTC (matching Binance 1w klines).
- Provides load_parquet_bars() helper for backtests.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent
LAKE_DIR = BASE_DIR / "knowledge_base" / "parquet_lake"
RAW_1M_DIR = LAKE_DIR / "1m"

TF_SECONDS: Dict[str, int] = {
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "8h": 28800,
    "1d": 86400,
    "1w": 604800,
}

WEEK_OFFSET_SEC = 345600  # 1970-01-01 (Thu) + 4 days = 1970-01-05 (Mon 00:00 UTC)


def _bucket_expr(tf: str) -> str:
    sec = TF_SECONDS[tf]
    if tf == "1w":
        return f"(((t - {WEEK_OFFSET_SEC}) // {sec}) * {sec} + {WEEK_OFFSET_SEC})"
    return f"((t // {sec}) * {sec})"


def aggregate_symbol_tf(symbol: str, tf: str, source_glob: Optional[str] = None, out_path: Optional[Path] = None) -> int:
    """Aggregate 1m Parquet files for `symbol` into timeframe `tf` and write zstd Parquet."""
    if tf not in TF_SECONDS:
        raise ValueError(f"Unsupported timeframe: {tf}")
    expected_bars = TF_SECONDS[tf] // 60
    bucket_sql = _bucket_expr(tf)

    if source_glob is None:
        sym_dir = RAW_1M_DIR / symbol
        if not sym_dir.exists():
            return 0
        source_glob = str(sym_dir / "year=*" / "data.parquet")

    if out_path is None:
        out_path = LAKE_DIR / tf / symbol / "data.parquet"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".parquet.tmp")

    con = duckdb.connect(database=":memory:")
    con.execute("SET memory_limit='1GB'")
    con.execute("SET threads=2")
    try:
        query = f"""
            COPY (
                SELECT
                    CAST({bucket_sql} AS BIGINT) AS t,
                    ARG_MIN(o, t) AS o,
                    MAX(h) AS h,
                    MIN(l) AS l,
                    ARG_MAX(c, t) AS c,
                    SUM(v) AS v,
                    SUM(qv) AS qv,
                    CAST(SUM(trades) AS BIGINT) AS trades,
                    CAST(COUNT(*) AS INTEGER) AS bar_count,
                    (COUNT(*) = {expected_bars}) AS is_complete
                FROM read_parquet('{source_glob}')
                GROUP BY 1
                ORDER BY 1 ASC
            ) TO '{tmp_path}' (FORMAT PARQUET, COMPRESSION ZSTD, COMPRESSION_LEVEL 3)
        """
        con.execute(query)
        os.replace(tmp_path, out_path)
        cnt = con.execute(f"SELECT COUNT(*) FROM read_parquet('{out_path}')").fetchone()[0]
        return int(cnt)
    finally:
        con.close()


def aggregate_all_for_symbol(symbol: str, timeframes: Optional[List[str]] = None) -> Dict[str, int]:
    """Aggregate all target timeframes for a symbol."""
    tfs = timeframes or list(TF_SECONDS.keys())
    counts: Dict[str, int] = {}
    for tf in tfs:
        counts[tf] = aggregate_symbol_tf(symbol, tf)
    return counts


def load_parquet_bars(symbol: str, tf: str, complete_only: bool = False) -> List[Dict[str, Any]]:
    """Load OHLCV bars from the Parquet lake as list of dicts compatible with existing engines."""
    if tf == "1m":
        glob_path = str(RAW_1M_DIR / symbol / "year=*" / "data.parquet")
        sql = f"SELECT t, o, h, l, c, v FROM read_parquet('{glob_path}') ORDER BY t ASC"
    else:
        p = LAKE_DIR / tf / symbol / "data.parquet"
        if not p.exists():
            return []
        where = "WHERE is_complete = TRUE" if complete_only else ""
        sql = f"SELECT t, o, h, l, c, v, bar_count, is_complete FROM read_parquet('{p}') {where} ORDER BY t ASC"

    con = duckdb.connect(database=":memory:")
    try:
        rows = con.execute(sql).fetchall()
        cols = [d[0] for d in con.description]
        return [dict(zip(cols, r)) for r in rows]
    finally:
        con.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="Aggregate 1m Parquet data into higher timeframes.")
    ap.add_argument("--symbols", nargs="*", default=["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"])
    ap.add_argument("--tfs", nargs="*", default=list(TF_SECONDS.keys()))
    args = ap.parse_args()

    for sym in args.symbols:
        sym_u = sym.upper()
        counts = aggregate_all_for_symbol(sym_u, args.tfs)
        summary = ", ".join(f"{tf}={cnt:,}" for tf, cnt in counts.items())
        print(f"📊 {sym_u}: {summary}")


if __name__ == "__main__":
    main()
