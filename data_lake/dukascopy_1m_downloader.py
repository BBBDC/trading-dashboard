#!/usr/bin/env python3
"""
dukascopy_1m_downloader.py
==========================
Respectful, resumable Dukascopy FX 1m historical downloader (Phase 2).
Uses daily BID_candles_min_1.bi5 & ASK_candles_min_1.bi5 endpoints (24x fewer requests
than hourly tick files), computes Mid OHLC + average spread, and stores zstd-compressed
Parquet partitioned by symbol/year under knowledge_base/parquet_lake/fx_1m/{SYMBOL}/.

Rate-limit & safety:
- Throttled requests (--sleep, default 1.0s) + exponential backoff on HTTP 429.
- Cleanly stops and saves manifest if Dukascopy enforces a longer 429 cooldown.
- Incremental manifest tracking so every run resumes exactly where it left off.
"""

from __future__ import annotations

import argparse
import json
import lzma
import os
import struct
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

BASE_DIR = Path(__file__).resolve().parent.parent
LAKE_DIR = BASE_DIR / "knowledge_base" / "parquet_lake"
FX_1M_DIR = LAKE_DIR / "fx_1m"
MANIFEST_FILE = LAKE_DIR / "dukascopy_1m_manifest.json"

BASE_URL = "https://datafeed.dukascopy.com/datafeed"
USER_AGENT = "Mozilla/5.0 (compatible; TradingDataLake/1.0)"
NY_TZ = ZoneInfo("America/New_York")

FX_SYMBOLS: Dict[str, Dict[str, Any]] = {
    "EURUSD": {"start": "2012-01-01", "scale": 1e-5},
    "USDJPY": {"start": "2012-01-01", "scale": 1e-3},
    "GBPUSD": {"start": "2012-01-01", "scale": 1e-5},
}

FX_PARQUET_SCHEMA = pa.schema([
    ("t", pa.int64()),
    ("o", pa.float64()),
    ("h", pa.float64()),
    ("l", pa.float64()),
    ("c", pa.float64()),
    ("v", pa.float64()),
    ("spread_avg", pa.float64()),
])

RECORD_STRUCT = struct.Struct(">IIIIIf")  # time_offset_s, open, close, low, high, vol


class RateLimitedError(RuntimeError):
    """Raised when Dukascopy returns HTTP 429 after backoff retries."""


def parse_bi5_candles(raw_bytes: bytes, day_start_ts: int, scale: float) -> Dict[int, Tuple[float, float, float, float, float]]:
    """Decompress LZMA .bi5 1m candle payload into {ts_sec: (o, h, l, c, v)}."""
    if not raw_bytes:
        return {}
    dec = lzma.decompress(raw_bytes)
    n_rec = len(dec) // RECORD_STRUCT.size
    out: Dict[int, Tuple[float, float, float, float, float]] = {}
    for i in range(n_rec):
        off_s, o_i, c_i, l_i, h_i, vol = RECORD_STRUCT.unpack_from(dec, i * RECORD_STRUCT.size)
        ts = day_start_ts + int(off_s)
        out[ts] = (o_i * scale, h_i * scale, l_i * scale, c_i * scale, float(vol))
    return out


def merge_bid_ask_mid(
    bid_map: Dict[int, Tuple[float, float, float, float, float]],
    ask_map: Dict[int, Tuple[float, float, float, float, float]],
) -> pa.Table:
    """Combine Bid & Ask 1m bars into Mid OHLC + average spread PyArrow Table."""
    common_ts = sorted(set(bid_map.keys()) & set(ask_map.keys()))
    if not common_ts:
        return pa.Table.from_pylist([], schema=FX_PARQUET_SCHEMA)

    rows = []
    for ts in common_ts:
        bo, bh, bl, bc, bv = bid_map[ts]
        ao, ah, al, ac, av = ask_map[ts]
        spread = ((ao - bo) + (ah - bh) + (al - bl) + (ac - bc)) / 4.0
        rows.append({
            "t": ts,
            "o": (bo + ao) / 2.0,
            "h": (bh + ah) / 2.0,
            "l": (bl + al) / 2.0,
            "c": (bc + ac) / 2.0,
            "v": (bv + av) / 2.0,
            "spread_avg": max(0.0, spread),
        })
    return pa.Table.from_pylist(rows, schema=FX_PARQUET_SCHEMA)


