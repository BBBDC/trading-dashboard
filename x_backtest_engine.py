#!/usr/bin/env python3
"""
x_backtest_engine.py
====================
100 % deterministischer Zero-Lookahead-Backtest für klassifizierte X-Calls gegen
historische OHLCV-Daten aus backtest_data_loader.py.
"""

import bisect
import math
import statistics
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from backtest_data_loader import get_cached_bars

HORIZONS_DAYS = [1, 3, 7, 14, 30, 60, 90]
MATCH_DAYS = {"SHORT_TERM": 7, "SWING": 30, "MACRO": 90}
CLUSTER_COOLDOWN_SEC = 14 * 86400
MIN_REACTION_DELAY_SEC = 300  # Mindestverzögerung (5 Min.) -> Entry auf nächster Kerze danach

# Direktes kostenloses Asset-Mapping auf Binance (Krypto) oder Yahoo Finance (Makro/Aktien)
BINANCE_ASSETS = {
    "BTC": ("BTCUSDT", "Bitcoin", None),
    "ETH": ("ETHUSDT", "Ethereum", None),
    "SOL": ("SOLUSDT", "Solana", None),
    "XRP": ("XRPUSDT", "XRP", None),
    "BNB": ("BNBUSDT", "BNB", None),
    "ADA": ("ADAUSDT", "Cardano", None),
    "DOGE": ("DOGEUSDT", "Dogecoin", None),
    "LINK": ("LINKUSDT", "Chainlink", None),
    "AVAX": ("AVAXUSDT", "Avalanche", None),
    "SUI": ("SUIUSDT", "Sui", None),
    "LTC": ("LTCUSDT", "Litecoin", None),
    "DOT": ("DOTUSDT", "Polkadot", None),
    "NEAR": ("NEARUSDT", "NEAR Protocol", None),
    "AAVE": ("AAVEUSDT", "Aave", None),
    "UNI": ("UNIUSDT", "Uniswap", None),
    "ARB": ("ARBUSDT", "Arbitrum", None),
    "OP": ("OPUSDT", "Optimism", None),
    "ATOM": ("ATOMUSDT", "Cosmos", None),
    "TRX": ("TRXUSDT", "TRON", None),
    "TON": ("TONUSDT", "Toncoin", None),
    "BCH": ("BCHUSDT", "Bitcoin Cash", None),
    "XLM": ("XLMUSDT", "Stellar", None),
    "APT": ("APTUSDT", "Aptos", None),
    "SEI": ("SEIUSDT", "Sei", None),
    "TIA": ("TIAUSDT", "Celestia", None),
    "INJ": ("INJUSDT", "Injective", None),
    "FET": ("FETUSDT", "Fetch.ai", None),
    "RENDER": ("RENDERUSDT", "Render", None),
    "RNDR": ("RENDERUSDT", "Render", "RENDERUSDT"),
    "TAO": ("TAOUSDT", "Bittensor", None),
    "ONDO": ("ONDOUSDT", "Ondo", None),
    "PEPE": ("PEPEUSDT", "Pepe", None),
    "SHIB": ("SHIBUSDT", "Shiba Inu", None),
    "TOTAL": ("BTCUSDT", "Krypto-Gesamtmarkt (Proxy BTC)", "BTCUSDT"),
    "ALTCOINS": ("ETHUSDT", "Altcoins (Proxy ETH)", "ETHUSDT"),
}

YAHOO_ASSETS = {
    "SPY": ("SPY", "S&P 500 ETF (SPY)", None),
    "SPX": ("^GSPC", "S&P 500 Index", None),
    "QQQ": ("QQQ", "Nasdaq 100 ETF (QQQ)", None),
    "NDX": ("^NDX", "Nasdaq 100 Index", None),
    "DJI": ("^DJI", "Dow Jones", None),
    "DXY": ("DX-Y.NYB", "US Dollar Index (DXY)", None),
    "GOLD": ("GC=F", "Gold Futures", None),
    "SILVER": ("SI=F", "Silber Futures", None),
    "OIL": ("CL=F", "WTI Rohöl", None),
    "WTI": ("CL=F", "WTI Rohöl", None),
    "VIX": ("^VIX", "CBOE Volatility Index", None),
    "US10Y": ("^TNX", "US 10Y Rendite", None),
    "TLT": ("TLT", "20+ Year Treasury ETF", None),
    "NVDA": ("NVDA", "Nvidia", None),
    "TSLA": ("TSLA", "Tesla", None),
    "AAPL": ("AAPL", "Apple", None),
    "MSFT": ("MSFT", "Microsoft", None),
    "MSTR": ("MSTR", "MicroStrategy", None),
    "COIN": ("COIN", "Coinbase", None),
    "IBIT": ("IBIT", "BlackRock Bitcoin ETF", None),
    "HYPE": ("HYPE32196-USD", "Hyperliquid", None),
}


