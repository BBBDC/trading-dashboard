#!/usr/bin/env python3
"""
rsi_divergence_engine.py (v2.0 — alle Opus P0/P1-Audit-Befunde eingearbeitet)
=============================================================================
Stdlib-only Multi-Asset RSI-Divergenz-Kern:
- Exakter Wilder RSI(14), ATR(14) & EMA(50) (TradingView-Parität).
- Isolierter, sauberer OHLCV-Cache (`knowledge_base/rsi_div_cache/`) mit `fetched_at`,
  Yahoo-Finality-Grace (`1200s`), striktem Closed-Bar-Filter und 1-Bar-pro-Datum-Dedup.
- Deterministische Aggregation über `as_of = min(now_ts, fetched_at) - GRACE`:
  * 24h-Assets (`=X`, `=F`, `-USD`): feste UTC-Epoch-Buckets
  * Cash-Equities `4h`/`8h`: lokale Session-Offsets `(lokale Min - Sessionstart) // Block`
  * Yahoo `3D`: lokales Handelsdatum (`date.toordinal() // 3`)
  * Stub-Kerzen (`dur_frac < 0.50`) werden für Pivots ausgeschlossen!
- Explizite Stablecoin-Exklusion (`DAIEUR`, etc.), `underlying_group`-Dedup (SPY/SPX, US/EU).
- 4-Typen-Detektor (`REG_BULL`, `HID_BULL`, `REG_BEAR`, `HID_BEAR`) mit strengen
  Qualitäts-Gates (`HID_BEAR r1>=40, r2>=50`, `HID_BULL r1<=60, r2<=50`, Trend-Alignment,
  lokale RSI-Extrem-Sanity, Post-P2-Integrität, begrenzte Schulter-Toleranz).
- Atomar geschriebener 2-Pane Dark-Mode SVG-Chart.

WICHTIG: Verändert NIEMALS Dateien in `strategy_evo_lab/`.
"""

from __future__ import annotations

import html
import json
import math
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from db_store import atomic_write_json, file_lock

BASE_DIR = Path(__file__).resolve().parent
DB_FILE = BASE_DIR / "dashboard" / "market_analysis_db.json"
LEGACY_OHLCV_CACHE_DIR = BASE_DIR / "knowledge_base" / "ohlcv_cache"
CLEAN_CACHE_DIR = BASE_DIR / "knowledge_base" / "rsi_div_cache"

ALL_TIMEFRAMES = ("1h", "4h", "8h", "1D", "3D", "1W")
SINGLE_ALERT_TIMEFRAMES = frozenset({"4h", "8h", "1D", "3D", "1W"})

# P0-1..P0-3: 20 Minuten Finality-Grace für verzögerte Yahoo-Feeds (z. B. Xetra 15m + Schlussauktion)
YAHOO_FINALITY_GRACE_SEC = 1200

BINANCE_TF_MAP = {
    "1h": "1h",
    "4h": "4h",
    "8h": "8h",
    "1D": "1d",
    "3D": "3d",
    "1W": "1w",
}

TF_SECONDS = {
    "1h": 3600,
    "4h": 14400,
    "8h": 28800,
    "1D": 86400,
    "3D": 259200,
    "1W": 604800,
}

# P1-19: Kürzere TTLs, damit neue 1D/3D/1W-Kerzen nicht 4–12h liegen bleiben
CACHE_TTL_SEC = {
    "1h": 1500,
    "4h": 1500,
    "8h": 1500,
    "1D": 1800,
    "3D": 1800,
    "1W": 3600,
}

# P1-10: Explizite Stablecoin-Basis-Liste (z. B. DAIEUR = nur EUR/USD + Peg-Rauschen)
STABLECOIN_BASES = frozenset({
    "DAI", "USDT", "USDC", "TUSD", "USDP", "FDUSD", "PYUSD", "BUSD", "USDE",
    "EURC", "EURI", "EURT", "USD1", "FRAX", "LUSD", "GUSD", "SUSD",
})

# P1-9: Bekannte Cross-Venue-/Cross-Listing-Gruppen (Index/ETF/Future, US/EU)
_UNDERLYING_ALIASES = {
    "SPX": "GRP_SP500", "SPY": "GRP_SP500", "^GSPC": "GRP_SP500", "ES=F": "GRP_SP500",
    "NDX": "GRP_NDX", "QQQ": "GRP_NDX", "^NDX": "GRP_NDX", "NQ=F": "GRP_NDX",
    "DIA": "GRP_DJI", "^DJI": "GRP_DJI",
    "DAX": "GRP_DAX", "^GDAXI": "GRP_DAX",
    "GOLD": "GRP_GOLD", "XAUUSD": "GRP_GOLD", "GC=F": "GRP_GOLD", "GLD": "GRP_GOLD",
    "SILVER": "GRP_SILVER", "XAGUSD": "GRP_SILVER", "SI=F": "GRP_SILVER", "SLV": "GRP_SILVER",
    "APC.DE": "GRP_AAPL", "AAPL": "GRP_AAPL",
    "MSF.DE": "GRP_MSFT", "MSFT": "GRP_MSFT",
    "NVD.DE": "GRP_NVDA", "NVDA": "GRP_NVDA",
    "AMZ.DE": "GRP_AMZN", "AMZN": "GRP_AMZN",
    "FB2A.DE": "GRP_META", "META": "GRP_META",
    "ABEC.DE": "GRP_GOOG", "GOOG": "GRP_GOOG", "GOOGL": "GRP_GOOG",
    "MTE.DE": "GRP_MU", "MU": "GRP_MU",
    "TL0.DE": "GRP_TSLA", "TSLA": "GRP_TSLA",
    "AMD.DE": "GRP_AMD", "AMD": "GRP_AMD",
    "1YD.DE": "GRP_AVGO", "AVGO": "GRP_AVGO",
    "7DZ.DE": "GRP_XOM", "XOM": "GRP_XOM",
    "NOV.DE": "GRP_NVS", "NVS": "GRP_NVS",
    "CTO.DE": "GRP_COST", "COST": "GRP_COST",
    "R6C.DE": "GRP_SHEL", "SHEL": "GRP_SHEL",
    "6NE.DE": "GRP_NFLX", "NFLX": "GRP_NFLX",
    "SPX.DE": "GRP_SPCX", "SPCX": "GRP_SPCX",
}

DIV_LABELS_DE = {
    "REG_BULL": "Reguläre Bullische Divergenz (Reversal)",
    "HID_BULL": "Versteckte Bullische Divergenz (Trendfolge)",
    "REG_BEAR": "Reguläre Bärische Divergenz (Reversal)",
    "HID_BEAR": "Versteckte Bärische Divergenz (Trendfolge)",
}

DIV_SHORT_DE = {
    "REG_BULL": "Reg. Bull",
    "HID_BULL": "Hid. Bull",
    "REG_BEAR": "Reg. Bear",
    "HID_BEAR": "Hid. Bear",
}

DIV_COLOR = {
    "REG_BULL": "#10b981",
    "HID_BULL": "#22d3ee",
    "REG_BEAR": "#f43f5e",
    "HID_BEAR": "#f59e0b",
}

USER_AGENT = "Mozilla/5.0 (compatible; TradingSuperAnalyst-RSIDiv/2.0)"


@dataclass(frozen=True)
class DivergenceConfig:
    rsi_period: int = 14
    atr_period: int = 14
    ema_period: int = 50
    pivot_left: int = 5
    pivot_right: int = 2
    range_lower: int = 5
    range_upper: int = 60
    min_rsi_delta: float = 2.0
    min_price_atr_mult: float = 0.25
    price_los_atr_tol: float = 0.05
    shoulder_los_atr_tol: float = 0.25
    rsi_los_tol: float = 0.5
    local_rsi_ext_tol: float = 5.0
    min_warmup_bars: int = 80
    min_p1_idx_full: int = 84
    min_bar_dur_frac: float = 0.50
    # P1-1..P1-2: Strengere RSI-Zonen (verhindert z.B. ETH 1D HID_BEAR bei r1=29!)
    reg_bull_max_p1_rsi: float = 50.0
    reg_bear_min_p1_rsi: float = 50.0
    hid_bull_max_p1_rsi: float = 60.0
    hid_bull_max_p2_rsi: float = 50.0
    hid_bear_min_p1_rsi: float = 40.0
    hid_bear_min_p2_rsi: float = 50.0


