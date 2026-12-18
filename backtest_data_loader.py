#!/usr/bin/env python3
"""
backtest_data_loader.py
=======================
Automatisierter, kostenloser (0 € / 0 Tokens) Data-Lake Loader & dauerhaftes History-Archiv
für den Multi-Asset & Multi-Timeframe Matrix-Backtest.

Quellen:
1. Krypto: Binance REST API (paginiert bis ~22.000 Bars = 2,5–19 Jahre je Timeframe)
2. Aktien, ETFs, Indizes, Forex, Rohstoffe: Yahoo Finance REST API (bis 20 Jahre Daily/Weekly)
3. Dauerhaftes Archiv: Vorhandene Kerzen verfallen nicht, sondern werden inkrementell
   nach Timestamp t gemergt (inkl. späterer TV-MCP Intraday-Batches).
"""

import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from db_store import CorruptStateError, atomic_write_json, file_lock, load_json_strict

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / "knowledge_base" / "backtest_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
DEEP_META_FILE = BASE_DIR / "knowledge_base" / "deep_archive_meta.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json"
}

ARCHIVE_TTL_SEC = 604800  # 7 Tage für tiefes Backtest-Archiv

BINANCE_TARGETS = {
    "15m": 18000,
    "30m": 18000,
    "1h": 22000,
    "4h": 10000,
    "1d": 4000,
    "1D": 4000,
    "1w": 1000,
    "1W": 1000,
}


def _load_meta() -> Dict[str, Any]:
    try:
        if DEEP_META_FILE.exists():
            with open(DEEP_META_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
                return d if isinstance(d, dict) else {}
    except Exception:
        pass
    return {}


def _save_meta(meta: Dict[str, Any]) -> None:
    try:
        DEEP_META_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = DEEP_META_FILE.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=1, sort_keys=True)
        os.replace(tmp, DEEP_META_FILE)
    except Exception:
        pass


def archive_path(src: str, sym: str, interval: str) -> Path:
    safe_name = f"{src}_{sym.replace(':', '_').replace('=', '_').replace('^', '')}_{interval}.json"
    return CACHE_DIR / safe_name


def load_archive_bars(src: str, sym: str, interval: str) -> List[Dict[str, Any]]:
    p = archive_path(src, sym, interval)
    if not p.exists():
        return []
    with file_lock(p):
        bars = load_json_strict(p, list, expected_type=list)
        return bars if isinstance(bars, list) else []


