#!/usr/bin/env python3
"""
Dynamic Watchlist Synchronizer & Pruner.
- Synchronisiert Symbole direkt mit den TradingView-Watchlists.
- Erkennt neu hinzugefügte Symbole automatisch und analysiert sie.
- Entfernt gelöschte Symbole sauber aus der Datenbank und löscht verwaiste Charts.
- Aktualisiert das Dashboard und die Artifacts automatisch.
"""

import sys
import json
import time
from pathlib import Path
from datetime import datetime, timezone

from db_store import file_lock, load_json_strict, update_json

BASE_DIR = Path(__file__).resolve().parent
DB_FILE = BASE_DIR / "dashboard" / "market_analysis_db.json"
CHARTS_DIR = BASE_DIR / "dashboard" / "charts"
WL_CACHE = BASE_DIR / "knowledge_base" / "live_watchlists.json"

TRADEGATE_NAMES = {
    "TL0": "Tesla (Tradegate)",
    "NVD": "Nvidia (Tradegate)",
    "MTE": "Micron (Tradegate)",
    "RHM": "Rheinmetall",
    "AMD": "AMD (Tradegate)",
    "AMZ": "Amazon (Tradegate)",
    "SIE": "Siemens",
    "YDX": "Nebius Group",
    "SPX": "SpaceX / SPCX (Tradegate)",
    "MSF": "Microsoft (Tradegate)",
    "ABEA": "Alphabet A (Tradegate)",
    "PTX": "Palantir (Tradegate)",
    "2PP": "PayPal (Tradegate)",
    "FB2A": "Meta Platforms (Tradegate)",
    "APC": "Apple (Tradegate)",
    "1YD": "Broadcom (Tradegate)",
    "INL": "Intel (Tradegate)",
    "NFC": "Netflix (Tradegate)",
    "9MW": "Marvell Technology (Tradegate)",
    "CSA": "Accenture (Tradegate)",
    "45C": "CrowdStrike (Tradegate)",
    "IBM": "IBM (Tradegate)",
    "IFX": "Infineon Technologies",
    "34Q0": "Coinbase (Tradegate)",
    "SAP": "SAP SE",
    "BW9": "SanDisk (Tradegate)",
    "FMV": "First Majestic Silver (Tradegate)",
    "PRG": "Procter & Gamble (Tradegate)",
    "JNJ": "Johnson & Johnson (Tradegate)",
    "MDO": "McDonald's (Tradegate)",
    "CTO": "Costco Wholesale (Tradegate)",
    "RY6": "Realty Income (Tradegate)",
    "LOM": "Lockheed Martin (Tradegate)",
    "NTH": "Northrop Grumman (Tradegate)",
    "DTE": "Deutsche Telekom",
    "MUV2": "Munich Re",
    "D2MN": "Duke Energy (Tradegate)",
    "DUK": "Duke Energy (Tradegate)",
    "FP3": "NextEra Energy (Tradegate)",
    "NXE": "NextEra Energy (Tradegate)",
    "7DZ": "Exxon Mobil (Tradegate)",
    "XONA": "Exxon Mobil (Tradegate)",
    "A1T": "American Tower (Tradegate)",
}

