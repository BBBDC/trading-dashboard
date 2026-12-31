#!/usr/bin/env python3
"""
backtest_audit/degencoder_data_packager.py
==========================================
Discovers, normalizes, deduplicates, and streams ALL local OHLCV datasets across
timeframes ['5m', '15m', '30m', '1h', '4h', '8h', '1d', '3d', '1w'] (no 1m!) into
compact zstd-compressed per-timeframe Parquet files + manifest.json + payload.tar
ready for Google Colab.

Memory-safe for Raspberry Pi (3.7 GB RAM): processes one timeframe at a time and
streams rows via pyarrow.parquet.ParquetWriter.
"""

from __future__ import annotations

import argparse
import json
import sys
import tarfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from backtest_symbol_map import BINANCE_MAP, CRYPTO_YAHOO_MAP, YAHOO_MAP

TIMEFRAMES = ["5m", "15m", "30m", "1h", "4h", "8h", "1d", "3d", "1w"]

ASSET_CLASS_COSTS: Dict[str, float] = {
    "Crypto": 0.0020,     # 20 bp RT
    "US_Equity": 0.0010,  # 10 bp RT
    "EU_Equity": 0.0012,  # 12 bp RT
    "ETF_Index": 0.0008,  # 8 bp RT
    "Commodity": 0.0012,  # 12 bp RT
    "Forex": 0.0006,      # 6 bp RT
}

CUTOFF_CRYPTO = 1672531199        # 2022-12-31 23:59:59 UTC
CUTOFF_NONCRYPTO_HTF = 1640995199 # 2021-12-31 23:59:59 UTC
CUTOFF_NONCRYPTO_ITF = 1719791999 # 2024-06-30 23:59:59 UTC

MIN_BARS = 260
MIN_CAL_OOS = 80
MIN_CHRONO_OOS = 20
WARMUP = 233

ETF_SYMBOLS = {
    "SPY", "QQQ", "DIA", "EWG", "EWU", "EWJ", "TLT", "IEF", "GLD", "DBC",
    "FXE", "FXY", "TIP", "XLU", "KMLM", "BTAL", "SLV", "IWM", "VTI", "VOO",
    "^GSPC", "^DJI", "^NDX", "^FTSE", "^N225", "^GDAXI", "^TNX",
}

COMMODITY_SYMBOLS = {
    "GC=F", "SI=F", "CL=F", "HG=F", "ALI=F", "ZC=F", "NG=F", "BZ=F",
    "KC=F", "SB=F", "CC=F", "ZW=F", "PL=F", "PA=F",
}

FOREX_SYMBOLS = {
    "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "EURINR", "EURIDR", "EURCRC",
    "EURLKR", "DX-Y.NYB", "DAI-EUR",
}

YAHOO_SANITIZED_MAP: Dict[str, str] = {
    "GC_F": "GC=F", "SI_F": "SI=F", "CL_F": "CL=F", "HG_F": "HG=F",
    "ALI_F": "ALI=F", "ZC_F": "ZC=F", "NG_F": "NG=F", "BZ_F": "BZ=F",
    "KC_F": "KC=F", "SB_F": "SB=F", "CC_F": "CC=F", "ZW_F": "ZW=F",
    "PL_F": "PL=F", "PA_F": "PA=F",
    "EURUSD_X": "EURUSD", "GBPUSD_X": "GBPUSD", "JPY_X": "USDJPY",
    "CHF_X": "USDCHF", "EURINR_X": "EURINR", "EURIDR_X": "EURIDR",
    "EURCRC_X": "EURCRC", "EURLKR_X": "EURLKR",
    "GSPC": "^GSPC", "DJI": "^DJI", "NDX": "^NDX", "FTSE": "^FTSE",
    "N225": "^N225", "GDAXI": "^GDAXI", "DAX": "^GDAXI", "TNX": "^TNX",
    "NVD": "NVDA", "GOOG": "GOOGL", "XMR-USD": "XMR-USD",
}

EXTRA_TV_MAP: Dict[str, Tuple[str, str, str]] = {
    "TRADEGATE_HNR1": ("HNR1.DE", "Hannover Rück", "EU_Equity"),
    "TRADEGATE_1ANT": ("1ANT.DE", "1ANT", "EU_Equity"),
    "TRADEGATE_A1TNDG": ("AMT", "American Tower", "US_Equity"),
    "CRYPTO_XMRUSD": ("XMR-USD", "Monero", "Crypto"),
    "OANDA_SPX500USD": ("^GSPC", "S&P 500", "ETF_Index"),
}