def resolve_market_asset(asset_code: str) -> Optional[Dict[str, Any]]:
    code = str(asset_code or "").upper().strip()
    if code in BINANCE_ASSETS:
        sym, name, proxy = BINANCE_ASSETS[code]
        return {"code": code, "symbol": sym, "source": "binance", "name": name, "proxy_used": proxy}
    if code in YAHOO_ASSETS:
        sym, name, proxy = YAHOO_ASSETS[code]
        return {"code": code, "symbol": sym, "source": "yahoo", "name": name, "proxy_used": proxy}
    return None


def _r(val: Optional[float], digits: int = 2) -> Optional[float]:
    if val is None or not isinstance(val, (int, float)) or not math.isfinite(val):
        return None
    return round(float(val), digits)


def exact_binomial_p_one_sided(wins: int, n: int, p0: float = 0.5) -> Optional[float]:
    """Exakter einseitiger Binomialtest (H1: Trefferquote > p0) mittels pure stdlib math.comb."""
    if n <= 0 or wins < 0 or wins > n:
        return None
    if n > 1000:
        # Normalapproximation mit Stetigkeitskorrektur bei extrem großem n
        sd = math.sqrt(n * p0 * (1.0 - p0))
        z = (wins - 0.5 - n * p0) / sd
        return round(0.5 * math.erfc(z / math.sqrt(2.0)), 6)
    total = 0.0
    q = 1.0 - p0
    for k in range(wins, n + 1):
        total += math.comb(n, k) * (p0 ** k) * (q ** (n - k))
    return round(min(1.0, max(0.0, total)), 6)


class MarketDataHub:
    """In-Memory-Cache über backtest_data_loader (einmaliger Force-Refresh pro Symbol/TF)."""

    def __init__(self, refresh_once: bool = True):
        self._cache: Dict[Tuple[str, str, str], Tuple[List[Dict[str, Any]], List[int]]] = {}
        self.refresh_once = refresh_once

    def get_bars(self, source: str, symbol: str, interval: str) -> Tuple[List[Dict[str, Any]], List[int]]:
        key = (source, symbol, interval)
        if key not in self._cache:
            bars = get_cached_bars({"source": source, "symbol": symbol}, interval=interval, force_refresh=self.refresh_once)
            bars = sorted((b for b in (bars or []) if isinstance(b, dict) and "t" in b), key=lambda x: int(x["t"]))
            ts_list = [int(b["t"]) for b in bars]
            self._cache[key] = (bars, ts_list)
        return self._cache[key]

    def get_series_for_t0(self, source: str, symbol: str, t0: float) -> Tuple[List[Dict[str, Any]], List[int], str]:
        """Liefert bevorzugt 1h-Daten, fällt bei Lücken vor t0 sauber auf 1d zurück."""
        bars_1h, ts_1h = self.get_bars(source, symbol, "1h")
        if bars_1h and ts_1h[0] <= t0 + 3600:
            return bars_1h, ts_1h, "1h"
        bars_1d, ts_1d = self.get_bars(source, symbol, "1d")
        if bars_1d and ts_1d[0] <= t0 + 86400:
            return bars_1d, ts_1d, "1d"
        return [], [], "NONE"