SYMBOL_DISPLAY_NAMES = {
    "ICEUS:KC1!": "Kaffee Future",
    "ICEUS:SB1!": "Zucker Future",
    "ICEUS:CC1!": "Kakao Future",
    "CBOT:ZW1!": "Weizen Future",
    "FX:USDJPY": "USD/JPY",
    "FX:USDCHF": "USD/CHF",
    "TVC:US10Y": "US 10Y Rendite",
    "BINANCE:TRXUSDT": "TRON (TRX)",
    "NYSE:PG": "Procter & Gamble",
    "NYSE:JNJ": "Johnson & Johnson",
    "NYSE:MCD": "McDonald's",
    "NASDAQ:COST": "Costco Wholesale",
    "NYSE:DUK": "Duke Energy",
    "NYSE:NEE": "NextEra Energy",
    "NYSE:O": "Realty Income",
    "NYSE:AMT": "American Tower",
    "NYSE:LMT": "Lockheed Martin",
    "NYSE:NOC": "Northrop Grumman",
    "NYSE:XOM": "Exxon Mobil",
    "NASDAQ:ANT": "Anthropic",
    "XETR:DTE": "Deutsche Telekom",
    "XETR:MUV2": "Munich Re",
    "NASDAQ:TLT": "US 20+Y Treasury (TLT)",
    "NASDAQ:IEF": "US 7-10Y Treasury (IEF)",
    "AMEX:TIP": "US TIPS Bond (TIP)",
    "AMEX:XLU": "US Utilities ETF (XLU)",
    "AMEX:KMLM": "Managed Futures (KMLM)",
    "AMEX:BTAL": "Anti-Beta Hedge (BTAL)",
}


def infer_currency(sym, category=""):
    s = sym.upper()
    prefix = s.split(":")[0] if ":" in s else ""
    if prefix in ("TRADEGATE", "XETR", "FWB") or "Tradegate" in category or "Deutsche Aktien" in category or "DAX" in s:
        return "EUR"
    return "USD"


def infer_meta(sym, wl_name="Watchlist"):
    s = sym.upper()
    prefix = s.split(":")[0] if ":" in s else ""
    ticker = s.split(":")[1] if ":" in s else s
    display = SYMBOL_DISPLAY_NAMES.get(s, ticker)

    if prefix == "TRADEGATE":
        name = TRADEGATE_NAMES.get(ticker, f"{ticker} (Tradegate)")
        return name, "Tradegate / EU", "Stock"
    elif any(idx in s for idx in ["SP:SPX", "TVC:NDX", "TVC:DJI", "XETR:DAX", "TVC:DXY", "TVC:US10Y", "FX_IDC:", "FX:"]):
        return display, "Indizes / Devisen", "Macro"
    elif any(ex in s for ex in ["COMEX:", "NYMEX:", "ICEEUR:", "ICEUS:", "CBOT:", "LME:", "CAPITALCOM:", "TVC:GOLD", "TVC:SILVER", "TVC:PLATINUM", "TVC:PALLADIUM", "RUS:BR"]):
        return display, "Rohstoffe & Metalle", "Commodity"
    elif any(ex in s for ex in ["BINANCE:", "COINBASE:", "KRAKEN:", "BITSTAMP:", "UNISWAP", "AERODROME"]) or any(s.endswith(q) for q in ["USD", "USDT", "USDC", "BTC", "ETH", "USDT.P"]):
        if "BTC.D" in s or "TOTAL" in s:
            return display, "Krypto-Makro", "Macro"
        return display, "Crypto", "Crypto"
    elif prefix in ("XETR", "FWB"):
        return display, "Deutsche Aktien", "Stock"
    else:
        return display, "Aktien", "Stock"


def is_tv_sync_due(force=False):
    """
    Ermittelt, ob ein Live-Sync mit TradingView fällig ist:
    1. Wenn force=True erzwungen wird.
    2. 2-mal täglich: Morgens (07:00 - 08:30 CET) vor EU-Markteröffnung.
    3. 2-mal täglich: Nachmittags (14:00 - 15:30 CET) vor US-Markteröffnung.
    4. Wenn der bestehende Watchlist-Cache älter als 6 Stunden ist.
    """
    if force:
        return True
    if not WL_CACHE.exists():
        return True

    try:
        with open(WL_CACHE, "r", encoding="utf-8") as f:
            data = json.load(f)
        up_str = data.get("updated_at")
        if not up_str:
            return True
        up_dt = datetime.fromisoformat(up_str)
        now_dt = datetime.now(timezone.utc)
        age_hours = (now_dt - up_dt).total_seconds() / 3600.0

        # Wenn Cache älter als 6 Stunden -> fällig
        if age_hours >= 6.0:
            return True

        # CET Zeit berechnen (UTC + 1 / UTC + 2)
        # Grob: UTC+1
        cet_hour = (now_dt.hour + 1) % 24
        cet_minute = now_dt.minute

        # 07:00 - 08:30 CET Slot (einmalig im Slot abrufen wenn älter als 2h)
        if 7 <= cet_hour <= 8 and age_hours >= 2.0:
            return True

        # 14:00 - 15:30 CET Slot (einmalig im Slot abrufen wenn älter als 2h)
        if 14 <= cet_hour <= 15 and age_hours >= 2.0:
            return True

        return False
    except Exception:
        return True