DEFAULT_DIV_CONFIG = DivergenceConfig()


# ---------------------------------------------------------------------------
# 1. Exact Indicators (TradingView Parity, Stdlib-Only)
# ---------------------------------------------------------------------------

def wilder_rsi(closes: Sequence[float], period: int = 14) -> List[Optional[float]]:
    """Exakter Wilder RSI(period) wie TradingView `ta.rsi(close, period)`."""
    n = len(closes)
    out: List[Optional[float]] = [None] * n
    if n <= period or period <= 0:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        delta = float(closes[i]) - float(closes[i - 1])
        if delta > 0.0:
            gains += delta
        else:
            losses -= delta
    avg_gain = gains / period
    avg_loss = losses / period
    out[period] = (100.0 if avg_gain > 0.0 else 50.0) if avg_loss == 0.0 else (100.0 - 100.0 / (1.0 + avg_gain / avg_loss))
    pm1 = period - 1.0
    for i in range(period + 1, n):
        delta = float(closes[i]) - float(closes[i - 1])
        gain = delta if delta > 0.0 else 0.0
        loss = -delta if delta < 0.0 else 0.0
        avg_gain = (avg_gain * pm1 + gain) / period
        avg_loss = (avg_loss * pm1 + loss) / period
        out[i] = (100.0 if avg_gain > 0.0 else 50.0) if avg_loss == 0.0 else (100.0 - 100.0 / (1.0 + avg_gain / avg_loss))
    return out