CRYPTO_YAHOO_SUFFIXES = ("-USD", "-EUR", "-BTC")

PARQUET_SCHEMA = pa.schema([
    ("series_id", pa.int32()),
    ("t", pa.int64()),
    ("o", pa.float64()),
    ("h", pa.float64()),
    ("l", pa.float64()),
    ("c", pa.float64()),
    ("v", pa.float64()),
])


def _load_db_names() -> Dict[str, Tuple[str, str]]:
    """Loads display names and categories from dashboard/market_analysis_db.json."""
    out: Dict[str, Tuple[str, str]] = {}
    p = BASE_DIR / "dashboard" / "market_analysis_db.json"
    if not p.exists():
        return out
    try:
        db = json.loads(p.read_text(encoding="utf-8"))
        for a in db.get("assets", []):
            raw = str(a.get("symbol", "")).upper()
            name = str(a.get("name", "") or "").strip()
            cat = str(a.get("category", "") or "").strip()
            if raw:
                out[raw] = (name, cat)
                if ":" in raw:
                    out[raw.split(":", 1)[1]] = (name, cat)
    except Exception:
        pass
    return out


def _normalize_tv_sym(sym_part: str) -> Tuple[str, Optional[str], Optional[str]]:
    """Maps sanitized TV filename symbol (e.g. TRADEGATE_NVD) to canonical ticker."""
    if sym_part in EXTRA_TV_MAP:
        return EXTRA_TV_MAP[sym_part]

    # Try reconstructing EXCHANGE:TICKER keys used in backtest_symbol_map
    candidates = []
    parts = sym_part.split("_")
    if len(parts) >= 2:
        candidates.append(f"{parts[0]}:{'_'.join(parts[1:])}")
    if len(parts) >= 3:
        candidates.append(f"{parts[0]}_{parts[1]}:{'_'.join(parts[2:])}")

    for raw_key in candidates:
        if raw_key in YAHOO_MAP:
            yt, nm, cat = YAHOO_MAP[raw_key]
            canon = YAHOO_SANITIZED_MAP.get(yt.replace("=", "_").replace("^", ""), yt)
            return canon, nm, _map_cat_to_class(cat, canon)
        if raw_key in BINANCE_MAP:
            bt, nm, _ = BINANCE_MAP[raw_key]
            return bt, nm, "Crypto"
        if raw_key in CRYPTO_YAHOO_MAP:
            yt, nm = CRYPTO_YAHOO_MAP[raw_key]
            return yt, nm, "Crypto"

    # Fallback: strip exchange prefix if unambiguous
    if len(parts) >= 2:
        return parts[-1], None, None
    return sym_part, None, None


def _map_cat_to_class(raw_cat: str, canon: str) -> str:
    cu = canon.upper()
    if cu in COMMODITY_SYMBOLS or cu.endswith("=F"):
        return "Commodity"
    if cu in FOREX_SYMBOLS or cu.endswith("=X"):
        return "Forex"
    if cu in ETF_SYMBOLS or cu.startswith("^"):
        return "ETF_Index"
    if cu.endswith("USDT") or any(cu.endswith(sf) for sf in CRYPTO_YAHOO_SUFFIXES):
        return "Crypto"
    if cu.endswith(".DE") or cu.endswith(".PA") or cu.endswith(".AS") or cu.endswith(".MI"):
        return "EU_Equity"

    rc = (raw_cat or "").lower()
    if "crypto" in rc or "krypto" in rc:
        return "Crypto"
    if "forex" in rc or "devisen" in rc:
        return "Forex"
    if "commodity" in rc or "rohstoff" in rc or "edelmetall" in rc:
        return "Commodity"
    if "index" in rc or "indiz" in rc or "anleihen" in rc or "etf" in rc:
        return "ETF_Index"
    if "dax" in rc or "deutsche" in rc or "eu" in rc:
        return "EU_Equity"
    return "US_Equity"