def load_live_watchlists(refresh_from_mcp=True, force=False):
    """
    Lädt Watchlists direkt live von TradingView via MCP.
    Beachtet die 2x tägliche Taktung (07:30 & 14:30 CET), um TV-Quotas zu schonen.
    Falls der API-Aufruf fehlschlägt, wird nahtlos der lokale Cache verwendet.
    """
    should_refresh = refresh_from_mcp and (force or is_tv_sync_due(force=force))

    if should_refresh:
        try:
            from fetch_real_ohlcv_cache import refresh_access_token
            from batch_analyzer import fetch_live_watchlists
            tok = refresh_access_token()
            if tok:
                remote_wls = fetch_live_watchlists(tok)
                if remote_wls and isinstance(remote_wls, list) and len(remote_wls) > 0:
                    def _merge_remote_and_local_wls(cur_cache):
                        local_custom_wls = [
                            wl for wl in (cur_cache.get("watchlists") or [])
                            if isinstance(wl, dict)
                            and (wl.get("type") == "custom" or wl.get("name") in ("Eigene Trades", "User Trades"))
                            and wl.get("symbols")
                        ]
                        remote_names = {str(w.get("name")) for w in remote_wls if isinstance(w, dict)}
                        merged_wls = list(remote_wls)
                        for lwl in local_custom_wls:
                            if lwl.get("name") not in remote_names:
                                merged_wls.append(lwl)
                        return {
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                            "source": "TradingView Official MCP Server (mcp-watchlist-list-watchlists)",
                            "watchlists": merged_wls,
                        }

                    merged_cache = update_json(
                        WL_CACHE,
                        _merge_remote_and_local_wls,
                        default_factory=lambda: {"watchlists": []},
                        expected_type=dict,
                    )
                    final_wls = merged_cache.get("watchlists", remote_wls)
                    print(f"✅ Live-Watchlists von TradingView MCP synchronisiert: {len(final_wls)} Listen geladen.")
                    return final_wls
        except Exception as e:
            print(f"⚠️ Hinweis: Live-Watchlist-Abfrage über MCP ({e}) -> Nutze lokalen Snapshot.", file=sys.stderr)

    if WL_CACHE.exists():
        try:
            with file_lock(WL_CACHE):
                data = load_json_strict(WL_CACHE, dict, expected_type=None)
            if isinstance(data, dict) and "watchlists" in data:
                return data["watchlists"]
            elif isinstance(data, list):
                return data
        except Exception as e:
            print(f"Fehler beim Laden von {WL_CACHE}: {e}", file=sys.stderr)
    return []


