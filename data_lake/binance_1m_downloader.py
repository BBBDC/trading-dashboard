#!/usr/bin/env python3
"""
binance_1m_downloader.py
========================
Idempotent, SHA-256-verified Binance Spot 1m historical downloader.
Stores memory-efficient zstd-compressed Parquet files partitioned by symbol/year
under knowledge_base/parquet_lake/1m/{SYMBOL}/year={YYYY}/data.parquet.

Handles:
- Monthly ZIPs (listing -> last completed month) + daily ZIPs (current month).
- .CHECKSUM SHA-256 verification before parsing.
- 2025+ microsecond vs. pre-2025 millisecond open_time normalization to UTC seconds.
- Optional CSV header detection.
- Incremental manifest tracking so re-runs only fetch missing/new periods.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pyarrow as pa
import pyarrow.parquet as pq

BASE_DIR = Path(__file__).resolve().parent.parent
LAKE_DIR = BASE_DIR / "knowledge_base" / "parquet_lake"
RAW_1M_DIR = LAKE_DIR / "1m"
MANIFEST_FILE = LAKE_DIR / "binance_1m_manifest.json"

BASE_URL = "https://data.binance.vision/data/spot"

DEFAULT_SYMBOLS: Dict[str, str] = {
    "BTCUSDT": "2017-08",
    "ETHUSDT": "2017-08",
    "BNBUSDT": "2017-11",
    "XRPUSDT": "2018-05",
    "SOLUSDT": "2020-08",
}

PARQUET_SCHEMA = pa.schema([
    ("t", pa.int64()),
    ("o", pa.float64()),
    ("h", pa.float64()),
    ("l", pa.float64()),
    ("c", pa.float64()),
    ("v", pa.float64()),
    ("qv", pa.float64()),
    ("trades", pa.int64()),
])

USER_AGENT = "Mozilla/5.0 (compatible; TradingDataLake/1.0)"


def normalize_binance_ts_to_sec(raw_ts: int) -> int:
    """Normalize Binance open_time (us >= 1e14, ms >= 1e11, or s) to UTC epoch seconds."""
    if raw_ts >= 10**14:
        return raw_ts // 1_000_000
    if raw_ts >= 10**11:
        return raw_ts // 1_000
    return raw_ts


def _http_get_bytes(url: str, timeout: int = 30, retries: int = 3) -> Optional[bytes]:
    """Fetch URL bytes; returns None on HTTP 404, raises on persistent network errors."""
    last_err: Optional[Exception] = None
    for attempt in range(retries):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            last_err = e
        except Exception as e:
            last_err = e
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Failed to download {url}: {last_err}")


def verify_sha256(payload: bytes, checksum_text: str) -> bool:
    """Verify SHA-256 hex digest against Binance .CHECKSUM content."""
    expected = checksum_text.strip().split()[0].lower()
    actual = hashlib.sha256(payload).hexdigest().lower()
    return actual == expected


def parse_kline_zip(zip_bytes: bytes) -> pa.Table:
    """Extract and parse a Binance Spot kline ZIP into a typed PyArrow Table."""
    ts_list: List[int] = []
    o_list: List[float] = []
    h_list: List[float] = []
    l_list: List[float] = []
    c_list: List[float] = []
    v_list: List[float] = []
    qv_list: List[float] = []
    tr_list: List[int] = []

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        csv_names = [n for n in zf.namelist() if n.endswith(".csv")]
        if not csv_names:
            return pa.Table.from_pylist([], schema=PARQUET_SCHEMA)
        with zf.open(csv_names[0]) as f:
            text_stream = io.TextIOWrapper(f, encoding="utf-8")
            reader = csv.reader(text_stream)
            for row in reader:
                if not row or not row[0]:
                    continue
                if row[0] == "open_time":
                    continue
                ts_sec = normalize_binance_ts_to_sec(int(row[0]))
                ts_list.append(ts_sec)
                o_list.append(float(row[1]))
                h_list.append(float(row[2]))
                l_list.append(float(row[3]))
                c_list.append(float(row[4]))
                v_list.append(float(row[5]))
                qv_list.append(float(row[7]))
                tr_list.append(int(row[8]))

    return pa.table(
        {
            "t": pa.array(ts_list, type=pa.int64()),
            "o": pa.array(o_list, type=pa.float64()),
            "h": pa.array(h_list, type=pa.float64()),
            "l": pa.array(l_list, type=pa.float64()),
            "c": pa.array(c_list, type=pa.float64()),
            "v": pa.array(v_list, type=pa.float64()),
            "qv": pa.array(qv_list, type=pa.float64()),
            "trades": pa.array(tr_list, type=pa.int64()),
        },
        schema=PARQUET_SCHEMA,
    )


def _load_manifest() -> Dict[str, Any]:
    if MANIFEST_FILE.exists():
        try:
            with open(MANIFEST_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {"files": {}, "updated_at": None}


def _save_manifest(manifest: Dict[str, Any]) -> None:
    manifest["updated_at"] = datetime.now(timezone.utc).isoformat()
    MANIFEST_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = MANIFEST_FILE.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
    os.replace(tmp, MANIFEST_FILE)


def _write_year_parquet(symbol: str, year: int, new_tables: List[pa.Table]) -> int:
    """Merge new tables with existing year Parquet, sort & deduplicate on t, write atomically."""
    if not new_tables:
        return 0
    year_dir = RAW_1M_DIR / symbol / f"year={year}"
    year_dir.mkdir(parents=True, exist_ok=True)
    out_path = year_dir / "data.parquet"

    tables_to_combine = []
    if out_path.exists():
        tables_to_combine.append(pq.read_table(out_path, schema=PARQUET_SCHEMA))
    tables_to_combine.extend(new_tables)

    combined = pa.concat_tables(tables_to_combine)
    # Sort and deduplicate on t via pandas (year max ~527k rows -> < 60 MB RAM)
    df = combined.to_pandas()
    df.drop_duplicates(subset=["t"], keep="last", inplace=True)
    df.sort_values("t", inplace=True, kind="mergesort")
    deduped = pa.Table.from_pandas(df, schema=PARQUET_SCHEMA, preserve_index=False)

    tmp_path = out_path.with_suffix(".parquet.tmp")
    pq.write_table(deduped, tmp_path, compression="zstd", compression_level=3)
    os.replace(tmp_path, out_path)
    return deduped.num_rows


def _iter_months(start_ym: str, end_ym: str) -> List[Tuple[int, int]]:
    sy, sm = map(int, start_ym.split("-"))
    ey, em = map(int, end_ym.split("-"))
    months = []
    y, m = sy, sm
    while (y, m) <= (ey, em):
        months.append((y, m))
        m += 1
        if m > 12:
            m = 1
            y += 1
    return months


def download_and_verify_zip(zip_url: str) -> Optional[Tuple[pa.Table, str]]:
    """Download ZIP + .CHECKSUM, verify SHA-256, and parse into PyArrow Table."""
    zip_bytes = _http_get_bytes(zip_url)
    if zip_bytes is None:
        return None
    chk_bytes = _http_get_bytes(zip_url + ".CHECKSUM")
    if chk_bytes is None:
        raise RuntimeError(f"Missing .CHECKSUM for {zip_url}")
    chk_text = chk_bytes.decode("utf-8", errors="replace")
    if not verify_sha256(zip_bytes, chk_text):
        raise RuntimeError(f"SHA-256 mismatch for {zip_url}")
    table = parse_kline_zip(zip_bytes)
    sha = chk_text.strip().split()[0].lower()
    return table, sha


def sync_symbol_1m(symbol: str, start_ym: str, now_utc: Optional[datetime] = None) -> Dict[str, Any]:
    """Download all missing monthly + current-month daily 1m files for a symbol."""
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    manifest = _load_manifest()
    files_meta: Dict[str, Any] = manifest.setdefault("files", {})

    cur_y, cur_m = now_utc.year, now_utc.month
    last_completed = (now_utc.replace(day=1) - timedelta(days=1))
    end_monthly_ym = f"{last_completed.year:04d}-{last_completed.month:02d}"

    stats = {"symbol": symbol, "new_months": 0, "new_days": 0, "skipped": 0, "total_rows_updated": 0}

    # 1. Monthly ZIPs grouped by year to keep peak RAM low
    months = _iter_months(start_ym, end_monthly_ym)
    by_year: Dict[int, List[int]] = {}
    for y, m in months:
        by_year.setdefault(y, []).append(m)

    for y, ms in sorted(by_year.items()):
        year_tables: List[pa.Table] = []
        pending_keys: List[Tuple[str, str, int]] = []
        for m in ms:
            key = f"{symbol}/monthly/{y:04d}-{m:02d}"
            if key in files_meta:
                stats["skipped"] += 1
                continue
            url = f"{BASE_URL}/monthly/klines/{symbol}/1m/{symbol}-1m-{y:04d}-{m:02d}.zip"
            res = download_and_verify_zip(url)
            if res is None:
                continue
            tbl, sha = res
            year_tables.append(tbl)
            pending_keys.append((key, sha, tbl.num_rows))
            stats["new_months"] += 1

        if year_tables:
            total_year_rows = _write_year_parquet(symbol, y, year_tables)
            stats["total_rows_updated"] += total_year_rows
            for key, sha, rows in pending_keys:
                files_meta[key] = {"sha256": sha, "rows": rows}
            _save_manifest(manifest)
            print(f"  [{symbol}] {y}: +{len(pending_keys)} Monate -> {total_year_rows:,} Rows in year={y}")

    # 2. Daily ZIPs for current month (up to yesterday UTC)
    yesterday = (now_utc - timedelta(days=1)).date()
    day_cursor = datetime(cur_y, cur_m, 1, tzinfo=timezone.utc).date()
    cur_year_tables: List[pa.Table] = []
    cur_pending: List[Tuple[str, str, int]] = []

    while day_cursor <= yesterday:
        ds = day_cursor.strftime("%Y-%m-%d")
        key = f"{symbol}/daily/{ds}"
        if key in files_meta:
            stats["skipped"] += 1
            day_cursor += timedelta(days=1)
            continue
        url = f"{BASE_URL}/daily/klines/{symbol}/1m/{symbol}-1m-{ds}.zip"
        res = download_and_verify_zip(url)
        if res is not None:
            tbl, sha = res
            cur_year_tables.append(tbl)
            cur_pending.append((key, sha, tbl.num_rows))
            stats["new_days"] += 1
        day_cursor += timedelta(days=1)

    if cur_year_tables:
        total_cur_rows = _write_year_parquet(symbol, cur_y, cur_year_tables)
        stats["total_rows_updated"] += total_cur_rows
        for key, sha, rows in cur_pending:
            files_meta[key] = {"sha256": sha, "rows": rows}
        _save_manifest(manifest)
        print(f"  [{symbol}] {cur_y}-{cur_m:02d}: +{len(cur_pending)} Tage -> {total_cur_rows:,} Rows in year={cur_y}")

    return stats


def main() -> None:
    ap = argparse.ArgumentParser(description="Download Binance Spot 1m historical data to Parquet.")
    ap.add_argument("--symbols", nargs="*", default=list(DEFAULT_SYMBOLS.keys()), help="Symbols to sync")
    args = ap.parse_args()

    print(f"🚀 Starte Binance 1m Parquet-Sync für: {', '.join(args.symbols)}")
    for sym in args.symbols:
        sym_u = sym.upper()
        start_ym = DEFAULT_SYMBOLS.get(sym_u, "2020-01")
        st = sync_symbol_1m(sym_u, start_ym)
        print(f"✅ {sym_u}: +{st['new_months']} Monate, +{st['new_days']} Tage ({st['skipped']} bereits vorhanden)")


if __name__ == "__main__":
    main()
