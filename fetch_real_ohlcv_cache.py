#!/usr/bin/env python3
"""
Echter Multi-Timeframe OHLCV Datafeed-Manager & Cache.
Holt echte historische Kerzen (Open, High, Low, Close, Volume, Timestamp)
primär kostenlos über Binance/Coinbase & Yahoo Finance und nutzt TradingView MCP
nur als gezielten Fallback (z. B. CRYPTOCAP:TOTAL, CRYPTOCAP:BTC.D).
Beinhaltet persistentes Quota-Tracking und automatisches OAuth-Token-Management.
"""

import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent
TOKEN_FILE = BASE_DIR / ".mcp_tokens.json"
CACHE_DIR = BASE_DIR / "knowledge_base" / "ohlcv_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
DB_FILE = BASE_DIR / "dashboard" / "market_analysis_db.json"

import tv_mcp_quota

try:
    from backtest_symbol_map import CRYPTO_YAHOO_MAP, YAHOO_MAP
except Exception:
    CRYPTO_YAHOO_MAP = {}
    YAHOO_MAP = {}

CACHE_TTL_MCP = {
    "5m": 240, "15m": 600, "30m": 1200, "1h": 3000,
    "4h": 12600, "8h": 25200, "1D": 43200, "3D": 86400, "1W": 259200,
}
CACHE_TTL_FREE = {
    "5m": 240, "15m": 600, "30m": 900, "1h": 1200,
    "4h": 3600, "8h": 7200, "1D": 14400, "3D": 28800, "1W": 86400,
}

_run_saved_counts: Dict[str, int] = {
    "yahoo": 0, "binance": 0, "cache_hit": 0, "aggregated": 0, "dex_skipped": 0
}
_MCP_AUTH_INVALID = False

_CRYPTO_EXCHANGES = (
    "BINANCE:", "COINBASE:", "KRAKEN:", "BITSTAMP:", "KUCOIN:",
    "BYBIT:", "OKX:", "MEXC:", "GATEIO:", "BITGET:", "POLONIEX:", "INDEX:BTC",
)
_NON_CRYPTO_PREFIXES = (
    "OANDA:", "FX_IDC:", "FX:", "TVC:", "SP:", "CRYPTOCAP:",
    "UNISWAP", "AERODROME:", "TRADEGATE:", "XETR:", "FWB:",
    "NASDAQ:", "NYSE:", "AMEX:", "OTC:", "NYMEX:", "ICEUS:", "CBOT:", "RUS:", "CAPITALCOM:",
)


def _bump_saved(key: str) -> None:
    if key in _run_saved_counts:
        _run_saved_counts[key] += 1


def _flush_saved_counts() -> None:
    if any(_run_saved_counts.values()):
        tv_mcp_quota.record_free_source_batch(_run_saved_counts)
        for k in _run_saved_counts:
            _run_saved_counts[k] = 0


def _round_px(v: float) -> float:
    av = abs(v)
    if av < 0.001:
        return round(v, 8)
    if av < 0.1:
        return round(v, 5)
    if av < 10:
        return round(v, 4)
    return round(v, 2)


def is_mcp_quota_suspended() -> bool:
    return tv_mcp_quota.is_suspended()


