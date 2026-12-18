#!/usr/bin/env python3
"""
Symbol-Mapping TradingView -> kostenlose Backtest-Datenquelle (Yahoo Finance / Binance).
========================================================================================
resolve_override(raw) liefert:
  * ein Ziel-Dict {symbol, source, name, category}  -> abweichend vom Standard-Mapping
  * ein Dict mit "untestable": Grund                -> es gibt keine sinnvolle Datenquelle
  * None                                            -> Standard-Mapping (asset_onboarding_evaluator) gilt

Zusätzlich werden zur Laufzeit ermittelte Fallbacks aus
knowledge_base/backtest_symbol_overrides.json gelesen (vom Gesamtlauf geschrieben).
"""

import json
from pathlib import Path
from typing import Any, Dict, Optional

BASE_DIR = Path(__file__).resolve().parent
RUNTIME_OVERRIDES = BASE_DIR / "knowledge_base" / "backtest_symbol_overrides.json"

# TradingView-Symbol -> (Yahoo-Ticker, Anzeigename, Kategorie)
YAHOO_MAP: Dict[str, tuple] = {
    # Edelmetalle / Rohstoffe (Futures)
    "TVC:GOLD": ("GC=F", "Gold", "Commodity"),
    "FX_IDC:XAUUSD": ("GC=F", "Gold (XAUUSD)", "Commodity"),
    "TVC:SILVER": ("SI=F", "Silber", "Commodity"),
    "TVC:PLATINUM": ("PL=F", "Platin", "Commodity"),
    "TVC:PALLADIUM": ("PA=F", "Palladium", "Commodity"),
    "CAPITALCOM:COPPER": ("HG=F", "Kupfer", "Commodity"),
    "CAPITALCOM:ALUMINUM": ("ALI=F", "Aluminium", "Commodity"),
    "CAPITALCOM:CORN": ("ZC=F", "Mais", "Commodity"),
    "NYMEX:NG1!": ("NG=F", "Erdgas", "Commodity"),
    "RUS:BR1!": ("BZ=F", "Brent Öl", "Commodity"),
    "ICEUS:KC1!": ("KC=F", "Kaffee", "Commodity"),
    "ICEUS:SB1!": ("SB=F", "Zucker", "Commodity"),
    "ICEUS:CC1!": ("CC=F", "Kakao", "Commodity"),
    "CBOT:ZW1!": ("ZW=F", "Weizen", "Commodity"),
    # Indizes
    "SP:SPX": ("^GSPC", "S&P 500", "Index"),
    "OANDA:SPX500USD": ("^GSPC", "S&P 500 (CFD)", "Index"),
    "TVC:DJI": ("^DJI", "Dow Jones", "Index"),
    "TVC:NDX": ("^NDX", "Nasdaq 100", "Index"),
    "TVC:UKX": ("^FTSE", "FTSE 100", "Index"),
    "TVC:NI225": ("^N225", "Nikkei 225", "Index"),
    "XETR:DAX": ("^GDAXI", "DAX", "Index"),
    # Makro / Forex
    "TVC:DXY": ("DX-Y.NYB", "US Dollar Index", "Forex"),
    "TVC:US10Y": ("^TNX", "US 10Y Rendite", "Index"),
    "FX:USDJPY": ("JPY=X", "USD/JPY", "Forex"),
    "FX:USDCHF": ("CHF=X", "USD/CHF", "Forex"),
    "FX_IDC:EURINR": ("EURINR=X", "EUR/INR", "Forex"),
    "FX_IDC:EURIDR": ("EURIDR=X", "EUR/IDR", "Forex"),
    "FX_IDC:EURCRC": ("EURCRC=X", "EUR/CRC", "Forex"),
    "FX_IDC:EURLKR": ("EURLKR=X", "EUR/LKR", "Forex"),
    # Verifizierte Tradegate-Mappings (26 Stück gegen TV-Scanner geprüft)
    "TRADEGATE:TL0": ("TSLA", "Tesla", "US-Tech"),
    "TRADEGATE:NVD": ("NVDA", "Nvidia", "US-Tech"),
    "TRADEGATE:MTE": ("MU", "Micron Technology", "US-Tech"),
    "TRADEGATE:AMD": ("AMD", "AMD", "US-Tech"),
    "TRADEGATE:AMZ": ("AMZN", "Amazon", "US-Tech"),
    "TRADEGATE:APC": ("AAPL", "Apple", "US-Tech"),
    "TRADEGATE:MSF": ("MSFT", "Microsoft", "US-Tech"),
    "TRADEGATE:ABEA": ("GOOGL", "Alphabet A", "US-Tech"),
    "TRADEGATE:PTX": ("PLTR", "Palantir", "US-Tech"),
    "TRADEGATE:2PP": ("PYPL", "PayPal", "US-Tech"),
    "TRADEGATE:FB2A": ("META", "Meta Platforms", "US-Tech"),
    "TRADEGATE:1YD": ("AVGO", "Broadcom", "US-Tech"),
    "TRADEGATE:INL": ("INTC", "Intel", "US-Tech"),
    "TRADEGATE:NFC": ("NFLX", "Netflix", "US-Tech"),
    "TRADEGATE:9MW": ("MRVL", "Marvell Technology", "US-Tech"),
    "TRADEGATE:CSA": ("ACN", "Accenture", "Aktien"),
    "TRADEGATE:45C": ("CRWD", "CrowdStrike", "US-Tech"),
    "TRADEGATE:IBM": ("IBM", "IBM", "Aktien"),
    "TRADEGATE:SPX": ("SPCX", "SpaceX / SPCX", "Aktien"),
    "TRADEGATE:YDX": ("NBIS", "Nebius Group", "US-Tech"),
    "TRADEGATE:IFX": ("IFX.DE", "Infineon Technologies", "DAX"),
    "TRADEGATE:RHM": ("RHM.DE", "Rheinmetall", "DAX"),
    "TRADEGATE:SAP": ("SAP.DE", "SAP", "DAX"),
    "TRADEGATE:SIE": ("SIE.DE", "Siemens", "DAX"),
    "TRADEGATE:FMV": ("AG", "First Majestic Silver", "Aktien"),
    "TRADEGATE:BW9": ("SNDK", "SanDisk Corp.", "US-Tech"),
    # Neue Diversifikations-Tradegate-Kürzel (verifiziert gegen TV germany/scan + Fallback-Aliases)
    "TRADEGATE:PRG": ("PG", "Procter & Gamble", "Aktien"),
    "TRADEGATE:JNJ": ("JNJ", "Johnson & Johnson", "Aktien"),
    "TRADEGATE:MDO": ("MCD", "McDonald's", "Aktien"),
    "TRADEGATE:CTO": ("COST", "Costco Wholesale", "Aktien"),
    "TRADEGATE:RY6": ("O", "Realty Income", "Aktien"),
    "TRADEGATE:LOM": ("LMT", "Lockheed Martin", "Aktien"),
    "TRADEGATE:NTH": ("NOC", "Northrop Grumman", "Aktien"),
    "TRADEGATE:DTE": ("DTE.DE", "Deutsche Telekom", "DAX"),
    "TRADEGATE:MUV2": ("MUV2.DE", "Munich Re", "DAX"),
    "TRADEGATE:D2MN": ("DUK", "Duke Energy", "Aktien"),
    "TRADEGATE:DUK": ("DUK", "Duke Energy", "Aktien"),
    "TRADEGATE:FP3": ("NEE", "NextEra Energy", "Aktien"),
    "TRADEGATE:NXE": ("NEE", "NextEra Energy", "Aktien"),
    "TRADEGATE:7DZ": ("XOM", "Exxon Mobil", "Aktien"),
    "TRADEGATE:XONA": ("XOM", "Exxon Mobil", "Aktien"),
    "TRADEGATE:A1T": ("AMT", "American Tower", "Aktien"),
    # XETRA & neue Diversifikations-Aktien/ETFs
    "XETR:NOV": ("NOV.DE", "Novo Nordisk", "Aktien"),
    "XETR:BAYN": ("BAYN.DE", "Bayer", "DAX"),
    "XETR:MUV2": ("MUV2.DE", "Munich Re", "DAX"),
    "XETR:DTE": ("DTE.DE", "Deutsche Telekom", "DAX"),
    "NYSE:PG": ("PG", "Procter & Gamble", "Aktien"),
    "NYSE:JNJ": ("JNJ", "Johnson & Johnson", "Aktien"),
    "NYSE:MCD": ("MCD", "McDonald's", "Aktien"),
    "NASDAQ:COST": ("COST", "Costco Wholesale", "Aktien"),
    "NYSE:DUK": ("DUK", "Duke Energy", "Aktien"),
    "NYSE:NEE": ("NEE", "NextEra Energy", "Aktien"),
    "NYSE:O": ("O", "Realty Income", "Aktien"),
    "NYSE:AMT": ("AMT", "American Tower", "Aktien"),
    "NYSE:LMT": ("LMT", "Lockheed Martin", "Aktien"),
    "NYSE:NOC": ("NOC", "Northrop Grumman", "Aktien"),
    "NYSE:XOM": ("XOM", "Exxon Mobil", "Aktien"),
    "NASDAQ:ANT": ("ANT", "Anthropic", "US-Tech"),
    "NASDAQ:TLT": ("TLT", "iShares 20+ Year Treasury (TLT)", "Anleihen/ETF"),
    "NASDAQ:IEF": ("IEF", "iShares 7-10 Year Treasury (IEF)", "Anleihen/ETF"),
    "AMEX:TIP": ("TIP", "iShares TIPS Bond (TIP)", "Anleihen/ETF"),
    "AMEX:XLU": ("XLU", "Utilities Select Sector (XLU)", "Anleihen/ETF"),
    "AMEX:KMLM": ("KMLM", "KFA Mount Lucas Managed Futures", "Anleihen/ETF"),
    "AMEX:BTAL": ("BTAL", "AGFiQ US Market Neutral Anti-Beta", "Anleihen/ETF"),
    "AMEX:GLD": ("GLD", "SPDR Gold Shares", "Commodity"),
    "AMEX:DIA": ("DIA", "SPDR Dow Jones ETF", "Index"),
    "AMEX:FXE": ("FXE", "Invesco Euro Trust", "Forex"),
}