def _simulate_level_trade(
    bars: List[Dict[str, Any]],
    ts_list: List[int],
    entry_idx: int,
    t0_price: float,
    direction: str,
    entry_level: Optional[float],
    sl_level: Optional[float],
    tp_level: Optional[float],
) -> Dict[str, Any]:
    """Simuliert konkrete Preis-Levels (Entry/SL/TP) ohne Lookahead; SL-first bei gleicher Kerze."""
    res: Dict[str, Any] = {
        "has_levels": True,
        "status": "INVALID_LEVELS",
        "outcome": None,
        "r_multiple": None,
        "used_entry": None,
        "used_sl": sl_level,
        "used_tp": tp_level,
    }
    if direction not in {"LONG", "SHORT"} or t0_price <= 0:
        return res

    # Plausibilitätsprüfung gegen t0_price
    for lvl in (entry_level, sl_level, tp_level):
        if lvl is not None and (lvl <= 0 or lvl < 0.15 * t0_price or lvl > 6.0 * t0_price):
            return res

    if sl_level is None and tp_level is None:
        return res

    eff_entry = entry_level if entry_level is not None else t0_price
    if sl_level is not None:
        if direction == "LONG" and sl_level >= eff_entry:
            return res
        if direction == "SHORT" and sl_level <= eff_entry:
            return res
    if tp_level is not None:
        if direction == "LONG" and tp_level <= eff_entry:
            return res
        if direction == "SHORT" and tp_level >= eff_entry:
            return res

    # Limit-/Trigger-Entry-Prüfung (bis max 14 Tage), falls expliziter Entry >1% vom t0_price entfernt ist
    fill_idx = entry_idx
    if entry_level is not None and abs(entry_level - t0_price) / t0_price > 0.01:
        fill_deadline = ts_list[entry_idx] + 14 * 86400
        filled = False
        is_limit_pullback = (entry_level < t0_price) if direction == "LONG" else (entry_level > t0_price)
        for i in range(entry_idx, len(bars)):
            if ts_list[i] > fill_deadline:
                break
            b = bars[i]
            if is_limit_pullback:
                hit = (b["l"] <= entry_level) if direction == "LONG" else (b["h"] >= entry_level)
            else:
                hit = (b["h"] >= entry_level) if direction == "LONG" else (b["l"] <= entry_level)
            if hit:
                fill_idx = i
                filled = True
                break
        if not filled:
            res.update({"status": "OK", "outcome": "NOT_FILLED", "used_entry": round(eff_entry, 4)})
            return res

    res["used_entry"] = round(eff_entry, 4)
    res["status"] = "OK"
    risk = abs(eff_entry - sl_level) if sl_level is not None else None
    sim_deadline = ts_list[fill_idx] + 90 * 86400
    last_i = fill_idx

    for i in range(fill_idx, len(bars)):
        if ts_list[i] > sim_deadline:
            break
        last_i = i
        b = bars[i]
        sl_hit = False
        tp_hit = False
        if direction == "LONG":
            if sl_level is not None and b["l"] <= sl_level:
                sl_hit = True
            if tp_level is not None and b["h"] >= tp_level:
                tp_hit = True
        else:
            if sl_level is not None and b["h"] >= sl_level:
                sl_hit = True
            if tp_level is not None and b["l"] <= tp_level:
                tp_hit = True

        # Konservativ: SL zuerst prüfen, wenn beide innerhalb einer Kerze berührt werden
        if sl_hit:
            res["outcome"] = "SL_HIT"
            res["r_multiple"] = -1.0 if risk else None
            return res
        if tp_hit:
            res["outcome"] = "TP_HIT"
            res["r_multiple"] = round(abs(tp_level - eff_entry) / risk, 2) if (risk and risk > 0) else None
            return res

    # Noch offen nach 90 Tagen (oder Ende der Datenreihe)
    end_close = float(bars[last_i]["c"])
    res["outcome"] = "OPEN_TIMEOUT"
    if risk and risk > 0:
        pnl = (end_close - eff_entry) if direction == "LONG" else (eff_entry - end_close)
        res["r_multiple"] = round(pnl / risk, 2)
    return res


