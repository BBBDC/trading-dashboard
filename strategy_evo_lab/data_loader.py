"""
data_loader.py
==============
Clean, causal, snapshot-safe market data loader for Strategy Evolution Lab v2.0.
- Loads US 1d (2006-2026 total-return adjusted) from audit_cache/sp500_1d + audit_cache ETFs
- Loads Risk-Free Rate IRX (13-week T-Bill) from audit_cache/IRX_1d.json
- Loads Crypto (5m..1w) from knowledge_base/parquet_lake
- Loads US Intraday SIP (5m, 15m, 30m, 1h, us_4h) from strategy_evo_lab/data/sip_parquet
- Every bar carries explicit t_open, t_close, o, h, l, c, v, n_min, is_stub, daily_atr20
- Physical Holdout Firewall: build_bundle(..., max_ts=...) physically strips all bars with t_close > max_ts!
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .config import (
    AUDIT_CACHE_DIR,
    CRYPTO_5_SYMBOLS,
    MACRO_ETF_SYMBOLS,
    PARQUET_LAKE_DIR,
    SIP_DATA_DIR,
    SP500_1D_DIR,
    TF_SECONDS,
    get_equal_sector_weights,
)
from .indicators import align_htf_by_close_time, atr_wilder_np

NY_TZ = ZoneInfo("America/New_York")


@dataclass
class AssetBars:
    symbol: str
    asset_class: str          # "US" or "CRYPTO"
    tf: str
    t_open: np.ndarray        # int64 UTC epoch seconds
    t_close: np.ndarray       # int64 UTC epoch seconds (STRICT causal boundary!)
    o: np.ndarray             # float64
    h: np.ndarray             # float64
    l: np.ndarray             # float64
    c: np.ndarray             # float64
    v: np.ndarray             # float64
    n_min: np.ndarray         # int32 (underlying minute count)
    is_stub: np.ndarray       # bool (shortened bar, e.g. early close)
    daily_atr20: np.ndarray   # float64 strictly causal Daily ATR(20) aligned by t_close_daily <= t_close
    day_id: np.ndarray        # int32 YYYYMMDD in market calendar (NY for US, UTC for Crypto)
    minute_of_day: np.ndarray # int32 minute-of-day (NY for US, UTC for Crypto)

    def __len__(self) -> int:
        return len(self.c)

    def slice_by_time(self, min_ts: Optional[int] = None, max_ts: Optional[int] = None) -> "AssetBars":
        """Physically strip bars outside [min_ts, max_ts] using t_close for upper bound (Zero Leakage)."""
        mask = np.ones(len(self.c), dtype=bool)
        if min_ts is not None:
            mask &= self.t_open >= min_ts
        if max_ts is not None:
            mask &= self.t_close <= max_ts
        return AssetBars(
            symbol=self.symbol,
            asset_class=self.asset_class,
            tf=self.tf,
            t_open=self.t_open[mask].copy(),
            t_close=self.t_close[mask].copy(),
            o=self.o[mask].copy(),
            h=self.h[mask].copy(),
            l=self.l[mask].copy(),
            c=self.c[mask].copy(),
            v=self.v[mask].copy(),
            n_min=self.n_min[mask].copy(),
            is_stub=self.is_stub[mask].copy(),
            daily_atr20=self.daily_atr20[mask].copy(),
            day_id=self.day_id[mask].copy(),
            minute_of_day=self.minute_of_day[mask].copy(),
        )


@dataclass
class MarketBundle:
    bundle_id: str
    asset_class: str
    tf: str
    assets: Dict[str, AssetBars]
    weights: Dict[str, float]
    rf_daily: Dict[int, float]     # day_id (YYYYMMDD) -> daily risk-free return (e.g. 0.04/252)
    max_ts_enforced: Optional[int] # Physical firewall ceiling (t_close <= max_ts_enforced)
    data_sha256: str               # Deterministic snapshot hash of all included OHLCV data


def _compute_calendar_fields(t_open: np.ndarray, asset_class: str) -> Tuple[np.ndarray, np.ndarray]:
    """Compute (day_id YYYYMMDD, minute_of_day) in NY time for US or UTC for Crypto."""
    n = len(t_open)
    if n == 0:
        return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int32)
    ts_utc = pd.to_datetime(t_open, unit="s", utc=True)
    if asset_class.upper() == "US":
        ts_loc = ts_utc.tz_convert(NY_TZ)
    else:
        ts_loc = ts_utc
    day_id = (ts_loc.year * 10000 + ts_loc.month * 100 + ts_loc.day).to_numpy(dtype=np.int32)
    mod = (ts_loc.hour * 60 + ts_loc.minute).to_numpy(dtype=np.int32)
    return day_id, mod


def load_irx_daily_rf(annual_days: float = 252.0) -> Dict[int, float]:
    """
    Load 13-week T-Bill annualized yield (%) from audit_cache/IRX_1d.json
    and convert to daily risk-free return (rate/100 / annual_days).
    """
    p = AUDIT_CACHE_DIR / "IRX_1d.json"
    if not p.exists():
        return {}
    raw = json.loads(p.read_text())
    bars = raw.get("bars", raw) if isinstance(raw, dict) else raw
    out: Dict[int, float] = {}
    for b in bars:
        rate_pct = float(b.get("c", 0.0))
        if np.isnan(rate_pct) or rate_pct < 0.0:
            rate_pct = 0.0
        if "date" in b:
            d_int = int(str(b["date"]).replace("-", ""))
        else:
            dt = datetime.fromtimestamp(int(b["t"]), tz=timezone.utc)
            d_int = dt.year * 10000 + dt.month * 100 + dt.day
        out[d_int] = (rate_pct / 100.0) / annual_days
    return out


def _load_us_1d_raw(symbol: str) -> Optional[Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """
    Load total-return adjusted US daily bars (2006-2026) from audit_cache/sp500_1d or audit_cache.
    Returns (t_open, t_close, o, h, l, c, v) where t_open = 09:30 NY, t_close = 16:00 NY!
    """
    p = SP500_1D_DIR / f"{symbol}.json"
    if not p.exists():
        p = AUDIT_CACHE_DIR / f"{symbol}_1d.json"
    if not p.exists():
        # Check SIP daily fallback
        p_sip = SIP_DATA_DIR / "1d" / f"{symbol}.parquet"
        if p_sip.exists():
            return _load_sip_parquet_raw(p_sip, "1d")
        return None

    raw = json.loads(p.read_text())
    bars = raw.get("bars", raw) if isinstance(raw, dict) else raw
    if not bars:
        return None

    t_raw = np.array([int(b["t"]) for b in bars], dtype=np.int64)
    o = np.array([float(b["o"]) for b in bars], dtype=np.float64)
    h = np.array([float(b["h"]) for b in bars], dtype=np.float64)
    l = np.array([float(b["l"]) for b in bars], dtype=np.float64)
    c = np.array([float(b["c"]) for b in bars], dtype=np.float64)
    v = np.array([float(b.get("v", 0.0)) for b in bars], dtype=np.float64)

    # Sort & deduplicate by timestamp
    order = np.argsort(t_raw)
    t_raw, o, h, l, c, v = t_raw[order], o[order], h[order], l[order], c[order], v[order]
    _, uniq_idx = np.unique(t_raw, return_index=True)
    t_raw, o, h, l, c, v = t_raw[uniq_idx], o[uniq_idx], h[uniq_idx], l[uniq_idx], c[uniq_idx], v[uniq_idx]

    # Normalize t_open to 09:30 NY and t_close to 16:00 NY (6.5h = 23400s) for strict HTF close-time joins
    # Use Timedelta('1s') division so timestamps are exact UTC seconds across pandas 2.x (ns) & 3.x (us/s)!
    ts_ny = pd.to_datetime(t_raw, unit="s", utc=True).tz_convert(NY_TZ)
    dates = ts_ny.normalize()
    epoch = pd.Timestamp("1970-01-01", tz="UTC")
    t_open = ((dates + pd.Timedelta(hours=9, minutes=30)).tz_convert("UTC") - epoch) // pd.Timedelta("1s")
    t_close = ((dates + pd.Timedelta(hours=16, minutes=0)).tz_convert("UTC") - epoch) // pd.Timedelta("1s")
    t_open = t_open.to_numpy(dtype=np.int64)
    t_close = t_close.to_numpy(dtype=np.int64)

    valid = (o > 0) & (h >= l) & (c > 0) & np.isfinite(o) & np.isfinite(h) & np.isfinite(l) & np.isfinite(c)
    return t_open[valid], t_close[valid], o[valid], h[valid], l[valid], c[valid], v[valid]


def _load_sip_parquet_raw(path: Path, tf: str):
    df = pd.read_parquet(path)
    if df.empty:
        return None
    df = df.sort_values("t_open").drop_duplicates("t_open")
    t_open = df["t_open"].to_numpy(dtype=np.int64)
    if "t_close" in df.columns:
        t_close = df["t_close"].to_numpy(dtype=np.int64)
    else:
        t_close = t_open + TF_SECONDS[tf]
    o = df["o"].to_numpy(dtype=np.float64)
    h = df["h"].to_numpy(dtype=np.float64)
    l = df["l"].to_numpy(dtype=np.float64)
    c = df["c"].to_numpy(dtype=np.float64)
    v = df["v"].to_numpy(dtype=np.float64)
    n_min = df["n_min"].to_numpy(dtype=np.int32) if "n_min" in df.columns else np.full(len(df), TF_SECONDS[tf] // 60, dtype=np.int32)
    is_stub = df["is_stub"].to_numpy(dtype=bool) if "is_stub" in df.columns else np.zeros(len(df), dtype=bool)
    return t_open, t_close, o, h, l, c, v, n_min, is_stub


def load_crypto_bars(symbol: str, tf: str) -> Optional[AssetBars]:
    """Load Crypto OHLCV from parquet_lake with explicit t_open, t_close, and causal Daily ATR(20)."""
    p = PARQUET_LAKE_DIR / tf / symbol / "data.parquet"
    if not p.exists():
        return None
    df = pd.read_parquet(p)
    if df.empty:
        return None
    df = df.sort_values("t").drop_duplicates("t")
    tf_sec = TF_SECONDS[tf]
    t_open = df["t"].to_numpy(dtype=np.int64)
    t_close = t_open + tf_sec
    o = df["o"].to_numpy(dtype=np.float64)
    h = df["h"].to_numpy(dtype=np.float64)
    l = df["l"].to_numpy(dtype=np.float64)
    c = df["c"].to_numpy(dtype=np.float64)
    v = df["v"].to_numpy(dtype=np.float64)
    n_min = df["bar_count"].to_numpy(dtype=np.int32) if "bar_count" in df.columns else np.full(len(df), tf_sec // 60, dtype=np.int32)
    is_stub = (~df["is_complete"].to_numpy(dtype=bool)) if "is_complete" in df.columns else np.zeros(len(df), dtype=bool)

    # Compute causal Daily ATR(20) from 1d parquet and align by t_close_daily <= t_close
    if tf == "1d":
        daily_atr20 = atr_wilder_np(h, l, c, 20)
    else:
        p1d = PARQUET_LAKE_DIR / "1d" / symbol / "data.parquet"
        if p1d.exists():
            d1 = pd.read_parquet(p1d).sort_values("t").drop_duplicates("t")
            d_t_close = d1["t"].to_numpy(dtype=np.int64) + 86400
            d_atr = atr_wilder_np(
                d1["h"].to_numpy(dtype=np.float64),
                d1["l"].to_numpy(dtype=np.float64),
                d1["c"].to_numpy(dtype=np.float64),
                20,
            )
            daily_atr20 = align_htf_by_close_time(t_close, d_t_close, d_atr)
        else:
            # Fallback: scale bar ATR by sqrt(86400/tf_sec)
            daily_atr20 = atr_wilder_np(h, l, c, 20) * np.sqrt(86400.0 / tf_sec)

    day_id, mod = _compute_calendar_fields(t_open, "CRYPTO")
    return AssetBars(
        symbol=symbol,
        asset_class="CRYPTO",
        tf=tf,
        t_open=t_open,
        t_close=t_close,
        o=o, h=h, l=l, c=c, v=v,
        n_min=n_min,
        is_stub=is_stub,
        daily_atr20=daily_atr20,
        day_id=day_id,
        minute_of_day=mod,
    )


def load_us_bars(symbol: str, tf: str) -> Optional[AssetBars]:
    """
    Load US Equity/ETF bars:
    - 1d: total-return adjusted 2006-2026 from audit_cache/sp500_1d (or ETF audit_cache)
    - 1w: aggregated cleanly from 1d (Mon-Fri calendar weeks)
    - Intraday (5m, 15m, 30m, 1h, us_4h): from frozen Alpaca SIP snapshot (strategy_evo_lab/data/sip_parquet)
    Always aligns strictly causal Daily ATR(20) via t_close_daily <= t_close.
    """
    raw_1d = _load_us_1d_raw(symbol)
    if raw_1d is None and tf in ("1d", "1w"):
        return None

    if raw_1d is not None:
        if len(raw_1d) == 7:
            d_open, d_close, d_o, d_h, d_l, d_c, d_v = raw_1d
        else:
            d_open, d_close, d_o, d_h, d_l, d_c, d_v, _, _ = raw_1d
        d_atr20 = atr_wilder_np(d_h, d_l, d_c, 20)
    else:
        d_close, d_atr20 = None, None

    if tf == "1d":
        n_min = np.full(len(d_c), 390, dtype=np.int32)
        is_stub = np.zeros(len(d_c), dtype=bool)
        day_id, mod = _compute_calendar_fields(d_open, "US")
        return AssetBars(
            symbol=symbol,
            asset_class="US",
            tf="1d",
            t_open=d_open,
            t_close=d_close,
            o=d_o, h=d_h, l=d_l, c=d_c, v=d_v,
            n_min=n_min,
            is_stub=is_stub,
            daily_atr20=d_atr20,
            day_id=day_id,
            minute_of_day=mod,
        )

    if tf == "1w":
        # Clean ISO-week aggregation from 1d (no index-chunking!)
        df = pd.DataFrame({"t_open": d_open, "t_close": d_close, "o": d_o, "h": d_h, "l": d_l, "c": d_c, "v": d_v})
        ts_ny = pd.to_datetime(d_open, unit="s", utc=True).tz_convert(NY_TZ)
        iso = ts_ny.isocalendar()
        df["wk"] = iso.year.astype(int) * 100 + iso.week.astype(int)
        agg = df.groupby("wk", sort=True).agg(
            t_open=("t_open", "first"),
            t_close=("t_close", "last"),
            o=("o", "first"),
            h=("h", "max"),
            l=("l", "min"),
            c=("c", "last"),
            v=("v", "sum"),
            days=("c", "count"),
        )
        t_open = agg["t_open"].to_numpy(dtype=np.int64)
        t_close = agg["t_close"].to_numpy(dtype=np.int64)
        o = agg["o"].to_numpy(dtype=np.float64)
        h = agg["h"].to_numpy(dtype=np.float64)
        l = agg["l"].to_numpy(dtype=np.float64)
        c = agg["c"].to_numpy(dtype=np.float64)
        v = agg["v"].to_numpy(dtype=np.float64)
        n_min = (agg["days"].to_numpy(dtype=np.int32) * 390)
        is_stub = agg["days"].to_numpy(dtype=np.int32) < 4
        daily_atr20 = align_htf_by_close_time(t_close, d_close, d_atr20)
        day_id, mod = _compute_calendar_fields(t_open, "US")
        return AssetBars(
            symbol=symbol, asset_class="US", tf="1w",
            t_open=t_open, t_close=t_close, o=o, h=h, l=l, c=c, v=v,
            n_min=n_min, is_stub=is_stub, daily_atr20=daily_atr20,
            day_id=day_id, minute_of_day=mod,
        )

    # Intraday SIP path
    p_sip = SIP_DATA_DIR / tf / f"{symbol}.parquet"
    if not p_sip.exists():
        return None
    loaded = _load_sip_parquet_raw(p_sip, tf)
    if loaded is None:
        return None
    t_open, t_close, o, h, l, c, v, n_min, is_stub = loaded
    if d_close is not None and d_atr20 is not None:
        daily_atr20 = align_htf_by_close_time(t_close, d_close, d_atr20)
    else:
        # Build causal daily bars directly from this intraday series
        day_id_tmp, _ = _compute_calendar_fields(t_open, "US")
        df_tmp = pd.DataFrame({"day": day_id_tmp, "t_close": t_close, "h": h, "l": l, "c": c})
        dg = df_tmp.groupby("day", sort=True).agg(t_close=("t_close", "last"), h=("h", "max"), l=("l", "min"), c=("c", "last"))
        d_atr_loc = atr_wilder_np(dg["h"].to_numpy(float), dg["l"].to_numpy(float), dg["c"].to_numpy(float), 20)
        daily_atr20 = align_htf_by_close_time(t_close, dg["t_close"].to_numpy(np.int64), d_atr_loc)

    day_id, mod = _compute_calendar_fields(t_open, "US")
    return AssetBars(
        symbol=symbol, asset_class="US", tf=tf,
        t_open=t_open, t_close=t_close, o=o, h=h, l=l, c=c, v=v,
        n_min=n_min, is_stub=is_stub, daily_atr20=daily_atr20,
        day_id=day_id, minute_of_day=mod,
    )


def _hash_assets(assets: Dict[str, AssetBars]) -> str:
    h = hashlib.sha256()
    for sym in sorted(assets.keys()):
        b = assets[sym]
        h.update(sym.encode("utf-8"))
        h.update(b.t_open.tobytes())
        h.update(b.t_close.tobytes())
        h.update(np.round(b.c, 8).tobytes())
    return h.hexdigest()[:16]


def build_market_bundle(
    bundle_id: str,
    symbols: List[str],
    asset_class: str,
    tf: str,
    min_ts: Optional[int] = None,
    max_ts: Optional[int] = None,
    min_bars_required: int = 250,
) -> MarketBundle:
    """
    Load symbols and PHYSICALLY enforce the Temporal Firewall (t_close <= max_ts).
    No future/holdout rows exist anywhere inside the returned MarketBundle.
    """
    assets: Dict[str, AssetBars] = {}
    for sym in symbols:
        bars = load_crypto_bars(sym, tf) if asset_class.upper() == "CRYPTO" else load_us_bars(sym, tf)
        if bars is None:
            continue
        sliced = bars.slice_by_time(min_ts=min_ts, max_ts=max_ts)
        if len(sliced) >= min_bars_required:
            # Verify physical holdout firewall
            if max_ts is not None and len(sliced) > 0:
                assert int(sliced.t_close[-1]) <= int(max_ts), f"Holdout leak in {sym}!"
            assets[sym] = sliced

    weights = get_equal_sector_weights(list(assets.keys()))
    annual_days = 365.0 if asset_class.upper() == "CRYPTO" else 252.0
    rf_daily = load_irx_daily_rf(annual_days=annual_days)
    sha = _hash_assets(assets)
    return MarketBundle(
        bundle_id=bundle_id,
        asset_class=asset_class.upper(),
        tf=tf,
        assets=assets,
        weights=weights,
        rf_daily=rf_daily,
        max_ts_enforced=max_ts,
        data_sha256=sha,
    )