def _canonicalize(src_type: str, raw_sym: str, hint_class: Optional[str], db_names: Dict[str, Tuple[str, str]]) -> Tuple[str, str, str]:
    """Returns (canonical_symbol, display_name, asset_class)."""
    sym_u = raw_sym.upper()
    nm: Optional[str] = None
    cls: Optional[str] = hint_class

    if src_type == "tv":
        canon, nm, tv_cls = _normalize_tv_sym(sym_u)
        if tv_cls:
            cls = tv_cls
    elif src_type == "yahoo":
        canon = YAHOO_SANITIZED_MAP.get(sym_u, sym_u)
    else:
        canon = sym_u

    # Re-run strict symbol-based overrides
    canon = YAHOO_SANITIZED_MAP.get(canon.upper(), canon.upper())

    if canon in db_names:
        db_nm, db_cat = db_names[canon]
        if not nm and db_nm:
            nm = db_nm
        if not cls and db_cat:
            cls = _map_cat_to_class(db_cat, canon)

    # Known nice names fallback from YAHOO_MAP
    if not nm:
        for _, (yt, ynm, ycat) in YAHOO_MAP.items():
            yt_norm = YAHOO_SANITIZED_MAP.get(yt.replace("=", "_").replace("^", ""), yt).upper()
            if yt_norm == canon:
                nm = ynm
                if not cls:
                    cls = _map_cat_to_class(ycat, canon)
                break

    final_cls = _map_cat_to_class(cls or "", canon)
    if hint_class == "Crypto":
        final_cls = "Crypto"
    elif hint_class == "Forex":
        final_cls = "Forex"
    elif canon in ETF_SYMBOLS:
        final_cls = "ETF_Index"
    elif canon in COMMODITY_SYMBOLS:
        final_cls = "Commodity"
    elif canon in FOREX_SYMBOLS:
        final_cls = "Forex"
    elif canon.endswith(".DE"):
        final_cls = "EU_Equity"

    return canon, (nm or canon), final_cls