def sync_watchlists(live_wls=None, rebuild=False):
    if live_wls is None:
        live_wls = load_live_watchlists(refresh_from_mcp=True)

    if not live_wls:
        print("Keine Live-Watchlists verfügbar. Abbruch der Synchronisation.")
        return

    # 1. Sammle alle gültigen Symbole aus den Live-Watchlists
    active_symbols_map = {}
    symbol_watchlists_map = {}
    for wl in live_wls:
        wl_name = wl.get("name", "Watchlist")
        for sym in wl.get("symbols", []):
            if sym.startswith(("MULTPL:", "ECONOMICS:", "FTX:", "BITTREX:")):
                continue
            symbol_watchlists_map.setdefault(sym, set()).add(wl_name)
            if sym not in active_symbols_map:
                name, cat, asset_type = infer_meta(sym, wl_name)
                active_symbols_map[sym] = {
                    "symbol": sym,
                    "name": name,
                    "category": cat,
                    "asset_type": asset_type,
                    "source_watchlist": wl_name
                }

    print(f"TradingView Watchlists aktiv: {len(active_symbols_map)} einzigartige Assets identifiziert.")

    # 2. Lade existierende Datenbank
    if not DB_FILE.exists():
        print(f"Datenbank {DB_FILE} nicht gefunden!")
        return

    with file_lock(DB_FILE):
        db = load_json_strict(DB_FILE, dict, expected_type=dict)

    existing_assets = db.get("assets", [])
    existing_by_sym = {a["symbol"]: a for a in existing_assets}

    # 3. Ermittle Hinzugefügte und Gelöschte
    current_syms = set(active_symbols_map.keys())
    db_syms = set(existing_by_sym.keys())

    added_syms = current_syms - db_syms
    removed_syms = db_syms - current_syms
    retained_syms = db_syms & current_syms

    print("\n" + "=" * 55)
    print("WATCHLIST-SYNCHRONISATIONS-BERICHT")
    print("=" * 55)
    print(f"Beibehaltene Assets : {len(retained_syms)}")
    print(f"Neu hinzugefügt     : {len(added_syms)}")
    print(f"Aus Watchlists gelöscht: {len(removed_syms)}")

    # 4. Entferne gelöschte Symbole & bereinige Chart-Dateien
    pruned_assets = []
    deleted_charts_count = 0
    for a in existing_assets:
        sym = a["symbol"]
        if sym in removed_syms:
            print(f"  [-] GELÖSCHT: {a['name']} ({sym}) - Aus Watchlist entfernt.")
            safe_sym = sym.replace(":", "_").replace("!", "_").replace(".", "_").replace("/", "_")
            for tf in ["1h", "4h", "1D", "1W", "3D", "8h"]:
                chart_path = CHARTS_DIR / f"{safe_sym}_{tf}.svg"
                if chart_path.exists():
                    try:
                        chart_path.unlink()
                        deleted_charts_count += 1
                    except Exception:
                        pass
        else:
            # Watchlist-Zugehörigkeiten für beibehaltene Assets aktualisieren
            wls = sorted(list(symbol_watchlists_map.get(sym, set())))
            if not wls:
                wls = [a.get("source_watchlist") or a.get("category", "Watchlist")]
            a["watchlists"] = wls
            a["source_watchlist"] = wls[0]
            a["currency"] = infer_currency(sym, a.get("category", ""))

            # Klarnamen für neue/korrigierte Symbole anreichern
            sym_u = sym.upper()
            ticker = sym_u.split(":")[-1]
            if sym_u in SYMBOL_DISPLAY_NAMES and a.get("name", "") == ticker:
                a["name"] = SYMBOL_DISPLAY_NAMES[sym_u]
            elif sym_u.startswith("TRADEGATE:") and ticker in TRADEGATE_NAMES:
                stale_tg = {
                    f"{ticker} (Tradegate)", "BYD Company", "S&P 500 (Tradegate)",
                    "Eli Lilly (Tradegate)", "Super Micro Computer",
                    "Cisco Systems (Tradegate)", "Broadcom (Tradegate)",
                }
                if a.get("name", "") in stale_tg:
                    a["name"] = TRADEGATE_NAMES[ticker]

            pruned_assets.append(a)

    if deleted_charts_count > 0:
        print(f"  -> {deleted_charts_count} verwaiste Chart-Dateien sauber bereinigt.")

    # 5. Füge neue Symbole hinzu (mit Standardwerten und Basis-Setup)
    from chart_generator import generate_svg_chart

    added_count = 0
    for sym in added_syms:
        meta = active_symbols_map[sym]
        safe_sym = sym.replace(":", "_").replace("!", "_").replace(".", "_").replace("/", "_")
        print(f"  [+] NEU HINZUGEFÜGT: {meta['name']} ({sym}) aus '{meta['source_watchlist']}'")

        # Initialer Datenrahmen (ohne last_analyzed -> Gatekeeper erkennt: sofort fällig!)
        wls = sorted(list(symbol_watchlists_map.get(sym, [meta["source_watchlist"]])))
        new_entry = {
            "symbol": sym,
            "name": meta["name"],
            "category": meta["category"],
            "asset_type": meta["asset_type"],
            "currency": infer_currency(sym, meta["category"]),
            "source_watchlist": wls[0],
            "watchlists": wls,
            "price": 100.0,
            "price_is_placeholder": True,
            "signal": "NEUTRAL",
            "setup_name": "Neu synchronisiert - Bereit für HTF-Analyse",
            "score": 50,
            "crv": 2.0,
            "entry_range": [95.0, 98.0],
            "stop_loss": 90.0,
            "take_profit_1": 105.0,
            "take_profit_2": 115.0,
            "reasons": [
                f"Neu aus TradingView-Watchlist '{meta['source_watchlist']}' synchronisiert.",
                "Multi-Timeframe-Scan wird beim nächsten Scan-Zyklus aktualisiert."
            ],
            "timeframes": {
                "1D": {
                    "name": f"{meta['name']} ({sym})",
                    "trend": "NEUTRAL",
                    "rsi": 50.0,
                    "channel_position": "Kanal-Mitte",
                    "vsa_class": "Normal Volume",
                    "golden_pocket": [92.0, 94.0],
                    "in_golden_pocket": False,
                    "divergences": []
                },
                "4h": {
                    "name": f"{meta['name']} ({sym})",
                    "trend": "NEUTRAL",
                    "rsi": 50.0,
                    "channel_position": "Kanal-Mitte",
                    "vsa_class": "Normal Volume",
                    "golden_pocket": [92.0, 94.0],
                    "in_golden_pocket": False,
                    "divergences": []
                },
                "1h": {
                    "name": f"{meta['name']} ({sym})",
                    "trend": "NEUTRAL",
                    "rsi": 50.0,
                    "channel_position": "Kanal-Mitte",
                    "vsa_class": "Normal Volume",
                    "golden_pocket": [92.0, 94.0],
                    "in_golden_pocket": False,
                    "divergences": []
                },
                "1W": {
                    "name": f"{meta['name']} ({sym})",
                    "trend": "NEUTRAL",
                    "rsi": 50.0,
                    "channel_position": "Kanal-Mitte",
                    "vsa_class": "Normal Volume",
                    "golden_pocket": [92.0, 94.0],
                    "in_golden_pocket": False,
                    "divergences": []
                }
            },
            "analyst_note": f"Frisch aus TV-Watchlist '{meta['source_watchlist']}' synchronisiert. Bereit für automatische Scan-Berechnung.",
            "charts": {},
            "last_analyzed": None
        }

        # Generiere initiale SVGs
        for tf in ["1h", "4h", "1D", "1W"]:
            svg = generate_svg_chart(None, new_entry["timeframes"][tf], timeframe=tf)
            c_path = CHARTS_DIR / f"{safe_sym}_{tf}.svg"
            with open(c_path, "w", encoding="utf-8") as f:
                f.write(svg)
            new_entry["charts"][tf] = f"charts/{safe_sym}_{tf}.svg"

        pruned_assets.append(new_entry)
        added_count += 1

    # 5.1 Automatische historische Evaluierung aller neu hinzugefügten Assets
    if added_syms:
        try:
            from asset_onboarding_evaluator import evaluate_new_symbols
            evaluate_new_symbols(list(added_syms))
        except Exception as e:
            print(f"Hinweis bei automatischer Asset-Evaluierung: {e}", file=sys.stderr)

    # 6. Aktualisiere Datenbank
    pruned_assets.sort(key=lambda x: x.get("score", 0), reverse=True)
    db["assets"] = pruned_assets
    db["total_analyzed"] = len(pruned_assets)
    db["long_count"] = sum(1 for a in pruned_assets if a["signal"] == "LONG")
    db["short_count"] = sum(1 for a in pruned_assets if a["signal"] == "SHORT")
    db["neutral_count"] = sum(1 for a in pruned_assets if a["signal"] == "NEUTRAL")
    db["timestamp"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    # Sammle verfügbare Watchlist-Statistiken
    available_watchlists = []
    wl_names_seen = set()
    for wl in live_wls:
        w_name = wl.get("name", "Watchlist")
        if w_name not in wl_names_seen:
            wl_names_seen.add(w_name)
            cnt = sum(1 for a in pruned_assets if w_name in a.get("watchlists", []))
            available_watchlists.append({
                "name": w_name,
                "count": cnt
            })
    db["watchlists"] = available_watchlists

    sync_updates = {
        "total_analyzed": db["total_analyzed"],
        "long_count": db["long_count"],
        "short_count": db["short_count"],
        "neutral_count": db["neutral_count"],
        "timestamp": db["timestamp"],
        "watchlists": available_watchlists,
    }
    synced_by_sym = {a["symbol"]: a for a in pruned_assets}
    removed_sym_set = set(removed_syms)

    added_sym_set = set(added_syms)

    def _apply_watchlist_sync(cur_db):
        cur_assets = cur_db.get("assets", [])
        cur_by_sym = {a.get("symbol"): a for a in cur_assets if isinstance(a, dict) and "symbol" in a}
        merged_assets = []
        for sym, synced_a in synced_by_sym.items():
            cur_a = cur_by_sym.get(sym)
            if cur_a and (sym not in added_sym_set or cur_a.get("last_analyzed") is not None):
                # N2: Fuer bestehende (oder inzwischen gescannte) Assets von cur_db ausgehen, nur Watchlist-Metadaten setzen
                entry = dict(cur_a)
                for wf in ("watchlists", "source_watchlist", "currency"):
                    if wf in synced_a:
                        entry[wf] = synced_a[wf]
                if synced_a.get("name"):
                    entry["name"] = synced_a["name"]
            else:
                entry = dict(synced_a)
            merged_assets.append(entry)
        for cur_a in cur_assets:
            csym = cur_a.get("symbol") if isinstance(cur_a, dict) else None
            if csym and csym not in synced_by_sym and csym not in existing_by_sym and csym not in removed_sym_set:
                merged_assets.append(cur_a)
        merged_assets.sort(key=lambda x: x.get("score", 0), reverse=True)
        cur_db["assets"] = merged_assets
        cur_db.update(sync_updates)
        cur_db["total_analyzed"] = len(merged_assets)
        cur_db["long_count"] = sum(1 for a in merged_assets if a.get("signal") == "LONG")
        cur_db["short_count"] = sum(1 for a in merged_assets if a.get("signal") == "SHORT")
        cur_db["neutral_count"] = sum(1 for a in merged_assets if a.get("signal") == "NEUTRAL")

    db = update_json(DB_FILE, _apply_watchlist_sync, default_factory=dict, expected_type=dict)

    print("=" * 55)
    print(f"Synchronisation erfolgreich abgeschlossen! Gesamt-Assets: {len(pruned_assets)}")
    print(f"LONG: {db['long_count']} | SHORT: {db['short_count']} | NEUTRAL: {db['neutral_count']}")
    print("=" * 55 + "\n")

    # 7. Baue Dashboard und Artifact neu (optional)
    if rebuild:
        import subprocess
        subprocess.run([sys.executable, str(BASE_DIR / "build_dashboard.py")], check=True)


if __name__ == "__main__":
    sync_watchlists(rebuild=True)
