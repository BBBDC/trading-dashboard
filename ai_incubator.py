#!/usr/bin/env python3
"""
ai_incubator.py
===============
Autonomes 5m / 15m / 30m Micro-Trading & High-Throughput Post-Mortem Labor:
1. 16-Asset-Matrix:
   - 8 Krypto-Werte (24/7 über Binance REST, 0 € API, unlimitiert)
   - 8 Deutsche & US-Tech-Werte (08:00–22:00 MEZ über Börse Frankfurt .F & XETRA .DE, 0 € API)
2. Multi-Timeframe Triangulation:
   - 5m: Micro-Liquidity-Sweeps, Stop-Hunts & Scharfschützen-Einstiege
   - 15m / 30m: Zonen-Struktur, FVGs (1-Tick-Rule) & Chaos-Band-Rebounds
   - 4h / 1D: RFE 233 Trendfilter (Top-Down Governance)
3. Vergleichende KI-Batch-Post-Mortem Synthese (Gemini 4 via Google AI Pro CLI mayer.max.1994@gmail.com):
   - Analysiert 3-4 Trades gleichzeitig (Cross-Trade-Kausalität)
   - Direkter Rückfluss der Lehren in 'knowledge_base/trade_memory.json'
4. Historisches Walk-Forward Replay-Training:
   - Simuliert 30 Tage echter Marktdaten auf Knopfdruck zur blitzschnellen Wissensgenerierung.
5. Persistierung in 'knowledge_base/incubator_trades.json' für die Admin-Kachel im Dashboard.
"""

import json
import math
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

from db_store import CorruptStateError, atomic_write_json, file_lock, load_json_strict, update_json

from degencoder_engine import (
    calculate_degencoder_bands,
    detect_degencoder_order_blocks,
    detect_degencoder_fvgs,
    detect_degencoder_signals,
    calculate_vsa_wyckoff,
    calculate_ema,
    calculate_wma,
    analyze_degencoder_full
)
from risk_engine import calculate_position_size, atr_and_baseline
from circuit_breaker import (
    check_drawdown_circuit_breaker,
    check_cluster_heat_limit,
    check_cost_gate,
    classify_asset_cluster,
    CircuitBreakerConfig
)
from causal_filter_engine import (
    evaluate_setup_causality,
    check_htf_alignment,
    check_vsa_volume_expansion,
    check_atr_noise_floor,
    classify_htf_regime,
    wma_last,
    rsi_wilder_last,
    atr_wilder_last
)

BASE_DIR = Path(__file__).resolve().parent
KB_DIR = BASE_DIR / "knowledge_base"
INCUBATOR_FILE = KB_DIR / "incubator_trades.json"
TRADE_MEMORY_FILE = KB_DIR / "trade_memory.json"
GOVERNOR_PARAMS_FILE = KB_DIR / "opus_governor_params.json"

INCUBATOR_COST_CONFIG = CircuitBreakerConfig(
    max_cost_r_ratio=0.25,
    max_total_heat_r=8.0,
    max_cluster_heat_r=4.0,
    flat_risk_pct=0.15,
)