def _summarize_group(calls: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Berechnet aggregierte Trefferquoten, Durchschnitts-/Median-Returns, MFE/MAE und p-Werte."""
    out: Dict[str, Any] = {
        "count": len(calls),
        "evaluable_count": sum(1 for c in calls if c.get("price_status") == "OK"),
        "horizons": {},
        "horizon_matched": {},
        "mfe_median_pct": None,
        "mae_median_pct": None,
        "mfe_mae_ratio": None,
    }

    for h in HORIZONS_DAYS:
        hk = f"{h}d"
        vals = [c["returns_pct"][hk] for c in calls if c.get("returns_pct", {}).get(hk) is not None]
        alphas = [c["alpha_vs_btc_pct"][hk] for c in calls if c.get("alpha_vs_btc_pct", {}).get(hk) is not None]
        if vals:
            wins = sum(1 for v in vals if v > 0)
            n = len(vals)
            out["horizons"][hk] = {
                "n": n,
                "wins": wins,
                "win_rate_pct": round(100.0 * wins / n, 1),
                "mean_pct": round(statistics.mean(vals), 2),
                "median_pct": round(statistics.median(vals), 2),
                "mean_alpha_vs_btc_pct": round(statistics.mean(alphas), 2) if alphas else None,
                "p_value": exact_binomial_p_one_sided(wins, n, 0.5),
            }
        else:
            out["horizons"][hk] = {"n": 0, "wins": 0, "win_rate_pct": None, "mean_pct": None, "median_pct": None, "mean_alpha_vs_btc_pct": None, "p_value": None}

    hm_vals = [c["horizon_matched_return_pct"] for c in calls if c.get("horizon_matched_return_pct") is not None]
    hm_alphas = [c["horizon_matched_alpha_pct"] for c in calls if c.get("horizon_matched_alpha_pct") is not None]
    if hm_vals:
        hm_wins = sum(1 for v in hm_vals if v > 0)
        hm_n = len(hm_vals)
        out["horizon_matched"] = {
            "n": hm_n,
            "wins": hm_wins,
            "win_rate_pct": round(100.0 * hm_wins / hm_n, 1),
            "mean_pct": round(statistics.mean(hm_vals), 2),
            "median_pct": round(statistics.median(hm_vals), 2),
            "mean_alpha_vs_btc_pct": round(statistics.mean(hm_alphas), 2) if hm_alphas else None,
            "p_value": exact_binomial_p_one_sided(hm_wins, hm_n, 0.5),
        }
    else:
        out["horizon_matched"] = {"n": 0, "wins": 0, "win_rate_pct": None, "mean_pct": None, "median_pct": None, "mean_alpha_vs_btc_pct": None, "p_value": None}

    mfes = [c["mfe_pct"] for c in calls if c.get("mfe_pct") is not None]
    maes = [abs(c["mae_pct"]) for c in calls if c.get("mae_pct") is not None]
    if mfes and maes:
        mfe_med = statistics.median(mfes)
        mae_med = statistics.median(maes)
        out["mfe_median_pct"] = round(mfe_med, 2)
        out["mae_median_pct"] = round(-mae_med, 2)
        out["mfe_mae_ratio"] = round(mfe_med / mae_med, 2) if mae_med > 0.01 else None

    return out


def _simulate_btc_timing(hub: MarketDataHub, calls: List[Dict[str, Any]], period_from: str) -> Dict[str, Any]:
    """
    Harter Benchmark-Test auf täglichen BTCUSDT-Closes:
    Vergleicht BTC Buy & Hold vs. Folge-Strategie Long/Cash vs. Long/Short (1x).
    Signale greifen erst ab der nächsten Tageskerze nach dem Tweet (Zero-Lookahead).
    """
    bars_1d, _ = hub.get_bars("binance", "BTCUSDT", "1d")
    if not bars_1d:
        return {"available": False}

    # 24m-Kontext ab period_from
    try:
        p_start_ts = datetime.fromisoformat(period_from).replace(tzinfo=timezone.utc).timestamp()
    except Exception:
        p_start_ts = bars_1d[0]["t"]

    ctx_bars = [b for b in bars_1d if b["t"] >= p_start_ts - 86400] or bars_1d
    btc_24m_start = float(ctx_bars[0]["c"])
    btc_24m_end = float(ctx_bars[-1]["c"])
    btc_24m_ret = (btc_24m_end / btc_24m_start - 1.0) * 100.0 if btc_24m_start > 0 else 0.0

    btc_calls = sorted(
        (c for c in calls if c.get("resolved_symbol") == "BTCUSDT" and c.get("price_status") == "OK" and c.get("direction") in {"LONG", "SHORT"}),
        key=lambda x: x["created_at_ts"],
    )
    if not btc_calls:
        return {
            "available": False,
            "btc_24m_context": {
                "start_price": round(btc_24m_start, 2),
                "end_price": round(btc_24m_end, 2),
                "return_pct": round(btc_24m_ret, 2),
            },
        }

    first_ts = btc_calls[0]["created_at_ts"]
    sim_bars = [b for b in bars_1d if b["t"] >= first_ts - 86400]
    if len(sim_bars) < 2:
        return {"available": False}

    def _max_dd(curve: List[float]) -> float:
        peak = curve[0]
        mdd = 0.0
        for v in curve:
            if v > peak:
                peak = v
            if peak > 0:
                dd = (v / peak - 1.0) * 100.0
                if dd < mdd:
                    mdd = dd
        return round(mdd, 2)

    eq_bh = 100.0
    eq_lc = 100.0
    eq_ls = 100.0
    bh_curve = [eq_bh]
    lc_curve = [eq_lc]
    ls_curve = [eq_ls]

    monthly_points: List[Dict[str, Any]] = []
    last_ym = ""
    sig_ptr = 0
    current_dir = 0  # +1 LONG, -1 SHORT/RISK_WARNING
    switches = 0
    prev_dir = 0

    for i in range(1, len(sim_bars)):
        prev_bar = sim_bars[i - 1]
        cur_bar = sim_bars[i]
        # Alle Calls verarbeiten, die VOR Eröffnung/Schluss des aktuellen Tages gepostet wurden
        while sig_ptr < len(btc_calls) and btc_calls[sig_ptr]["created_at_ts"] <= prev_bar["t"] + 86399:
            new_dir = 1 if btc_calls[sig_ptr]["direction"] == "LONG" else -1
            if new_dir != current_dir:
                switches += 1
            current_dir = new_dir
            sig_ptr += 1

        if prev_bar["c"] <= 0:
            continue
        day_ret = (float(cur_bar["c"]) - float(prev_bar["c"])) / float(prev_bar["c"])
        eq_bh *= (1.0 + day_ret)
        if current_dir == 1:
            eq_lc *= (1.0 + day_ret)
            eq_ls *= (1.0 + day_ret)
        elif current_dir == -1:
            eq_ls = max(0.0, eq_ls * (1.0 - day_ret))
        prev_dir = current_dir

        bh_curve.append(eq_bh)
        lc_curve.append(eq_lc)
        ls_curve.append(eq_ls)

        dt = datetime.fromtimestamp(cur_bar["t"], tz=timezone.utc)
        ym = dt.strftime("%Y-%m")
        if ym != last_ym or i == len(sim_bars) - 1:
            if len(monthly_points) > 0 and monthly_points[-1]["ym"] == ym:
                monthly_points[-1] = {
                    "ym": ym,
                    "date": dt.strftime("%Y-%m-%d"),
                    "bh": round(eq_bh, 2),
                    "lc": round(eq_lc, 2),
                    "ls": round(eq_ls, 2),
                    "btc_price": round(float(cur_bar["c"]), 2),
                }
            else:
                monthly_points.append({
                    "ym": ym,
                    "date": dt.strftime("%Y-%m-%d"),
                    "bh": round(eq_bh, 2),
                    "lc": round(eq_lc, 2),
                    "ls": round(eq_ls, 2),
                    "btc_price": round(float(cur_bar["c"]), 2),
                })
            last_ym = ym

    bh_ret = round(eq_bh - 100.0, 2)
    lc_ret = round(eq_lc - 100.0, 2)
    ls_ret = round(eq_ls - 100.0, 2)
    bh_dd = _max_dd(bh_curve)
    lc_dd = _max_dd(lc_curve)
    ls_dd = _max_dd(ls_curve)

    return {
        "available": True,
        "start_date": datetime.fromtimestamp(sim_bars[0]["t"], tz=timezone.utc).strftime("%Y-%m-%d"),
        "end_date": datetime.fromtimestamp(sim_bars[-1]["t"], tz=timezone.utc).strftime("%Y-%m-%d"),
        "btc_calls_used": len(btc_calls),
        "regime_switches": switches,
        "btc_24m_context": {
            "start_price": round(btc_24m_start, 2),
            "end_price": round(btc_24m_end, 2),
            "return_pct": round(btc_24m_ret, 2),
            "high_price": round(max(float(b["h"]) for b in ctx_bars), 2),
            "low_price": round(min(float(b["l"]) for b in ctx_bars), 2),
        },
        "btc_buy_hold": {"return_pct": bh_ret, "max_drawdown_pct": bh_dd, "end_index": round(eq_bh, 2)},
        "long_cash": {
            "return_pct": lc_ret,
            "max_drawdown_pct": lc_dd,
            "end_index": round(eq_lc, 2),
            "alpha_vs_bh_pct": round(lc_ret - bh_ret, 2),
            "dd_saved_pct": round(abs(bh_dd) - abs(lc_dd), 2),
        },
        "long_short": {
            "return_pct": ls_ret,
            "max_drawdown_pct": ls_dd,
            "end_index": round(eq_ls, 2),
            "alpha_vs_bh_pct": round(ls_ret - bh_ret, 2),
        },
        "monthly_curve": monthly_points,
    }


def _compute_scores(
    clustered_metrics: Dict[str, Any],
    timing_sim: Dict[str, Any],
    category_counts: Dict[str, int],
    calls: List[Dict[str, Any]],
    unfalsifiable_tweets: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Berechnet einen transparenten, gewichteten Trust- & Fundamental-Score (0–100)."""
    # 1. Performance Score (40 %) — Bayesian-Shrinkage auf geclusterte Trefferquote + Timing-Alpha
    h30 = clustered_metrics.get("horizons", {}).get("30d", {})
    hm = clustered_metrics.get("horizon_matched", {})
    target_h = h30 if (h30.get("n") or 0) >= 8 else hm
    n = target_h.get("n") or 0
    wins = target_h.get("wins") or 0
    shrunk_wr = (wins + 5.0) / (n + 10.0) if n >= 0 else 0.5
    wr_component = max(0.0, min(100.0, 50.0 + (shrunk_wr - 0.5) * 160.0))

    med_ret = target_h.get("median_pct") or 0.0
    ret_component = max(0.0, min(100.0, 50.0 + med_ret * 2.0))

    lc_alpha = (timing_sim.get("long_cash") or {}).get("alpha_vs_bh_pct")
    if lc_alpha is not None:
        alpha_component = max(0.0, min(100.0, 50.0 + lc_alpha * 0.6))
        perf_score = 0.50 * wr_component + 0.25 * ret_component + 0.25 * alpha_component
    else:
        perf_score = 0.65 * wr_component + 0.35 * ret_component

    # 2. MFE / MAE Chance-Risiko-Score (20 %)
    ratio = clustered_metrics.get("mfe_mae_ratio")
    if ratio is None:
        rr_score = 50.0
    else:
        rr_score = max(10.0, min(100.0, 15.0 + ratio * 38.0))

    # 3. Klarheit & Falsifizierbarkeit (20 %) — CHART_ONLY zählt nicht negativ!
    falsifiable_cnt = (
        category_counts.get("TRADE_CALL", 0)
        + category_counts.get("DIRECTIONAL_THESIS", 0)
        + category_counts.get("RISK_WARNING", 0)
    )
    unfals_cnt = category_counts.get("UNFALSIFIABLE", 0)
    fals_denom = falsifiable_cnt + unfals_cnt
    fals_ratio = (falsifiable_cnt / fals_denom * 100.0) if fals_denom > 0 else 50.0

    opus_clarities = [
        c["opus_clarity_score"]
        for c in (calls + unfalsifiable_tweets)
        if c.get("opus_clarity_score") is not None
    ]
    if opus_clarities:
        clarity_score = 0.55 * fals_ratio + 0.45 * statistics.mean(opus_clarities)
    else:
        clarity_score = fals_ratio

    # 4. Fundamental- & Kausalitätstiefe (20 %) — Opus 70 % + Grok 30 % (oder Grok 100 %)
    opus_funds = [c["opus_fundamental_score"] for c in calls if c.get("opus_fundamental_score") is not None]
    grok_funds = [c["grok_fundamental_score"] for c in calls if c.get("grok_fundamental_score") is not None]
    if opus_funds and grok_funds:
        fundamental_score = 0.70 * statistics.mean(opus_funds) + 0.30 * statistics.mean(grok_funds)
    elif opus_funds:
        fundamental_score = statistics.mean(opus_funds)
    elif grok_funds:
        fundamental_score = statistics.mean(grok_funds)
    else:
        fundamental_score = 35.0

    trust_score = (
        0.40 * perf_score
        + 0.20 * rr_score
        + 0.20 * clarity_score
        + 0.20 * fundamental_score
    )

    return {
        "trust_score": round(trust_score, 1),
        "perf_score": round(perf_score, 1),
        "rr_score": round(rr_score, 1),
        "clarity_score": round(clarity_score, 1),
        "fundamental_score": round(fundamental_score, 1),
        "falsifiable_ratio_pct": round(fals_ratio, 1),
        "weights": {"perf": 0.40, "rr": 0.20, "clarity": 0.20, "fundamental": 0.20},
    }


def run_backtest_for_account(
    handle: str,
    classified_data: Dict[str, Any],
    opus_effort: str = "high",
    calibration_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Führt den deterministischen Backtest durch und gibt das vollständige Account-Audit-Objekt zurück."""
    clean_handle = handle.lstrip("@").strip()
    tweets = sorted(classified_data.get("tweets", []), key=lambda x: x["created_at_ts"])
    period = classified_data.get("period", {})
    hub = MarketDataHub(refresh_once=True)

    # BTC-Basisdaten vorab laden
    hub.get_bars("binance", "BTCUSDT", "1h")
    hub.get_bars("binance", "BTCUSDT", "1d")

    category_counts = {
        "TRADE_CALL": 0,
        "DIRECTIONAL_THESIS": 0,
        "RISK_WARNING": 0,
        "UNFALSIFIABLE": 0,
        "CHART_ONLY": 0,
        "NOISE": 0,
    }

    calls: List[Dict[str, Any]] = []
    chart_only_tweets: List[Dict[str, Any]] = []
    unfalsifiable_tweets: List[Dict[str, Any]] = []

    for t in tweets:
        cat = t.get("category", "NOISE")
        category_counts[cat] = category_counts.get(cat, 0) + 1
        if cat == "CHART_ONLY":
            chart_only_tweets.append({
                "tweet_id": t["tweet_id"],
                "url": t["url"],
                "created_at_utc": t["created_at_utc"],
                "asset": t.get("asset", "NONE"),
                "text": t.get("text", ""),
                "summary_de": t.get("summary_de", ""),
            })
            continue
        if cat == "UNFALSIFIABLE":
            unfalsifiable_tweets.append({
                "tweet_id": t["tweet_id"],
                "url": t["url"],
                "created_at_utc": t["created_at_utc"],
                "asset": t.get("asset", "NONE"),
                "text": t.get("text", ""),
                "summary_de": t.get("summary_de", ""),
                "opus_clarity_score": t.get("opus_clarity_score"),
                "red_flags": t.get("red_flags", []),
            })
            continue
        if cat not in {"TRADE_CALL", "DIRECTIONAL_THESIS", "RISK_WARNING"}:
            continue

        t0 = float(t["created_at_ts"])
        resolved = resolve_market_asset(t.get("asset", "NONE"))
        record = dict(t)
        record["price_status"] = "NO_DATA"
        record["resolved_symbol"] = resolved["symbol"] if resolved else None
        record["proxy_used"] = resolved["proxy_used"] if resolved else None
        record["t0_price"] = None
        record["entry_ts"] = None
        record["timeframe_used"] = None
        record["returns_pct"] = {f"{h}d": None for h in HORIZONS_DAYS}
        record["alpha_vs_btc_pct"] = {f"{h}d": None for h in HORIZONS_DAYS}
        record["horizon_matched_days"] = MATCH_DAYS.get(t.get("horizon", "SWING"), 30)
        record["eval_horizon_days"] = None
        record["horizon_matched_return_pct"] = None
        record["horizon_matched_alpha_pct"] = None
        record["mfe_pct"] = None
        record["mae_pct"] = None
        record["level_trade"] = None

        if resolved:
            bars, ts_list, tf_used = hub.get_series_for_t0(resolved["source"], resolved["symbol"], t0)
            btc_bars, btc_ts, btc_tf = hub.get_series_for_t0("binance", "BTCUSDT", t0)
            entry_idx = bisect.bisect_left(ts_list, int(t0 + MIN_REACTION_DELAY_SEC)) if bars else -1
            if bars and 0 <= entry_idx < len(bars):
                entry_bar = bars[entry_idx]
                entry_ts = int(entry_bar["t"])
                t0_price = float(entry_bar["o"])
                last_ts = ts_list[-1]

                record["price_status"] = "OK"
                record["t0_price"] = round(t0_price, 6 if t0_price < 1 else 2)
                record["entry_ts"] = entry_ts
                record["timeframe_used"] = tf_used

                btc_entry_idx = bisect.bisect_left(btc_ts, entry_ts) if btc_bars else -1
                btc_entry_price = float(btc_bars[btc_entry_idx]["o"]) if (btc_bars and 0 <= btc_entry_idx < len(btc_bars)) else None
                btc_last_ts = btc_ts[-1] if btc_ts else 0

                direction = t.get("direction", "LONG")
                sign = 1.0 if direction == "LONG" else -1.0

                for h in HORIZONS_DAYS:
                    hk = f"{h}d"
                    target_ts = entry_ts + h * 86400
                    tol = 3600 if tf_used == "1h" else 43200
                    if last_ts + tol >= target_ts:
                        ex_idx = bisect.bisect_right(ts_list, target_ts) - 1
                        if ex_idx >= entry_idx:
                            ex_close = float(bars[ex_idx]["c"])
                            raw_ret = ((ex_close - t0_price) / t0_price) * 100.0 if t0_price > 0 else 0.0
                            dir_ret = sign * raw_ret
                            record["returns_pct"][hk] = round(dir_ret, 2)

                            # BTC-Benchmark im selben Zeitraum
                            btc_tol = 3600 if btc_tf == "1h" else 43200
                            if btc_entry_price and btc_entry_price > 0 and btc_last_ts + btc_tol >= target_ts:
                                bx_idx = bisect.bisect_right(btc_ts, target_ts) - 1
                                if bx_idx >= btc_entry_idx:
                                    btc_close = float(btc_bars[bx_idx]["c"])
                                    btc_raw = ((btc_close - btc_entry_price) / btc_entry_price) * 100.0
                                    record["alpha_vs_btc_pct"][hk] = round(dir_ret - btc_raw, 2)

                # Horizon-matched (wenn Soll-Horizont noch nicht reif, längster reifer Horizont)
                pref_days = record["horizon_matched_days"]
                chosen_days = None
                if record["returns_pct"].get(f"{pref_days}d") is not None:
                    chosen_days = pref_days
                else:
                    for h in reversed(HORIZONS_DAYS):
                        if h <= pref_days and record["returns_pct"].get(f"{h}d") is not None:
                            chosen_days = h
                            break
                    if chosen_days is None:
                        for h in HORIZONS_DAYS:
                            if record["returns_pct"].get(f"{h}d") is not None:
                                chosen_days = h
                                break
                if chosen_days is not None:
                    record["eval_horizon_days"] = chosen_days
                    record["horizon_matched_return_pct"] = record["returns_pct"][f"{chosen_days}d"]
                    record["horizon_matched_alpha_pct"] = record["alpha_vs_btc_pct"][f"{chosen_days}d"]

                # MFE / MAE über das relevante Haltefenster
                mfe_window_days = chosen_days or pref_days
                end_win_ts = min(last_ts, entry_ts + mfe_window_days * 86400)
                end_win_idx = bisect.bisect_right(ts_list, end_win_ts)
                win_slice = bars[entry_idx:max(entry_idx + 1, end_win_idx)]
                if win_slice and t0_price > 0:
                    hi = max(float(b["h"]) for b in win_slice)
                    lo = min(float(b["l"]) for b in win_slice)
                    if direction == "LONG":
                        mfe = max(0.0, ((hi - t0_price) / t0_price) * 100.0)
                        mae = min(0.0, ((lo - t0_price) / t0_price) * 100.0)
                    else:
                        mfe = max(0.0, ((t0_price - lo) / t0_price) * 100.0)
                        mae = min(0.0, ((t0_price - hi) / t0_price) * 100.0)
                    record["mfe_pct"] = round(mfe, 2)
                    record["mae_pct"] = round(mae, 2)

                # Konkrete Level-Simulation bei TRADE_CALL
                if cat == "TRADE_CALL":
                    record["level_trade"] = _simulate_level_trade(
                        bars,
                        ts_list,
                        entry_idx,
                        t0_price,
                        direction,
                        t.get("entry_price"),
                        t.get("invalidation_sl"),
                        t.get("target_price"),
                    )

        calls.append(record)

    # Anti-Cluster-Deduplizierung (14 Tage pro Asset+Richtung, reset bei Richtungswechsel)
    last_cluster_head: Dict[str, Tuple[float, str, str]] = {}
    cluster_seq = 0
    for c in calls:
        akey = str(c.get("resolved_symbol") or c.get("asset") or "NONE")
        d = c.get("direction", "NEUTRAL")
        ts = float(c["created_at_ts"])
        prev = last_cluster_head.get(akey)
        if prev is None or prev[1] != d or (ts - prev[0]) >= CLUSTER_COOLDOWN_SEC:
            cluster_seq += 1
            cid = f"C{cluster_seq:03d}"
            c["is_cluster_head"] = True
            c["cluster_id"] = cid
            last_cluster_head[akey] = (ts, d, cid)
        else:
            c["is_cluster_head"] = False
            c["cluster_id"] = prev[2]

    clustered_calls = [c for c in calls if c["is_cluster_head"]]
    long_clustered = [c for c in clustered_calls if c.get("direction") == "LONG"]
    short_clustered = [c for c in clustered_calls if c.get("direction") == "SHORT"]

    level_calls = [c for c in calls if c.get("level_trade") and c["level_trade"].get("status") == "OK"]
    tp_hits = sum(1 for c in level_calls if c["level_trade"].get("outcome") == "TP_HIT")
    sl_hits = sum(1 for c in level_calls if c["level_trade"].get("outcome") == "SL_HIT")
    r_vals = [c["level_trade"]["r_multiple"] for c in level_calls if c["level_trade"].get("r_multiple") is not None]

    clustered_summary = _summarize_group(clustered_calls)
    raw_summary = _summarize_group(calls)
    timing_sim = _simulate_btc_timing(hub, calls, period.get("from", "2024-11-23"))
    scores = _compute_scores(clustered_summary, timing_sim, category_counts, calls, unfalsifiable_tweets)

    by_category = {}
    for cat_name in ("TRADE_CALL", "DIRECTIONAL_THESIS", "RISK_WARNING"):
        sub = [c for c in clustered_calls if c.get("category") == cat_name]
        by_category[cat_name] = _summarize_group(sub)

    disclosures = [
        "Deletion- / Survivorship-Bias: Rückwirkende X-Suchen zeigen keine nachträglich gelöschten Tweets. Das lokale Roh-Archiv bildet ab heute eine unveränderliche Basis für künftiges Forward-Tracking.",
        f"CHART_ONLY-Trennung: {category_counts['CHART_ONLY']} Posts enthielten die Kern-Aussage nur im Chart-Bild ohne klaren Text und wurden strikt aus Trefferquote und Alpha ausgeschlossen.",
        "Cluster-Deduplizierung: Wiederholte Signale derselben Richtung innerhalb von 14 Tagen werden im Haupt-Audit zu einem unabhängigen Signal (Cluster-Head) zusammengefasst.",
        "Reaktions-Delay: Jeder Backtest-Entry nutzt frühestens die Eröffnung der nächsten Kerze mindestens 5 Minuten nach Tweet-Zeitpunkt (0 Lookahead).",
    ]

    return {
        "handle": clean_handle,
        "display_name": f"@{clean_handle}",
        "audited_at": datetime.now(timezone.utc).isoformat(),
        "period": period,
        "models": {
            "collector": "Grok Build 4.7 CLI (OAuth 2.0, 0 € API)",
            "classifier": "Grok Build 4.7 CLI (medium)",
            "auditor": f"Claude Opus 5.5 CLI (effort={opus_effort})" if opus_effort != "off" else "Deaktiviert",
            "opus_effort": opus_effort,
        },
        "calibration_meta": calibration_meta or {},
        "collection_stats": classified_data.get("collection_stats", {}),
        "category_counts": category_counts,
        "scores": scores,
        "metrics": {
            "clustered": clustered_summary,
            "raw": raw_summary,
            "by_direction": {
                "LONG": _summarize_group(long_clustered),
                "SHORT": _summarize_group(short_clustered),
            },
            "by_category": by_category,
            "level_trades": {
                "total_with_levels": len(level_calls),
                "invalid_levels_skipped": sum(1 for c in calls if c.get("level_trade") and c["level_trade"].get("status") == "INVALID_LEVELS"),
                "tp_hits": tp_hits,
                "sl_hits": sl_hits,
                "not_filled": sum(1 for c in level_calls if c["level_trade"].get("outcome") == "NOT_FILLED"),
                "open_timeout": sum(1 for c in level_calls if c["level_trade"].get("outcome") == "OPEN_TIMEOUT"),
                "mean_r": round(statistics.mean(r_vals), 2) if r_vals else None,
            },
        },
        "timing_simulation": timing_sim,
        "bias_disclosures": disclosures,
        "calls": calls,
        "chart_only_tweets": chart_only_tweets,
        "unfalsifiable_tweets": unfalsifiable_tweets,
    }
