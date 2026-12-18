#!/usr/bin/env python3
"""
data_loader.py
==============
Sauberes Laden und Zeitachsen-Ausrichten von Crypto- und US-Parquet-Daten
aus knowledge_base/parquet_lake ohne Lookahead.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Tuple
from zoneinfo import ZoneInfo

import duckdb
import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent.parent
LAKE_DIR = BASE_DIR / "knowledge_base" / "parquet_lake"
NY_TZ = ZoneInfo("America/New_York")

CRYPTO_5 = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]

US_ALL_46 = [
    "AAPL", "AMD", "AMZN", "AVGO", "BAC", "CAT", "COST", "CRM", "CRWD", "CVX",
    "DBC", "DIA", "DIS", "EWG", "EWJ", "EWU", "GE", "GLD", "GOOGL", "GS",
    "HD", "HON", "IEF", "JNJ", "JPM", "KO", "LIN", "LLY", "MA", "META",
    "MSFT", "NEE", "NFLX", "NVDA", "ORCL", "PEP", "PFE", "PG", "QQQ", "SPY",
    "TLT", "TSLA", "UNH", "V", "WMT", "XOM",
]

US_EQUITIES_39 = [s for s in US_ALL_46 if s not in {"DBC", "DIA", "EWG", "EWJ", "EWU", "GLD", "IEF", "QQQ", "SPY", "TLT"}]
US_ETFS_7 = ["SPY", "QQQ", "DIA", "TLT", "IEF", "GLD", "DBC"]

# Zeitsplits (Unix Seconds UTC)
def ts_utc(year: int, month: int, day: int, h: int = 0, m: int = 0, s: int = 0) -> int:
    return int(datetime(year, month, day, h, m, s, tzinfo=timezone.utc).timestamp())


CRYPTO_SPLITS = {
    "IS": (ts_utc(2018, 1, 1), ts_utc(2021, 6, 30, 23, 59, 59)),
    "VAL": (ts_utc(2021, 7, 1), ts_utc(2022, 12, 31, 23, 59, 59)),
    "HOLDOUT": (ts_utc(2023, 1, 1), ts_utc(2026, 11, 30, 23, 59, 59)),
}

US_SPLITS = {
    "IS": (ts_utc(2020, 8, 1), ts_utc(2022, 12, 31, 23, 59, 59)),
    "VAL": (ts_utc(2023, 1, 1), ts_utc(2024, 6, 30, 23, 59, 59)),
    "HOLDOUT": (ts_utc(2024, 7, 1), ts_utc(2026, 12, 31, 23, 59, 59)),
}


def load_bars_np(asset_class: str, symbol: str, tf: str, max_ts: Optional[int] = None) -> Dict[str, np.ndarray]:
    """
    Laedt OHLCV + trades aus parquet_lake als NumPy-Arrays:
    Keys: t (int64), o, h, l, c, v, qv, trades (float64).
    """
    folder = f"us_{tf}" if asset_class == "US" else tf
    p = LAKE_DIR / folder / symbol / "data.parquet"
    if not p.exists():
        return {}

    where = f"WHERE t <= {int(max_ts)}" if max_ts is not None else ""
    con = duckdb.connect(database=":memory:")
    try:
        cols_info = con.execute(f"DESCRIBE SELECT * FROM read_parquet('{p}')").fetchall()
        avail = {r[0] for r in cols_info}
        sel_qv = "qv" if "qv" in avail else "(v * c) AS qv"
        sel_tr = "trades" if "trades" in avail else "0.0 AS trades"
        rows = con.execute(
            f"SELECT t, o, h, l, c, v, {sel_qv}, {sel_tr} FROM read_parquet('{p}') {where} ORDER BY t ASC"
        ).fetchall()
    finally:
        con.close()

    if not rows:
        return {}
    arr = np.array(rows, dtype=np.float64)
    return {
        "t": arr[:, 0].astype(np.int64),
        "o": arr[:, 1],
        "h": arr[:, 2],
        "l": arr[:, 3],
        "c": arr[:, 4],
        "v": arr[:, 5],
        "qv": arr[:, 6],
        "trades": arr[:, 7],
    }


def load_universe(
    asset_class: str,
    symbols: List[str],
    tf: str,
    max_ts: Optional[int] = None,
) -> Dict[str, Dict[str, np.ndarray]]:
    out: Dict[str, Dict[str, np.ndarray]] = {}
    for sym in symbols:
        data = load_bars_np(asset_class, sym, tf, max_ts=max_ts)
        if data and len(data["t"]) > 0:
            out[sym] = data
    return out


def extract_ny_session_arrays(t_arr: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Berechnet fuer jeden Bar-Timestamp:
    - day_int: YYYYMMDD (NY Time) als int64
    - min_of_day: Minuten seit Mitternacht (NY Time), z.B. 09:30 -> 570, 15:45 -> 945
    - bar_in_day: 0, 1, 2, ... innerhalb des aktuellen NY-Handelstags
    """
    n = len(t_arr)
    day_int = np.empty(n, dtype=np.int64)
    min_of_day = np.empty(n, dtype=np.int32)
    bar_in_day = np.empty(n, dtype=np.int32)

    prev_d = -1
    cnt = 0
    fromtimestamp = datetime.fromtimestamp
    for i, ts in enumerate(t_arr.tolist()):
        dt = fromtimestamp(ts, tz=NY_TZ)
        d = dt.year * 10000 + dt.month * 100 + dt.day
        if d != prev_d:
            prev_d = d
            cnt = 0
        else:
            cnt += 1
        day_int[i] = d
        min_of_day[i] = dt.hour * 60 + dt.minute
        bar_in_day[i] = cnt
    return day_int, min_of_day, bar_in_day


def extract_utc_slot_arrays(t_arr: np.ndarray, slot_minutes: int = 60) -> Tuple[np.ndarray, np.ndarray]:
    """
    Fuer 24/7-Crypto (vektorisiert O(N)):
    - day_int: UTC-Tag-Index (t // 86400) als int64
    - slot_id: Tages-Slot (z.B. 0..23 bei 1h oder 0..95 bei 15m)
    """
    day_int = (t_arr // 86400).astype(np.int64)
    slot_id = ((t_arr % 86400) // (slot_minutes * 60)).astype(np.int32)
    return day_int, slot_id