def mark_mcp_quota_suspended(msg: str = "") -> None:
    until_ts = tv_mcp_quota.mark_suspended(msg)
    until_str = datetime.fromtimestamp(until_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    print(f"⚠️ TradingView MCP Quota aktiv: Pausiere MCP-Tool-Aufrufe bis {until_str}. Nutze freie Quellen & Cache.", file=sys.stderr)


def refresh_access_token() -> Optional[str]:
    """Erneuert das TradingView OAuth-Token automatisch via refresh_token."""
    global _MCP_AUTH_INVALID
    if not TOKEN_FILE.exists():
        return None
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            conf = json.load(f)

        is_nested = ("https://mcp.tradingview.com/mcp" in conf)
        target = conf["https://mcp.tradingview.com/mcp"] if is_nested else conf
        tok_data = target.get("token", target)

        token_url = target.get("token_url", conf.get("token_url", "https://www.tradingview.com/mcp/oauth/token"))
        client_id = target.get("client_id", conf.get("client_id"))
        refresh_token = tok_data.get("refresh_token", conf.get("refresh_token"))

        if not refresh_token or not client_id:
            return tok_data.get("access_token")

        data = urllib.parse.urlencode({
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id
        }).encode("utf-8")

        req = urllib.request.Request(token_url, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            new_tokens = json.loads(resp.read().decode("utf-8"))
            tok_data["access_token"] = new_tokens.get("access_token", tok_data.get("access_token"))
            if "refresh_token" in new_tokens:
                tok_data["refresh_token"] = new_tokens["refresh_token"]
            target["expiry"] = datetime.now(timezone.utc).isoformat()
            with open(TOKEN_FILE, "w", encoding="utf-8") as f_out:
                json.dump(conf, f_out, indent=2)
            print("TradingView MCP OAuth-Token erfolgreich erneuert!")
            _MCP_AUTH_INVALID = False
            return tok_data.get("access_token")
    except Exception as e:
        _MCP_AUTH_INVALID = True
        print(f"Token-Refresh fehlgeschlagen ({e}) -> nutze bestehendes Token / lokalen Cache.", file=sys.stderr)
        if TOKEN_FILE.exists():
            with open(TOKEN_FILE, "r", encoding="utf-8") as f:
                c = json.load(f)
                if "https://mcp.tradingview.com/mcp" in c:
                    return c["https://mcp.tradingview.com/mcp"].get("token", {}).get("access_token")
                return c.get("access_token")
    return None


def get_token() -> Optional[str]:
    if TOKEN_FILE.exists():
        try:
            with open(TOKEN_FILE, "r", encoding="utf-8") as f:
                conf = json.load(f)
                if "https://mcp.tradingview.com/mcp" in conf:
                    entry = conf["https://mcp.tradingview.com/mcp"]
                    tok = entry.get("token", {}).get("access_token")
                    if tok:
                        return tok
                tok = conf.get("access_token")
                if tok:
                    return tok
        except Exception:
            pass
    return refresh_access_token()


def is_dex_symbol(symbol: str) -> bool:
    s = symbol.upper()
    return s.startswith(("UNISWAP3ETH:", "UNISWAP", "AERODROME:"))


def is_crypto_symbol(symbol: str) -> bool:
    s = symbol.upper()
    if s == "CME:BTC1!":
        return True
    if s.startswith(_NON_CRYPTO_PREFIXES):
        return False
    if s.startswith(_CRYPTO_EXCHANGES):
        return True
    return any(s.endswith(q) for q in ("USD", "USDT", "USDC", "BTC", "ETH", "USDT.P"))


def is_us_stock_symbol(symbol: str) -> bool:
    s = symbol.upper()
    return s.startswith(("NASDAQ:", "NYSE:", "AMEX:", "OTC:"))


def resolve_live_yahoo_tickers(symbol: str) -> List[str]:
    """
    Löst TradingView-Symbole für Live-Chart/Scanner-Kerzen in Yahoo-Ticker auf.
    WICHTIG: TRADEGATE:* bleibt strikt auf .DE / .F (EUR-Währung!), damit
    EUR-Live-Preise von tv_live_quotes.py und Chart-Levels zusammenpassen.
    """
    s = symbol.strip().upper()
    prefix, _, ticker = s.partition(":")
    if not ticker:
        prefix, ticker = "", s

    if s in CRYPTO_YAHOO_MAP:
        return [CRYPTO_YAHOO_MAP[s][0]]
    if prefix == "TRADEGATE":
        return [f"{ticker}.DE", f"{ticker}.F"]
    if prefix in ("XETR", "FWB"):
        if ticker == "DAX":
            return ["^GDAXI"]
        return [f"{ticker}.DE"]
    if prefix in ("NASDAQ", "NYSE", "AMEX", "OTC"):
        return [ticker]
    if s in YAHOO_MAP:
        return [YAHOO_MAP[s][0]]
    if prefix == "FX" and ticker:
        return [f"{ticker}=X"]
    return []


def _has_free_source(symbol: str) -> bool:
    s = symbol.strip().upper()
    return (s in CRYPTO_YAHOO_MAP) or is_crypto_symbol(s) or bool(resolve_live_yahoo_tickers(s))


def fetch_crypto_bars_direct(symbol: str, interval: str = "1D", count: int = 120) -> List[Dict[str, Any]]:
    """
    Holt 100% echte historische Kerzen für Krypto kostenlos über Binance/Coinbase REST.
    Verbraucht 0 MCP-Quota!
    """
    s = symbol.strip().upper()
    if s == "CME:BTC1!":
        clean_sym = "BTCUSDT"
    else:
        clean_sym = s.split(":")[-1].replace("/", "").replace(".P", "")
        if clean_sym.endswith("USD") and not clean_sym.endswith("USDT") and not clean_sym.startswith("USDT"):
            clean_sym += "T"

    tf_map = {"5m": "5m", "15m": "15m", "30m": "30m", "1h": "1h", "4h": "4h", "1D": "1d", "1W": "1w", "3D": "3d"}
    binance_tf = tf_map.get(interval, "1d")

    url = f"https://api.binance.com/api/v3/klines?symbol={clean_sym}&interval={binance_tf}&limit={count}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    try:
        with urllib.request.urlopen(req, timeout=7) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data and isinstance(data, list):
                bars = []
                for b in data:
                    bars.append({
                        "t": int(b[0]) // 1000,
                        "o": _round_px(float(b[1])),
                        "h": _round_px(float(b[2])),
                        "l": _round_px(float(b[3])),
                        "c": _round_px(float(b[4])),
                        "v": round(float(b[5]), 2)
                    })
                return bars
    except Exception:
        pass

    # Coinbase Fallback (für 1h / 1D)
    try:
        cb_id = clean_sym.replace("USDT", "-USD").replace("USD", "-USD")
        gran_map = {"1h": 3600, "1D": 86400}
        if interval in gran_map:
            url_cb = f"https://api.exchange.coinbase.com/products/{cb_id}/candles?granularity={gran_map[interval]}"
            req_cb = urllib.request.Request(url_cb, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req_cb, timeout=7) as resp:
                data_cb = json.loads(resp.read().decode("utf-8"))
                if data_cb and isinstance(data_cb, list):
                    bars = []
                    for b in reversed(data_cb[:count]):
                        bars.append({
                            "t": int(b[0]),
                            "l": _round_px(float(b[1])),
                            "h": _round_px(float(b[2])),
                            "o": _round_px(float(b[3])),
                            "c": _round_px(float(b[4])),
                            "v": round(float(b[5]), 2)
                        })
                    return bars
    except Exception:
        pass

    return []


def fetch_yahoo_bars_direct(yahoo_ticker: str, interval: str = "1D", count: int = 120) -> List[Dict[str, Any]]:
    """
    Holt echte historische Kerzen kostenlos über Yahoo Finance REST.
    Akzeptiert einen Yahoo-Ticker (oder EXCHANGE:TICKER als Abwärtskompatibilität).
    """
    ticker = yahoo_ticker.split(":")[-1].strip()
    now = int(time.time())

    if interval in ("5m", "15m", "30m"):
        y_int = interval
        lookback_days = min(55, max(7, count // 6 + 5))
    elif interval in ("1h", "4h"):
        y_int = "1h"
        mult = 4 if interval == "4h" else 1
        lookback_days = min(700, max(45, (count * mult) // 6 + 30))
    elif interval in ("1D", "3D"):
        y_int = "1d"
        mult = 3 if interval == "3D" else 1
        lookback_days = int(count * mult * 1.6) + 30
    elif interval == "1W":
        y_int = "1wk"
        lookback_days = (count + 15) * 7
    else:
        y_int = "1d"
        lookback_days = int(count * 1.6) + 30

    start = now - lookback_days * 86400
    encoded = urllib.parse.quote(ticker, safe="=^.-")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}?period1={start}&period2={now}&interval={y_int}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            res = data.get("chart", {}).get("result", [])
            if not res:
                return []
            entry = res[0]
            ts = entry.get("timestamp", []) or []
            q = (entry.get("indicators", {}).get("quote") or [{}])[0]
            opens = q.get("open", [])
            highs = q.get("high", [])
            lows = q.get("low", [])
            closes = q.get("close", [])
            vols = q.get("volume", [])

            bars = []
            for i in range(len(ts)):
                o, h, l, c = opens[i], highs[i], lows[i], closes[i]
                if o is not None and c is not None and h is not None and l is not None:
                    bars.append({
                        "t": int(ts[i]),
                        "o": _round_px(float(o)),
                        "h": _round_px(float(h)),
                        "l": _round_px(float(l)),
                        "c": _round_px(float(c)),
                        "v": float((vols[i] if i < len(vols) else 0.0) or 0.0)
                    })

            if interval == "4h" and y_int == "1h" and bars:
                chunked = []
                for k in range(0, len(bars), 4):
                    chk = bars[k:k + 4]
                    if chk:
                        chunked.append({
                            "t": chk[0]["t"],
                            "o": chk[0]["o"],
                            "h": max(b["h"] for b in chk),
                            "l": min(b["l"] for b in chk),
                            "c": chk[-1]["c"],
                            "v": sum(b["v"] for b in chk)
                        })
                return chunked[-count:]

            if interval == "3D" and y_int == "1d" and bars:
                chunked = []
                for k in range(0, len(bars), 3):
                    chk = bars[k:k + 3]
                    if chk:
                        chunked.append({
                            "t": chk[0]["t"],
                            "o": chk[0]["o"],
                            "h": max(b["h"] for b in chk),
                            "l": min(b["l"] for b in chk),
                            "c": chk[-1]["c"],
                            "v": sum(b["v"] for b in chk)
                        })
                return chunked[-count:]

            return bars[-count:]
    except Exception:
        pass
    return []


def _read_cache(cache_file: Path, max_age: Optional[int] = None) -> List[Dict[str, Any]]:
    if not cache_file.exists():
        return []
    try:
        if max_age is not None and (time.time() - cache_file.stat().st_mtime) >= max_age:
            return []
        with open(cache_file, "r", encoding="utf-8") as f:
            bars = json.load(f).get("bars", [])
            return bars if isinstance(bars, list) else []
    except Exception:
        return []


def _write_cache(cache_file: Path, symbol: str, interval: str, bars: List[Dict[str, Any]]) -> None:
    try:
        with open(cache_file, "w", encoding="utf-8") as f_out:
            json.dump({"symbol": symbol, "interval": interval, "bars": bars}, f_out)
    except Exception:
        pass


def fetch_bars_direct(symbol: str, interval: str = "1D", count: int = 120, retries: int = 1) -> List[Dict[str, Any]]:
    """
    Ruft echte historische Kerzen ab:
    1. DEX-Skip -> 2. Cache (TTL je Timeframe) -> 3. CRYPTO_YAHOO_MAP ->
    4. Binance/Coinbase -> 5. Yahoo Finance (Aktien/Tradegate EUR/XETRA/Indizes/Rohstoffe/FX) ->
    6. MCP Fallback (nur wenn keine kostenlose Quelle existiert).
    """
    s = symbol.strip().upper()
    safe_sym = s.replace(":", "_").replace("!", "_").replace(".", "_").replace("/", "_")
    cache_file = CACHE_DIR / f"{safe_sym}_{interval}.json"

    # 1. DEX-Tokens nie gegen MCP retrying
    if is_dex_symbol(s):
        _bump_saved("dex_skipped")
        return _read_cache(cache_file)

    # 2. Cache prüfen (TTL nach Timeframe & Quellentyp)
    has_free = _has_free_source(s)
    ttl_map = CACHE_TTL_FREE if has_free else CACHE_TTL_MCP
    ttl = ttl_map.get(interval, 3600)
    cached = _read_cache(cache_file, max_age=ttl)
    if len(cached) >= 15:
        _bump_saved("cache_hit")
        return cached

    # 3. Delistete / kurze Coins über Yahoo (vor CEX-Routing)
    if s in CRYPTO_YAHOO_MAP:
        y_sym = CRYPTO_YAHOO_MAP[s][0]
        bars = fetch_yahoo_bars_direct(y_sym, interval=interval, count=count)
        if bars and len(bars) >= 10:
            _write_cache(cache_file, s, interval, bars)
            _bump_saved("yahoo")
            return bars

    # 4. Krypto via Binance / Coinbase
    if is_crypto_symbol(s):
        crypto_bars = fetch_crypto_bars_direct(s, interval=interval, count=count)
        if crypto_bars and len(crypto_bars) >= 10:
            _write_cache(cache_file, s, interval, crypto_bars)
            _bump_saved("binance")
            return crypto_bars

    # 5. Alle Yahoo-Quellen (US-Aktien, Tradegate EUR, XETRA, Indizes, Rohstoffe, FX)
    for y_ticker in resolve_live_yahoo_tickers(s):
        y_bars = fetch_yahoo_bars_direct(y_ticker, interval=interval, count=count)
        if y_bars and len(y_bars) >= 10:
            _write_cache(cache_file, s, interval, y_bars)
            _bump_saved("yahoo")
            return y_bars

    # 6. MCP Fallback (nur für Symbole ohne kostenlose Datenquelle, z. B. CRYPTOCAP)
    global _MCP_AUTH_INVALID
    if is_mcp_quota_suspended() or _MCP_AUTH_INVALID:
        return _read_cache(cache_file)

    token = get_token()
    if not token:
        return _read_cache(cache_file)

    url = "https://mcp.tradingview.com/mcp"
    req_data = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "mcp-tv-get-ohlcv",
            "arguments": {"symbol": s, "interval": interval, "count": count}
        }
    }

    max_attempts = max(1, min(retries, 2))
    for attempt in range(max_attempts):
        try:
            tv_mcp_quota.record_mcp_call("ohlcv")
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json"
            }
            req = urllib.request.Request(url, data=json.dumps(req_data).encode("utf-8"), headers=headers)
            with urllib.request.urlopen(req, timeout=12) as resp:
                res = json.loads(resp.read().decode("utf-8"))
                result = res.get("result") or {}
                content = result.get("content") or []
                txt = content[0].get("text", "") if content and isinstance(content, list) else ""
                if result.get("isError") or "TOOL_QUOTA_EXCEEDED" in txt or "cooldown" in txt.lower() or "suspended" in txt.lower():
                    if "TOOL_QUOTA_EXCEEDED" in txt or "cooldown" in txt.lower() or "suspended" in txt.lower():
                        mark_mcp_quota_suspended(txt)
                    break
                try:
                    bars = json.loads(txt).get("bars", [])
                    if bars:
                        _write_cache(cache_file, s, interval, bars)
                        return bars
                except (json.JSONDecodeError, ValueError):
                    pass
                break  # Leere Antwort nicht blind retrying
        except urllib.error.HTTPError as e:
            if e.code == 401 and attempt == 0:
                print(f"401 Unauthorized bei {s} -> Erneuere Token...")
                token = refresh_access_token()
                if not token:
                    break
                continue
            print(f"HTTP Fehler bei {s} ({interval}): {e}", file=sys.stderr)
            break
        except Exception as e:
            print(f"Verbindungsfehler bei {s} ({interval}): {e}", file=sys.stderr)
            break

    return _read_cache(cache_file)


def aggregate_to_8h(bars_4h: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Aggregiert 4h-Kerzen mathematisch präzise in 8h-Kerzen."""
    if not bars_4h:
        return []
    res = []
    bars_sorted = sorted(bars_4h, key=lambda x: x["t"])
    for i in range(0, len(bars_sorted), 2):
        chunk = bars_sorted[i:i + 2]
        if not chunk:
            continue
        res.append({
            "t": chunk[0]["t"],
            "o": chunk[0]["o"],
            "h": max(b["h"] for b in chunk),
            "l": min(b["l"] for b in chunk),
            "c": chunk[-1]["c"],
            "v": sum(b.get("v") or 0.0 for b in chunk)
        })
    return res


def aggregate_to_1w(bars_1d: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Aggregiert 1D-Kerzen mathematisch präzise in 1W-Wochenkerzen (5 Handelstage pro Woche)."""
    if not bars_1d:
        return []
    bars_sorted = sorted(bars_1d, key=lambda x: x["t"])
    res = []
    for i in range(0, len(bars_sorted), 5):
        chunk = bars_sorted[i:i + 5]
        if not chunk:
            continue
        res.append({
            "t": chunk[0]["t"],
            "o": chunk[0]["o"],
            "h": max(b["h"] for b in chunk),
            "l": min(b["l"] for b in chunk),
            "c": chunk[-1]["c"],
            "v": sum(b.get("v") or 0.0 for b in chunk)
        })
    return res


def get_real_bars(symbol: str, interval: str = "1D") -> List[Dict[str, Any]]:
    """Liefert echte historische Kerzen für symbol und interval."""
    s = symbol.strip().upper()
    safe_sym = s.replace(":", "_").replace("!", "_").replace(".", "_").replace("/", "_")

    if interval == "8h":
        cache_8h = CACHE_DIR / f"{safe_sym}_8h.json"
        ttl_8h = CACHE_TTL_FREE["8h"] if _has_free_source(s) else CACHE_TTL_MCP["8h"]
        cached_8h = _read_cache(cache_8h, max_age=ttl_8h)
        if cached_8h:
            _bump_saved("cache_hit")
            return cached_8h
        bars_4h = fetch_bars_direct(s, interval="4h", count=180)
        bars_8h = aggregate_to_8h(bars_4h)
        if bars_8h:
            _write_cache(cache_8h, s, "8h", bars_8h)
            _bump_saved("aggregated")
        return bars_8h

    if interval in ("1h", "4h"):
        return fetch_bars_direct(s, interval=interval, count=180)

    if interval in ("1D", "3D"):
        return fetch_bars_direct(s, interval=interval, count=120)

    if interval == "1W":
        # Bei reinen MCP-Symbolen zuerst aus 1D aggregieren (spart 1 MCP-Call!)
        if not _has_free_source(s):
            bars_1d = get_real_bars(s, interval="1D")
            bars_agg = aggregate_to_1w(bars_1d)
            if bars_agg:
                _write_cache(CACHE_DIR / f"{safe_sym}_1W.json", s, "1W", bars_agg)
                _bump_saved("aggregated")
                return bars_agg
        bars = fetch_bars_direct(s, interval="1W", count=100)
        if not bars or len(bars) < 10:
            bars_1d = get_real_bars(s, interval="1D")
            bars_agg = aggregate_to_1w(bars_1d)
            if bars_agg:
                _write_cache(CACHE_DIR / f"{safe_sym}_1W.json", s, "1W", bars_agg)
                _bump_saved("aggregated")
            return bars_agg
        return bars

    return fetch_bars_direct(s, interval=interval, count=120)


def fetch_premarket_batch_data(symbols: List[str]) -> Dict[str, Dict[str, Any]]:
    """Holt vorbörsliche Snapshot-Daten (premarket_close, premarket_gap, premarket_volume) in Batches."""
    if not symbols or is_mcp_quota_suspended():
        return {}
    token = get_token()
    if not token:
        return {}

    url = "https://mcp.tradingview.com/mcp"
    results = {}

    for i in range(0, len(symbols), 40):
        chunk = symbols[i:i + 40]
        req_data = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "mcp-tv-get-symbol-data-batch",
                "arguments": {
                    "symbols": chunk,
                    "columns": ["close", "premarket_close", "premarket_change", "premarket_gap", "premarket_volume"]
                }
            }
        }
        try:
            tv_mcp_quota.record_mcp_call("batch")
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json"
            }
            req = urllib.request.Request(url, data=json.dumps(req_data).encode("utf-8"), headers=headers)
            with urllib.request.urlopen(req, timeout=12) as resp:
                res = json.loads(resp.read().decode("utf-8"))
                result = res.get("result") or {}
                content = result.get("content") or []
                txt = content[0].get("text", "{}") if content and isinstance(content, list) else "{}"
                if result.get("isError") or "TOOL_QUOTA_EXCEEDED" in txt or "cooldown" in txt.lower():
                    if "TOOL_QUOTA_EXCEEDED" in txt or "cooldown" in txt.lower():
                        mark_mcp_quota_suspended(txt)
                    break
                parsed = json.loads(txt)
                results.update(parsed.get("data", {}))
        except Exception as e:
            print(f"Fehler bei Premarket-Abfrage für {len(chunk)} Symbole: {e}", file=sys.stderr)

    return results