def merge_and_save_bars(src: str, sym: str, interval: str, new_bars: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Mergt neue Kerzen inkrementell nach Timestamp t mit dem dauerhaften Archiv (gelockt & atomar)."""
    p = archive_path(src, sym, interval)
    with file_lock(p):
        old_bars = load_json_strict(p, list, expected_type=list) if p.exists() else []
        merged: Dict[int, Dict[str, Any]] = {}
        for b in old_bars:
            if isinstance(b, dict) and "t" in b:
                merged[int(b["t"])] = b
        for b in (new_bars or []):
            if isinstance(b, dict) and "t" in b:
                merged[int(b["t"])] = b
        sorted_bars = [merged[t] for t in sorted(merged.keys())]
        if sorted_bars and new_bars:
            atomic_write_json(p, sorted_bars, indent=None, ensure_ascii=True)
        return sorted_bars


def aggregate_bars(bars: List[Dict[str, Any]], factor: int) -> List[Dict[str, Any]]:
    """Aggregiert aufeinanderfolgende OHLCV-Kerzen sauber um Faktor k (z.B. 1h->4h, 1h->8h, 1d->3d)."""
    if not bars or factor <= 1:
        return bars or []
    bars_sorted = sorted(bars, key=lambda x: x["t"])
    chunked = []
    for k in range(0, len(bars_sorted), factor):
        chk = bars_sorted[k : k + factor]
        if chk:
            chunked.append({
                "t": int(chk[0]["t"]),
                "o": float(chk[0]["o"]),
                "h": max(float(b["h"]) for b in chk),
                "l": min(float(b["l"]) for b in chk),
                "c": float(chk[-1]["c"]),
                "v": sum(float(b.get("v") or 0.0) for b in chk),
            })
    return chunked


# ==============================================================================
# 1. BINANCE REST LOADER (KRYPTO)
# ==============================================================================
def fetch_binance_klines_chunk(symbol: str, interval: str = "1h", start_ts: Optional[int] = None, end_ts: Optional[int] = None, limit: int = 1000) -> List[Dict[str, Any]]:
    sym = symbol.upper().replace("-", "").replace("/", "")
    if not sym.endswith("USDT") and not sym.endswith("USD") and not sym.endswith("BTC") and not sym.endswith("EUR"):
        sym += "USDT"

    url = f"https://api.binance.com/api/v3/klines?symbol={sym}&interval={interval}&limit={limit}"
    if start_ts:
        url += f"&startTime={int(start_ts * 1000)}"
    if end_ts:
        url += f"&endTime={int(end_ts * 1000)}"

    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if not isinstance(data, list):
                return []
            bars = []
            for b in data:
                bars.append({
                    "t": int(b[0] // 1000),
                    "o": float(b[1]),
                    "h": float(b[2]),
                    "l": float(b[3]),
                    "c": float(b[4]),
                    "v": float(b[5])
                })
            return bars
    except Exception:
        return []


def fetch_binance_history(symbol: str, interval: str = "1h", target_bars: int = 18000, stop_before_ts: Optional[int] = None) -> List[Dict[str, Any]]:
    """Lädt bis zu target_bars rückwärts über mehrere 1000er Chunks."""
    bars_dict: Dict[int, Dict[str, Any]] = {}
    end_ts = int(time.time())
    chunk_size = 1000
    int_sec = {
        "15m": 900, "30m": 1800, "1h": 3600,
        "4h": 14400, "8h": 28800, "1d": 86400,
        "3d": 259200, "1w": 604800
    }.get(interval.lower(), 3600)

    current_end = end_ts
    while len(bars_dict) < target_bars:
        start_ts = current_end - (chunk_size * int_sec)
        chunk = fetch_binance_klines_chunk(symbol, interval=interval, start_ts=start_ts, end_ts=current_end, limit=chunk_size)
        if not chunk:
            break
        for b in chunk:
            bars_dict[b["t"]] = b
        earliest_in_chunk = min(b["t"] for b in chunk)
        if earliest_in_chunk >= current_end:
            break
        if stop_before_ts and earliest_in_chunk <= stop_before_ts:
            break
        current_end = earliest_in_chunk - 1
        time.sleep(0.04)
        if len(chunk) < 50:
            break

    sorted_bars = sorted(bars_dict.values(), key=lambda x: x["t"])
    return sorted_bars[-target_bars:] if sorted_bars else []


# ==============================================================================
# 2. YAHOO FINANCE REST LOADER (AKTIEN, INDIZES, COMMODITIES, FOREX)
# ==============================================================================
def fetch_yahoo_history(ticker: str, interval: str = "1d", range_str: str = "20y") -> List[Dict[str, Any]]:
    """Lädt historische Kerzen über Yahoo Finance REST (bis 20 Jahre Daily/Weekly)."""
    int_map = {
        "15m": "15m", "30m": "30m",
        "1h": "1h", "4h": "1h", "8h": "1h",
        "1d": "1d", "1D": "1d",
        "3d": "1d", "3D": "1d",
        "1w": "1wk", "1W": "1wk"
    }
    y_int = int_map.get(interval, "1d")

    if interval in ("15m", "30m") and range_str not in ("1d", "5d", "1mo", "60d"):
        range_str = "60d"
    elif interval in ("1h", "4h", "8h") and range_str not in ("1mo", "3mo", "6mo", "1y", "2y", "730d"):
        range_str = "730d"
    elif interval in ("1d", "1D", "3d", "3D", "1w", "1W") and range_str not in ("5y", "10y", "15y", "20y"):
        range_str = "20y"

    encoded = urllib.parse.quote(ticker, safe="=^.-")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}?interval={y_int}&range={range_str}"
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            chart = data.get("chart", {}).get("result", [])
            if not chart:
                return []
            res = chart[0]
            ts = res.get("timestamp", []) or []
            quote = (res.get("indicators", {}).get("quote") or [{}])[0]
            opens = quote.get("open", [])
            highs = quote.get("high", [])
            lows = quote.get("low", [])
            closes = quote.get("close", [])
            vols = quote.get("volume", [])

            bars = []
            for i in range(len(ts)):
                o, h, l, c = opens[i], highs[i], lows[i], closes[i]
                if o is not None and c is not None and h is not None and l is not None:
                    bars.append({
                        "t": int(ts[i]),
                        "o": float(o),
                        "h": float(h),
                        "l": float(l),
                        "c": float(c),
                        "v": float((vols[i] if i < len(vols) else 0.0) or 0.0)
                    })

            if interval == "4h" and y_int == "1h" and bars:
                return aggregate_bars(bars, 4)
            if interval == "8h" and y_int == "1h" and bars:
                return aggregate_bars(bars, 8)
            if interval in ("3d", "3D") and y_int == "1d" and bars:
                return aggregate_bars(bars, 3)

            return bars
    except Exception:
        return []


# ==============================================================================
# 3. UNIFIZIERTER LOADER MIT PERMANENTEM HISTORY-ARCHIV
# ==============================================================================
def _needs_deep_upgrade(src: str, sym: str, interval: str, bars: List[Dict[str, Any]], meta: Dict[str, Any]) -> bool:
    meta_key = f"{src}:{sym}:{interval}"
    if src == "binance":
        if interval in ("15m", "30m", "1h") and len(bars) <= 3200:
            return meta.get(meta_key) != "deep_binance_v1"
        if interval == "4h" and len(bars) <= 1600:
            return meta.get(meta_key) != "deep_binance_v1"
        if interval in ("1d", "1D") and len(bars) <= 1600:
            return meta.get(meta_key) != "deep_binance_v1"
        return meta.get(meta_key) != "deep_binance_v1"
    else:
        if interval in ("1d", "1D", "1w", "1W"):
            return meta.get(meta_key) != "deep_yahoo_20y"
        if interval in ("4h", "8h", "3d", "3D"):
            return meta.get(meta_key) != "deep_agg_v1"
    return False


def _mark_meta(src: str, sym: str, interval: str, tag: str) -> None:
    meta = _load_meta()
    meta_key = f"{src}:{sym}:{interval}"
    if meta.get(meta_key) != tag:
        meta[meta_key] = tag
        _save_meta(meta)


def get_cached_bars(asset: Dict[str, Any], interval: str = "1d", force_refresh: bool = False) -> List[Dict[str, Any]]:
    """
    Lädt Kerzen aus dem dauerhaften Archiv oder zieht fehlende / neue Kerzen
    inkrementell herunter. Aggregierte Timeframes (4h/8h aus 1h bzw. 4h; 3d aus 1d)
    nutzen direkt das Basis-Archiv ohne zusätzliche HTTP-Calls.
    """
    sym = asset["symbol"]
    src = asset.get("source", "yahoo")
    cache_path = archive_path(src, sym, interval)
    meta = _load_meta()
    iv_low = interval.lower()

    # Aggregierte Timeframes zuerst aus dem dauerhaften Basis-Archiv ableiten
    if src == "binance" and iv_low == "8h":
        base_bars = get_cached_bars(asset, interval="4h", force_refresh=force_refresh)
        agg = aggregate_bars(base_bars, 2)
        if agg:
            merged = merge_and_save_bars(src, sym, interval, agg)
            _mark_meta(src, sym, interval, "deep_agg_v1")
            return merged
    elif src == "binance" and iv_low == "3d":
        base_bars = get_cached_bars(asset, interval="1d", force_refresh=force_refresh)
        agg = aggregate_bars(base_bars, 3)
        if agg:
            merged = merge_and_save_bars(src, sym, interval, agg)
            _mark_meta(src, sym, interval, "deep_agg_v1")
            return merged
    elif src != "binance" and iv_low in ("4h", "8h"):
        base_bars = get_cached_bars(asset, interval="1h", force_refresh=force_refresh)
        agg = aggregate_bars(base_bars, 4 if iv_low == "4h" else 8)
        if agg:
            merged = merge_and_save_bars(src, sym, interval, agg)
            _mark_meta(src, sym, interval, "deep_agg_v1")
            return merged
    elif src != "binance" and iv_low == "3d":
        base_bars = get_cached_bars(asset, interval="1d", force_refresh=force_refresh)
        agg = aggregate_bars(base_bars, 3)
        if agg:
            merged = merge_and_save_bars(src, sym, interval, agg)
            _mark_meta(src, sym, interval, "deep_agg_v1")
            return merged

    old_bars = load_archive_bars(src, sym, interval)
    needs_upgrade = _needs_deep_upgrade(src, sym, interval, old_bars, meta)

    if not force_refresh and not needs_upgrade and len(old_bars) >= 30 and cache_path.exists():
        try:
            if (time.time() - cache_path.stat().st_mtime) < ARCHIVE_TTL_SEC:
                return old_bars
        except Exception:
            pass

    # Frisch abrufen und inkrementell ins Archiv mergen (alte TV-MCP-Daten bleiben erhalten!)
    new_bars: List[Dict[str, Any]] = []
    if src == "binance":
        target = BINANCE_TARGETS.get(interval, BINANCE_TARGETS.get(iv_low, 4000))
        # Falls nur neuer Kopf nachgeladen werden muss (schon >= target Bars vorhanden), bei ältestem neuem Bar stoppen
        stop_ts = old_bars[-1]["t"] - 86400 if (old_bars and not needs_upgrade and len(old_bars) >= target) else None
        new_bars = fetch_binance_history(sym, interval=iv_low, target_bars=target, stop_before_ts=stop_ts)
        tag = "deep_binance_v1"
    else:
        range_s = "60d" if iv_low in ("15m", "30m") else ("730d" if iv_low == "1h" else "20y")
        new_bars = fetch_yahoo_history(sym, interval=interval, range_str=range_s)
        tag = "deep_yahoo_20y" if iv_low in ("1d", "1w") else "deep_yahoo_v1"

    merged = merge_and_save_bars(src, sym, interval, new_bars)
    if merged and len(merged) >= 30:
        _mark_meta(src, sym, interval, tag)
    elif src == "binance" and not new_bars and old_bars:
        _mark_meta(src, sym, interval, tag)

    return merged