def _http_get_dukascopy(url: str, timeout: int = 25, max_429_retries: int = 3) -> Optional[bytes]:
    backoff = 10.0
    for attempt in range(max_429_retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code in (429, 500, 502, 503, 504):
                if attempt >= max_429_retries:
                    raise RateLimitedError(f"HTTP {e.code} persisted for {url}")
                time.sleep(backoff)
                backoff *= 2.0
                continue
            raise
        except Exception:
            if attempt >= max_429_retries:
                raise
            time.sleep(3.0)
    return None


def _load_manifest() -> Dict[str, Any]:
    if MANIFEST_FILE.exists():
        try:
            with open(MANIFEST_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
                if isinstance(d, dict):
                    return d
        except Exception:
            pass
    return {"days": {}, "updated_at": None}


def _save_manifest(manifest: Dict[str, Any]) -> None:
    manifest["updated_at"] = datetime.now(timezone.utc).isoformat()
    MANIFEST_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = MANIFEST_FILE.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
    os.replace(tmp, MANIFEST_FILE)


def _write_fx_year_parquet(symbol: str, year: int, tables: List[pa.Table]) -> int:
    if not tables:
        return 0
    year_dir = FX_1M_DIR / symbol / f"year={year}"
    year_dir.mkdir(parents=True, exist_ok=True)
    out_path = year_dir / "data.parquet"

    to_combine = []
    if out_path.exists():
        to_combine.append(pq.read_table(out_path, schema=FX_PARQUET_SCHEMA))
    to_combine.extend(tables)

    combined = pa.concat_tables(to_combine)
    df = combined.to_pandas()
    df = df.drop_duplicates(subset=["t"], keep="last").sort_values("t", kind="mergesort")
    deduped = pa.Table.from_pandas(df, schema=FX_PARQUET_SCHEMA, preserve_index=False)

    tmp_path = out_path.with_suffix(".parquet.tmp")
    pq.write_table(deduped, tmp_path, compression="zstd", compression_level=3)
    os.replace(tmp_path, out_path)
    return deduped.num_rows


def fx_trading_day_start_utc(ts_sec: int) -> int:
    """Map UTC epoch seconds to the FX NY-17:00 trading day start (UTC epoch seconds)."""
    dt_ny = datetime.fromtimestamp(ts_sec, tz=timezone.utc).astimezone(NY_TZ)
    # Day rolls at 17:00 NY time
    if dt_ny.hour < 17:
        session_date = dt_ny.date() - timedelta(days=1)
    else:
        session_date = dt_ny.date()
    session_start_ny = datetime(session_date.year, session_date.month, session_date.day, 17, 0, 0, tzinfo=NY_TZ)
    return int(session_start_ny.astimezone(timezone.utc).timestamp())


def aggregate_fx_timeframes(symbol: str, tfs: Optional[List[str]] = None) -> Dict[str, int]:
    """Aggregate FX 1m Mid+Spread Parquet into higher timeframes (1D aligned to NY 17:00)."""
    sym_dir = FX_1M_DIR / symbol
    if not sym_dir.exists():
        return {}
    source_glob = str(sym_dir / "year=*" / "data.parquet")
    targets = tfs or ["5m", "15m", "30m", "1h", "4h", "1d"]

    con = duckdb.connect(database=":memory:")
    con.execute("SET memory_limit='1GB'")
    con.execute("SET threads=2")
    counts: Dict[str, int] = {}
    try:
        for tf in targets:
            out_path = LAKE_DIR / f"fx_{tf}" / symbol / "data.parquet"
            out_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = out_path.with_suffix(".parquet.tmp")
            if tf == "1d":
                # NY 17:00 alignment via Python UDF or America/New_York shift:
                # 17:00 NY == 00:00 of (NY_time + 7h)
                bucket_sql = "CAST(EPOCH(DATE_TRUNC('day', (TO_TIMESTAMP(t) AT TIME ZONE 'America/New_York') + INTERVAL '7 hours') AT TIME ZONE 'America/New_York' - INTERVAL '7 hours') AS BIGINT)"
                expected_bars = 1440
            else:
                sec_map = {"5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400}
                sec = sec_map[tf]
                bucket_sql = f"((t // {sec}) * {sec})"
                expected_bars = sec // 60

            con.execute(f"""
                COPY (
                    SELECT
                        CAST({bucket_sql} AS BIGINT) AS t,
                        ARG_MIN(o, t) AS o,
                        MAX(h) AS h,
                        MIN(l) AS l,
                        ARG_MAX(c, t) AS c,
                        SUM(v) AS v,
                        AVG(spread_avg) AS spread_avg,
                        CAST(COUNT(*) AS INTEGER) AS bar_count,
                        (COUNT(*) = {expected_bars}) AS is_complete
                    FROM read_parquet('{source_glob}')
                    GROUP BY 1
                    ORDER BY 1 ASC
                ) TO '{tmp_path}' (FORMAT PARQUET, COMPRESSION ZSTD, COMPRESSION_LEVEL 3)
            """)
            os.replace(tmp_path, out_path)
            cnt = con.execute(f"SELECT COUNT(*) FROM read_parquet('{out_path}')").fetchone()[0]
            counts[tf] = int(cnt)
    finally:
        con.close()
    return counts


def sync_fx_symbol(symbol: str, sleep_sec: float = 1.0, max_days: int = 0) -> Dict[str, Any]:
    """Download missing Dukascopy 1m days for `symbol`, flushing per year."""
    cfg = FX_SYMBOLS[symbol]
    scale = float(cfg["scale"])
    start_d = date.fromisoformat(cfg["start"])
    end_d = (datetime.now(timezone.utc) - timedelta(days=1)).date()

    manifest = _load_manifest()
    days_meta: Dict[str, Any] = manifest.setdefault("days", {})

    stats = {"symbol": symbol, "fetched": 0, "skipped": 0, "rate_limited": False}
    cur_year: Optional[int] = None
    year_tables: List[pa.Table] = []
    pending_keys: List[Tuple[str, int]] = []

    d = start_d
    while d <= end_d:
        if max_days > 0 and stats["fetched"] >= max_days:
            break
        # Skip Saturday (FX closed; Sunday evening UTC has data)
        if d.weekday() == 5:
            d += timedelta(days=1)
            continue

        ds = d.isoformat()
        key = f"{symbol}/{ds}"
        if key in days_meta:
            stats["skipped"] += 1
            d += timedelta(days=1)
            continue

        if cur_year is not None and d.year != cur_year and year_tables:
            _write_fx_year_parquet(symbol, cur_year, year_tables)
            for k, rows in pending_keys:
                days_meta[k] = rows
            _save_manifest(manifest)
            year_tables.clear()
            pending_keys.clear()
        cur_year = d.year

        day_ts = int(datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=timezone.utc).timestamp())
        mm0 = f"{d.month - 1:02d}"
        dd0 = f"{d.day:02d}"
        bid_url = f"{BASE_URL}/{symbol}/{d.year:04d}/{mm0}/{dd0}/BID_candles_min_1.bi5"
        ask_url = f"{BASE_URL}/{symbol}/{d.year:04d}/{mm0}/{dd0}/ASK_candles_min_1.bi5"

        try:
            bid_raw = _http_get_dukascopy(bid_url)
            time.sleep(sleep_sec)
            ask_raw = _http_get_dukascopy(ask_url)
            time.sleep(sleep_sec)
        except RateLimitedError as e:
            print(f"⏸️ [{symbol}] {ds}: {e}. Speichere Zwischenstand und pausiere sauber.")
            stats["rate_limited"] = True
            break

        if bid_raw and ask_raw:
            tbl = merge_bid_ask_mid(
                parse_bi5_candles(bid_raw, day_ts, scale),
                parse_bi5_candles(ask_raw, day_ts, scale),
            )
            if tbl.num_rows > 0:
                year_tables.append(tbl)
            pending_keys.append((key, tbl.num_rows))
        else:
            pending_keys.append((key, 0))

        stats["fetched"] += 1
        if len(pending_keys) >= 30:
            _write_fx_year_parquet(symbol, cur_year, year_tables)
            for k, rows in pending_keys:
                days_meta[k] = rows
            _save_manifest(manifest)
            year_tables.clear()
            pending_keys.clear()
            print(f"  [{symbol}] bis {ds}: +{stats['fetched']} Tage")

        d += timedelta(days=1)

    if cur_year is not None and (year_tables or pending_keys):
        if year_tables:
            _write_fx_year_parquet(symbol, cur_year, year_tables)
        for k, rows in pending_keys:
            days_meta[k] = rows
        _save_manifest(manifest)

    return stats


def main() -> None:
    ap = argparse.ArgumentParser(description="Dukascopy FX 1m Parquet downloader (Phase 2).")
    ap.add_argument("--symbols", nargs="*", default=list(FX_SYMBOLS.keys()))
    ap.add_argument("--sleep", type=float, default=1.0, help="Seconds between HTTP requests")
    ap.add_argument("--max-days", type=int, default=0, help="Max days per symbol per run (0=all)")
    args = ap.parse_args()

    for sym in args.symbols:
        sym_u = sym.upper()
        st = sync_fx_symbol(sym_u, sleep_sec=args.sleep, max_days=args.max_days)
        print(f"📊 {sym_u}: +{st['fetched']} Tage geladen ({st['skipped']} vorhanden, rate_limited={st['rate_limited']})")
        if (FX_1M_DIR / sym_u).exists():
            cnts = aggregate_fx_timeframes(sym_u)
            print(f"  Aggregation {sym_u}: {cnts}")
        if st["rate_limited"]:
            break


if __name__ == "__main__":
    main()