def sync_all_real_data(due_symbols=None, limit=None, collect_only=False):
    """
    Lädt echte Kerzen für fällige Assets herunter und cacht sie.
    - due_symbols: Optionales Set oder Liste von Symbolen (z. B. vom Market Gatekeeper).
    - collect_only: Wenn True, werden nur 1h und 4h Kerzen zur schnellen, token-freien Datensammlung geladen.
    """
    if not DB_FILE.exists():
        print(f"Datenbank {DB_FILE} nicht gefunden!")
        return

    with open(DB_FILE, "r", encoding="utf-8") as f:
        db = json.load(f)

    all_assets = db.get("assets", [])
    if limit:
        all_assets = all_assets[:limit]

    if due_symbols is not None:
        due_set = set(due_symbols)
        assets_to_fetch = [a for a in all_assets if a["symbol"] in due_set]
        skipped_count = len(all_assets) - len(assets_to_fetch)
        print(f"\nGatekeeper aktiv: {len(assets_to_fetch)} Assets fällig ({skipped_count} geschlossene/aktuelle pausiert).")
    else:
        assets_to_fetch = all_assets

    if not assets_to_fetch:
        print("Keine fälligen Assets zum Herunterladen.")
        return

    if is_mcp_quota_suspended():
        print("ℹ️ TradingView MCP-Fallback pausiert (Quota-Schutz aktiv) – freie Quellen (Yahoo/Binance/Cache) laufen weiter.")

    from market_schedule import classify_symbol

    mode_label = "Schnell-Cache (1h/4h)" if collect_only else "Voll-Sync (1h, 4h, 1D, 1W)"
    print(f"Starte echten OHLCV-Download ({mode_label}) für {len(assets_to_fetch)} Assets (Yahoo/Binance zuerst, MCP-Fallback)...")
    success_count = 0

    for idx, a in enumerate(assets_to_fetch, 1):
        sym = a["symbol"]
        print(f"[{idx}/{len(assets_to_fetch)}] Lade echte Kerzen für {a['name']} ({sym})...", end="", flush=True)

        is_crypto = (classify_symbol(sym).get("category") == "CRYPTO")
        b_1h = get_real_bars(sym, interval="1h")
        b_4h = get_real_bars(sym, interval="4h")

        if collect_only:
            if b_1h and b_4h:
                print(f" OK (1h: {len(b_1h)} Bars | 4h: {len(b_4h)} Bars)")
                success_count += 1
            else:
                print(f" WARNUNG: Unvollständig (1h: {len(b_1h)}, 4h: {len(b_4h)})")
        else:
            b_1d = get_real_bars(sym, interval="1D")
            b_1w = get_real_bars(sym, interval="1W")
            b_3d = get_real_bars(sym, interval="3D") if is_crypto else None

            info_parts = [f"1h: {len(b_1h)}", f"4h: {len(b_4h)}", f"1D: {len(b_1d)}", f"1W: {len(b_1w)}"]
            if is_crypto and b_3d:
                info_parts.append(f"3D: {len(b_3d)}")

            if b_1d and b_4h and b_1h:
                print(f" OK ({' | '.join(info_parts)})")
                success_count += 1
            else:
                print(f" WARNUNG: Unvollständige Daten (1D: {len(b_1d)}, 4h: {len(b_4h)})")

        time.sleep(0.05)

    _flush_saved_counts()
    st = tv_mcp_quota.get_status_summary()
    print(f"\nDownload abgeschlossen: {success_count}/{len(assets_to_fetch)} Assets aktualisiert! "
          f"(MCP-Calls heute: {st['calls_today_total']} | Frei/Cache gespart heute: {st['saved_total']})")


if __name__ == "__main__":
    sync_all_real_data()
