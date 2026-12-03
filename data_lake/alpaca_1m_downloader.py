#!/usr/bin/env python3
"""
alpaca_1m_downloader.py
=======================
Idempotent, split-adjusted Alpaca Market Data v2 (IEX feed) 1m downloader (Phase 3).
Reads APCA_API_KEY_ID & APCA_API_SECRET_KEY from /home/admin/trading/.env (or env vars).
Stores zstd-compressed Parquet under knowledge_base/parquet_lake/us_1m/{SYMBOL}/year={YYYY}/data.parquet
and aggregates RTH (09:30-16:00 America/New_York) bars into 5m, 15m, 30m, 1h, 1d, 1w.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BASE_DIR / ".env"
LAKE_DIR = BASE_DIR / "knowledge_base" / "parquet_lake"
US_1M_DIR = LAKE_DIR / "us_1m"
MANIFEST_FILE = LAKE_DIR / "alpaca_1m_manifest.json"

ALPACA_DATA_URL = "https://data.alpaca.markets/v2/stocks"
NY_TZ = ZoneInfo("America/New_York")

DEFAULT_US_SYMBOLS: List[str] = [
    # 10 Makro-ETFs (audit_cache)
    "SPY", "QQQ", "DIA", "TLT", "IEF", "GLD", "DBC", "EWG", "EWU", "EWJ",
    # 12 US-Tech / Large-Caps (backtest_matrix_engine)
    "NVDA", "AAPL", "MSFT", "AMZN", "META", "GOOGL", "TSLA", "AVGO", "AMD", "CRWD", "PLTR", "NFLX",
]

US_PARQUET_SCHEMA = pa.schema([
    ("t", pa.int64()),
    ("o", pa.float64()),
    ("h", pa.float64()),
    ("l", pa.float64()),
    ("c", pa.float64()),
    ("v", pa.float64()),
    ("vw", pa.float64()),
    ("trades", pa.int64()),
    ("is_rth", pa.bool_()),
])


def load_alpaca_credentials(env_path: Path = ENV_FILE) -> Tuple[str, str]:
    """Load APCA_API_KEY_ID and APCA_API_SECRET_KEY from env or .env file."""
    key_id = os.environ.get("APCA_API_KEY_ID", "").strip()
    secret = os.environ.get("APCA_API_SECRET_KEY", "").strip()
    if key_id and secret:
        return key_id, secret

    if env_path.exists():
        vals: Dict[str, str] = {}
        for line in env_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                k, v = s.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
        key_id = key_id or vals.get("APCA_API_KEY_ID", "")
        secret = secret or vals.get("APCA_API_SECRET_KEY", "")

    if not key_id or not secret:
        raise RuntimeError(f"Missing APCA_API_KEY_ID / APCA_API_SECRET_KEY in env or {env_path}")
    return key_id, secret


def is_us_rth(ts_sec: int) -> bool:
    """Return True if ts_sec falls within regular US equity hours (09:30 <= t < 16:00 America/New_York, Mon-Fri)."""
    dt_ny = datetime.fromtimestamp(ts_sec, tz=timezone.utc).astimezone(NY_TZ)
    if dt_ny.weekday() >= 5:
        return False
    mins = dt_ny.hour * 60 + dt_ny.minute
    return (9 * 60 + 30) <= mins < (16 * 60)


def parse_alpaca_bars(bars: List[Dict[str, Any]]) -> pa.Table:
    """Parse Alpaca v2 bar dicts into typed PyArrow Table."""
    if not bars:
        return pa.Table.from_pylist([], schema=US_PARQUET_SCHEMA)

    ts_list: List[int] = []
    o_list: List[float] = []
    h_list: List[float] = []
    l_list: List[float] = []
    c_list: List[float] = []
    v_list: List[float] = []
    vw_list: List[float] = []
    tr_list: List[int] = []
    rth_list: List[bool] = []

    for b in bars:
        ts_str = b["t"]
        if ts_str.endswith("Z"):
            ts_str = ts_str[:-1] + "+00:00"
        ts_sec = int(datetime.fromisoformat(ts_str).timestamp())
        ts_list.append(ts_sec)
        o_list.append(float(b["o"]))
        h_list.append(float(b["h"]))
        l_list.append(float(b["l"]))
        c_list.append(float(b["c"]))
        v_list.append(float(b.get("v") or 0.0))
        vw_list.append(float(b.get("vw") or b["c"]))
        tr_list.append(int(b.get("n") or 0))
        rth_list.append(is_us_rth(ts_sec))

    return pa.table(
        {
            "t": pa.array(ts_list, type=pa.int64()),
            "o": pa.array(o_list, type=pa.float64()),
            "h": pa.array(h_list, type=pa.float64()),
            "l": pa.array(l_list, type=pa.float64()),
            "c": pa.array(c_list, type=pa.float64()),
            "v": pa.array(v_list, type=pa.float64()),
            "vw": pa.array(vw_list, type=pa.float64()),
            "trades": pa.array(tr_list, type=pa.int64()),
            "is_rth": pa.array(rth_list, type=pa.bool_()),
        },
        schema=US_PARQUET_SCHEMA,
    )


def _alpaca_get_json(url: str, key_id: str, secret: str, timeout: int = 25) -> Dict[str, Any]:
    backoff = 5.0
    for attempt in range(5):
        req = urllib.request.Request(
            url,
            headers={
                "APCA-API-KEY-ID": key_id,
                "APCA-API-SECRET-KEY": secret,
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < 4:
                time.sleep(backoff)
                backoff *= 2.0
                continue
            raise
        except Exception:
            if attempt < 4:
                time.sleep(3.0)
                continue
            raise
    return {}


def fetch_alpaca_1m_range(
    symbol: str,
    start_iso: str,
    end_iso: str,
    key_id: str,
    secret: str,
    sleep_sec: float = 0.35,
) -> pa.Table:
    """Fetch paginated 1Min bars for `symbol` over [start_iso, end_iso]."""
    all_bars: List[Dict[str, Any]] = []
    page_token: Optional[str] = None

    while True:
        params = {
            "timeframe": "1Min",
            "start": start_iso,
            "end": end_iso,
            "limit": "10000",
            "adjustment": "split",
            "feed": "iex",
        }
        if page_token:
            params["page_token"] = page_token
        url = f"{ALPACA_DATA_URL}/{urllib.parse.quote(symbol)}/bars?{urllib.parse.urlencode(params)}"
        data = _alpaca_get_json(url, key_id, secret)
        bars = data.get("bars") or []
        if bars:
            all_bars.extend(bars)
        page_token = data.get("next_page_token")
        time.sleep(sleep_sec)
        if not page_token:
            break

    return parse_alpaca_bars(all_bars)


def _load_manifest() -> Dict[str, Any]:
    if MANIFEST_FILE.exists():
        try:
            with open(MANIFEST_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
                if isinstance(d, dict):
                    return d
        except Exception:
            pass
    return {"months": {}, "updated_at": None}


def _save_manifest(manifest: Dict[str, Any]) -> None:
    manifest["updated_at"] = datetime.now(timezone.utc).isoformat()
    MANIFEST_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = MANIFEST_FILE.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
    os.replace(tmp, MANIFEST_FILE)


def _write_us_year_parquet(symbol: str, year: int, tables: List[pa.Table]) -> int:
    if not tables:
        return 0
    year_dir = US_1M_DIR / symbol / f"year={year}"
    year_dir.mkdir(parents=True, exist_ok=True)
    out_path = year_dir / "data.parquet"

    to_combine = []
    if out_path.exists():
        to_combine.append(pq.read_table(out_path, schema=US_PARQUET_SCHEMA))
    to_combine.extend(tables)

    combined = pa.concat_tables(to_combine)
    df = combined.to_pandas()
    df = df.drop_duplicates(subset=["t"], keep="last").sort_values("t", kind="mergesort")
    deduped = pa.Table.from_pandas(df, schema=US_PARQUET_SCHEMA, preserve_index=False)

    tmp_path = out_path.with_suffix(".parquet.tmp")
    pq.write_table(deduped, tmp_path, compression="zstd", compression_level=3)
    os.replace(tmp_path, out_path)
    return deduped.num_rows


def _month_bounds_utc(year: int, month: int, max_end_utc: datetime) -> Tuple[str, str, bool]:
    start_dt = datetime(year, month, 1, 0, 0, 0, tzinfo=timezone.utc)
    if month == 12:
        next_dt = datetime(year + 1, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    else:
        next_dt = datetime(year, month + 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    is_completed = next_dt <= max_end_utc
    end_dt = min(next_dt - timedelta(seconds=1), max_end_utc)
    return start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), end_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), is_completed


def sync_us_symbol_1m(
    symbol: str,
    start_ym: str = "2020-07",
    sleep_sec: float = 0.35,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Download missing monthly 1Min bars for `symbol` from start_ym up to yesterday UTC."""
    key_id, secret = load_alpaca_credentials()
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    max_end = now_utc.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(seconds=1)

    manifest = _load_manifest()
    months_meta: Dict[str, Any] = manifest.setdefault("months", {})

    sy, sm = map(int, start_ym.split("-"))
    ey, em = max_end.year, max_end.month
    by_year: Dict[int, List[int]] = {}
    y, m = sy, sm
    while (y, m) <= (ey, em):
        by_year.setdefault(y, []).append(m)
        m += 1
        if m > 12:
            m = 1
            y += 1

    stats = {"symbol": symbol, "new_months": 0, "skipped": 0, "rows": 0}
    for yr, ms in sorted(by_year.items()):
        year_tables: List[pa.Table] = []
        pending_keys: List[Tuple[str, int, bool]] = []
        for mo in ms:
            key = f"{symbol}/{yr:04d}-{mo:02d}"
            if key in months_meta:
                stats["skipped"] += 1
                continue
            s_iso, e_iso, is_completed = _month_bounds_utc(yr, mo, max_end)
            tbl = fetch_alpaca_1m_range(symbol, s_iso, e_iso, key_id, secret, sleep_sec=sleep_sec)
            if tbl.num_rows > 0:
                year_tables.append(tbl)
            pending_keys.append((key, tbl.num_rows, is_completed))
            stats["new_months"] += 1

        if year_tables:
            total_yr = _write_us_year_parquet(symbol, yr, year_tables)
            stats["rows"] += total_yr
        if pending_keys:
            for key, rows, is_completed in pending_keys:
                if is_completed:
                    months_meta[key] = rows
            _save_manifest(manifest)
            print(f"  [{symbol}] {yr}: +{len(pending_keys)} Monate synchronisiert")

    return stats