# Explizite Binance-Mappings (verhindert Vermischung mit YAHOO_MAP)
BINANCE_MAP: Dict[str, tuple] = {
    "CME:BTC1!": ("BTCUSDT", "Bitcoin Future", "Crypto"),
}

# Delistete / kurze Binance-Coins mit vollwertiger Historie über Yahoo Finance
CRYPTO_YAHOO_MAP: Dict[str, tuple] = {
    "BINANCE:HYPEUSDT.P": ("HYPE32196-USD", "Hyperliquid"),
    "POLONIEX:POLSUSDT": ("POLS-USD", "Polkastarter"),
    "COINBASE:EOSUSD": ("EOS-USD", "EOS"),
    "KRAKEN:DAIEUR": ("DAI-EUR", "DAI/EUR"),
    "KRAKEN:EWTUSD": ("EWT-USD", "Energy Web Token"),
    "KUCOIN:EWTUSDT": ("EWT-USD", "Energy Web Token"),
    "KUCOIN:EWTBTC": ("EWT-BTC", "EWT/BTC"),
    "POLONIEX:SWAPUSD": ("SWAP-USD", "TrustSwap"),
    "KUCOIN:LYXEUSDT": ("LYX-USD", "LUKSO (LYX)"),
}

# Präfixe ohne handelbare Datenreihe
UNTESTABLE_PREFIX = {
    "CRYPTOCAP": "Krypto-Marktindex (Dominanz/Marktkapitalisierung), kein handelbares Instrument",
    "MULTPL": "Fundamentale Kennzahl (z. B. Shiller-KGV), keine Kursreihe",
    "ECONOMICS": "Makroökonomische Zeitreihe, kein handelbares Instrument",
    "UNISWAP3ETH": "DEX-Token ohne Börsendaten in Yahoo/Binance",
    "AERODROME": "DEX-Token ohne Börsendaten in Yahoo/Binance",
}