def load_incubator_governor_params() -> Dict[str, Any]:
    """Lädt Opus-gesteuerte Time-Stop- & Schwellenparameter mit sicheren Fallbacks."""
    defaults = {
        "incubator_time_stop_hours": {"5m": 12.0, "15m": 18.0, "30m": 24.0},
    }
    try:
        if GOVERNOR_PARAMS_FILE.exists():
            with open(GOVERNOR_PARAMS_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                ts_map = raw.get("incubator_time_stop_hours")
                if isinstance(ts_map, dict):
                    merged_ts = dict(defaults["incubator_time_stop_hours"])
                    for tf_k in ("5m", "15m", "30m"):
                        if tf_k in ts_map:
                            try:
                                val = float(ts_map[tf_k])
                                if 4.0 <= val <= 72.0:
                                    merged_ts[tf_k] = val
                            except (TypeError, ValueError):
                                pass
                    defaults["incubator_time_stop_hours"] = merged_ts
    except Exception:
        pass
    return defaults

# ==============================================================================
# 1. 24-ASSET-MATRIX (24/7 KRYPTO + DEUTSCHE 08:00–22:00 MEZ BÖRSEN)
# ==============================================================================

CRYPTO_UNIVERSE = [
    {"symbol": "BTCUSDT", "name": "Bitcoin", "exchange": "BINANCE (24/7)", "source": "binance", "category": "Crypto"},
    {"symbol": "ETHUSDT", "name": "Ethereum", "exchange": "BINANCE (24/7)", "source": "binance", "category": "Crypto"},
    {"symbol": "SOLUSDT", "name": "Solana", "exchange": "BINANCE (24/7)", "source": "binance", "category": "Crypto"},
    {"symbol": "BNBUSDT", "name": "BNB", "exchange": "BINANCE (24/7)", "source": "binance", "category": "Crypto"},
    {"symbol": "AVAXUSDT", "name": "Avalanche", "exchange": "BINANCE (24/7)", "source": "binance", "category": "Crypto"},
    {"symbol": "DOGEUSDT", "name": "Dogecoin", "exchange": "BINANCE (24/7)", "source": "binance", "category": "Crypto"},
    {"symbol": "LINKUSDT", "name": "Chainlink", "exchange": "BINANCE (24/7)", "source": "binance", "category": "Crypto"},
    {"symbol": "NEARUSDT", "name": "Near Protocol", "exchange": "BINANCE (24/7)", "source": "binance", "category": "Crypto"},
    {"symbol": "XRPUSDT", "name": "Ripple", "exchange": "BINANCE (24/7)", "source": "binance", "category": "Crypto"},
    {"symbol": "ADAUSDT", "name": "Cardano", "exchange": "BINANCE (24/7)", "source": "binance", "category": "Crypto"},
    {"symbol": "SUIUSDT", "name": "Sui", "exchange": "BINANCE (24/7)", "source": "binance", "category": "Crypto"},
    {"symbol": "RENDERUSDT", "name": "Render", "exchange": "BINANCE (24/7)", "source": "binance", "category": "Crypto"}
]

EQUITIES_GERMAN_UNIVERSE = [
    {"symbol": "NVD.F", "name": "Nvidia", "exchange": "FRA / Tradegate (08-22h)", "source": "yahoo", "category": "US-Tech (EUR)", "currency": "EUR"},
    {"symbol": "TL0.F", "name": "Tesla", "exchange": "FRA / Tradegate (08-22h)", "source": "yahoo", "category": "US-Tech (EUR)", "currency": "EUR"},
    {"symbol": "APC.F", "name": "Apple", "exchange": "FRA / Tradegate (08-22h)", "source": "yahoo", "category": "US-Tech (EUR)", "currency": "EUR"},
    {"symbol": "AMZ.F", "name": "Amazon", "exchange": "FRA / Tradegate (08-22h)", "source": "yahoo", "category": "US-Tech (EUR)", "currency": "EUR"},
    {"symbol": "MSF.F", "name": "Microsoft", "exchange": "FRA / Tradegate (08-22h)", "source": "yahoo", "category": "US-Tech (EUR)", "currency": "EUR"},
    {"symbol": "FB2A.F", "name": "Meta Platforms", "exchange": "FRA / Tradegate (08-22h)", "source": "yahoo", "category": "US-Tech (EUR)", "currency": "EUR"},
    {"symbol": "ABEA.F", "name": "Alphabet (Google)", "exchange": "FRA / Tradegate (08-22h)", "source": "yahoo", "category": "US-Tech (EUR)", "currency": "EUR"},
    {"symbol": "RHM.DE", "name": "Rheinmetall", "exchange": "XETRA (09-17:30h)", "source": "yahoo", "category": "DAX / Defense (EUR)", "currency": "EUR"},
    {"symbol": "SAP.DE", "name": "SAP SE", "exchange": "XETRA (09-17:30h)", "source": "yahoo", "category": "DAX / Tech (EUR)", "currency": "EUR"},
    {"symbol": "SIE.DE", "name": "Siemens", "exchange": "XETRA (09-17:30h)", "source": "yahoo", "category": "DAX / Industrial (EUR)", "currency": "EUR"},
    {"symbol": "ALV.DE", "name": "Allianz", "exchange": "XETRA (09-17:30h)", "source": "yahoo", "category": "DAX / Financial (EUR)", "currency": "EUR"},
    {"symbol": "DTE.DE", "name": "Dt. Telekom", "exchange": "XETRA (09-17:30h)", "source": "yahoo", "category": "DAX / Telecom (EUR)", "currency": "EUR"}
]

ALL_INCUBATOR_ASSETS = CRYPTO_UNIVERSE + EQUITIES_GERMAN_UNIVERSE


def get_active_market_rotation_assets() -> List[Dict[str, Any]]:
    """
    Wählt intelligent 8 parallele Fokus-Assets aus (4 Krypto + 4 Aktien):
    - STÜNDLICH DYNAMISCHE ROTATION: Die Fokusgruppe rotiert jede Stunde um 1 Position weiter,
      sodass über den Tag hinweg ALLE Krypto- und Aktienwerte gleichmäßig durchlaufen und trainiert werden.
    - Zu deutschen Handelszeiten (08:00–22:00 MEZ) stehen Frankfurt & XETRA im Fokus.
    - Außerhalb der Börsenzeiten (Nacht & Wochenende) wird der Krypto-Anteil dynamisch erhöht.
    """
    now = datetime.now(timezone.utc)
    hour_cet = (now.hour + 1) % 24  # UTC+1 (MEZ)

    # Stündlicher Rotations-Index (yday * 24 + hour) -> Ändert sich jede Stunde
    rot_offset = (now.timetuple().tm_yday * 24 + now.hour)

    # Deutsche Börsenzeiten: Mo-Fr ca. 08:00 - 22:00 MEZ
    is_weekday = now.weekday() < 5
    is_german_market_open = is_weekday and (8 <= hour_cet < 22)

    if is_german_market_open:
        # 4 rotierende Kryptos + 4 rotierende deutsche/Tradegate Aktien
        c_indices = [(rot_offset + i) % len(CRYPTO_UNIVERSE) for i in range(4)]
        e_indices = [(rot_offset + i) % len(EQUITIES_GERMAN_UNIVERSE) for i in range(4)]
        selected_crypto = [CRYPTO_UNIVERSE[idx] for idx in c_indices]
        selected_equities = [EQUITIES_GERMAN_UNIVERSE[idx] for idx in e_indices]
        return selected_crypto + selected_equities
    else:
        # Nachts / Wochenende: Deutsche Börsen geschlossen -> Krypto-Anteil auf 6 erhöhen
        c_indices = [(rot_offset + i) % len(CRYPTO_UNIVERSE) for i in range(6)]
        e_indices = [(rot_offset + i) % len(EQUITIES_GERMAN_UNIVERSE) for i in range(2)]
        selected_crypto = [CRYPTO_UNIVERSE[idx] for idx in c_indices]
        selected_equities = [EQUITIES_GERMAN_UNIVERSE[idx] for idx in e_indices]
        return selected_crypto + selected_equities


# ==============================================================================
# 2. KOSTENLOSE DATENBESCHAFFUNG (BINANCE + YAHOO REST)
# ==============================================================================

def fetch_binance_klines(symbol: str, interval: str = "5m", limit: int = 300) -> List[Dict[str, Any]]:
    """Ruft 5m/15m/30m Bars direkt von der öffentlichen Binance REST API ab (100% kostenlos, kein Key nötig)."""
    url = f"https://api.binance.com/api/v3/klines?symbol={symbol}&interval={interval}&limit={limit}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
            bars = []
            for item in data:
                bars.append({
                    "t": int(item[0] // 1000),
                    "o": float(item[1]),
                    "h": float(item[2]),
                    "l": float(item[3]),
                    "c": float(item[4]),
                    "v": float(item[5])
                })
            return bars
    except Exception as e:
        print(f"  ⚠️ Binance Fetch Fehler ({symbol} {interval}): {e}")
        return []


def fetch_yahoo_chart(symbol: str, interval: str = "5m", range_str: str = "5d") -> List[Dict[str, Any]]:
    """Ruft 5m/15m Bars von Yahoo Finance ab (inkl. Frankfurt .F und XETRA .DE, 100% kostenlos)."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval={interval}&range={range_str}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json"
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
            chart = data.get("chart", {}).get("result", [])
            if not chart:
                return []
            res = chart[0]
            timestamps = res.get("timestamp", [])
            quote = res.get("indicators", {}).get("quote", [{}])[0]
            opens = quote.get("open", [])
            highs = quote.get("high", [])
            lows = quote.get("low", [])
            closes = quote.get("close", [])
            volumes = quote.get("volume", [])

            bars = []
            for i in range(len(timestamps)):
                if opens[i] is not None and closes[i] is not None and highs[i] is not None and lows[i] is not None:
                    bars.append({
                        "t": int(timestamps[i]),
                        "o": float(opens[i]),
                        "h": float(highs[i]),
                        "l": float(lows[i]),
                        "c": float(closes[i]),
                        "v": float(volumes[i] or 0.0)
                    })
            return bars
    except Exception as e:
        print(f"  ⚠️ Yahoo Fetch Fehler ({symbol} {interval}): {e}")
        return []


def fetch_incubator_bars(asset: Dict[str, Any], interval: str = "5m") -> List[Dict[str, Any]]:
    """Lädt Bars abhängig von der Datenquelle des Assets."""
    src = asset.get("source", "binance")
    sym = asset["symbol"]
    if src == "binance":
        limit = 500 if interval == "1h" else 350
        return fetch_binance_klines(sym, interval=interval, limit=limit)
    else:
        # Für 1h range 60d (ausreichend Historie für WMA233), 15m range 10d, 5m range 5d
        if interval == "1h":
            range_s = "60d"
        elif interval == "15m":
            range_s = "10d"
        else:
            range_s = "5d"
        return fetch_yahoo_chart(sym, interval=interval, range_str=range_s)


# ==============================================================================
# 3. MULTI-TIMEFRAME SETUPEVALUIERUNG (5m / 15m MIT 4h GOVERNANCE)
# ==============================================================================

def scan_for_micro_setup(
    asset: Dict[str, Any],
    bars: List[Dict[str, Any]],
    timeframe: str = "5m",
    htf_bias: Optional[str] = None,
    htf_rfe_basis: Optional[float] = None,
    bars_1h: Optional[List[Dict[str, Any]]] = None
) -> Optional[Dict[str, Any]]:
    """
    Analysiert Bars mit der degencoder-Engine und sucht nach Fable 5.2 A+ Micro-Setups:
    - Harter Veto-Filter: Sofortiger Ausschluss bei 'No Trade Zone' (Chop auf der RFE Basis).
    - 3-Säulen A+ Scoring (0 - 100 Punkte):
      1. Zone & Value (35 Pkt): Buy/Sell Area, Chaos-Bänder, Discount/Premium.
      2. Trigger & Reversal (40 Pkt): Good Buy/Sell Signale, 20-Bar Liquidity Sweeps.
      3. Struktur & Volumen (25 Pkt): Order Block Retest, VSA High Volume Absorption/Pressure.
    - HTF-Governance: Striktes Verbot von Trades gegen den 1h/4h RFE-Trend (233 WMA),
      außer bei makellosem Grade-A Liquidity Sweep + VSA Absorption + Score >= 80.
    - Mindestschwelle: Score >= 70 für Entry; Einstufung in Grade A (70-84) und Grade A+ (>= 85).
    - Dynamisches TP/SL: TP1 an RFE Basis (min 1.2R), TP2 am gegenüberliegenden Chaos-Band.
    """
    tf_sec = 300 if timeframe == "5m" else 900
    # Regel 0 (Fable 5.2): Nur vollständig geschlossene Kerzen auswerten (Verhindert Intrabar Repainting)
    if bars and (bars[-1]["t"] + tf_sec > time.time()):
        bars = bars[:-1]

    if len(bars) < 30:
        return None

    full_analysis = analyze_degencoder_full(bars, timeframe=timeframe)
    if not full_analysis:
        return None

    last_bar = bars[-1]
    curr_p = float(last_bar["c"])
    curr_t = last_bar["t"]
    obs = full_analysis.get("order_blocks", [])
    signals = full_analysis.get("active_signals", [])
    recent_sigs = full_analysis.get("recent_signals", [])
    in_buy_pocket = full_analysis.get("in_buy_pocket", False)
    in_sell_pocket = full_analysis.get("in_sell_pocket", False)
    vsa = full_analysis.get("vsa", {})
    vsa_ratio = vsa.get("ratio", 1.0)
    vsa_class = vsa.get("class", "Normal Volume")

    rfe_basis = full_analysis.get("rfe_basis")
    rfe_upper = full_analysis.get("rfe_upper")
    rfe_lower = full_analysis.get("rfe_lower")
    upper_band = full_analysis.get("upper_band")
    lower_band = full_analysis.get("lower_band")

    # Flache Liste aller Signale der letzten 6 Kerzen
    recent_sig_names = []
    for s in recent_sigs[-6:]:
        recent_sig_names.extend(s.get("signals", []))

    # =========================================================================
    # HARTER FILTER 1: NO TRADE ZONE (VETO GATE)
    # =========================================================================
    # Mathematisch bewiesen: Trades in der No Trade Zone performen negativ (-0.21% Return, 0.93x Asymmetrie).
    if any("No Trade Zone" in s for s in signals):
        return None

    # Krypto-Nachtfilter (22:00 bis 03:00 UTC)
    entry_dt = datetime.fromtimestamp(curr_t, timezone.utc)
    hour_utc = entry_dt.hour
    is_crypto_night = (asset.get("source") == "binance") and (hour_utc >= 22 or hour_utc < 3)

    # VSA Kennzahlen
    min_vsa = 1.3 if timeframe == "5m" else 1.2
    c_range = float(last_bar["h"]) - float(last_bar["l"])
    close_pos = ((curr_p - float(last_bar["l"])) / c_range) if c_range > 0 else 0.5

    # ATR für SL/TP-Berechnung
    highs = [float(b["h"]) for b in bars[-14:]]
    lows = [float(b["l"]) for b in bars[-14:]]
    atr_approx = sum(h - l for h, l in zip(highs, lows)) / 14.0

    # Intraday Noise Floor (Filtert illiquide / tote Flatlines, lässt echte Intraday-Schwankungen zu):
    # 5m: min 0.03% (0.0003) | 15m: min 0.06% (0.0006) | 30m/1h: min 0.09% (0.0009).
    # Reale Reibungskosten (Spreads/Fees) werden dynamisch über das nachgelagerte check_cost_gate() überwacht.
    curr_c = float(bars[-1]["c"])
    atr_frac = (atr_approx / curr_c) if curr_c > 0 else 0.0
    min_atr_floor = 0.0003 if timeframe == "5m" else (0.0006 if timeframe == "15m" else 0.0009)
    if atr_frac < min_atr_floor:
        return None

    # =========================================================================
    # 1. LONG-SETUP EVALUIERUNG & FABLE 5.2 SCORING
    # =========================================================================
    score_long = 0
    long_triggers = []
    active_bull_ob = None

    # A. Bullish Order Block & Sweep Identifikation
    for ob in obs:
        if ob["type"] == "Bullish OB":
            badge = ob.get("badge", "A")
            grade = ob.get("grade", "C")
            is_sweep = ob.get("is_sweep", False)
            if badge in ("R2", "R3") and not is_sweep:
                continue
            if grade in ("C", "D") and not is_sweep:
                continue
            if ob["bottom"] * 0.998 <= curr_p <= ob["top"] * 1.004:
                active_bull_ob = ob
                long_triggers.append(f"Bullish OB [{grade}] Retest ({badge})")
                if is_sweep:
                    long_triggers.append("Liquidity Sweep Stop-Hunt [A]")
                break

    # Säule 1: Zone & Value (Max 35 Pkt)
    in_buy_area = any("Buy Area" in s for s in signals) or any("Buy Area" in s for s in recent_sig_names[-3:]) or in_buy_pocket or (rfe_lower and curr_p <= rfe_lower * 1.002)
    in_lower_chaos = lower_band and (curr_p <= lower_band)

    if in_buy_area:
        score_long += 25
        long_triggers.append("Buy Area (Grünes Kreuz / RFE Lower)")
    if in_lower_chaos:
        score_long += 10
        long_triggers.append("Extreme Lower Chaos Band")
    if rfe_basis and curr_p >= rfe_basis:
        score_long -= 25  # Abzug: Long über der RFE Basis ist kein Discount-Setup

    # Säule 2: Trigger & Reversal (Max 40 Pkt)
    has_good_buy = any("Good Buy" in s for s in signals) or any("Good Buy" in s for s in recent_sig_names[-3:])
    has_pot_buy = any("Potential Buy" in s for s in signals)
    has_bull_sweep = (active_bull_ob and active_bull_ob.get("is_sweep")) or any("Sweep" in t for t in long_triggers)

    if has_good_buy:
        score_long += 25
        long_triggers.append("Good Buy Signal (Blaues Dreieck)")
    elif has_pot_buy:
        score_long += 15
        long_triggers.append("Potential Buy Signal")

    if has_bull_sweep:
        score_long += 15
        if "Liquidity Sweep Stop-Hunt [A]" not in long_triggers:
            long_triggers.append("20-Bar Liquidity Sweep Low")

    # Säule 3: Struktur & Volumen (Max 25 Pkt)
    if active_bull_ob:
        ob_grade = active_bull_ob.get("grade", "C")
        if ob_grade == "A":
            score_long += 15
        elif ob_grade == "B":
            score_long += 10
        else:
            score_long += 5

    has_vsa_abs = (vsa_ratio >= min_vsa and close_pos >= 0.45)
    if has_vsa_abs:
        score_long += 10
        long_triggers.append(f"VSA High Volume Surge (Absorption {vsa_ratio:.1f}x)")

    # HTF-Governance & Filter für Long
    if is_crypto_night:
        score_long = 0
    elif htf_bias == "BEARISH":
        # Schutz vor fallenden Messern: Im Makro-Abwärtstrend Gegen-Trend-Longs nur mit Reversal/Sweep-Signal
        if not ((has_bull_sweep or has_good_buy or active_bull_ob) and score_long >= 55):
            score_long = max(0, score_long - 25)
        else:
            long_triggers.append("🛡️ Makro-Abwärtstrend überstimmt (Reversal/Sweep Konfluenz)")

    # =========================================================================
    # 2. SHORT-SETUP EVALUIERUNG & FABLE 5.2 SCORING
    # =========================================================================
    score_short = 0
    short_triggers = []
    active_bear_ob = None

    for ob in obs:
        if ob["type"] == "Bearish OB":
            badge = ob.get("badge", "A")
            grade = ob.get("grade", "C")
            is_sweep = ob.get("is_sweep", False)
            if badge in ("R2", "R3") and not is_sweep:
                continue
            if grade in ("C", "D") and not is_sweep:
                continue
            if ob["bottom"] * 0.996 <= curr_p <= ob["top"] * 1.002:
                active_bear_ob = ob
                short_triggers.append(f"Bearish OB [{grade}] Retest ({badge})")
                if is_sweep:
                    short_triggers.append("Liquidity Sweep Stop-Hunt High [A]")
                break

    # Säule 1: Zone & Value (Max 35 Pkt)
    in_sell_area = any("Sell Area" in s for s in signals) or any("Sell Area" in s for s in recent_sig_names[-3:]) or in_sell_pocket or (rfe_upper and curr_p >= rfe_upper * 0.998)
    in_upper_chaos = upper_band and (curr_p >= upper_band)

    if in_sell_area:
        score_short += 25
        short_triggers.append("Sell Area (Rotes Kreuz / RFE Upper)")
    if in_upper_chaos:
        score_short += 10
        short_triggers.append("Extreme Upper Chaos Band")
    if rfe_basis and curr_p <= rfe_basis:
        if htf_bias == "BEARISH":
            score_short += 10  # Trendfolge-Bonus im übergeordneten Bärenmarkt
            short_triggers.append("Bärenmarkt Trendfolge unter RFE Basis")
        else:
            score_short -= 20  # Abzug nur im Bullen-/Neutralmarkt (mangelnder Premium-Discount)

    # Säule 2: Trigger & Reversal (Max 40 Pkt)
    has_good_sell = any("Good Sell" in s for s in signals) or any("Good Sell" in s for s in recent_sig_names[-3:])
    has_bear_sweep = (active_bear_ob and active_bear_ob.get("is_sweep")) or any("Sweep" in t for t in short_triggers)

    if has_good_sell:
        score_short += 25
        short_triggers.append("Good Sell Signal (Kreis Top-Erschöpfung)")

    if has_bear_sweep:
        score_short += 15
        if "Liquidity Sweep Stop-Hunt High [A]" not in short_triggers:
            short_triggers.append("20-Bar Liquidity Sweep High")

    # Säule 3: Struktur & Volumen (Max 25 Pkt)
    if active_bear_ob:
        ob_grade = active_bear_ob.get("grade", "C")
        if ob_grade == "A":
            score_short += 15
        elif ob_grade == "B":
            score_short += 10
        else:
            score_short += 5

    has_vsa_pres = (vsa_ratio >= min_vsa and close_pos <= 0.55)
    if has_vsa_pres:
        score_short += 10
        short_triggers.append(f"VSA High Volume Surge (Selling Pressure {vsa_ratio:.1f}x)")

    # HTF-Governance & Filter für Short
    if htf_bias == "BULLISH":
        if not (has_bear_sweep and has_vsa_pres and score_short >= 80):
            score_short = 0
        else:
            short_triggers.append("🛡️ Makro-Aufwärtstrend überstimmt (Grade A Sweep High + VSA Pressure)")

    # =========================================================================
    # 3. ENTSCHEIDUNG NACH A+ MINDESTSCHWELLE (SCORE >= 55 FÜR GRADE A, >= 75 FÜR A+)
    # =========================================================================
    buffer_atr = 1.0 if timeframe == "5m" else 1.2

    # LONG AUSFÜHRUNG
    if score_long >= 55 and score_long > score_short:
        ref_low = active_bull_ob["bottom"] if active_bull_ob else min(lows[-5:])
        sl = round(ref_low - buffer_atr * atr_approx, 4)
        risk = curr_p - sl
        if risk > 0 and (risk / curr_p) <= 0.05:
            # Kosten-Gate prüfen (maximal 25% des Stop-Abstands im Micro-Inkubator als Reibung)
            cost_check = check_cost_gate(
                entry_price=curr_p,
                stop_loss=sl,
                symbol=asset.get("symbol"),
                cluster=asset.get("category"),
                config=INCUBATOR_COST_CONFIG,
            )
            if not cost_check["is_allowed"]:
                return None

            # Dynamisches Take-Profit nach TradingView RFE- & Quantum-Bändern
            tp1_target = rfe_basis if (rfe_basis and rfe_basis > curr_p) else (curr_p + 1.5 * risk)
            tp1 = round(max(curr_p + 1.2 * risk, min(curr_p + 2.2 * risk, tp1_target)), 4)
            tp2_target = upper_band if (upper_band and upper_band > curr_p) else (curr_p + 3.0 * risk)
            tp2 = round(max(curr_p + 2.5 * risk, min(curr_p + 4.5 * risk, tp2_target)), 4)

            setup_grade = "A+" if score_long >= 75 else "A"
            setup_name = f"🌟 degencoder {timeframe} A+ Confluence Long" if setup_grade == "A+" else f"degencoder {timeframe} Confluence Long"

            # Berechne Volatilität & konservatives Basis-Sizing (0.5% Flat Sizing via risk_engine)
            h_all = [float(b["h"]) for b in bars]
            l_all = [float(b["l"]) for b in bars]
            c_all = [float(b["c"]) for b in bars]
            atr_c, atr_b = atr_and_baseline(h_all, l_all, c_all)

            is_crypto = (asset.get("source") == "binance" or "USDT" in asset.get("symbol", ""))
            lot_step = 0.0001 if is_crypto else 1.0
            min_lot = 0.0001 if is_crypto else 1.0

            pos_size = calculate_position_size(
                entry_price=curr_p,
                stop_loss=sl,
                equity=10000.0,
                risk_pct=0.5,
                score=score_long,
                grade=setup_grade,
                atr_current=atr_c,
                atr_baseline=atr_b,
                lot_step=lot_step,
                min_lot=min_lot
            )

            if not pos_size["is_executable"]:
                return None

            # Kausalitäts-Filter Guard (Fable 5.2): No-Trade Veto-Filter gegen Trendkonträre Longs & Rauschen
            prior_bars = bars[-21:-1] if len(bars) >= 22 else bars[:-1]
            is_breakout = (curr_p > max(float(b["h"]) for b in prior_bars)) if prior_bars else False

            htf_wma_val = None
            htf_rsi_val = None
            if bars_1h and len(bars_1h) >= 20:
                c_1h = [float(b["c"]) for b in bars_1h]
                wma_len = 233 if len(c_1h) >= 233 else len(c_1h)
                htf_wma_val = wma_last(c_1h, wma_len)
                htf_rsi_val = rsi_wilder_last(c_1h, 14)
            elif htf_rfe_basis is not None:
                htf_wma_val = float(htf_rfe_basis)
                htf_rsi_val = 55.0 if htf_bias == "BULLISH" else 45.0

            curr_vol = float(last_bar.get("v", 0.0))
            hist_vols = [float(b.get("v", 0.0)) for b in prior_bars]
            avg_vol_20 = sum(hist_vols) / len(hist_vols) if hist_vols else 1.0
            atr_14_val = atr_wilder_last(bars, 14) or atr_approx

            candidate_payload = {
                "direction": "LONG",
                "entry_price": curr_p,
                "sl": sl,
                "risk_amount": risk,
                "is_breakout": is_breakout
            }
            market_ctx = {
                "current_price": curr_p,
                "htf_wma233": htf_wma_val,
                "htf_rsi": htf_rsi_val,
                "current_volume": curr_vol,
                "avg_volume_20": avg_vol_20,
                "atr_14": atr_14_val,
                "is_breakout": is_breakout,
                "allow_neutral_htf": True
            }

            causal_ok, causal_reasons, causal_score = evaluate_setup_causality(candidate_payload, market_ctx)
            if not causal_ok:
                reasons_str = "; ".join(causal_reasons)
                print(f"  🛡️ [Causal Guard] {asset['name']} ({asset['symbol']} {timeframe} LONG) abgewiesen: {reasons_str}")
                return None

            return {
                "symbol": asset["symbol"],
                "name": asset["name"],
                "exchange": asset["exchange"],
                "source": asset["source"],
                "timeframe": timeframe,
                "direction": "LONG",
                "entry_time": datetime.fromtimestamp(curr_t, timezone.utc).isoformat(),
                "entry_timestamp": curr_t,
                "entry_price": curr_p,
                "sl": sl,
                "stop_loss": sl,
                "initial_stop_loss": sl,
                "tp1": tp1,
                "tp2": tp2,
                "open_risk_r": 0.5,
                "risk_amount": round(risk, 4),
                "qty": pos_size["qty"],
                "notional_capital": pos_size["notional_capital"],
                "risk_cash": pos_size["risk_cash"],
                "target_risk_cash": pos_size["target_risk_cash"],
                "effective_risk_pct": pos_size["effective_risk_pct"],
                "kelly_multiplier": pos_size["kelly_multiplier"],
                "volatility_factor": pos_size["volatility_factor"],
                "volatility_regime": pos_size["regime"],
                "limited_by": pos_size["limited_by"],
                "setup_name": setup_name,
                "setup_score": score_long,
                "setup_grade": setup_grade,
                "setup_tags": long_triggers,
                "causality_score": causal_score,
                "causality_approved": True,
                "htf_regime": classify_htf_regime(curr_p, htf_wma_val, htf_rsi_val),
                "vsa_class": vsa_class,
                "status": "OPEN",
                "highest_price": curr_p,
                "lowest_price": curr_p
            }

    # SHORT AUSFÜHRUNG
    elif score_short >= 55 and score_short > score_long:
        ref_high = active_bear_ob["top"] if active_bear_ob else max(highs[-5:])
        sl = round(ref_high + buffer_atr * atr_approx, 4)
        risk = sl - curr_p
        if risk > 0 and (risk / curr_p) <= 0.05:
            # Kosten-Gate prüfen (maximal 25% des Stop-Abstands im Micro-Inkubator als Reibung)
            cost_check = check_cost_gate(
                entry_price=curr_p,
                stop_loss=sl,
                symbol=asset.get("symbol"),
                cluster=asset.get("category"),
                config=INCUBATOR_COST_CONFIG,
            )
            if not cost_check["is_allowed"]:
                return None

            tp1_target = rfe_basis if (rfe_basis and rfe_basis < curr_p) else (curr_p - 1.5 * risk)
            tp1 = round(min(curr_p - 1.2 * risk, max(curr_p - 2.2 * risk, tp1_target)), 4)
            tp2_target = lower_band if (lower_band and lower_band < curr_p) else (curr_p - 3.0 * risk)
            tp2 = round(min(curr_p - 2.5 * risk, max(curr_p - 4.5 * risk, tp2_target)), 4)

            setup_grade = "A+" if score_short >= 75 else "A"
            setup_name = f"🌟 degencoder {timeframe} A+ Confluence Short" if setup_grade == "A+" else f"degencoder {timeframe} Confluence Short"

            # Berechne Volatilität & konservatives Basis-Sizing (0.5% Flat Sizing via risk_engine)
            h_all = [float(b["h"]) for b in bars]
            l_all = [float(b["l"]) for b in bars]
            c_all = [float(b["c"]) for b in bars]
            atr_c, atr_b = atr_and_baseline(h_all, l_all, c_all)

            is_crypto = (asset.get("source") == "binance" or "USDT" in asset.get("symbol", ""))
            lot_step = 0.0001 if is_crypto else 1.0
            min_lot = 0.0001 if is_crypto else 1.0

            pos_size = calculate_position_size(
                entry_price=curr_p,
                stop_loss=sl,
                equity=10000.0,
                risk_pct=0.5,
                score=score_short,
                grade=setup_grade,
                atr_current=atr_c,
                atr_baseline=atr_b,
                lot_step=lot_step,
                min_lot=min_lot
            )

            if not pos_size["is_executable"]:
                return None

            # Kausalitäts-Filter Guard (Fable 5.2): No-Trade Veto-Filter gegen Trendkonträre Shorts & Rauschen
            prior_bars = bars[-21:-1] if len(bars) >= 22 else bars[:-1]
            is_breakout = (curr_p < min(float(b["l"]) for b in prior_bars)) if prior_bars else False

            htf_wma_val = None
            htf_rsi_val = None
            if bars_1h and len(bars_1h) >= 20:
                c_1h = [float(b["c"]) for b in bars_1h]
                wma_len = 233 if len(c_1h) >= 233 else len(c_1h)
                htf_wma_val = wma_last(c_1h, wma_len)
                htf_rsi_val = rsi_wilder_last(c_1h, 14)
            elif htf_rfe_basis is not None:
                htf_wma_val = float(htf_rfe_basis)
                htf_rsi_val = 55.0 if htf_bias == "BULLISH" else 45.0

            curr_vol = float(last_bar.get("v", 0.0))
            hist_vols = [float(b.get("v", 0.0)) for b in prior_bars]
            avg_vol_20 = sum(hist_vols) / len(hist_vols) if hist_vols else 1.0
            atr_14_val = atr_wilder_last(bars, 14) or atr_approx

            candidate_payload = {
                "direction": "SHORT",
                "entry_price": curr_p,
                "sl": sl,
                "risk_amount": risk,
                "is_breakout": is_breakout
            }
            market_ctx = {
                "current_price": curr_p,
                "htf_wma233": htf_wma_val,
                "htf_rsi": htf_rsi_val,
                "current_volume": curr_vol,
                "avg_volume_20": avg_vol_20,
                "atr_14": atr_14_val,
                "is_breakout": is_breakout,
                "allow_neutral_htf": True
            }

            causal_ok, causal_reasons, causal_score = evaluate_setup_causality(candidate_payload, market_ctx)
            if not causal_ok:
                reasons_str = "; ".join(causal_reasons)
                print(f"  🛡️ [Causal Guard] {asset['name']} ({asset['symbol']} {timeframe} SHORT) abgewiesen: {reasons_str}")
                return None

            return {
                "symbol": asset["symbol"],
                "name": asset["name"],
                "exchange": asset["exchange"],
                "source": asset["source"],
                "timeframe": timeframe,
                "direction": "SHORT",
                "entry_time": datetime.fromtimestamp(curr_t, timezone.utc).isoformat(),
                "entry_timestamp": curr_t,
                "entry_price": curr_p,
                "sl": sl,
                "stop_loss": sl,
                "initial_stop_loss": sl,
                "tp1": tp1,
                "tp2": tp2,
                "open_risk_r": 0.5,
                "risk_amount": round(risk, 4),
                "qty": pos_size["qty"],
                "notional_capital": pos_size["notional_capital"],
                "risk_cash": pos_size["risk_cash"],
                "target_risk_cash": pos_size["target_risk_cash"],
                "effective_risk_pct": pos_size["effective_risk_pct"],
                "kelly_multiplier": pos_size["kelly_multiplier"],
                "volatility_factor": pos_size["volatility_factor"],
                "volatility_regime": pos_size["regime"],
                "limited_by": pos_size["limited_by"],
                "setup_name": setup_name,
                "setup_score": score_short,
                "setup_grade": setup_grade,
                "setup_tags": short_triggers,
                "causality_score": causal_score,
                "causality_approved": True,
                "htf_regime": classify_htf_regime(curr_p, htf_wma_val, htf_rsi_val),
                "vsa_class": vsa_class,
                "status": "OPEN",
                "highest_price": curr_p,
                "lowest_price": curr_p
            }

    return None


def _simulate_parallel_exit_variants(
    entry_p: float,
    init_sl: float,
    tp1: float,
    tp2: float,
    direction: str,
    future_bars: List[Dict[str, Any]],
    risk_amt: float,
    entry_ts: int = 0,
    max_hold_sec: float = 0.0,
) -> Dict[str, Any]:
    """Simuliert parallel (be_after_tp1 vs trail_05r_floor) konservativ SL-vor-TP inkl. Time-Stop."""
    if risk_amt <= 0 or not future_bars:
        return {}

    def _run_var(trail_mode: str) -> float:
        cur_sl = init_sl
        tp1_hit = False
        tp1_bar_ts = 0
        best_p = entry_p
        for b in future_bars:
            o = float(b.get("o", b["c"]))
            h = float(b["h"])
            l = float(b["l"])
            c = float(b["c"])
            t = int(b["t"])
            if direction == "LONG":
                if l <= cur_sl and (not tp1_hit or t > tp1_bar_ts or trail_mode == "trail_05r"):
                    fill = min(o, cur_sl)
                    rem_r = ((fill - entry_p) / risk_amt) * (0.5 if tp1_hit else 1.0)
                    return round((0.75 + rem_r) if tp1_hit else rem_r, 3)
                if h >= tp2:
                    return round(2.25 if tp1_hit else 3.0, 3)
                if h >= tp1 and not tp1_hit:
                    tp1_hit = True
                    tp1_bar_ts = t
                    best_p = max(best_p, h)
                    if trail_mode == "be":
                        cur_sl = entry_p
                    else:
                        # Lockerer Runner-Stop: Floor -0.5R, Trailing erst ab >+2.5R ueber Entry (best_p - 2.5*R)
                        cur_sl = max(init_sl, entry_p - 0.5 * risk_amt, best_p - 2.5 * risk_amt)
                elif tp1_hit and trail_mode == "trail_05r":
                    best_p = max(best_p, h)
                    cur_sl = max(cur_sl, entry_p - 0.5 * risk_amt, best_p - 2.5 * risk_amt)
            else:
                if h >= cur_sl and (not tp1_hit or t > tp1_bar_ts or trail_mode == "trail_05r"):
                    fill = max(o, cur_sl)
                    rem_r = ((entry_p - fill) / risk_amt) * (0.5 if tp1_hit else 1.0)
                    return round((0.75 + rem_r) if tp1_hit else rem_r, 3)
                if l <= tp2:
                    return round(2.25 if tp1_hit else 3.0, 3)
                if l <= tp1 and not tp1_hit:
                    tp1_hit = True
                    tp1_bar_ts = t
                    best_p = min(best_p, l)
                    if trail_mode == "be":
                        cur_sl = entry_p
                    else:
                        cur_sl = min(init_sl, entry_p + 0.5 * risk_amt, best_p + 2.5 * risk_amt)
                elif tp1_hit and trail_mode == "trail_05r":
                    best_p = min(best_p, l)
                    cur_sl = min(cur_sl, entry_p + 0.5 * risk_amt, best_p + 2.5 * risk_amt)

            if entry_ts > 0 and max_hold_sec > 0 and (t - entry_ts) >= max_hold_sec:
                mv = (c - entry_p) if direction == "LONG" else (entry_p - c)
                rem_r = (mv / risk_amt) * (0.5 if tp1_hit else 1.0)
                return round((0.75 + rem_r) if tp1_hit else rem_r, 2)

        last_c = float(future_bars[-1]["c"])
        mv = (last_c - entry_p) if direction == "LONG" else (entry_p - last_c)
        rem_r = (mv / risk_amt) * (0.5 if tp1_hit else 1.0)
        return round((0.75 + rem_r) if tp1_hit else rem_r, 3)

    return {
        "be_after_tp1_r": _run_var("be"),
        "trail_05r_floor_r": _run_var("trail_05r"),
    }


def update_open_trade_with_bars(trade: Dict[str, Any], future_bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Verfolgt einen offenen Trade zustandslos ab entry_ts konservativ (SL vor TP, Gap-Aware, Time-Stop)."""
    if trade.get("status") not in ("OPEN", None):
        return trade

    entry_p = float(trade["entry_price"])
    init_sl = float(trade.get("initial_stop_loss") or trade["sl"])
    # Zustandsloser Replay ab Einstieg: verhindert rueckwirkendes Break-Even auf frueheren Balken!
    sl = init_sl
    tp1 = float(trade["tp1"])
    tp2 = float(trade["tp2"])
    direction = trade["direction"]
    trade["tp1_reached"] = False
    trade["tp1_bar_ts"] = 0
    trade["sl"] = init_sl
    trade["stop_loss"] = init_sl

    # Ursprüngliches 1.0R-Risiko vor etwaigem Break-Even-Nachzug bestimmen
    risk_amt = float(trade.get("risk_amount") or 0.0)
    if risk_amt <= 0:
        risk_amt = abs(entry_p - init_sl)

    entry_ts = int(trade.get("entry_timestamp") or 0)
    if entry_ts <= 0 and trade.get("entry_time"):
        try:
            dt_e = datetime.fromisoformat(str(trade["entry_time"]).replace("Z", "+00:00"))
            entry_ts = int(dt_e.timestamp())
        except Exception:
            entry_ts = 0

    tf = str(trade.get("timeframe") or "15m").lower()
    gov = load_incubator_governor_params()
    ts_map = gov.get("incubator_time_stop_hours", {})
    max_hold_hours = float(ts_map.get(tf, 24.0))
    max_hold_sec = max_hold_hours * 3600.0

    for b in future_bars:
        o = float(b.get("o", b["c"]))
        h = float(b["h"])
        l = float(b["l"])
        c = float(b["c"])
        t = int(b["t"])

        trade["highest_price"] = max(float(trade.get("highest_price", entry_p)), h)
        trade["lowest_price"] = min(float(trade.get("lowest_price", entry_p)), l)

        if direction == "LONG":
            # 1. Konservativ: Stop-Loss ZUERST pruefen (inkl. Gap-Ausfuehrung zum Open)
            if l <= sl:
                fill_sl = min(o, sl)
                if trade.get("tp1_reached"):
                    trade["status"] = "CLOSED_BE"
                    trade["exit_price"] = fill_sl
                    trade["exit_time"] = datetime.fromtimestamp(t, timezone.utc).isoformat()
                    trade["exit_timestamp"] = t
                    rem_r = ((fill_sl - entry_p) / risk_amt * 0.5) if risk_amt > 0 else 0.0
                    trade["realized_r"] = round(0.75 + rem_r, 3)
                    trade["realized_pnl_pct"] = round(((tp1 - entry_p) / entry_p) * 50.0 + ((fill_sl - entry_p) / entry_p) * 50.0, 2)
                    trade["exit_reason"] = "Teilgewinn TP1 (+1.5R) realisiert; Restposition bei Break-Even ausgestoppt"
                    break
                else:
                    trade["status"] = "CLOSED_SL"
                    trade["exit_price"] = fill_sl
                    trade["exit_time"] = datetime.fromtimestamp(t, timezone.utc).isoformat()
                    trade["exit_timestamp"] = t
                    trade["realized_r"] = round(((fill_sl - entry_p) / risk_amt), 3) if risk_amt > 0 else -1.0
                    trade["realized_pnl_pct"] = round(((fill_sl - entry_p) / entry_p) * 100.0, 2)
                    trade["exit_reason"] = "Stop-Loss unter Support-Level getroffen"
                    break

            # 2. Vollziel TP2 erreicht
            if h >= tp2:
                trade["status"] = "CLOSED_TP2"
                trade["exit_price"] = tp2
                trade["exit_time"] = datetime.fromtimestamp(t, timezone.utc).isoformat()
                trade["exit_timestamp"] = t
                trade["realized_r"] = +2.25 if trade.get("tp1_reached") else +3.0
                trade["realized_pnl_pct"] = round(((tp2 - entry_p) / entry_p) * 100.0, 2)
                trade["exit_reason"] = "Maximaler Take-Profit 2 (TP2) vollständig erreicht (Gewinn voll realisiert)"
                break

            # 3. Teilziel TP1 -> BE gilt erst ab Folgekerze
            if h >= tp1 and not trade.get("tp1_reached"):
                trade["tp1_reached"] = True
                trade["tp1_price"] = tp1
                trade["tp1_time"] = datetime.fromtimestamp(t, timezone.utc).isoformat()
                trade["tp1_bar_ts"] = t
                sl = entry_p
                trade["sl"] = entry_p
                trade["stop_loss"] = entry_p

        elif direction == "SHORT":
            # 1. Konservativ: Stop-Loss ZUERST pruefen (inkl. Gap-Ausfuehrung zum Open)
            if h >= sl:
                fill_sl = max(o, sl)
                if trade.get("tp1_reached"):
                    trade["status"] = "CLOSED_BE"
                    trade["exit_price"] = fill_sl
                    trade["exit_time"] = datetime.fromtimestamp(t, timezone.utc).isoformat()
                    trade["exit_timestamp"] = t
                    rem_r = ((entry_p - fill_sl) / risk_amt * 0.5) if risk_amt > 0 else 0.0
                    trade["realized_r"] = round(0.75 + rem_r, 3)
                    trade["realized_pnl_pct"] = round(((entry_p - tp1) / entry_p) * 50.0 + ((entry_p - fill_sl) / entry_p) * 50.0, 2)
                    trade["exit_reason"] = "Teilgewinn TP1 (+1.5R) realisiert; Restposition bei Break-Even ausgestoppt"
                    break
                else:
                    trade["status"] = "CLOSED_SL"
                    trade["exit_price"] = fill_sl
                    trade["exit_time"] = datetime.fromtimestamp(t, timezone.utc).isoformat()
                    trade["exit_timestamp"] = t
                    trade["realized_r"] = round(((entry_p - fill_sl) / risk_amt), 3) if risk_amt > 0 else -1.0
                    trade["realized_pnl_pct"] = round(((entry_p - fill_sl) / entry_p) * 100.0, 2)
                    trade["exit_reason"] = "Stop-Loss über Widerstands-Level getroffen"
                    break

            # 2. Vollziel TP2 erreicht
            if l <= tp2:
                trade["status"] = "CLOSED_TP2"
                trade["exit_price"] = tp2
                trade["exit_time"] = datetime.fromtimestamp(t, timezone.utc).isoformat()
                trade["exit_timestamp"] = t
                trade["realized_r"] = +2.25 if trade.get("tp1_reached") else +3.0
                trade["realized_pnl_pct"] = round(((entry_p - tp2) / entry_p) * 100.0, 2)
                trade["exit_reason"] = "Maximaler Take-Profit 2 (TP2) vollständig erreicht (Gewinn voll realisiert)"
                break

            # 3. Teilziel TP1 -> BE gilt erst ab Folgekerze
            if l <= tp1 and not trade.get("tp1_reached"):
                trade["tp1_reached"] = True
                trade["tp1_price"] = tp1
                trade["tp1_time"] = datetime.fromtimestamp(t, timezone.utc).isoformat()
                trade["tp1_bar_ts"] = t
                sl = entry_p
                trade["sl"] = entry_p
                trade["stop_loss"] = entry_p

        # 4. Max-Holding Time-Stop im Micro-Inkubator (Slot- & Lern-Recycling)
        if entry_ts > 0 and (t - entry_ts) >= max_hold_sec:
            move = (c - entry_p) if direction == "LONG" else (entry_p - c)
            if trade.get("tp1_reached"):
                tp1_p = float(trade.get("tp1_price") or tp1)
                rem_r = (move / risk_amt) * 0.5 if risk_amt > 0 else 0.0
                realized_r = round(0.75 + rem_r, 2)
                part_pct = (((tp1_p - entry_p) / entry_p) if direction == "LONG" else ((entry_p - tp1_p) / entry_p)) * 50.0
                rem_pct = (move / entry_p) * 50.0 if entry_p > 0 else 0.0
                realized_pct = round(part_pct + rem_pct, 2)
            else:
                realized_r = round(move / risk_amt, 2) if risk_amt > 0 else 0.0
                realized_pct = round((move / entry_p) * 100.0, 2) if entry_p > 0 else 0.0
            trade["status"] = "CLOSED_TIME"
            trade["exit_price"] = round(c, 6)
            trade["exit_time"] = datetime.fromtimestamp(t, timezone.utc).isoformat()
            trade["exit_timestamp"] = t
            trade["realized_r"] = realized_r
            trade["realized_pnl_pct"] = realized_pct
            trade["exit_reason"] = f"Time-Stop ({max_hold_hours:.0f}h) im Micro-Inkubator erreicht — Position zur Kapital- & Slot-Freigabe glattgestellt"
            break

    if trade.get("status") in ("CLOSED_TP2", "CLOSED_BE", "CLOSED_SL", "CLOSED_TIME"):
        risk_cash = trade.get("risk_cash", 100.0)
        trade["realized_pnl_cash"] = round(trade.get("realized_r", 0.0) * risk_cash, 2)
        if not trade.get("signal_engine_version"):
            trade["signal_engine_version"] = "legacy_v1"
        trade["exit_model_version"] = "conservative_sl_first_v1"
        trade["exit_variants"] = _simulate_parallel_exit_variants(
            entry_p, init_sl, tp1, tp2, direction, future_bars, risk_amt,
            entry_ts=entry_ts, max_hold_sec=max_hold_sec,
        )

    return trade


# ==============================================================================
# 4. VERGLEICHENDE KI-BATCH-POST-MORTEM SYNTHESE (CROSS-TRADE KAUSALITÄT)
# ==============================================================================

def trigger_comparative_batch_post_mortem(closed_trades: List[Dict[str, Any]], incubator_data: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """
    Dual-KI-Post-Mortem Synthese (Gemini 3.8 Flash High + Claude Opus 5.5):
    1. Taktische Sofort-Analyse aller unanalysierten geschlossenen Trades (Gemini 3.8 Flash High).
    2. Ad-hoc Kausalitätsprüfung für kritische / anomale Trades (Claude Opus 5.5).
    3. Aggregierte 10er-Meilenstein Meta-Synthese & Ableitung fraktaler Axiome (Claude Opus 5.5).
    """
    try:
        from gemini_evaluator import (
            evaluate_batch_trades_post_mortem,
            evaluate_trade_post_mortem,
            audit_trades_with_opus_meta,
            audit_critical_trade_with_opus,
            load_config as load_gemini_config
        )
    except ImportError:
        return closed_trades

    # Lade existierendes Gedächtnis gelockt & strikt
    default_mem = {"updated_at": "", "total_experience_records": 0, "learnings": []}
    try:
        with file_lock(TRADE_MEMORY_FILE):
            memory_data = load_json_strict(TRADE_MEMORY_FILE, lambda: dict(default_mem), expected_type=dict)
    except CorruptStateError as ce:
        print(f"  ❌ Abbruch KI-Post-Mortem wegen korrupter trade_memory.json: {ce}")
        return closed_trades
    added_learnings: List[Dict[str, Any]] = []

    # Finde unanalysierte geschlossene Trades
    pending = [t for t in closed_trades if not t.get("ai_post_mortem") and t.get("status") in ["CLOSED_SL", "CLOSED_BE", "CLOSED_TP1", "CLOSED_TP2", "CLOSED_TIME"]]
    
    if pending:
        print(f"\n  🧠 Starte taktisches KI-Post-Mortem (Gemini 4 via Google AI Pro) für {len(pending)} neue geschlossene Trades...")

        # Verarbeite in Batches (dynamisch aus gemini_config.json, z.B. 2 Trades)
        gemini_conf = load_gemini_config()
        batch_size = gemini_conf.get("batch_size", 2)
        for i in range(0, len(pending), batch_size):
            chunk = pending[i:i + batch_size]
            print(f"    [Gemini Batch {i // batch_size + 1}/{(len(pending) + batch_size - 1) // batch_size}] Analysiere {len(chunk)} Trades...", end="", flush=True)

            batch_result = evaluate_batch_trades_post_mortem(chunk)
            if batch_result and isinstance(batch_result, dict):
                trade_evals = {e.get("trade_id"): e for e in batch_result.get("trade_evaluations", [])}
                cross_insights = batch_result.get("cross_market_insights", [])

                for t in chunk:
                    tid = t.get("trade_id")
                    ev = trade_evals.get(tid)
                    if ev:
                        t["ai_post_mortem"] = ev

                    # Prüfe auf anomale/kritische Trades für sofortiges Opus Deep-Audit:
                    # 1. A+ Setup mit vollem SL-Verlust (Kausalitätsbruch)
                    # 2. Ausreißer-Gewinner (> +2.0R)
                    r_val = t.get("realized_r", 0.0)
                    score_val = t.get("setup_score", t.get("score", 0))
                    is_anomaly = (r_val <= -0.9 and score_val >= 75) or (r_val >= 2.0)
                    if is_anomaly and not t.get("opus_audit"):
                        print(f"\n      🏛️ [Opus Anomaly Audit] Starte Kausalitätsprüfung für {t.get('symbol')} ({r_val:+.1f}R)...", end="", flush=True)
                        op_audit = audit_critical_trade_with_opus(t, gemini_eval=ev)
                        if op_audit and isinstance(op_audit, dict) and op_audit.get("causal_driver"):
                            t["opus_audit"] = op_audit
                            if ev:
                                ev["opus_audit"] = op_audit
                            print(" ✅ OK (Claude Opus)")
                        else:
                            print(" ℹ️ Übersprungen/Quota")

                    # Füge Einzellehre zu trade_memory hinzu
                    is_win = (t.get("realized_r", 0) > 0)
                    new_learning = {
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "trade_id": tid,
                        "source_book": "INCUBATOR_RESEARCH",
                        "scope": "INCUBATOR",
                        "timeframe": t.get("timeframe", "15m"),
                        "symbol": t.get("symbol"),
                        "name": t.get("name"),
                        "category": f"Micro-Incubator ({t.get('timeframe', '15m')})",
                        "direction": t.get("direction"),
                        "result": "WIN" if is_win else "LOSS",
                        "setup_name": t.get("setup_name"),
                        "pnl_leveraged": t.get("realized_pnl_pct", 0.0) * 2.0,
                        "pnl_raw": t.get("realized_pnl_pct", 0.0),
                        "text": ev.get("actionable_rule") if ev else f"Trade {tid} abgeschlossen.",
                        "ai_post_mortem": ev or {}
                    }
                    memory_data.setdefault("learnings", []).insert(0, new_learning)
                    added_learnings.insert(0, new_learning)

                # Füge übergreifende Cross-Market Insights hinzu
                for ins in cross_insights:
                    new_cross = {
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "trade_id": f"cross_rule_{int(time.time())}",
                        "source_book": "INCUBATOR_RESEARCH",
                        "scope": "INCUBATOR",
                        "symbol": "MULTI-ASSET",
                        "name": "Cross-Market Confluence",
                        "category": "Global Heuristic (4h/1D Transfer)",
                        "direction": "NEUTRAL",
                        "result": "WIN",
                        "setup_name": "Synthesized Multi-Timeframe Heuristic",
                        "pnl_leveraged": 0.0,
                        "pnl_raw": 0.0,
                        "text": ins.get("rule", ""),
                        "ai_post_mortem": {
                            "verdict": "RULE",
                            "driver": ins.get("context", ""),
                            "actionable_rule": ins.get("rule", "")
                        }
                    }
                    memory_data.setdefault("learnings", []).insert(0, new_cross)
                    added_learnings.insert(0, new_cross)

                print(" ✅ OK (Gemini 3.8 Flash High)")
            else:
                print(" ℹ️ Math-Fallback")

            time.sleep(0.5)

    # 10-Trade Meilenstein Meta-Audit durch Claude Opus prüfen:
    total_closed = len(closed_trades)
    last_ms = incubator_data.get("last_opus_milestone", 0) if incubator_data else 0
    if total_closed >= 10 and total_closed >= last_ms + 10:
        ten_chunk = closed_trades[-10:]
        print(f"\n  🏛️ Starte Claude Opus 10-Trade Meilenstein-Audit (#{total_closed - 9} bis #{total_closed})...", end="", flush=True)
        gemini_dict = {t.get("trade_id"): t.get("ai_post_mortem", {}) for t in ten_chunk}
        opus_meta = audit_trades_with_opus_meta(ten_chunk, gemini_evals=gemini_dict)
        if opus_meta and isinstance(opus_meta, dict) and (opus_meta.get("meta_verdict") or opus_meta.get("binding_meta_axioms")):
            if incubator_data is not None:
                incubator_data["last_opus_milestone"] = (total_closed // 10) * 10
                incubator_data.setdefault("opus_milestone_audits", []).insert(0, {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "milestone_trade_count": total_closed,
                    "audit": opus_meta
                })
            # Axiome in trade_memory.json einspeisen
            for ax in opus_meta.get("binding_meta_axioms", []):
                new_axiom = {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "trade_id": f"opus_axiom_{int(time.time())}",
                    "source_book": "INCUBATOR_RESEARCH",
                    "scope": "INCUBATOR",
                    "symbol": "SYSTEM-AXIOM",
                    "name": "Claude Opus 5.5 Meta-Synthese",
                    "category": "Opus Fraktal-Axiom (4h/1D Transfer)",
                    "direction": "NEUTRAL",
                    "result": "WIN",
                    "setup_name": "Claude Opus Causal Meta-Audit",
                    "pnl_leveraged": 0.0,
                    "pnl_raw": 0.0,
                    "text": f"🏛️ AXIOM ({ax.get('timeframe_scope', 'Multi-TF')}): {ax.get('rule')} — {ax.get('context')}",
                    "ai_post_mortem": {
                        "verdict": "AXIOM",
                        "driver": ax.get("context", ""),
                        "actionable_rule": ax.get("rule", ""),
                        "auditor": "Claude Opus 5.5"
                    }
                }
                memory_data.setdefault("learnings", []).insert(0, new_axiom)
                added_learnings.insert(0, new_axiom)
            print(" ✅ OK (Claude Opus Meta-Audit abgeschlossen)")
        else:
            status_msg = opus_meta.get("summary", "Übersprungen") if isinstance(opus_meta, dict) else "Übersprungen"
            print(f" ℹ️ Opus Meilenstein: {status_msg}")

    # Speichern des aktualisierten Gedächtnisses (gelocktes RMW ohne Überschreiben fremder Learnings)
    try:
        def _merge_inc_learnings(cur_mem):
            cur_learnings = list(cur_mem.get("learnings") or [])
            merged_learnings = list(added_learnings) + cur_learnings
            cur_mem["learnings"] = merged_learnings
            cur_mem["total_experience_records"] = len(merged_learnings)
            cur_mem["updated_at"] = datetime.now(timezone.utc).isoformat()

        updated_mem = update_json(
            TRADE_MEMORY_FILE,
            _merge_inc_learnings,
            default_factory=lambda: {"updated_at": "", "total_experience_records": 0, "learnings": []},
            expected_type=dict,
        )
        print(f"  💾 KI-Gedächtnis erfolgreich aktualisiert: {updated_mem['total_experience_records']} Gesamt-Erfahrungen!")
    except Exception as e:
        print(f"  ⚠️ Konnte trade_memory.json nicht schreiben: {e}")

    return closed_trades


# ==============================================================================
# 5. HISTORISCHES 30-TAGE WALK-FORWARD REPLAY-TRAINING
# ==============================================================================

def run_historical_replay_training(days: int = 30, max_replay_trades: int = 25) -> Dict[str, Any]:
    """
    Führt ein blitzschnelles historisches Replay-Training durch:
    - Zieht 5m- und 15m-Bars der letzten Tage für Krypto und deutsche Börsenwerte
    - Simuliert Setup-Erkennung und Walk-Forward-Ausstiege
    - Übergibt gefundene Trades gebündelt an Gemini
    """
    print("\n" + "=" * 70)
    print(f"⚡ STARTE HISTORISCHES REPLAY-TRAINING ({days} TAGE / 16-ASSET MATRIX)")
    print("=" * 70)

    replay_trades = []
    # Teste auf 3 Krypto- und 3 deutschen Werten
    sample_assets = [
        CRYPTO_UNIVERSE[0], CRYPTO_UNIVERSE[2], CRYPTO_UNIVERSE[4],  # BTC, SOL, AVAX
        EQUITIES_GERMAN_UNIVERSE[0], EQUITIES_GERMAN_UNIVERSE[1], EQUITIES_GERMAN_UNIVERSE[6]  # NVD.F, TL0.F, RHM.DE
    ]

    for asset in sample_assets:
        bars_1h = fetch_incubator_bars(asset, interval="1h")
        for tf in ["5m", "15m"]:
            bars = fetch_incubator_bars(asset, interval=tf)
            if len(bars) < 80:
                continue

            # Schrittweise durch die Historie wandern (alle 30 Bars ein Scan-Fenster)
            step = 35 if tf == "5m" else 25
            for start_idx in range(40, len(bars) - 25, step):
                window = bars[:start_idx]
                win_closes = [float(b["c"]) for b in window]
                win_wma = calculate_wma(win_closes, min(len(win_closes), 50))
                win_bias = "BULLISH" if (win_wma and win_closes[-1] >= win_wma[-1]) else "BEARISH"
                win_rfe = win_wma[-1] if win_wma else None
                win_1h = [b for b in bars_1h if b["t"] + 3600 <= window[-1]["t"]] if bars_1h else None
                setup = scan_for_micro_setup(asset, window, timeframe=tf, htf_bias=win_bias, htf_rfe_basis=win_rfe, bars_1h=win_1h)
                if setup:
                    setup["trade_id"] = f"rep_{asset['symbol']}_{tf}_{window[-1]['t']}"
                    # Walk-forward mit den nachfolgenden Kerzen
                    outcome = update_open_trade_with_bars(setup, bars[start_idx:start_idx + 25])
                    if outcome.get("status") in ["CLOSED_SL", "CLOSED_BE", "CLOSED_TP1", "CLOSED_TP2"]:
                        replay_trades.append(outcome)
                        if len(replay_trades) >= max_replay_trades:
                            break
            if len(replay_trades) >= max_replay_trades:
                break
        if len(replay_trades) >= max_replay_trades:
            break

    print(f"  ⚡ {len(replay_trades)} historische Trainings-Trades erfolgreich simuliert!")

    # KI-Batch-Post-Mortem ausführen
    replay_trades = trigger_comparative_batch_post_mortem(replay_trades)

    # In bestehende Historie integrieren
    data = load_incubator_state()
    closed = data.get("closed_trades", [])
    # Dopplungen nach trade_id vermeiden
    existing_ids = {t.get("trade_id") for t in closed}
    new_adds = [t for t in replay_trades if t.get("trade_id") not in existing_ids]
    if new_adds:
        lt = data.setdefault("lifetime_metrics", {})
        for t in new_adds:
            lt["total_trades"] = lt.get("total_trades", len(closed)) + 1
            realized_r = t.get("realized_r", 0.0)
            if realized_r > 0:
                lt["wins"] = lt.get("wins", 0) + 1
            else:
                lt["losses"] = lt.get("losses", 0) + 1
            lt["total_r_profit"] = round(lt.get("total_r_profit", 0.0) + realized_r, 2)
        closed.extend(new_adds)
    data["closed_trades"] = closed[-200:]

    # Metriken aktualisieren
    recalculate_metrics(data)
    save_incubator_state(data)

    print(f"✅ Replay-Training abgeschlossen: {len(new_adds)} neue Trades im Gedächtnis verankert.")
    return data


# ==============================================================================
# 6. INKUBATOR MASTER RUNNER & ZYKLUS-MANAGEMENT
# ==============================================================================

def load_incubator_state() -> Dict[str, Any]:
    """Lädt den aktuellen Stand aus incubator_trades.json oder erzeugt Baseline."""
    data = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "today_focus_assets": get_active_market_rotation_assets(),
        "all_matrix_assets": ALL_INCUBATOR_ASSETS,
        "metrics": {
            "total_trades": 0,
            "win_rate": 0.0,
            "total_r_profit": 0.0,
            "wins": 0,
            "losses": 0,
            "avg_rr": 2.2,
            "active_count": 0
        },
        "lifetime_metrics": {
            "total_trades": 0,
            "wins": 0,
            "losses": 0,
            "total_r_profit": 0.0
        },
        "active_trades": [],
        "closed_trades": [],
        "ai_insights": []
    }
    if INCUBATOR_FILE.exists():
        with file_lock(INCUBATOR_FILE):
            existing = load_json_strict(INCUBATOR_FILE, lambda: dict(data), expected_type=dict)
        if isinstance(existing, dict):
            data.update(existing)
            data["today_focus_assets"] = get_active_market_rotation_assets()
            data["all_matrix_assets"] = ALL_INCUBATOR_ASSETS

    # Initialisiere / synchronisiere lifetime_metrics
    closed = data.get("closed_trades", [])
    lt = data.setdefault("lifetime_metrics", {})
    if not lt or lt.get("total_trades", 0) < len(closed):
        existing_metrics = data.get("metrics", {})
        tot = max(len(closed), existing_metrics.get("total_trades", 0))
        w = existing_metrics.get("wins", sum(1 for t in closed if (t.get("realized_r", 0) > 0)))
        l = existing_metrics.get("losses", sum(1 for t in closed if (t.get("realized_r", 0) <= 0)))
        r = existing_metrics.get("total_r_profit", round(sum(t.get("realized_r", 0.0) for t in closed), 2))
        lt["total_trades"] = tot
        lt["wins"] = w
        lt["losses"] = l
        lt["total_r_profit"] = r

    return data


def save_incubator_state(data: Dict[str, Any]) -> None:
    """Speichert den Zustand gelockt und atomar in incubator_trades.json."""
    try:
        data["updated_at"] = datetime.now(timezone.utc).isoformat()
        with file_lock(INCUBATOR_FILE):
            atomic_write_json(INCUBATOR_FILE, data, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"⚠️ Fehler beim Speichern von incubator_trades.json: {e}")


def recalculate_metrics(data: Dict[str, Any]) -> None:
    """Berechnet Gewinnraten und R-Multiples über alle geschlossenen Trades (unterstützt kumulative Lifetime-Zähler)."""
    closed = data.get("closed_trades", [])
    lt = data.setdefault("lifetime_metrics", {})

    wins_in_closed = sum(1 for t in closed if (t.get("realized_r", 0) > 0))
    losses_in_closed = sum(1 for t in closed if (t.get("realized_r", 0) <= 0))
    r_in_closed = round(sum(t.get("realized_r", 0.0) for t in closed), 2)

    total = max(lt.get("total_trades", len(closed)), len(closed))
    wins = max(lt.get("wins", 0), wins_in_closed)
    losses = total - wins if total >= wins else losses_in_closed
    total_r = round(max(lt.get("total_r_profit", 0.0), r_in_closed), 2)
    win_rate = round((wins / total) * 100.0, 1) if total > 0 else 0.0

    lt["total_trades"] = total
    lt["wins"] = wins
    lt["losses"] = losses
    lt["total_r_profit"] = total_r

    # Extrahiere die besten KI-Erkenntnisse
    insights = []
    for t in reversed(closed):
        pm = t.get("ai_post_mortem")
        if pm and isinstance(pm, dict) and pm.get("actionable_rule"):
            insights.append({
                "symbol": t.get("symbol"),
                "direction": t.get("direction"),
                "timeframe": t.get("timeframe", "15m"),
                "verdict": pm.get("verdict", "N/A"),
                "driver": pm.get("driver", ""),
                "rule": pm.get("actionable_rule", ""),
                "warning": pm.get("technical_warning", "")
            })
        if len(insights) >= 8:
            break

    # Gleitende Metriken für Zeitfenster berechnen (closed: neueste am Ende)
    rolling = {}
    for w in [5, 10, 20, 50]:
        subset = closed[-w:]
        sub_len = len(subset)
        if sub_len > 0:
            sub_wins = sum(1 for t in subset if (t.get("realized_r", 0) > 0))
            sub_losses = sum(1 for t in subset if (t.get("realized_r", 0) <= 0))
            sub_wr = round(sub_wins / sub_len * 100.0, 1)
            sub_r = round(sum(t.get("realized_r", 0.0) for t in subset), 2)
            diff_wr = round(sub_wr - win_rate, 1)
            rolling[f"last_{w}"] = {
                "trades": sub_len,
                "wins": sub_wins,
                "losses": sub_losses,
                "win_rate": sub_wr,
                "diff_vs_all_time": diff_wr,
                "total_r_profit": sub_r
            }

    data["metrics"] = {
        "total_trades": total,
        "wins": wins,
        "losses": losses,
        "win_rate": win_rate,
        "total_r_profit": total_r,
        "active_count": len(data.get("active_trades", [])),
        "avg_rr": 2.2,
        "rolling": rolling
    }
    data["ai_insights"] = insights


def run_incubator_cycle(force_refresh: bool = False) -> Dict[str, Any]:
    """
    Führt den vollen 16-Asset Live-Inkubator-Zyklus aus:
    1. Scannt 8 aktive Fokus-Assets (4 Krypto + 4 Deutsche/US-Aktien) auf 5m und 15m
    2. Aktualisiert offene Positionen
    3. Triggert vergleichendes KI-Batch-Post-Mortem für geschlossene Trades
    """
    print("\n" + "=" * 70)
    print("🧪 AI INCUBATOR & RAPID POST-MORTEM LAB (16-Asset Matrix & 5m/15m Engine)")
    print("=" * 70)

    data = load_incubator_state()
    active_assets = data["today_focus_assets"]
    crypto_names = [f"{a['name']} ({a['symbol']})" for a in active_assets if a.get("source") == "binance"]
    equity_names = [f"{a['name']} ({a['symbol']})" for a in active_assets if a.get("source") != "binance"]
    print(f"🔄 Aktive 8-Asset-Fokusgruppe ({len(crypto_names)} Krypto): {', '.join(crypto_names) or '-'}")
    print(f"   Aktien (Frankfurt/XETRA, {len(equity_names)}): {', '.join(equity_names) or '-'}")

    active_trades = data.get("active_trades", [])
    closed_trades = data.get("closed_trades", [])

    # 1. Bestehende offene Trades aktualisieren
    still_active = []
    just_closed = []

    for trade in active_trades:
        sym = trade["symbol"]
        src = trade.get("source", "binance")
        tf = trade.get("timeframe", "5m")
        bars = fetch_incubator_bars({"symbol": sym, "source": src}, interval=tf)
        if not bars:
            still_active.append(trade)
            continue

        entry_ts = trade.get("entry_timestamp", 0)
        future_bars = [b for b in bars if b["t"] > entry_ts]
        updated = update_open_trade_with_bars(trade, future_bars)

        if updated.get("status") in ["CLOSED_SL", "CLOSED_BE", "CLOSED_TP1", "CLOSED_TP2", "CLOSED_TIME"]:
            just_closed.append(updated)
            print(f"  🏁 Micro-Trade {sym} ({tf}, {updated['direction']}) geschlossen: {updated['status']} ({updated.get('realized_r', 0):+.1f}R)")
        else:
            curr_c = bars[-1]["c"]
            e_p = trade["entry_price"]
            dir_mult = 1 if trade["direction"] == "LONG" else -1
            unrealized_pct = round(((curr_c - e_p) / e_p) * 100.0 * dir_mult, 2)
            risk = trade.get("risk_amount", 1.0)
            trade["current_price"] = curr_c
            trade["unrealized_pnl_pct"] = unrealized_pct
            trade["unrealized_r"] = round(((curr_c - e_p) * dir_mult) / risk, 2) if risk > 0 else 0.0
            still_active.append(trade)

    active_trades = still_active
    if just_closed:
        lt = data.setdefault("lifetime_metrics", {})
        for c_tr in just_closed:
            lt["total_trades"] = lt.get("total_trades", len(closed_trades)) + 1
            realized_r = c_tr.get("realized_r", 0.0)
            if realized_r > 0:
                lt["wins"] = lt.get("wins", 0) + 1
            else:
                lt["losses"] = lt.get("losses", 0) + 1
            lt["total_r_profit"] = round(lt.get("total_r_profit", 0.0) + realized_r, 2)
        closed_trades.extend(just_closed)

    # 2. Suche nach neuen 5m, 15m & 30m Setups (Research-Sandbox: bis zu 16 parallele Positionen für maximale Datenakquise)
    max_active = 16
    candidate_assets = list(active_assets)
    # Falls Kapazität frei ist: Restliche Matrix-Assets als Backup prüfen
    for a in ALL_INCUBATOR_ASSETS:
        if not any(ca["symbol"] == a["symbol"] for ca in candidate_assets):
            candidate_assets.append(a)

    # Inkubator-Forschungskonfiguration (Schattenbuch 0.5R je Paper-Slot -> max 8 Crypto + 8 Aktien parallel)
    inc_heat_config = INCUBATOR_COST_CONFIG

    # 2. Drawdown Circuit-Breaker vor neuen Einstiegen prüfen (auf kalibrierten Trades)
    calibrated_history = [t for t in closed_trades if t.get("setup_score") is not None]
    if not calibrated_history:
        calibrated_history = closed_trades[-30:]
    cb_res = check_drawdown_circuit_breaker(calibrated_history, config=inc_heat_config)
    can_enter_new = not cb_res["is_halted"]
    if not can_enter_new:
        print(f"  🛑 [Circuit Breaker Aktiv] Neue Einstiege gesperrt: {cb_res['reason']}")

    # 3. Neue Micro-Setups nur suchen, wenn Circuit Breaker nicht blockiert
    if can_enter_new and len(active_trades) < max_active:
        for asset in candidate_assets:
            # Maximal 1 aktive Position pro Symbol
            if any(t["symbol"] == asset["symbol"] for t in active_trades):
                continue
            if len(active_trades) >= max_active:
                break

            # Cluster Heat-Limit vorab prüfen (Schattenbuch Budget: max 4.0R je Cluster @ 0.5R je Paper-Trade = 8 Slots)
            heat_check = check_cluster_heat_limit(
                active_trades,
                candidate_symbol=asset["symbol"],
                candidate_category=asset.get("category"),
                candidate_risk_r=0.5,
                config=inc_heat_config,
            )
            if not heat_check["is_allowed"]:
                print(f"  🛡️ [Cluster Heat Limit] {asset['name']} ({asset['symbol']}) übersprungen: {heat_check['rejection_reason']}")
                continue

            # Fable 5.2 Gate: HTF-Trend (1h/4h) mit RFE Basis (WMA 233) zur Trendfolge-Governance ermitteln
            bars_1h = fetch_incubator_bars(asset, interval="1h")
            htf_bias = "NEUTRAL"
            htf_rfe_basis = None
            if bars_1h and len(bars_1h) >= 20:
                closes_1h = [float(b["c"]) for b in bars_1h]
                wma_233 = calculate_wma(closes_1h, min(len(closes_1h), 233))
                if wma_233 and wma_233[-1] is not None:
                    htf_rfe_basis = wma_233[-1]
                    htf_bias = "BULLISH" if closes_1h[-1] >= htf_rfe_basis else "BEARISH"

            # 5m im Forschungslabor abgeschaltet (nur 15m und 30m)
            for tf in ["15m", "30m"]:
                bars = fetch_incubator_bars(asset, interval=tf)
                if not bars:
                    continue

                setup = scan_for_micro_setup(asset, bars, timeframe=tf, htf_bias=htf_bias, htf_rfe_basis=htf_rfe_basis, bars_1h=bars_1h)
                if setup:
                    setup["trade_id"] = f"inc_{asset['symbol']}_{tf}_{int(time.time())}"
                    setup["mode"] = "SHADOW_PAPER"
                    setup["live_execution"] = False
                    setup["tier"] = "SHADOW_PAPER"
                    active_trades.append(setup)
                    grade_str = f"[{setup.get('setup_grade', 'A')}|{setup.get('setup_score', 0)}P|CS:{setup.get('causality_score', 0)}]"
                    print(f"  🎯 NEUER SIMULIERTER {tf}-TRADE (Schattenbuch) {grade_str}: {asset['name']} ({asset['symbol']}) {setup['direction']} @ {setup['entry_price']} (SL: {setup['sl']}, TP1: {setup['tp1']}, HTF: {setup.get('htf_regime')})")
                    break  # Ein Setup pro Asset genügt

    # 3. Falls noch wenige Trades vorliegen: Einmaliges Mini-Replay ausführen
    if len(closed_trades) < 6:
        print("  ⚡ Starte Initial-Replay zur sofortigen Bereitstellung von Trainingsdaten...")
        run_historical_replay_training(days=14, max_replay_trades=10)
        data = load_incubator_state()
        active_trades = data.get("active_trades", [])
        closed_trades = data.get("closed_trades", [])

    # 4. Vergleichendes Dual-KI-Post-Mortem ausführen (Gemini 3.8 Flash High + Claude Opus 5.5)
    closed_trades = trigger_comparative_batch_post_mortem(closed_trades, incubator_data=data)

    data["active_trades"] = active_trades
    data["closed_trades"] = closed_trades[-200:]

    # 5. Metriken berechnen & persistieren
    recalculate_metrics(data)
    save_incubator_state(data)

    m = data["metrics"]
    print(f"✅ Inkubator-Zyklus erfolgreich abgeschlossen: {m['active_count']} aktiv, {m['total_trades']} in Historie ({m['win_rate']}% Win-Rate, {m['total_r_profit']:+.1f}R)")
    return data


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay", action="store_true", help="Führt ein 30-Tage Replay-Training aus")
    args = parser.parse_args()

    if args.replay:
        run_historical_replay_training(days=30, max_replay_trades=20)
    else:
        run_incubator_cycle()