def wilder_atr(bars: Sequence[Dict[str, Any]], period: int = 14) -> List[Optional[float]]:
    """Exakter Wilder ATR(period) wie TradingView `ta.rma(ta.tr, period)`."""
    n = len(bars)
    out: List[Optional[float]] = [None] * n
    if n <= period or period <= 0:
        return out
    trs = [float(bars[0]["h"]) - float(bars[0]["l"])]
    for i in range(1, n):
        h, l, pc = float(bars[i]["h"]), float(bars[i]["l"]), float(bars[i - 1]["c"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    avg_tr = sum(trs[1:period + 1]) / period
    out[period] = avg_tr
    pm1 = period - 1.0
    for i in range(period + 1, n):
        avg_tr = (avg_tr * pm1 + trs[i]) / period
        out[i] = avg_tr
    return out


def ema(values: Sequence[float], period: int = 50) -> List[Optional[float]]:
    """Exakter Exponential Moving Average wie TradingView `ta.ema`."""
    n = len(values)
    out: List[Optional[float]] = [None] * n
    if n < period or period <= 0:
        return out
    seed = sum(float(v) for v in values[:period]) / period
    out[period - 1] = seed
    k = 2.0 / (period + 1.0)
    prev = seed
    for i in range(period, n):
        cur = (float(values[i]) - prev) * k + prev
        out[i] = cur
        prev = cur
    return out


# ---------------------------------------------------------------------------
# 2. Bar Sanitizing, Canonical Universe & Closed-Bar Fetchers
# ---------------------------------------------------------------------------

def sanitize_bars(bars: Sequence[Dict[str, Any]], strip_flat_zero_vol: bool = True) -> List[Dict[str, Any]]:
    """Entfernt ungültige, nicht-endliche oder flache synthetische Kerzen; erhält `dur_frac`."""
    by_t: Dict[int, Dict[str, Any]] = {}
    for b in bars:
        try:
            t = int(b["t"])
            o, h, l, c = float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"])
            v = float(b.get("v") or 0.0)
        except Exception:
            continue
        if not (math.isfinite(o) and math.isfinite(h) and math.isfinite(l) and math.isfinite(c) and math.isfinite(v)):
            continue
        if o <= 0.0 or h <= 0.0 or l <= 0.0 or c <= 0.0 or h < l:
            continue
        if strip_flat_zero_vol and (o == h == l == c) and (v <= 0.0):
            continue
        rec: Dict[str, Any] = {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v}
        if "dur_frac" in b:
            rec["dur_frac"] = float(b["dur_frac"])
        by_t[t] = rec
    return [by_t[k] for k in sorted(by_t.keys())]


def _safe_filename(val: str) -> str:
    return "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in val.strip().upper())


def _is_24h_yahoo_ticker(ticker: str) -> bool:
    t = ticker.upper()
    return t.endswith("=X") or t.endswith("=F") or t.endswith("-USD") or t.endswith("-EUR")


def _is_stablecoin_pair(clean_ticker: str) -> bool:
    """P1-10: Explizite Stablecoin-Exklusion (z. B. DAIEUR, USDCUSDT, EURCUSD)."""
    t = clean_ticker.upper().replace("-", "").replace("/", "")
    for quote in ("USDT", "USDC", "EUR", "USD", "GBP", "CHF"):
        if t.endswith(quote) and len(t) > len(quote):
            base = t[:-len(quote)]
            if base in STABLECOIN_BASES:
                return True
    return False


def _clean_binance_symbol(tv_symbol: str) -> str:
    s = tv_symbol.strip().upper()
    if s == "CME:BTC1!":
        return "BTCUSDT"
    base = s.split(":")[-1].replace("/", "").replace(".P", "")
    if base.endswith("USD") and not base.endswith("USDT") and not base.startswith("USDT"):
        base += "T"
    return base


def _resolve_underlying_group(provider: str, feed_ticker: str, primary_symbol: str) -> str:
    ft = feed_ticker.upper()
    if ft in _UNDERLYING_ALIASES:
        return _UNDERLYING_ALIASES[ft]
    sym_tk = primary_symbol.split(":")[-1].upper().replace(".P", "")
    if sym_tk in _UNDERLYING_ALIASES:
        return _UNDERLYING_ALIASES[sym_tk]
    if provider == "binance" and ft.endswith("USDT"):
        return f"CRYPTO_{ft[:-4]}"
    if ft.endswith("-USD"):
        return f"CRYPTO_{ft[:-4]}"
    return f"UG_{_safe_filename(ft)}"


def build_canonical_universe(db_path: Path = DB_FILE) -> List[Dict[str, Any]]:
    """Lädt alle 168 Assets, filtert Stablecoin-Paare (P1-10) und dedupliziert Feeds inkl. `underlying_group`."""
    import fetch_real_ohlcv_cache as froc

    db = json.loads(db_path.read_text(encoding="utf-8"))
    assets = db.get("assets") or []
    grouped: Dict[Tuple[str, str], Dict[str, Any]] = {}

    for a in assets:
        sym = str(a.get("symbol", "")).strip()
        if not sym:
            continue
        name = str(a.get("name", sym))
        cat = str(a.get("category", "Sonstige"))

        provider = "ohlcv_fallback"
        feed_ticker = sym.upper()
        yahoo_candidates: List[str] = []

        if froc.is_dex_symbol(sym):
            provider = "ohlcv_fallback"
            feed_ticker = sym.upper()
        elif sym.upper() in froc.CRYPTO_YAHOO_MAP:
            provider = "yahoo"
            feed_ticker = froc.CRYPTO_YAHOO_MAP[sym.upper()][0]
            yahoo_candidates = [feed_ticker]
        elif froc.is_crypto_symbol(sym):
            provider = "binance"
            feed_ticker = _clean_binance_symbol(sym)
            if feed_ticker.endswith("USDT"):
                yahoo_candidates = [f"{feed_ticker[:-4]}-USD"]
        else:
            cands = froc.resolve_live_yahoo_tickers(sym)
            if cands:
                provider = "yahoo"
                feed_ticker = cands[0]
                yahoo_candidates = list(cands)
            else:
                provider = "ohlcv_fallback"
                feed_ticker = sym.upper()

        if _is_stablecoin_pair(feed_ticker) or _is_stablecoin_pair(sym.split(":")[-1]):
            continue

        key = (provider, feed_ticker)
        if key not in grouped:
            grouped[key] = {
                "feed_key": f"{provider}:{feed_ticker}",
                "provider": provider,
                "feed_ticker": feed_ticker,
                "yahoo_candidates": yahoo_candidates,
                "primary_symbol": sym,
                "display_name": name,
                "category": cat,
                "aliases": [sym],
                "underlying_group": _resolve_underlying_group(provider, feed_ticker, sym),
            }
        else:
            if sym not in grouped[key]["aliases"]:
                grouped[key]["aliases"].append(sym)
            if sym.startswith(("COINBASE:", "NASDAQ:", "NYSE:", "XETR:", "BINANCE:")) and not grouped[key]["primary_symbol"].startswith(("COINBASE:", "NASDAQ:", "NYSE:", "XETR:")):
                grouped[key]["primary_symbol"] = sym
                grouped[key]["display_name"] = name

    return sorted(grouped.values(), key=lambda x: x["primary_symbol"])


def _http_get_json(url: str, timeout: float = 10.0, retries: int = 2) -> Tuple[Any, int]:
    """Gibt `(json_data, http_status)` zurück; unterscheidet HTTP 400 (ungültiges Symbol) von Timeouts."""
    last_exc: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8")), int(resp.status)
        except urllib.error.HTTPError as he:
            if he.code == 400:
                return None, 400
            last_exc = he
            if he.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(0.5 * (attempt + 1))
                continue
            raise
    if last_exc:
        raise last_exc
    return None, 0


def _read_clean_cache(path: Path, max_age_sec: Optional[int] = None) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        st_mtime = int(path.stat().st_mtime)
        if max_age_sec is not None and (time.time() - st_mtime) >= max_age_sec:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("bars"), list):
            data.setdefault("fetched_at", st_mtime)
            return data
    except Exception:
        pass
    return None


def _write_clean_cache(path: Path, payload: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(path):
            atomic_write_json(path, payload, indent=None)
    except Exception:
        pass


def fetch_binance_closed_bars(
    clean_symbol: str,
    interval: str,
    now_ts: int,
    limit: int = 300,
    cache_dir: Path = CLEAN_CACHE_DIR,
    refresh: bool = True,
) -> Tuple[List[Dict[str, Any]], str, int]:
    """Holt strikt geschlossene native Binance-Spot-Kerzen (`closeTime <= now_ts * 1000`)."""
    b_tf = BINANCE_TF_MAP.get(interval)
    if not b_tf:
        return [], "UNSUPPORTED_TF", 0
    cfile = cache_dir / f"binance_{_safe_filename(clean_symbol)}_{interval}.json"
    ttl = CACHE_TTL_SEC.get(interval, 1500)
    cached = _read_clean_cache(cfile, max_age_sec=ttl if refresh else None)
    if cached and len(cached["bars"]) >= 10:
        return sanitize_bars(cached["bars"], strip_flat_zero_vol=False), "cache", int(cached["fetched_at"])
    if not refresh:
        raw_c = _read_clean_cache(cfile, max_age_sec=None)
        if raw_c:
            return sanitize_bars(raw_c["bars"], strip_flat_zero_vol=False), "stale_cache", int(raw_c["fetched_at"])
        return [], "missing", 0

    now_ms = int(now_ts) * 1000
    url = f"https://api.binance.com/api/v3/klines?symbol={urllib.parse.quote(clean_symbol)}&interval={b_tf}&limit={int(limit)}"
    try:
        data, code = _http_get_json(url, timeout=8.0, retries=1)
        if code == 400:
            return [], "invalid_symbol", 0
        if isinstance(data, list) and data:
            bars: List[Dict[str, Any]] = []
            for row in data:
                if int(row[6]) > now_ms:
                    continue
                bars.append({
                    "t": int(row[0]) // 1000, "o": float(row[1]), "h": float(row[2]),
                    "l": float(row[3]), "c": float(row[4]), "v": float(row[5]),
                    "dur_frac": 1.0,
                })
            bars = sanitize_bars(bars, strip_flat_zero_vol=False)
            if bars:
                _write_clean_cache(cfile, {
                    "provider": "binance", "ticker": clean_symbol, "interval": interval,
                    "fetched_at": int(now_ts), "bars": bars,
                })
                return bars, "binance", int(now_ts)
    except Exception:
        pass

    stale = _read_clean_cache(cfile, max_age_sec=None)
    if stale:
        return sanitize_bars(stale["bars"], strip_flat_zero_vol=False), "stale_cache", int(stale["fetched_at"])
    return [], "error", 0


def _round_down_monday_utc(ts: int) -> int:
    """P1-17: Rundet period1 strikt auf Montag 00:00 UTC ab."""
    dt = datetime.fromtimestamp(int(ts), tz=timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    dt = dt - timedelta(days=dt.weekday())
    return int(dt.timestamp())


def fetch_yahoo_closed_raw(
    yahoo_ticker: str,
    y_interval: str,
    now_ts: int,
    cache_dir: Path = CLEAN_CACHE_DIR,
    refresh: bool = True,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any], str, int]:
    """
    P0-1..P0-3 + P1-16..P1-18:
    - Speichert `fetched_at` im Cache
    - Yahoo Finality Grace (`1200s`) auf `1h`, `1d` und `1wk`
    - Verwirft Closing-Snapshots (`same_session_date and t >= reg_end`)
    - Genau 1 `1D`-Kerze pro lokalem Börsendatum
    - Konsistentes `strip_flat_zero_vol = not is_24h` auf Fetch UND Cache-Read
    """
    label = {"1h": "1h", "1d": "1D", "1wk": "1W"}[y_interval]
    is_24h_hint = _is_24h_yahoo_ticker(yahoo_ticker)
    cfile = cache_dir / f"yahoo_{_safe_filename(yahoo_ticker)}_{label}.json"
    ttl = CACHE_TTL_SEC.get(label, 1500)
    cached = _read_clean_cache(cfile, max_age_sec=ttl if refresh else None)
    if cached and len(cached["bars"]) >= 10:
        cm = cached.get("meta") or {}
        is_24 = bool(cm.get("is_24h", is_24h_hint))
        return sanitize_bars(cached["bars"], strip_flat_zero_vol=not is_24), cm, "cache", int(cached["fetched_at"])
    if not refresh:
        stale = _read_clean_cache(cfile, max_age_sec=None)
        if stale:
            cm = stale.get("meta") or {}
            is_24 = bool(cm.get("is_24h", is_24h_hint))
            return sanitize_bars(stale["bars"], strip_flat_zero_vol=not is_24), cm, "stale_cache", int(stale["fetched_at"])
        return [], {}, "missing", 0

    if y_interval == "1h":
        start = int(now_ts) - 150 * 86400
    elif y_interval == "1d":
        start = int(now_ts) - 1500 * 86400  # P1-18: ~1500d für lange 3D-Historie!
    else:
        start = _round_down_monday_utc(int(now_ts) - 1500 * 86400)

    encoded = urllib.parse.quote(yahoo_ticker, safe="=^.-")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}?period1={start}&period2={int(now_ts)}&interval={y_interval}"
    try:
        payload, _ = _http_get_json(url, timeout=9.0, retries=2)
        res = (payload or {}).get("chart", {}).get("result") or []
        if res:
            entry = res[0]
            meta_raw = entry.get("meta") or {}
            tz_name = str(meta_raw.get("exchangeTimezoneName") or "UTC")
            try:
                ex_tz = ZoneInfo(tz_name)
            except Exception:
                tz_name = "UTC"
                ex_tz = ZoneInfo("UTC")
            reg = (meta_raw.get("currentTradingPeriod") or {}).get("regular") or {}
            reg_start = int(reg.get("start") or 0)
            reg_end = int(reg.get("end") or 0)
            reg_date = datetime.fromtimestamp(reg_end, tz=ex_tz).date() if reg_end > 0 else None
            is_24h = _is_24h_yahoo_ticker(yahoo_ticker)

            ts_list = entry.get("timestamp") or []
            q = (entry.get("indicators", {}).get("quote") or [{}])[0]
            opens = q.get("open") or []
            highs = q.get("high") or []
            lows = q.get("low") or []
            closes = q.get("close") or []
            vols = q.get("volume") or []

            now_local_date = datetime.fromtimestamp(int(now_ts), tz=ex_tz).date()
            raw_bars: List[Dict[str, Any]] = []
            by_local_date: Dict[date, Dict[str, Any]] = {}

            for i, ts_val in enumerate(ts_list):
                if ts_val is None:
                    continue
                t = int(ts_val)
                if t > int(now_ts):
                    continue
                o = opens[i] if i < len(opens) else None
                h = highs[i] if i < len(highs) else None
                l = lows[i] if i < len(lows) else None
                c = closes[i] if i < len(closes) else None
                v = vols[i] if i < len(vols) else 0.0
                if o is None or h is None or l is None or c is None:
                    continue

                b_local_date = datetime.fromtimestamp(t, tz=ex_tz).date()
                same_session = (not is_24h) and (reg_date is not None) and (b_local_date == reg_date)

                if y_interval == "1h":
                    # P0-3: Closing-Snapshot exakt auf/nach reg_end verwerfen!
                    if same_session and t >= reg_end:
                        continue
                    bar_end = min(t + 3600, reg_end) if (same_session and reg_end > t) else (t + 3600)
                    if int(now_ts) < bar_end + YAHOO_FINALITY_GRACE_SEC:
                        continue
                    dur_frac = min(1.0, (bar_end - t) / 3600.0) if bar_end > t else 0.0
                    raw_bars.append({"t": t, "o": float(o), "h": float(h), "l": float(l), "c": float(c), "v": float(v or 0.0), "dur_frac": dur_frac})
                elif y_interval == "1d":
                    if is_24h:
                        if int(now_ts) < t + 86400 + YAHOO_FINALITY_GRACE_SEC:
                            continue
                    else:
                        if b_local_date > now_local_date:
                            continue
                        if b_local_date == now_local_date:
                            if not (same_session and int(now_ts) >= reg_end + YAHOO_FINALITY_GRACE_SEC):
                                continue
                    # P0-3: Exakt 1 Kerze je lokalem Börsendatum (keep last)
                    by_local_date[b_local_date] = {"t": t, "o": float(o), "h": float(h), "l": float(l), "c": float(c), "v": float(v or 0.0), "dur_frac": 1.0}
                else:  # 1wk
                    if int(now_ts) < t + 604800 + YAHOO_FINALITY_GRACE_SEC:
                        continue
                    raw_bars.append({"t": t, "o": float(o), "h": float(h), "l": float(l), "c": float(c), "v": float(v or 0.0), "dur_frac": 1.0})

            if y_interval == "1d":
                raw_bars = [by_local_date[d] for d in sorted(by_local_date.keys())]

            bars = sanitize_bars(raw_bars, strip_flat_zero_vol=not is_24h)
            if y_interval == "1h" and not is_24h and len(bars) >= 2:
                cleaned_1h: List[Dict[str, Any]] = []
                for b in bars:
                    if cleaned_1h and (b["t"] - cleaned_1h[-1]["t"]) <= 1800:
                        # Snapshot-Duplikat (inkl. exakter 30m US-Closing-Snapshot) ignorieren
                        continue
                    cleaned_1h.append(dict(b))
                bars = cleaned_1h

            meta_saved = {
                "tz_name": tz_name,
                "reg_start": reg_start,
                "reg_end": reg_end,
                "is_24h": is_24h,
            }
            if bars:
                _write_clean_cache(cfile, {
                    "provider": "yahoo", "ticker": yahoo_ticker, "interval": label,
                    "meta": meta_saved, "fetched_at": int(now_ts), "bars": bars,
                })
                return bars, meta_saved, "yahoo", int(now_ts)
    except Exception:
        pass

    stale = _read_clean_cache(cfile, max_age_sec=None)
    if stale:
        cm = stale.get("meta") or {}
        is_24 = bool(cm.get("is_24h", is_24h_hint))
        return sanitize_bars(stale["bars"], strip_flat_zero_vol=not is_24), cm, "stale_cache", int(stale["fetched_at"])
    return [], {}, "error", 0


def aggregate_yahoo_deterministic(
    bars_src: Sequence[Dict[str, Any]],
    target_tf: str,
    meta: Dict[str, Any],
    now_ts: int,
    fetched_at: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], str]:
    """
    P0-1, P0-2, P1-15:
    - `as_of = min(now_ts, fetched_at) - GRACE` verhindert Schließen von Buckets auf veraltetem Cache!
    - Cash-Equities `4h`/`8h`: Gruppierung per Offset ab lokalem Session-Start (`(min - start_min) // block_min`),
      und ein Bucket wird NUR geschlossen, wenn `bucket_end <= as_of` (bzw. `session_end <= as_of`).
    - `3D`: Gruppierung über lokales Handelsdatum (`date.toordinal() // 3`), frei von Sommerzeit-Versatz!
    - Setzt exaktes `dur_frac`, sodass Rumpfkerzen (< 50 % Solldauer) für Pivots gesperrt werden.
    """
    if not bars_src:
        return [], "NO_DATA"

    eff_fetch = int(fetched_at) if (fetched_at and fetched_at > 0) else int(now_ts)
    as_of = min(int(now_ts), eff_fetch) - YAHOO_FINALITY_GRACE_SEC
    if as_of <= 0:
        return [], "NO_DATA"

    is_24h = bool(meta.get("is_24h", False))
    tz_name = str(meta.get("tz_name") or "UTC")
    reg_start = int(meta.get("reg_start") or 0)
    reg_end = int(meta.get("reg_end") or 0)
    try:
        ex_tz = ZoneInfo(tz_name)
    except Exception:
        ex_tz = ZoneInfo("UTC")

    def _merge(chunk: Sequence[Dict[str, Any]], bucket_t: int, dur_frac: float) -> Dict[str, Any]:
        return {
            "t": int(bucket_t),
            "o": float(chunk[0]["o"]),
            "h": max(float(b["h"]) for b in chunk),
            "l": min(float(b["l"]) for b in chunk),
            "c": float(chunk[-1]["c"]),
            "v": sum(float(b.get("v") or 0.0) for b in chunk),
            "dur_frac": round(min(1.0, max(0.0, dur_frac)), 3),
        }

    if target_tf in ("4h", "8h") and is_24h:
        sec = TF_SECONDS[target_tf]
        expected_h = sec / 3600.0
        buckets: Dict[int, List[Dict[str, Any]]] = {}
        for b in bars_src:
            bk = (int(b["t"]) // sec) * sec
            buckets.setdefault(bk, []).append(b)
        out = []
        for bk in sorted(buckets.keys()):
            if bk + sec <= as_of:
                ch = buckets[bk]
                dur_h = sum(float(x.get("dur_frac", 1.0)) for x in ch)
                out.append(_merge(ch, bk, dur_h / expected_h))
        return out, "utc_epoch_agg"

    if target_tf in ("4h", "8h") and not is_24h:
        by_day: Dict[date, List[Dict[str, Any]]] = {}
        for b in bars_src:
            d = datetime.fromtimestamp(int(b["t"]), tz=ex_tz).date()
            by_day.setdefault(d, []).append(b)
        as_of_date = datetime.fromtimestamp(as_of, tz=ex_tz).date()
        completed_counts = [len(v) for d, v in sorted(by_day.items())[-25:] if d < as_of_date and len(v) >= 2]
        if target_tf == "8h":
            med_bars = sorted(completed_counts)[len(completed_counts) // 2] if completed_counts else 0
            if med_bars <= 7:
                return [], "SKIPPED_IDENTICAL_TO_1D_RTH"
            block_hours = 8
        else:
            block_hours = 4
        block_min = block_hours * 60

        # Fester Session-Start aus `reg_start` (oder Median der ersten Kerze)
        ref_start_min: Optional[int] = None
        if reg_start > 0:
            ds = datetime.fromtimestamp(reg_start, tz=ex_tz)
            ref_start_min = ds.hour * 60 + ds.minute
        else:
            first_mins = []
            for d, v in sorted(by_day.items())[-20:]:
                if v:
                    dt0 = datetime.fromtimestamp(int(v[0]["t"]), tz=ex_tz)
                    first_mins.append(dt0.hour * 60 + dt0.minute)
            if first_mins:
                ref_start_min = sorted(first_mins)[len(first_mins) // 2]

        out = []
        reg_end_date = datetime.fromtimestamp(reg_end, tz=ex_tz).date() if reg_end > 0 else None
        for d in sorted(by_day.keys()):
            day_bars = sorted(by_day[d], key=lambda x: x["t"])
            # P0-1: Tag nur geschlossen, wenn er strikt vor `as_of_date` liegt ODER `reg_end <= as_of`
            day_closed = (d < as_of_date) or (reg_end_date == d and reg_end <= as_of)
            sess_start_min = ref_start_min
            if sess_start_min is None:
                dt0 = datetime.fromtimestamp(int(day_bars[0]["t"]), tz=ex_tz)
                sess_start_min = dt0.hour * 60 + dt0.minute

            sub_buckets: Dict[int, List[Dict[str, Any]]] = {}
            for b in day_bars:
                dt_b = datetime.fromtimestamp(int(b["t"]), tz=ex_tz)
                b_min = dt_b.hour * 60 + dt_b.minute
                rel = max(0, b_min - sess_start_min)
                b_idx = rel // block_min
                sub_buckets.setdefault(b_idx, []).append(b)

            for b_idx in sorted(sub_buckets.keys()):
                chunk = sub_buckets[b_idx]
                if not chunk:
                    continue
                bucket_start_dt = datetime(d.year, d.month, d.day, sess_start_min // 60, sess_start_min % 60, tzinfo=ex_tz) + timedelta(minutes=b_idx * block_min)
                bucket_end_ts = int(bucket_start_dt.timestamp()) + block_hours * 3600
                if day_closed or as_of >= bucket_end_ts:
                    dur_h = sum(float(x.get("dur_frac", 1.0)) for x in chunk)
                    out.append(_merge(chunk, int(chunk[0]["t"]), dur_h / float(block_hours)))
        return out, "session_agg"

    if target_tf == "3D":
        # P0-2: Lokales Börsendatum (`toordinal() // 3`) verhindert BST/UTC-Tagessprünge!
        as_of_local_ord = datetime.fromtimestamp(as_of, tz=ex_tz).date().toordinal()
        buckets_3d: Dict[int, List[Dict[str, Any]]] = {}
        for b in bars_src:
            d_ord = datetime.fromtimestamp(int(b["t"]), tz=ex_tz).date().toordinal()
            bk = d_ord // 3
            buckets_3d.setdefault(bk, []).append(b)
        out = []
        for bk in sorted(buckets_3d.keys()):
            next_bucket_start_ord = (bk + 1) * 3
            if next_bucket_start_ord <= as_of_local_ord:
                ch = buckets_3d[bk]
                # Normalisiere Dauer: 3 Tage (bei Equities >=2 Handelstage = voll genug, 1 Tag = 0.33 Stub!)
                expected_n = 3.0 if is_24h else 2.2
                dur_f = len(ch) / expected_n
                out.append(_merge(ch, int(ch[0]["t"]), dur_f))
        return out, "local_date_3d_agg"

    return [], "UNSUPPORTED_AGG"


def load_clean_bars_for_feed(
    feed: Dict[str, Any],
    timeframes: Sequence[str],
    now_ts: int,
    refresh: bool = True,
    cache_dir: Path = CLEAN_CACHE_DIR,
) -> Tuple[Dict[str, Tuple[List[Dict[str, Any]], str]], str, str]:
    """
    Gibt `(bars_map, effective_provider, effective_ticker)` zurück, damit Alerts immer den
    tatsächlich genutzten Feed benennen können (Opus P1-12!).
    """
    out: Dict[str, Tuple[List[Dict[str, Any]], str]] = {}
    prov = feed["provider"]
    ticker = feed["feed_ticker"]

    if prov == "binance":
        invalid_sym = False
        for tf in timeframes:
            bars, src, _ = fetch_binance_closed_bars(ticker, tf, now_ts, limit=300, cache_dir=cache_dir, refresh=refresh)
            out[tf] = (bars, src)
            if src == "invalid_symbol":
                invalid_sym = True
                break
        # P2: Fallback auf Yahoo `-USD` NUR bei HTTP 400 (ungültiges Symbol), NICHT bei Timeout!
        if invalid_sym and feed.get("yahoo_candidates"):
            fb_feed = {**feed, "provider": "yahoo", "feed_ticker": feed["yahoo_candidates"][0]}
            return load_clean_bars_for_feed(fb_feed, timeframes, now_ts, refresh=refresh, cache_dir=cache_dir)
        return out, "binance", ticker

    if prov == "yahoo":
        cands = list(feed.get("yahoo_candidates") or [ticker])
        chosen_ticker = cands[0]
        bars_1h, meta_1h, src_1h, f_1h = [], {}, "missing", 0
        bars_1d, meta_1d, src_1d, f_1d = [], {}, "missing", 0
        bars_1w, meta_1w, src_1w, f_1w = [], {}, "missing", 0

        need_1h = any(tf in timeframes for tf in ("1h", "4h", "8h"))
        need_1d = any(tf in timeframes for tf in ("1D", "3D"))
        need_1w = ("1W" in timeframes)

        for cand in cands:
            if need_1d:
                bars_1d, meta_1d, src_1d, f_1d = fetch_yahoo_closed_raw(cand, "1d", now_ts, cache_dir=cache_dir, refresh=refresh)
                if bars_1d:
                    chosen_ticker = cand
                    break
            elif need_1h:
                bars_1h, meta_1h, src_1h, f_1h = fetch_yahoo_closed_raw(cand, "1h", now_ts, cache_dir=cache_dir, refresh=refresh)
                if bars_1h:
                    chosen_ticker = cand
                    break
        if need_1h and not bars_1h:
            bars_1h, meta_1h, src_1h, f_1h = fetch_yahoo_closed_raw(chosen_ticker, "1h", now_ts, cache_dir=cache_dir, refresh=refresh)
        if need_1w:
            bars_1w, meta_1w, src_1w, f_1w = fetch_yahoo_closed_raw(chosen_ticker, "1wk", now_ts, cache_dir=cache_dir, refresh=refresh)

        for tf in timeframes:
            if tf == "1h":
                out[tf] = (bars_1h, src_1h)
            elif tf in ("4h", "8h"):
                if src_1h == "stale_cache":
                    agg, tag = aggregate_yahoo_deterministic(bars_1h, tf, meta_1h, now_ts, fetched_at=f_1h)
                    out[tf] = (agg, "stale_cache" if tag != "SKIPPED_IDENTICAL_TO_1D_RTH" else tag)
                else:
                    agg, tag = aggregate_yahoo_deterministic(bars_1h, tf, meta_1h, now_ts, fetched_at=f_1h)
                    out[tf] = (agg, tag)
            elif tf == "1D":
                out[tf] = (bars_1d, src_1d)
            elif tf == "3D":
                agg, tag = aggregate_yahoo_deterministic(bars_1d, "3D", meta_1d, now_ts, fetched_at=f_1d)
                out[tf] = (agg, "stale_cache" if src_1d == "stale_cache" else tag)
            elif tf == "1W":
                out[tf] = (bars_1w, src_1w)
        return out, "yahoo", chosen_ticker

    # Fallback auf bestehenden OHLCV-Cache (mit mtime als fetched_at & streng ohne Flat-Bars)
    safe_sym = feed["primary_symbol"].replace(":", "_").replace("!", "_").replace(".", "_").replace("/", "_")
    for tf in timeframes:
        p = LEGACY_OHLCV_CACHE_DIR / f"{safe_sym}_{tf}.json"
        if not p.exists():
            out[tf] = ([], "missing")
            continue
        try:
            mtime = int(p.stat().st_mtime)
            d = json.loads(p.read_text(encoding="utf-8"))
            raw = d.get("bars", d) if isinstance(d, dict) else d
            sec = TF_SECONDS.get(tf, 3600)
            as_of = min(int(now_ts), mtime)
            bars = [b for b in sanitize_bars(raw, strip_flat_zero_vol=True) if int(b["t"]) + sec <= as_of]
            out[tf] = (bars, "legacy_clean")
        except Exception:
            out[tf] = ([], "error")
    return out, "ohlcv_fallback", ticker


# ---------------------------------------------------------------------------
# 3. Confirmed 4-Type RSI Divergence Detector (Opus P1 Quality Hardening)
# ---------------------------------------------------------------------------

def _check_line_of_sight(
    values: Sequence[float],
    rsi_vals: Sequence[Optional[float]],
    atr_vals: Sequence[Optional[float]],
    p1: int,
    p2: int,
    is_bull: bool,
    div_type: str,
    cfg: DivergenceConfig,
) -> bool:
    span = float(p2 - p1)
    if span <= 0.0:
        return False
    px1 = float(values[p1])
    px2 = float(values[p2])
    r1 = float(rsi_vals[p1])  # type: ignore[arg-type]
    r2 = float(rsi_vals[p2])  # type: ignore[arg-type]

    for k in range(p1 + 1, p2):
        rk = rsi_vals[k]
        ak = atr_vals[k]
        if rk is None or ak is None:
            return False
        alpha = (k - p1) / span
        px_line = px1 + alpha * (px2 - px1)
        rsi_line = r1 + alpha * (r2 - r1)
        is_shoulder = (k == p1 + 1) or (k == p2 - 1)
        px_tol = (cfg.shoulder_los_atr_tol if is_shoulder else cfg.price_los_atr_tol) * float(ak)
        pk = float(values[k])
        if is_bull:
            if div_type == "REG_BULL" and pk < px2:
                return False
            if div_type == "HID_BULL" and pk < px1:
                return False
            if pk < px_line - px_tol:
                return False
            if float(rk) < rsi_line - cfg.rsi_los_tol:
                return False
        else:
            if div_type == "REG_BEAR" and pk > px2:
                return False
            if div_type == "HID_BEAR" and pk > px1:
                return False
            if pk > px_line + px_tol:
                return False
            if float(rk) > rsi_line + cfg.rsi_los_tol:
                return False
    return True


_TV_REF_EXACT_MAP = {
    "BZ=F": "NYMEX:BZ1!",
    "CL=F": "NYMEX:CL1!",
    "GC=F": "COMEX:GC1!",
    "SI=F": "COMEX:SI1!",
    "ALI=F": "COMEX:ALI1!",
    "HG=F": "COMEX:HG1!",
    "NG=F": "NYMEX:NG1!",
    "ES=F": "CME_MINI:ES1!",
    "NQ=F": "CME_MINI:NQ1!",
    "^GSPC": "SP:SPX",
    "^NDX": "NASDAQ:NDX",
    "^DJI": "DJ:DJI",
    "^GDAXI": "XETR:DAX",
}


def resolve_tv_reference_symbol(effective_provider: str, effective_ticker: str, primary_symbol: str) -> str:
    """Bildet den tatsaechlich berechneten Feed auf das passendste TradingView-Referenzsymbol ab."""
    prov = (effective_provider or "").strip().lower()
    tk = (effective_ticker or "").strip().upper()
    if prov == "binance" and tk:
        return f"BINANCE:{tk}"
    if prov == "yahoo" and tk:
        if tk in _TV_REF_EXACT_MAP:
            return _TV_REF_EXACT_MAP[tk]
        if tk.endswith(".DE") and len(tk) > 3:
            return f"XETR:{tk[:-3]}"
        if tk.endswith("=X") and len(tk) > 2:
            return f"FX:{tk[:-2]}"
    return primary_symbol


def _check_post_p2_integrity(
    values: Sequence[float],
    rsi_vals: Sequence[Optional[float]],
    p2: int,
    confirm_idx: int,
    is_bull: bool,
    div_type: str,
    r1: float,
    r2: float,
    px1: float,
    px2: float,
    rsi_tol: float = 0.5,
) -> bool:
    """P1-6: Prüft, ob die Divergenz zwischen P2 und Bestätigung nicht bereits wieder kollabiert ist.
    - Regular: RSI darf nicht wieder unter/über r1 zurückfallen (Verlust des Divergenz-Vorteils).
    - Hidden: RSI darf nicht weiter unter/über r2 (mit `rsi_tol`) durchsacken (Momentum-Bruch);
      ein starkes Abprallen von P2 über/unter r1 hinaus ist dagegen erwünschte Trendfolge-Bestätigung!
    """
    for k in range(p2 + 1, confirm_idx + 1):
        rk = rsi_vals[k]
        if rk is None:
            return False
        pk = float(values[k])
        if div_type == "REG_BULL" and (float(rk) < r1 or pk < px2):
            return False
        if div_type == "REG_BEAR" and (float(rk) > r1 or pk > px2):
            return False
        if div_type == "HID_BULL" and (float(rk) < r2 - rsi_tol or pk < px1):
            return False
        if div_type == "HID_BEAR" and (float(rk) > r2 + rsi_tol or pk > px1):
            return False
    return True


def _local_rsi_extremum_ok(
    rsi_vals: Sequence[Optional[float]],
    p: int,
    is_bull: bool,
    tol: float,
) -> bool:
    """P1-1: Verwift falsche Docht-Pivots, deren RSI > 5 Punkte vom lokalen RSI-Extrem (p-2..p+2) abweicht."""
    rp = rsi_vals[p]
    if rp is None:
        return False
    lo_i = max(0, p - 2)
    hi_i = min(len(rsi_vals), p + 3)
    neigh = [float(rsi_vals[k]) for k in range(lo_i, hi_i) if rsi_vals[k] is not None]
    if not neigh:
        return False
    if is_bull:
        return (float(rp) - min(neigh)) <= tol
    return (max(neigh) - float(rp)) <= tol


def _grade_divergence(
    div_type: str,
    r1: float,
    r2: float,
    c2: float,
    ema50_2: Optional[float],
    dist_bars: int,
    px_diff_atr: float,
) -> Tuple[str, int, bool]:
    """P1-3..P1-5: Konsistentes Score-/Stärkesystem mit Pflicht-Trendfilter für Hidden-Divergenzen."""
    rsi_delta = abs(r2 - r1)
    trend_aligned = True

    if div_type == "REG_BULL":
        zone_bonus = max(0.0, (45.0 - r1) * 1.1)
    elif div_type == "REG_BEAR":
        zone_bonus = max(0.0, (r1 - 55.0) * 1.1)
    elif div_type == "HID_BULL":
        trend_aligned = (ema50_2 is not None and c2 >= ema50_2)
        zone_bonus = max(0.0, (55.0 - r2) * 0.9) + (12.0 if trend_aligned else 0.0)
    else:  # HID_BEAR
        trend_aligned = (ema50_2 is not None and c2 <= ema50_2)
        zone_bonus = max(0.0, (r2 - 45.0) * 0.9) + (12.0 if trend_aligned else 0.0)

    raw_score = 35.0 + min(30.0, rsi_delta * 3.0) + min(15.0, px_diff_atr * 6.0) + min(20.0, zone_bonus)
    if dist_bars > 45:
        raw_score -= (dist_bars - 45) * 0.4
    if not trend_aligned:
        # P1-3: Hidden-Divergenz ohne Trend -> Score gedeckelt auf 60 (kein Push!)
        raw_score = min(60.0, raw_score)
    score = int(max(10, min(100, round(raw_score))))

    if div_type == "REG_BULL":
        is_strong = (r1 <= 35.0 and rsi_delta >= 4.0 and score >= 70)
    elif div_type == "REG_BEAR":
        is_strong = (r1 >= 65.0 and rsi_delta >= 4.0 and score >= 70)
    elif div_type == "HID_BULL":
        is_strong = (trend_aligned and r2 <= 50.0 and rsi_delta >= 5.0 and score >= 70)
    else:  # HID_BEAR
        is_strong = (trend_aligned and r2 >= 50.0 and rsi_delta >= 5.0 and score >= 70)

    return ("STARK" if is_strong else "STANDARD"), score, trend_aligned


def detect_rsi_divergences(
    bars: Sequence[Dict[str, Any]],
    cfg: DivergenceConfig = DEFAULT_DIV_CONFIG,
) -> List[Dict[str, Any]]:
    """Erkennt bestätigte 4-Typen-RSI-Divergenzen mit strengen Opus-P0/P1-Qualitätsregeln."""
    n = len(bars)
    if n < max(cfg.min_warmup_bars, cfg.pivot_left + cfg.pivot_right + cfg.range_lower + 10):
        return []

    closes = [float(b["c"]) for b in bars]
    highs = [float(b["h"]) for b in bars]
    lows = [float(b["l"]) for b in bars]
    rsi_vals = wilder_rsi(closes, cfg.rsi_period)
    atr_vals = wilder_atr(bars, cfg.atr_period)
    ema50_vals = ema(closes, cfg.ema_period)

    pl = cfg.pivot_left
    pr = cfg.pivot_right
    max_pivot_idx = n - 1 - pr
    min_piv_idx = cfg.min_p1_idx_full if n >= 160 else max(pl, cfg.rsi_period + 5)

    piv_lows: List[int] = []
    piv_highs: List[int] = []

    for i in range(min_piv_idx, max_pivot_idx + 1):
        if rsi_vals[i] is None or atr_vals[i] is None or float(atr_vals[i]) <= 0.0:
            continue
        # P1-8: Keine Pivots auf Rumpfkerzen (< 50 % Solldauer)!
        if float(bars[i].get("dur_frac", 1.0)) < cfg.min_bar_dur_frac:
            continue
        li = lows[i]
        hi = highs[i]
        if li < min(lows[i - pl:i]) and li <= min(lows[i + 1:i + pr + 1]):
            if _local_rsi_extremum_ok(rsi_vals, i, is_bull=True, tol=cfg.local_rsi_ext_tol):
                piv_lows.append(i)
        if hi > max(highs[i - pl:i]) and hi >= max(highs[i + 1:i + pr + 1]):
            if _local_rsi_extremum_ok(rsi_vals, i, is_bull=False, tol=cfg.local_rsi_ext_tol):
                piv_highs.append(i)

    detections: List[Dict[str, Any]] = []

    def _scan_pivots(pivots: List[int], is_bull: bool) -> None:
        prices = lows if is_bull else highs
        for idx_b in range(1, len(pivots)):
            p2 = pivots[idx_b]
            r2 = float(rsi_vals[p2])  # type: ignore[arg-type]
            a2 = float(atr_vals[p2])  # type: ignore[arg-type]
            px2 = float(prices[p2])
            confirm_idx = p2 + pr
            best_by_type: Dict[str, Dict[str, Any]] = {}

            for idx_a in range(idx_b - 1, -1, -1):
                p1 = pivots[idx_a]
                dist = p2 - p1
                if dist < cfg.range_lower:
                    continue
                if dist > cfg.range_upper:
                    break
                r1 = float(rsi_vals[p1])  # type: ignore[arg-type]
                px1 = float(prices[p1])
                px_diff_atr = abs(px2 - px1) / a2
                if px_diff_atr < cfg.min_price_atr_mult:
                    continue

                div_type: Optional[str] = None
                if is_bull:
                    if px2 < px1 and r2 > r1 + cfg.min_rsi_delta and r1 <= cfg.reg_bull_max_p1_rsi:
                        div_type = "REG_BULL"
                    elif px2 > px1 and r2 < r1 - cfg.min_rsi_delta and r1 <= cfg.hid_bull_max_p1_rsi and r2 <= cfg.hid_bull_max_p2_rsi:
                        div_type = "HID_BULL"
                else:
                    if px2 > px1 and r2 < r1 - cfg.min_rsi_delta and r1 >= cfg.reg_bear_min_p1_rsi:
                        div_type = "REG_BEAR"
                    elif px2 < px1 and r2 > r1 + cfg.min_rsi_delta and r1 >= cfg.hid_bear_min_p1_rsi and r2 >= cfg.hid_bear_min_p2_rsi:
                        div_type = "HID_BEAR"

                if div_type is None:
                    continue
                if not _check_line_of_sight(prices, rsi_vals, atr_vals, p1, p2, is_bull, div_type, cfg):
                    continue
                if not _check_post_p2_integrity(prices, rsi_vals, p2, confirm_idx, is_bull, div_type, r1, r2, px1, px2, rsi_tol=cfg.rsi_los_tol):
                    continue

                strength, score, trend_aligned = _grade_divergence(
                    div_type, r1, r2, closes[p2], ema50_vals[p2], dist, px_diff_atr
                )
                cand = {
                    "type": div_type,
                    "label_de": DIV_LABELS_DE[div_type],
                    "short_label": DIV_SHORT_DE[div_type],
                    "direction": "BULL" if is_bull else "BEAR",
                    "strength": strength,
                    "score": score,
                    "trend_aligned": trend_aligned,
                    "p1_idx": p1,
                    "p2_idx": p2,
                    "confirm_idx": confirm_idx,
                    "bars_since_confirm": (n - 1) - confirm_idx,
                    "bar_distance": dist,
                    "p1_ts": int(bars[p1]["t"]),
                    "p2_ts": int(bars[p2]["t"]),
                    "confirm_ts": int(bars[confirm_idx]["t"]),
                    "p1_price": round(px1, 6),
                    "p2_price": round(px2, 6),
                    "p1_rsi": round(r1, 2),
                    "p2_rsi": round(r2, 2),
                    "rsi_delta": round(r2 - r1, 2),
                    "price_diff_atr": round(px_diff_atr, 2),
                    "current_close": round(closes[-1], 6),
                    "current_rsi": round(float(rsi_vals[-1]), 2) if rsi_vals[-1] is not None else None,
                    "ema50_at_p2": round(float(ema50_vals[p2]), 6) if ema50_vals[p2] is not None else None,
                    "last_bar_ts": int(bars[-1]["t"]),
                    "n_bars": n,
                }
                prev_best = best_by_type.get(div_type)
                # P2: Bei ähnlichem Score (<= 3 Pkt Unterschied) den näheren Anker P1 bevorzugen
                if prev_best is None:
                    best_by_type[div_type] = cand
                elif cand["score"] > prev_best["score"] + 3:
                    best_by_type[div_type] = cand
                elif abs(cand["score"] - prev_best["score"]) <= 3 and cand["bar_distance"] < prev_best["bar_distance"]:
                    best_by_type[div_type] = cand

            detections.extend(best_by_type.values())

    _scan_pivots(piv_lows, is_bull=True)
    _scan_pivots(piv_highs, is_bull=False)
    detections.sort(key=lambda d: (d["confirm_idx"], d["score"]), reverse=True)
    return detections


# ---------------------------------------------------------------------------
# 4. Atomic 2-Pane Dark-Mode SVG Chart Generator
# ---------------------------------------------------------------------------

def write_text_atomic(target_path: Path, text: str) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = target_path.with_name(f".{target_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target_path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _fmt_svg_price(v: float) -> str:
    av = abs(v)
    if av >= 1000:
        return f"{v:,.0f}"
    if av >= 10:
        return f"{v:.2f}"
    if av >= 0.5:
        return f"{v:.4f}"
    return f"{v:.6f}"


def _fmt_svg_date(ts: int, tf: str, tz_name: str = "UTC") -> str:
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = timezone.utc  # type: ignore[assignment]
    dt = datetime.fromtimestamp(int(ts), tz=tz)
    if tf in ("1h", "4h", "8h"):
        return dt.strftime("%d.%m %H:%M")
    return dt.strftime("%d.%m.%y")


def render_divergence_svg(
    bars: Sequence[Dict[str, Any]],
    div_event: Dict[str, Any],
    symbol_label: str,
    tf: str,
    tz_name: str = "UTC",
    width: int = 760,
    height: int = 380,
) -> str:
    """Rendert einen 2-Pane Dark-Mode SVG-Chart (Kerzen + EMA50 + Wilder RSI(14) + Divergenzlinie)."""
    n = len(bars)
    closes = [float(b["c"]) for b in bars]
    rsi_vals = wilder_rsi(closes, DEFAULT_DIV_CONFIG.rsi_period)
    ema50 = ema(closes, DEFAULT_DIV_CONFIG.ema_period)

    p1 = int(div_event["p1_idx"])
    p2 = int(div_event["p2_idx"])
    ci = int(div_event["confirm_idx"])
    w_start = max(0, p1 - 15)
    w_end = min(n - 1, max(ci + 3, n - 1))
    if w_end - w_start > 110:
        w_start = max(0, p1 - 8)
    count = max(2, w_end - w_start + 1)

    pad_l, pad_r = 16, 68
    plot_w = width - pad_l - pad_r
    p_top, p_h = 46, 200
    r_top, r_h = 266, 90

    sub_bars = bars[w_start:w_end + 1]
    px_min = min(float(b["l"]) for b in sub_bars)
    px_max = max(float(b["h"]) for b in sub_bars)
    px_pad = max((px_max - px_min) * 0.12, abs(px_max) * 0.005, 1e-8)
    px_lo = px_min - px_pad
    px_hi = px_max + px_pad

    def x_at(idx: int) -> float:
        return pad_l + ((idx - w_start) / max(1, count - 1)) * plot_w

    def y_px(v: float) -> float:
        return p_top + (1.0 - (v - px_lo) / max(px_hi - px_lo, 1e-12)) * p_h

    def y_rsi(v: float) -> float:
        vv = max(0.0, min(100.0, v))
        return r_top + (1.0 - vv / 100.0) * r_h

    candle_w = max(2.0, min(9.0, (plot_w / count) * 0.62))
    col_accent = DIV_COLOR.get(div_event["type"], "#22d3ee")
    is_bull = div_event["direction"] == "BULL"

    parts: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" style="background:#0b1120;border-radius:12px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace">',
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="#0b1120" rx="12"/>',
        f'<text x="{pad_l}" y="22" fill="#f8fafc" font-size="13" font-weight="700">{html.escape(symbol_label)} · {html.escape(tf)} · {html.escape(div_event["label_de"])}</text>',
        f'<text x="{pad_l}" y="37" fill="#94a3b8" font-size="10">P1 {_fmt_svg_date(div_event["p1_ts"], tf, tz_name)} ({_fmt_svg_price(div_event["p1_price"])} / RSI {div_event["p1_rsi"]:.1f}) → P2 {_fmt_svg_date(div_event["p2_ts"], tf, tz_name)} ({_fmt_svg_price(div_event["p2_price"])} / RSI {div_event["p2_rsi"]:.1f}) · {html.escape(div_event["strength"])} (Score {div_event["score"]}) · Bestätigt</text>',
        f'<rect x="{pad_l}" y="{p_top}" width="{plot_w}" height="{p_h}" fill="#0f172a" stroke="#1e293b" stroke-width="1"/>',
        f'<rect x="{pad_l}" y="{r_top}" width="{plot_w}" height="{r_h}" fill="#0f172a" stroke="#1e293b" stroke-width="1"/>',
    ]

    for frac in (0.15, 0.5, 0.85):
        gv = px_lo + frac * (px_hi - px_lo)
        gy = y_px(gv)
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l + plot_w}" y2="{gy:.1f}" stroke="#1e293b" stroke-dasharray="3,3"/>')
        parts.append(f'<text x="{pad_l + plot_w + 5}" y="{gy + 3:.1f}" fill="#64748b" font-size="9">{_fmt_svg_price(gv)}</text>')

    for rv, rcol in ((70, "#475569"), (50, "#334155"), (30, "#475569")):
        gy = y_rsi(rv)
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l + plot_w}" y2="{gy:.1f}" stroke="{rcol}" stroke-dasharray="3,3"/>')
        parts.append(f'<text x="{pad_l + plot_w + 5}" y="{gy + 3:.1f}" fill="#64748b" font-size="9">RSI {rv}</text>')

    for i in range(w_start, w_end + 1):
        b = bars[i]
        o, h, l, c = float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"])
        cx = x_at(i)
        ccol = "#10b981" if c >= o else "#f43f5e"
        parts.append(f'<line x1="{cx:.1f}" y1="{y_px(h):.1f}" x2="{cx:.1f}" y2="{y_px(l):.1f}" stroke="{ccol}" stroke-width="1"/>')
        top_b = y_px(max(o, c))
        bh = max(1.2, y_px(min(o, c)) - top_b)
        parts.append(f'<rect x="{cx - candle_w / 2:.1f}" y="{top_b:.1f}" width="{candle_w:.1f}" height="{bh:.1f}" fill="{ccol}"/>')

    ema_pts = [f"{x_at(i):.1f},{y_px(float(ema50[i])):.1f}" for i in range(w_start, w_end + 1) if ema50[i] is not None]
    if len(ema_pts) >= 2:
        parts.append(f'<polyline fill="none" stroke="#6366f1" stroke-width="1.3" opacity="0.85" points="{" ".join(ema_pts)}"/>')

    rsi_pts = [f"{x_at(i):.1f},{y_rsi(float(rsi_vals[i])):.1f}" for i in range(w_start, w_end + 1) if rsi_vals[i] is not None]
    if len(rsi_pts) >= 2:
        parts.append(f'<polyline fill="none" stroke="#a855f7" stroke-width="1.6" points="{" ".join(rsi_pts)}"/>')

    xc = x_at(ci)
    x1, x2 = x_at(p1), x_at(p2)
    yp1, yp2 = y_px(float(div_event["p1_price"])), y_px(float(div_event["p2_price"]))
    yr1, yr2 = y_rsi(float(div_event["p1_rsi"])), y_rsi(float(div_event["p2_rsi"]))
    lbl_dy = 13 if is_bull else -7

    parts.extend([
        f'<line x1="{xc:.1f}" y1="{p_top}" x2="{xc:.1f}" y2="{r_top + r_h}" stroke="#475569" stroke-width="1" stroke-dasharray="2,3"/>',
        f'<line x1="{x1:.1f}" y1="{yp1:.1f}" x2="{x2:.1f}" y2="{yp2:.1f}" stroke="{col_accent}" stroke-width="2.6"/>',
        f'<circle cx="{x1:.1f}" cy="{yp1:.1f}" r="4.2" fill="{col_accent}" stroke="#0b1120" stroke-width="1.2"/>',
        f'<circle cx="{x2:.1f}" cy="{yp2:.1f}" r="4.2" fill="{col_accent}" stroke="#0b1120" stroke-width="1.2"/>',
        f'<text x="{x1:.1f}" y="{yp1 + lbl_dy:.1f}" fill="{col_accent}" font-size="9.5" font-weight="700" text-anchor="middle">P1</text>',
        f'<text x="{x2:.1f}" y="{yp2 + lbl_dy:.1f}" fill="{col_accent}" font-size="9.5" font-weight="700" text-anchor="middle">P2</text>',
        f'<line x1="{x1:.1f}" y1="{yr1:.1f}" x2="{x2:.1f}" y2="{yr2:.1f}" stroke="{col_accent}" stroke-width="2.6"/>',
        f'<circle cx="{x1:.1f}" cy="{yr1:.1f}" r="4.0" fill="{col_accent}" stroke="#0b1120" stroke-width="1.2"/>',
        f'<circle cx="{x2:.1f}" cy="{yr2:.1f}" r="4.0" fill="{col_accent}" stroke="#0b1120" stroke-width="1.2"/>',
        f'<text x="{x1:.1f}" y="{yr1 + lbl_dy:.1f}" fill="{col_accent}" font-size="9" font-weight="700" text-anchor="middle">{div_event["p1_rsi"]:.1f}</text>',
        f'<text x="{x2:.1f}" y="{yr2 + lbl_dy:.1f}" fill="{col_accent}" font-size="9" font-weight="700" text-anchor="middle">{div_event["p2_rsi"]:.1f}</text>',
        f'<text x="{pad_l}" y="{height - 8}" fill="#64748b" font-size="9">{_fmt_svg_date(int(bars[w_start]["t"]), tf, tz_name)} ({html.escape(tz_name)})</text>',
        f'<text x="{xc:.1f}" y="{height - 8}" fill="#94a3b8" font-size="9" text-anchor="middle">Bestätigt</text>',
        f'<text x="{pad_l + plot_w}" y="{height - 8}" fill="#64748b" font-size="9" text-anchor="end">{_fmt_svg_date(int(bars[w_end]["t"]), tf, tz_name)}</text>',
        '</svg>',
    ])
    return "\n".join(parts)