CRYPTO_EXCHANGES = {"BINANCE", "COINBASE", "KRAKEN", "BITSTAMP", "KUCOIN", "POLONIEX", "BITTREX", "INDEX"}


def _runtime_overrides() -> Dict[str, Any]:
    try:
        with open(RUNTIME_OVERRIDES, "r", encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_runtime_override(raw: str, target: Dict[str, Any]) -> None:
    data = _runtime_overrides()
    data[raw.upper()] = target
    RUNTIME_OVERRIDES.parent.mkdir(parents=True, exist_ok=True)
    tmp = RUNTIME_OVERRIDES.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    tmp.replace(RUNTIME_OVERRIDES)


def crypto_base(ticker: str) -> Optional[str]:
    """'SOLUSD' -> 'SOL', 'AVAXUSDT' -> 'AVAX', 'HYPEUSDT.P' -> 'HYPE'. None, falls kein USD-Paar."""
    t = ticker.upper().replace(".P", "")
    for q in ("USDT", "USDC", "USD"):
        if t.endswith(q) and len(t) > len(q):
            return t[: -len(q)]
    return None


def resolve_override(raw: str) -> Optional[Dict[str, Any]]:
    s = raw.strip().upper()
    rt = _runtime_overrides().get(s)
    if rt:
        return dict(rt, raw_symbol=s)

    prefix, _, ticker = s.partition(":")
    if not ticker:
        prefix, ticker = "", s

    if prefix in UNTESTABLE_PREFIX:
        return {"raw_symbol": s, "symbol": ticker, "name": ticker, "category": "n/a",
                "source": "none", "untestable": UNTESTABLE_PREFIX[prefix]}

    if s in CRYPTO_YAHOO_MAP:
        y, name = CRYPTO_YAHOO_MAP[s]
        return {"raw_symbol": s, "symbol": y, "name": name, "category": "Crypto", "source": "yahoo"}

    if s in BINANCE_MAP:
        b, name, cat = BINANCE_MAP[s]
        return {"raw_symbol": s, "symbol": b, "name": name, "category": cat, "source": "binance"}

    if s in YAHOO_MAP:
        y, name, cat = YAHOO_MAP[s]
        return {"raw_symbol": s, "symbol": y, "name": name, "category": cat, "source": "yahoo"}

    if prefix in CRYPTO_EXCHANGES:
        base = crypto_base(ticker)
        if base:
            return {"raw_symbol": s, "symbol": f"{base}USDT", "name": base, "category": "Crypto", "source": "binance"}
        if ticker.endswith("BTC") and len(ticker) > 3:  # z. B. ETHBTC
            return {"raw_symbol": s, "symbol": ticker, "name": ticker, "category": "Crypto", "source": "binance"}
        if ticker.endswith("EUR"):  # z. B. DAIEUR
            return {"raw_symbol": s, "symbol": ticker, "name": ticker, "category": "Crypto", "source": "binance"}
        return {"raw_symbol": s, "symbol": ticker, "name": ticker, "category": "n/a",
                "source": "none", "untestable": "Kein unterstütztes Krypto-Paar"}
    return None