def aggregate_us_timeframes(
    symbol: str,
    tfs: Optional[List[str]] = None,
    rth_only: bool = True,
    source_glob: Optional[str] = None,
    out_root: Optional[Path] = None,
) -> Dict[str, int]:
    """Aggregate US 1m Parquet into 5m, 15m, 30m, 1h, 1d, 1w (RTH-aligned by default)."""
    if source_glob is None:
        sym_dir = US_1M_DIR / symbol
        if not sym_dir.exists():
            return {}
        source_glob = str(sym_dir / "year=*" / "data.parquet")

    targets = tfs or ["5m", "15m", "30m", "1h", "1d", "1w"]
    base_out = out_root or LAKE_DIR
    where_clause = "WHERE is_rth = TRUE" if rth_only else ""

    con = duckdb.connect(database=":memory:")
    con.execute("SET memory_limit='1GB'")
    con.execute("SET threads=2")
    counts: Dict[str, int] = {}

    try:
        for tf in targets:
            out_path = base_out / f"us_{tf}" / symbol / "data.parquet"
            out_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = out_path.with_suffix(".parquet.tmp")

            if tf in ("5m", "15m", "30m"):
                sec = {"5m": 300, "15m": 900, "30m": 1800}[tf]
                bucket_sql = f"((t // {sec}) * {sec})"
                expected_bars = sec // 60
            elif tf == "1h":
                # US equity RTH 1h candles start at :30 NY (09:30, 10:30, ..., 15:30)
                bucket_sql = "CAST(EPOCH((DATE_TRUNC('hour', (TO_TIMESTAMP(t) AT TIME ZONE 'America/New_York') - INTERVAL '30 minutes') + INTERVAL '30 minutes') AT TIME ZONE 'America/New_York') AS BIGINT)"
                expected_bars = 60
            elif tf == "1d":
                bucket_sql = "CAST(EPOCH(DATE_TRUNC('day', TO_TIMESTAMP(t) AT TIME ZONE 'America/New_York') AT TIME ZONE 'America/New_York') AS BIGINT)"
                expected_bars = 390 if rth_only else 960
            elif tf == "1w":
                bucket_sql = "CAST(EPOCH(DATE_TRUNC('week', TO_TIMESTAMP(t) AT TIME ZONE 'America/New_York') AT TIME ZONE 'America/New_York') AS BIGINT)"
                expected_bars = 1950 if rth_only else 4800
            else:
                raise ValueError(f"Unsupported US timeframe: {tf}")

            con.execute(f"""
                COPY (
                    SELECT
                        CAST({bucket_sql} AS BIGINT) AS t,
                        ARG_MIN(o, t) AS o,
                        MAX(h) AS h,
                        MIN(l) AS l,
                        ARG_MAX(c, t) AS c,
                        SUM(v) AS v,
                        CAST(SUM(trades) AS BIGINT) AS trades,
                        CAST(COUNT(*) AS INTEGER) AS bar_count,
                        (COUNT(*) = {expected_bars}) AS is_complete
                    FROM read_parquet('{source_glob}')
                    {where_clause}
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


def main() -> None:
    ap = argparse.ArgumentParser(description="Alpaca US Equities/ETFs 1m Parquet downloader (Phase 3).")
    ap.add_argument("--symbols", nargs="*", default=DEFAULT_US_SYMBOLS)
    ap.add_argument("--start-ym", default="2020-07")
    ap.add_argument("--sleep", type=float, default=0.35)
    args = ap.parse_args()

    print(f"🚀 Starte Alpaca 1m Parquet-Sync für {len(args.symbols)} US-Assets ab {args.start_ym}")
    for sym in args.symbols:
        sym_u = sym.upper()
        st = sync_us_symbol_1m(sym_u, start_ym=args.start_ym, sleep_sec=args.sleep)
        cnts = aggregate_us_timeframes(sym_u)
        print(f"✅ {sym_u}: +{st['new_months']} Monate ({st['skipped']} vorhanden) | {cnts}")


if __name__ == "__main__":
    main()