def _day_id_to_epoch(day_ids: np.ndarray) -> np.ndarray:
    out = np.empty(day_ids.shape[0], dtype=np.int64)
    for i, did in enumerate(day_ids):
        iv = int(did)
        y = iv // 10000
        m = (iv // 100) % 100
        d = iv % 100
        out[i] = int(datetime(y, m, d, tzinfo=timezone.utc).timestamp())
    return out


_CLEAN_STATS: Dict[str, int] = {"dropped_flat": 0, "dropped_spike": 0}


def _clean_arrays(
    t: np.ndarray,
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
    track_stats: bool = False,
) -> Optional[Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    if t.shape[0] < MIN_BARS:
        return None
    valid = (
        np.isfinite(o) & np.isfinite(h) & np.isfinite(l) & np.isfinite(c)
        & (o > 0.0) & (h > 0.0) & (l > 0.0) & (c > 0.0)
        & (h >= l)
    )
    if not np.all(valid):
        t, o, h, l, c, v = t[valid], o[valid], h[valid], l[valid], c[valid], v[valid]
    if t.shape[0] < MIN_BARS:
        return None
    v = np.where(np.isfinite(v) & (v >= 0.0), v, 0.0)

    # Sort ascending by t and deduplicate (keep last) BEFORE contiguous flat-run detection
    if np.any(t[1:] <= t[:-1]):
        order = np.argsort(t, kind="mergesort")
        t, o, h, l, c, v = t[order], o[order], h[order], l[order], c[order], v[order]
        keep_mask = np.ones(t.shape[0], dtype=bool)
        keep_mask[:-1] = t[:-1] != t[1:]
        t, o, h, l, c, v = t[keep_mask], o[keep_mask], h[keep_mask], l[keep_mask], c[keep_mask], v[keep_mask]
        if t.shape[0] < MIN_BARS:
            return None

    # 1. Drop synthetic forward-filled flat runs: >= 3 contiguous bars with o==h==l==c and v==0.0
    is_flat = (o == h) & (h == l) & (l == c) & (v == 0.0)
    dropped_flat = 0
    if np.any(is_flat):
        drop_flat_mask = np.zeros(t.shape[0], dtype=bool)
        padded = np.concatenate(([False], is_flat, [False]))
        diffs = np.diff(padded.astype(np.int8))
        run_starts = np.flatnonzero(diffs == 1)
        run_ends = np.flatnonzero(diffs == -1)
        for rs, re in zip(run_starts, run_ends):
            if (re - rs) >= 3:
                drop_flat_mask[rs:re] = True
        dropped_flat = int(np.sum(drop_flat_mask))
        if dropped_flat > 0:
            keep = ~drop_flat_mask
            t, o, h, l, c, v = t[keep], o[keep], h[keep], l[keep], c[keep], v[keep]
            if t.shape[0] < MIN_BARS:
                return None

    # 2. Drop corrupted wick-spike ticks (e.g. Yahoo unit-mix glitches: wick > 5x body extreme)
    body_max = np.maximum(o, c)
    body_min = np.minimum(o, c)
    bad_spike = (h / body_max > 5.0) | (body_min / l > 5.0)
    dropped_spike = int(np.sum(bad_spike))
    if dropped_spike > 0:
        keep = ~bad_spike
        t, o, h, l, c, v = t[keep], o[keep], h[keep], l[keep], c[keep], v[keep]
        if t.shape[0] < MIN_BARS:
            return None

    if track_stats:
        _CLEAN_STATS["dropped_flat"] += dropped_flat
        _CLEAN_STATS["dropped_spike"] += dropped_spike

    return (
        np.ascontiguousarray(t, dtype=np.int64),
        np.ascontiguousarray(o, dtype=np.float64),
        np.ascontiguousarray(h, dtype=np.float64),
        np.ascontiguousarray(l, dtype=np.float64),
        np.ascontiguousarray(c, dtype=np.float64),
        np.ascontiguousarray(v, dtype=np.float64),
    )


def _load_candidate(cand: Dict[str, Any]) -> Optional[Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    path: Path = cand["path"]
    fmt: str = cand["fmt"]
    try:
        if fmt == "json":
            rows = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(rows, list) or len(rows) < MIN_BARS:
                return None
            t = np.array([int(r["t"]) for r in rows], dtype=np.int64)
            o = np.array([float(r["o"]) for r in rows], dtype=np.float64)
            h = np.array([float(r["h"]) for r in rows], dtype=np.float64)
            l = np.array([float(r["l"]) for r in rows], dtype=np.float64)
            c = np.array([float(r["c"]) for r in rows], dtype=np.float64)
            v = np.array([float(r.get("v") or 0.0) for r in rows], dtype=np.float64)
            return _clean_arrays(t, o, h, l, c, v, track_stats=True)

        con = duckdb.connect(database=":memory:")
        try:
            if fmt == "pq_t_complete":
                sql = f"SELECT t, o, h, l, c, COALESCE(v, 0.0) FROM read_parquet('{path}') WHERE is_complete = TRUE ORDER BY t ASC"
                tbl = con.execute(sql).fetchnumpy()
                t = np.asarray(tbl["t"], dtype=np.int64)
            elif fmt == "pq_t":
                sql = f"SELECT t, o, h, l, c, COALESCE(v, 0.0) AS v FROM read_parquet('{path}') ORDER BY t ASC"
                tbl = con.execute(sql).fetchnumpy()
                t = np.asarray(tbl["t"], dtype=np.int64)
            elif fmt == "pq_topen":
                sql = f"SELECT t_open AS t, o, h, l, c, COALESCE(v, 0.0) AS v FROM read_parquet('{path}') ORDER BY t_open ASC"
                tbl = con.execute(sql).fetchnumpy()
                t = np.asarray(tbl["t"], dtype=np.int64)
            elif fmt == "pq_dayid":
                sql = f"SELECT day_id, o, h, l, c, COALESCE(v, 0.0) AS v FROM read_parquet('{path}') ORDER BY day_id ASC"
                tbl = con.execute(sql).fetchnumpy()
                t = _day_id_to_epoch(np.asarray(tbl["day_id"], dtype=np.int64))
            else:
                return None
            # Handle DuckDB column alias differences cleanly
            keys = list(tbl.keys())
            o = np.asarray(tbl[keys[1]], dtype=np.float64)
            h = np.asarray(tbl[keys[2]], dtype=np.float64)
            l = np.asarray(tbl[keys[3]], dtype=np.float64)
            c = np.asarray(tbl[keys[4]], dtype=np.float64)
            v = np.asarray(tbl[keys[5]], dtype=np.float64)
            return _clean_arrays(t, o, h, l, c, v, track_stats=True)
        finally:
            con.close()
    except Exception as exc:
        print(f"  [WARN] Failed to load {path}: {exc}", file=sys.stderr)
        return None


def _discover_candidates(db_names: Dict[str, Tuple[str, str]]) -> Dict[str, Dict[str, List[Dict[str, Any]]]]:
    """Returns candidates[tf][canonical_symbol] = [candidate_dict, ...]."""
    cands: Dict[str, Dict[str, List[Dict[str, Any]]]] = {tf: defaultdict(list) for tf in TIMEFRAMES}

    def _add(tf: str, src_label: str, src_type: str, raw_sym: str, path: Path, fmt: str, priority: int, hint_cls: Optional[str] = None) -> None:
        if tf not in cands or not path.exists():
            return
        canon, name, cls = _canonicalize(src_type, raw_sym, hint_cls, db_names)
        cands[tf][canon].append({
            "canon": canon,
            "name": name,
            "asset_class": cls,
            "source_label": src_label,
            "path": path,
            "fmt": fmt,
            "priority": priority,
        })

    # 1. SIP 30m parquet (2016+ full tape)
    sip30 = BASE_DIR / "strategy_evo_lab" / "data" / "sip_parquet" / "30m"
    if sip30.exists():
        for p in sorted(sip30.glob("*.parquet")):
            _add("30m", "sip_30m", "sip", p.stem, p, "pq_topen", priority=1, hint_cls="US_Equity")

    # 2. Crypto 1m-aggregated Parquet lake (filter is_complete = TRUE)
    pl = BASE_DIR / "knowledge_base" / "parquet_lake"
    for tf in ("5m", "15m", "30m", "1h", "4h", "8h", "1d", "1w"):
        d = pl / tf
        if d.exists():
            for sd in sorted(d.iterdir()):
                if sd.is_dir():
                    _add(tf, "parquet_crypto", "binance", sd.name, sd / "data.parquet", "pq_t_complete", priority=1, hint_cls="Crypto")

    # 3. US Parquet lake (DO NOT filter is_complete — RTH hours!)
    for tf in ("5m", "15m", "30m", "1h", "1d", "1w"):
        d = pl / f"us_{tf}"
        if d.exists():
            prio = 2 if tf in ("5m", "15m", "30m", "1h") else 3
            for sd in sorted(d.iterdir()):
                if sd.is_dir():
                    _add(tf, "parquet_us", "us", sd.name, sd / "data.parquet", "pq_t", priority=prio, hint_cls="US_Equity")

    # 4. FX Parquet lake
    for tf in ("5m", "15m", "30m", "1h", "4h", "1d"):
        d = pl / f"fx_{tf}"
        if d.exists():
            for sd in sorted(d.iterdir()):
                if sd.is_dir():
                    _add(tf, "parquet_fx", "fx", sd.name, sd / "data.parquet", "pq_t", priority=2, hint_cls="Forex")

    # 5. SP500 1d (20y total-return JSON)
    sp = BASE_DIR / "knowledge_base" / "audit_cache" / "sp500_1d"
    if sp.exists():
        for p in sorted(sp.glob("*.json")):
            _add("1d", "audit_sp500_1d", "us", p.stem, p, "json", priority=1, hint_cls="US_Equity")

    # 6. Audit ETF 1d (skip IRX_1d.json!)
    ac = BASE_DIR / "knowledge_base" / "audit_cache"
    for p in sorted(ac.glob("*_1d.json")):
        if p.stem.upper() == "IRX_1D":
            continue
        sym = p.stem[:-3]
        _add("1d", "audit_etf_1d", "etf", sym, p, "json", priority=1, hint_cls="ETF_Index")

    # 7. US Panel 1d SIP (day_id)
    up = BASE_DIR / "strategy_evo_lab" / "data" / "us_panel_1d_sip"
    if up.exists():
        for p in sorted(up.glob("*.parquet")):
            _add("1d", "sip_panel_1d", "us", p.stem, p, "pq_dayid", priority=2, hint_cls="US_Equity")

    # 8. Crypto breadth 1d
    cb = BASE_DIR / "strategy_evo_lab" / "data" / "crypto_breadth_1d"
    if cb.exists():
        for p in sorted(cb.glob("*.parquet")):
            _add("1d", "crypto_breadth_1d", "binance", p.stem, p, "pq_topen", priority=2, hint_cls="Crypto")

    # 9-11. Backtest cache JSONs (binance, yahoo, tv)
    bc = BASE_DIR / "knowledge_base" / "backtest_cache"
    for p in sorted(bc.glob("*.json")):
        parts = p.stem.split("_")
        if len(parts) < 3:
            continue
        src = parts[0].lower()
        tf = parts[-1].lower()
        raw_sym = "_".join(parts[1:-1])
        if tf not in TIMEFRAMES:
            continue
        if src == "binance":
            _add(tf, "cache_binance", "binance", raw_sym, p, "json", priority=3, hint_cls="Crypto")
        elif src == "yahoo":
            # Give deep Yahoo daily/3d/1w priority 2 so 20y daily beats 5y us_1d parquet
            prio = 2 if tf in ("1d", "3d", "1w") else 4
            _add(tf, "cache_yahoo", "yahoo", raw_sym, p, "json", priority=prio)
        elif src == "tv":
            prio = 4 if tf in ("15m", "30m", "1h", "4h", "8h") else 5
            _add(tf, "cache_tv", "tv", raw_sym, p, "json", priority=prio)

    return cands


def _select_best(cand_list: List[Dict[str, Any]]) -> Optional[Tuple[Dict[str, Any], Tuple[np.ndarray, ...]]]:
    """
    Loads valid candidates (>= 260 bars) and chooses the best source:
    Prefer higher-priority (lower number) UNLESS another candidate has > 1.5x more bars
    AND the higher-priority candidate has < 1500 bars.
    (Also, for ties in priority, choose the longest series.)
    """
    loaded: List[Tuple[Dict[str, Any], Tuple[np.ndarray, ...]]] = []
    for c in cand_list:
        arrs = _load_candidate(c)
        if arrs is not None:
            loaded.append((c, arrs))
    if not loaded:
        return None

    # First sort by (priority asc, n_bars desc)
    loaded.sort(key=lambda x: (x[0]["priority"], -x[1][0].shape[0]))
    best_c, best_a = loaded[0]
    best_n = best_a[0].shape[0]

    # Check if any lower-priority candidate strongly beats a shallow high-priority series
    if best_n < 1500:
        alt_best = max(loaded, key=lambda x: x[1][0].shape[0])
        if alt_best[1][0].shape[0] > int(1.5 * best_n):
            best_c, best_a = alt_best

    # Special case: yahoo 1d priority=2 vs us_1d priority=3 is already handled, and
    # if both priority=2 (e.g. sip_panel_1d 2745 vs cache_yahoo 5036), longest wins!
    return best_c, best_a


def _compute_split(t_arr: np.ndarray, asset_class: str, tf: str) -> Tuple[str, int, int]:
    n = int(t_arr.shape[0])
    if asset_class == "Crypto":
        cutoff = CUTOFF_CRYPTO
    elif tf in ("1d", "3d", "1w"):
        cutoff = CUTOFF_NONCRYPTO_HTF
    else:
        cutoff = CUTOFF_NONCRYPTO_ITF

    split_pos = int(np.searchsorted(t_arr, cutoff, side="right"))
    n_is = split_pos
    n_oos = n - split_pos
    if n_is >= MIN_BARS and n_oos >= MIN_CAL_OOS:
        return "CALENDAR_HOLDOUT", split_pos, int(t_arr[split_pos])

    chrono_idx = WARMUP + int(0.70 * (n - WARMUP))
    if chrono_idx >= MIN_BARS and (n - chrono_idx) >= MIN_CHRONO_OOS:
        return "CHRONO_70_30", chrono_idx, int(t_arr[chrono_idx])

    return "IS_ONLY", n, 0


def build_package(out_dir: Path) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    _CLEAN_STATS["dropped_flat"] = 0
    _CLEAN_STATS["dropped_spike"] = 0
    db_names = _load_db_names()
    all_cands = _discover_candidates(db_names)

    manifest_series: List[Dict[str, Any]] = []
    tf_files: List[Path] = []
    unique_assets = set()
    total_bars = 0
    series_id = 0

    for tf in TIMEFRAMES:
        sym_map = all_cands[tf]
        if not sym_map:
            continue
        pq_path = out_dir / f"tf_{tf}.parquet"
        writer: Optional[pq.ParquetWriter] = None
        tf_series_cnt = 0
        tf_bars_cnt = 0

        for canon in sorted(sym_map.keys()):
            picked = _select_best(sym_map[canon])
            if picked is None:
                continue
            meta, (t, o, h, l, c, v) = picked
            n = int(t.shape[0])
            asset_class = meta["asset_class"]
            cost_rt = ASSET_CLASS_COSTS.get(asset_class, 0.0012)
            split_type, split_idx, split_ts = _compute_split(t, asset_class, tf)

            sid_arr = np.full(n, series_id, dtype=np.int32)
            batch = pa.RecordBatch.from_arrays(
                [
                    pa.array(sid_arr, type=pa.int32()),
                    pa.array(t, type=pa.int64()),
                    pa.array(o, type=pa.float64()),
                    pa.array(h, type=pa.float64()),
                    pa.array(l, type=pa.float64()),
                    pa.array(c, type=pa.float64()),
                    pa.array(v, type=pa.float64()),
                ],
                schema=PARQUET_SCHEMA,
            )
            if writer is None:
                writer = pq.ParquetWriter(str(pq_path), PARQUET_SCHEMA, compression="zstd", compression_level=3)
            writer.write_batch(batch)

            manifest_series.append({
                "series_id": series_id,
                "symbol": canon,
                "name": meta["name"],
                "asset_class": asset_class,
                "tf": tf,
                "source": meta["source_label"],
                "cost_rt": cost_rt,
                "n_bars": n,
                "start_ts": int(t[0]),
                "end_ts": int(t[-1]),
                "split_type": split_type,
                "split_idx": split_idx,
                "split_ts": split_ts,
            })
            unique_assets.add(canon)
            series_id += 1
            tf_series_cnt += 1
            tf_bars_cnt += n
            total_bars += n

        if writer is not None:
            writer.close()
            tf_files.append(pq_path)
            sz_mb = pq_path.stat().st_size / (1024 * 1024)
            print(f"  [{tf:3s}] {tf_series_cnt:4d} series | {tf_bars_cnt:10,d} bars | {sz_mb:6.2f} MB zstd", flush=True)

    # Counts by split_type and asset_class
    by_split: Dict[str, int] = defaultdict(int)
    by_class: Dict[str, int] = defaultdict(int)
    by_source: Dict[str, int] = defaultdict(int)
    for m in manifest_series:
        by_split[m["split_type"]] += 1
        by_class[m["asset_class"]] += 1
        by_source[m["source"]] += 1

    manifest = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "timeframes": TIMEFRAMES,
        "unique_assets": len(unique_assets),
        "total_series": len(manifest_series),
        "total_bars": total_bars,
        "dropped_flat": _CLEAN_STATS["dropped_flat"],
        "dropped_spike": _CLEAN_STATS["dropped_spike"],
        "asset_class_costs": ASSET_CLASS_COSTS,
        "counts_by_split": dict(sorted(by_split.items())),
        "counts_by_class": dict(sorted(by_class.items())),
        "counts_by_source": dict(sorted(by_source.items())),
        "series": manifest_series,
    }
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=1), encoding="utf-8")

    # Package uncompressed tar (parquet files are already zstd-compressed)
    tar_path = out_dir / "payload.tar"
    engine_path = BASE_DIR / "backtest_audit" / "degencoder_single_engine.py"
    with tarfile.open(tar_path, "w") as tf_arc:
        tf_arc.add(manifest_path, arcname="manifest.json")
        tf_arc.add(engine_path, arcname="degencoder_single_engine.py")
        for pqf in tf_files:
            tf_arc.add(pqf, arcname=pqf.name)
        extra_remote = out_dir / "remote_runner.py"
        if extra_remote.exists():
            tf_arc.add(extra_remote, arcname="remote_runner.py")

    tar_mb = tar_path.stat().st_size / (1024 * 1024)
    print(f"\nPACKAGED: {len(unique_assets)} unique assets | {len(manifest_series)} (asset,tf) series | {total_bars:,d} bars | payload.tar = {tar_mb:.2f} MB")
    print(f"  by_split : {dict(sorted(by_split.items()))}")
    print(f"  by_class : {dict(sorted(by_class.items()))}")
    print(f"  by_source: {dict(sorted(by_source.items()))}")
    print(f"  cleaned  : dropped_flat={_CLEAN_STATS['dropped_flat']:,d}, dropped_spike={_CLEAN_STATS['dropped_spike']:,d}")
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", type=str, default="/tmp/degencoder_study_pack")
    args = ap.parse_args()
    build_package(Path(args.out_dir))


if __name__ == "__main__":
    main()
