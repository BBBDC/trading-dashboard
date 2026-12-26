"""
sip_downloader.py
=================
Downloads consolidated US SIP historical intraday bars (`feed=sip`, `adjustment=all`)
from Alpaca Market Data v2 into an immutable, SHA-256-manifested snapshot under
`strategy_evo_lab/data/sip_parquet/`.

Fixes Opus P0-4 & §6.1:
- Full consolidated US tape (no thin 2% IEX holes!)
- Clean RTH filtering (09:30–16:00 America/New_York, Mon–Fri)
- Explicit t_open, t_close, n_min, is_stub columns
- Clean `us_1h` (merges 15:30–16:00 30m stub into 14:30–16:00 90m bar and marks is_stub=False, n_min=90)
- Clean `us_4h` (exact 2 x 195-minute half-session blocks: 09:30–12:45 & 12:45–16:00 NY!)
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

from .config import REPO_DIR, SIP_DATA_DIR, US_30_SYMBOLS, US_SURVIVORSHIP_CONTROLS

NY_TZ = ZoneInfo("America/New_York")
ALPACA_BASE_URL = "https://data.alpaca.markets/v2/stocks"


def _load_alpaca_headers() -> Dict[str, str]:
    env_path = REPO_DIR / ".env"
    env: Dict[str, str] = {}
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    key = env.get("APCA_API_KEY_ID")
    sec = env.get("APCA_API_SECRET_KEY")
    if not key or not sec:
        raise RuntimeError("APCA_API_KEY_ID / APCA_API_SECRET_KEY not found in .env")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": sec}


def _fetch_alpaca_sip_bars(
    symbol: str,
    timeframe: str,
    start_iso: str,
    end_iso: str,
    headers: Dict[str, str],
    sleep_sec: float = 0.25,
) -> pd.DataFrame:
    """Paginated Alpaca v2 SIP download with adjustment=all (splits + dividends + spinoffs)."""
    url = f"{ALPACA_BASE_URL}/{symbol}/bars"
    rows: List[Dict] = []
    page_token: Optional[str] = None
    retries = 0

    while True:
        params = {
            "timeframe": timeframe,
            "start": start_iso,
            "end": end_iso,
            "feed": "sip",
            "adjustment": "all",
            "limit": 10000,
        }
        if page_token:
            params["page_token"] = page_token
        r = requests.get(url, headers=headers, params=params, timeout=30)
        if r.status_code in (429, 500, 502, 503, 504):
            retries += 1
            if retries > 5:
                raise RuntimeError(f"Alpaca SIP failed for {symbol} ({timeframe}): HTTP {r.status_code} {r.text[:200]}")
            time.sleep(min(15.0, 1.5 ** retries))
            continue
        r.raise_for_status()
        retries = 0
        payload = r.json()
        bars = payload.get("bars") or []
        rows.extend(bars)
        page_token = payload.get("next_page_token")
        if not page_token:
            break
        time.sleep(sleep_sec)

    if not rows:
        return pd.DataFrame(columns=["t_open", "o", "h", "l", "c", "v"])

    df = pd.DataFrame(rows)
    ts = pd.to_datetime(df["t"], utc=True)
    epoch = pd.Timestamp("1970-01-01", tz="UTC")
    out = pd.DataFrame({
        "t_open": ((ts - epoch) // pd.Timedelta("1s")).to_numpy(dtype=np.int64),
        "o": df["o"].to_numpy(dtype=np.float64),
        "h": df["h"].to_numpy(dtype=np.float64),
        "l": df["l"].to_numpy(dtype=np.float64),
        "c": df["c"].to_numpy(dtype=np.float64),
        "v": df["v"].to_numpy(dtype=np.float64),
    })
    out = out.sort_values("t_open").drop_duplicates("t_open").reset_index(drop=True)
    return out


def _filter_rth_and_aggregate_from_15m(df_15m: pd.DataFrame) -> Dict[str, pd.DataFrame]:
    """
    From clean SIP 15m bars, filter strictly to RTH (09:30 <= NY time < 16:00, Mon-Fri)
    and construct clean `15m`, `30m`, `1h` (14:30-16:00 merged 90m bar), and `us_4h` (2x195m blocks)!
    """
    if df_15m.empty:
        return {}
    ts_ny = pd.to_datetime(df_15m["t_open"], unit="s", utc=True).dt.tz_convert(NY_TZ)
    dow = ts_ny.dt.dayofweek
    mod = ts_ny.dt.hour * 60 + ts_ny.dt.minute
    rth_mask = (dow < 5) & (mod >= 570) & (mod < 960)  # 09:30 .. 15:45 bar opens
    df = df_15m.loc[rth_mask].copy().reset_index(drop=True)
    if df.empty:
        return {}

    ts_ny = pd.to_datetime(df["t_open"], unit="s", utc=True).dt.tz_convert(NY_TZ)
    df["day_id"] = (ts_ny.dt.year * 10000 + ts_ny.dt.month * 100 + ts_ny.dt.day).to_numpy(dtype=np.int32)
    df["mod"] = (ts_ny.dt.hour * 60 + ts_ny.dt.minute).to_numpy(dtype=np.int32)
    df["t_close"] = df["t_open"] + 900
    df["n_min"] = np.int32(15)
    df["is_stub"] = False

    out_15m = df[["t_open", "t_close", "o", "h", "l", "c", "v", "n_min", "is_stub"]].copy()

    def _agg_bucket(bucket_key: pd.Series, expected_min: int) -> pd.DataFrame:
        g = df.groupby([df["day_id"], bucket_key], sort=True).agg(
            t_open=("t_open", "first"),
            t_close=("t_close", "last"),
            o=("o", "first"),
            h=("h", "max"),
            l=("l", "min"),
            c=("c", "last"),
            v=("v", "sum"),
            n_min=("n_min", "sum"),
        ).reset_index(drop=True)
        g["n_min"] = g["n_min"].astype(np.int32)
        g["is_stub"] = g["n_min"] < int(expected_min * 0.75)
        return g

    # 30m: RTH aligned starting 09:30 -> (mod - 570) // 30
    b30 = (df["mod"] - 570) // 30
    out_30m = _agg_bucket(b30, 30)

    # 1h: RTH aligned 09:30, 10:30, 11:30, 12:30, 13:30, 14:30-16:00 (merge 15:30 stub into bucket 5! Opus §6.1)
    b60 = np.minimum((df["mod"] - 570) // 60, 5)
    out_1h = _agg_bucket(pd.Series(b60, index=df.index), 60)

    # us_4h: Exact 2 x 195-minute half-session blocks: [09:30..12:45) = 0, [12:45..16:00) = 1 (Opus §4.2)
    b4h = np.where(df["mod"] < 765, 0, 1)  # 765 = 12*60 + 45
    out_4h = _agg_bucket(pd.Series(b4h, index=df.index), 195)

    return {"15m": out_15m, "30m": out_30m, "1h": out_1h, "us_4h": out_4h}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def download_sip_snapshot(
    symbols: Optional[List[str]] = None,
    start_date: str = "2017-01-01",
    end_date: str = "2026-12-02",
    include_5m: bool = False,
    overwrite: bool = False,
) -> Dict:
    """
    Download consolidated SIP 15m bars (and optionally 5m) for US symbols,
    derive clean RTH 15m/30m/1h/us_4h parquets, and write an immutable SHA-256 manifest.
    """
    headers = _load_alpaca_headers()
    syms = symbols or (US_30_SYMBOLS + US_SURVIVORSHIP_CONTROLS)
    SIP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    manifest_path = SIP_DATA_DIR / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {"files": {}, "updated_at": ""}

    start_iso = f"{start_date}T00:00:00Z"
    end_iso = f"{end_date}T23:59:59Z"

    summary = {"downloaded": [], "skipped": [], "errors": {}}
    for sym in syms:
        target_15m = SIP_DATA_DIR / "15m" / f"{sym}.parquet"
        if target_15m.exists() and not overwrite:
            summary["skipped"].append(sym)
            continue
        try:
            df_15 = _fetch_alpaca_sip_bars(sym, "15Min", start_iso, end_iso, headers)
            derived = _filter_rth_and_aggregate_from_15m(df_15)
            for tf, df_tf in derived.items():
                out_dir = SIP_DATA_DIR / tf
                out_dir.mkdir(parents=True, exist_ok=True)
                p = out_dir / f"{sym}.parquet"
                df_tf.to_parquet(p, index=False, compression="zstd")
                manifest["files"][f"{tf}/{sym}.parquet"] = {
                    "rows": int(len(df_tf)),
                    "sha256": _sha256_file(p),
                }
            if include_5m:
                df_5 = _fetch_alpaca_sip_bars(sym, "5Min", start_iso, end_iso, headers)
                ts_ny = pd.to_datetime(df_5["t_open"], unit="s", utc=True).dt.tz_convert(NY_TZ)
                mod = ts_ny.dt.hour * 60 + ts_ny.dt.minute
                df_5 = df_5.loc[(ts_ny.dt.dayofweek < 5) & (mod >= 570) & (mod < 960)].copy().reset_index(drop=True)
                df_5["t_close"] = df_5["t_open"] + 300
                df_5["n_min"] = np.int32(5)
                df_5["is_stub"] = False
                p5 = SIP_DATA_DIR / "5m" / f"{sym}.parquet"
                p5.parent.mkdir(parents=True, exist_ok=True)
                df_5.to_parquet(p5, index=False, compression="zstd")
                manifest["files"][f"5m/{sym}.parquet"] = {
                    "rows": int(len(df_5)),
                    "sha256": _sha256_file(p5),
                }
            summary["downloaded"].append(sym)
        except Exception as exc:
            summary["errors"][sym] = str(exc)

    manifest["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    manifest["start_date"] = start_date
    manifest["end_date"] = end_date
    manifest_path.write_text(json.dumps(manifest, indent=2))
    return summary


def download_sip_30m_batch(
    symbols: Optional[List[str]] = None,
    start_date: str = "2020-01-01",
    end_date: str = "2026-12-02",
    overwrite: bool = False,
    max_workers: int = 4,
) -> Dict:
    """
    Parallel multi-threaded Alpaca SIP 30Min downloader for Opus P3 (`US_INTRADAY_SIP` 30m).
    Saves each symbol immediately to disk as it finishes, strictly filtered to US RTH
    (09:30-16:00 NY, Mon-Fri) with `feed=sip`, `adjustment=all`, explicit t_open/t_close/n_min/is_stub,
    and SHA-256 manifest.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    headers = _load_alpaca_headers()
    syms = symbols or (US_30_SYMBOLS + US_SURVIVORSHIP_CONTROLS)
    out_dir = SIP_DATA_DIR / "30m"
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = SIP_DATA_DIR / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {"files": {}, "updated_at": ""}

    todo = [s for s in syms if overwrite or not (out_dir / f"{s}.parquet").exists()]
    summary = {"downloaded": [], "skipped": [s for s in syms if s not in todo], "errors": {}}
    if not todo:
        return summary

    epoch = pd.Timestamp("1970-01-01", tz="UTC")
    start_iso = f"{start_date}T00:00:00Z"
    end_iso = f"{end_date}T23:59:59Z"

    def _download_one(sym: str):
        df_raw = _fetch_alpaca_sip_bars(sym, "30Min", start_iso, end_iso, headers, sleep_sec=0.05)
        if df_raw.empty:
            return sym, None, "no_bars"
        ts_ny = pd.to_datetime(df_raw["t_open"], unit="s", utc=True).dt.tz_convert(NY_TZ)
        mod = ts_ny.dt.hour * 60 + ts_ny.dt.minute
        rth = (ts_ny.dt.dayofweek < 5) & (mod >= 570) & (mod < 960)
        df_rth = df_raw.loc[rth].copy().reset_index(drop=True)
        df_rth["t_close"] = df_rth["t_open"] + 1800
        df_rth["n_min"] = np.int32(30)
        df_rth["is_stub"] = False
        df_rth = df_rth[["t_open", "t_close", "o", "h", "l", "c", "v", "n_min", "is_stub"]]
        p = out_dir / f"{sym}.parquet"
        df_rth.to_parquet(p, index=False, compression="zstd")
        return sym, {"rows": int(len(df_rth)), "sha256": _sha256_file(p)}, None

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = {ex.submit(_download_one, s): s for s in todo}
        for fut in as_completed(futs):
            sym = futs[fut]
            try:
                s_out, meta, err = fut.result()
                if err:
                    summary["errors"][s_out] = err
                else:
                    manifest["files"][f"30m/{s_out}.parquet"] = meta
                    summary["downloaded"].append(s_out)
                    print(f"  [SIP 30m] {s_out}: {meta['rows']} RTH bars ({len(summary['downloaded'])}/{len(todo)})", flush=True)
            except Exception as exc:
                summary["errors"][sym] = str(exc)

    manifest["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    manifest["start_date"] = start_date
    manifest["end_date"] = end_date
    manifest_path.write_text(json.dumps(manifest, indent=2))
    return summary
