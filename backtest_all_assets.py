#!/usr/bin/env python3
"""
Gesamt-Backtest für alle noch nicht getesteten Watchlist-Assets.
================================================================
- Quellen: kostenlos (Binance REST / Yahoo Finance). Kein MCP, keine KI-Tokens.
- Symbole: alle Assets aus dashboard/market_analysis_db.json + EXTRA_SYMBOLS (neue Diversifikations-Aktien)
- Überspringt: bereits getestete Ziele (Matrix, Onboarding, frühere Läufe dieses Skripts)
- Wiederaufnehmbar: jedes Ergebnis wird sofort gespeichert
- Keine Push-Nachricht pro Asset; am Ende eine Sammelzusammenfassung (--no-notify zum Abschalten)

Ausgabe: knowledge_base/asset_evaluations_bulk.json
Aufruf:  python3 backtest_all_assets.py [--limit N] [--only SYM,SYM] [--retry-untestable] [--no-notify]
"""

import argparse
import json
import os
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
KB_DIR = BASE_DIR / "knowledge_base"
DB_FILE = BASE_DIR / "dashboard" / "market_analysis_db.json"
OUT_FILE = KB_DIR / "asset_evaluations_bulk.json"
MATRIX_SUMMARY = KB_DIR / "matrix_backtest_summary.json"
ONBOARDING_LOG = KB_DIR / "asset_evaluations.json"

# Von dir in die Liste "Aktien" aufgenommene Diversifikations-Assets
EXTRA_SYMBOLS = [
    "NYSE:PG", "NYSE:JNJ", "NYSE:MCD", "NASDAQ:COST", "NYSE:DUK", "NYSE:NEE", "NYSE:O", "NYSE:AMT",
    "NYSE:LMT", "NYSE:NOC", "NYSE:XOM", "XETR:DTE", "XETR:MUV2", "NASDAQ:TLT", "NASDAQ:IEF",
    "AMEX:TIP", "AMEX:XLU", "AMEX:KMLM", "AMEX:BTAL",
    "ICEUS:KC1!", "ICEUS:SB1!", "ICEUS:CC1!", "CBOT:ZW1!",
    "FX:USDJPY", "FX:USDCHF", "TVC:US10Y", "BINANCE:TRXUSDT",
    "BINANCE:NEARUSDT", "XETR:ALV",
]


def _load(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save(state):
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_FILE.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT_FILE)


def _target_key(t):
    return f"{t['source']}:{t['symbol']}"


def _add_untestable(state, raw, reason):
    raw_u = raw.upper()
    state["untestable"] = [u for u in state["untestable"] if str(u.get("raw_symbol", "")).upper() != raw_u]
    state["untestable"].append({"raw_symbol": raw_u, "reason": reason})


def _enrich_existing_names(state, db_names, resolve_asset_target):
    """Aktualisiert bereits gespeicherte Ergebnisse (z. B. NYSE:PG -> Procter & Gamble)."""
    changed = False
    for r in state.get("results", []):
        raw = str(r.get("raw_symbol", "")).upper()
        if not raw:
            continue
        t = resolve_asset_target(raw)
        if r.get("name") == r.get("symbol"):
            if t.get("name") and t["name"] != t["symbol"]:
                r["name"] = t["name"]
                changed = True
            elif raw in db_names and db_names[raw] and db_names[raw] != r.get("symbol"):
                r["name"] = db_names[raw]
                changed = True
        if t.get("category") and t["category"] != "n/a" and r.get("category") != t["category"]:
            r["category"] = t["category"]
            changed = True
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--only", type=str, default="")
    ap.add_argument("--retry-untestable", action="store_true")
    ap.add_argument("--no-notify", action="store_true")
    ap.add_argument("--download-only", action="store_true", help="Lädt nur das tiefe History-Archiv für alle 8 Timeframes ohne Backtests")
    ap.add_argument("--include-matrix", action="store_true", help="Bezieht die alten Matrix-Assets mit ein (entfernt 'abgeleitet')")
    ap.add_argument("--recalc-all", action="store_true", help="Berechnet alle testbaren Assets mit dem tiefen Archiv neu")
    ap.add_argument("--sleep", type=float, default=1.0)
    args = ap.parse_args()

    from asset_onboarding_evaluator import resolve_asset_target, evaluate_single_symbol
    from backtest_data_loader import get_cached_bars
    from backtest_matrix_engine import TIMEFRAMES
    from backtest_symbol_map import save_runtime_override, crypto_base

    state = _load(OUT_FILE, {"results": [], "untestable": []})
    state.setdefault("results", [])
    state.setdefault("untestable", [])
    if args.retry_untestable:
        state["untestable"] = []

    db = _load(DB_FILE, {})
    db_names = {}
    raws = []
    for a in db.get("assets", []):
        if a.get("symbol"):
            sym_u = a["symbol"].upper()
            raws.append(sym_u)
            if a.get("name"):
                db_names[sym_u] = a["name"]

    if _enrich_existing_names(state, db_names, resolve_asset_target):
        _save(state)

    # Bereits getestete Ziel-Symbole
    if args.include_matrix or args.recalc_all:
        done_symbols = set()
    else:
        done_symbols = {r.get("symbol") for r in _load(MATRIX_SUMMARY, []) if isinstance(r, dict)}

    if args.recalc_all or args.download_only:
        done_keys = set()
        done_raw = set()
    else:
        done_keys = {r.get("target_key") for r in state["results"]}
        done_raw = {str(r.get("raw_symbol", "")).upper() for r in state["results"]}
        for ev in _load(ONBOARDING_LOG, []):
            if isinstance(ev, dict):
                done_symbols.add(ev.get("symbol"))
                if ev.get("raw_symbol"):
                    done_raw.add(str(ev["raw_symbol"]).upper())
    untestable_raw = {str(u.get("raw_symbol", "")).upper() for u in state["untestable"]}

    raws += EXTRA_SYMBOLS
    seen = set()
    raws = [r.upper() for r in raws if not (r.upper() in seen or seen.add(r.upper()))]
    if args.only:
        wanted = {x.strip().upper() for x in args.only.split(",") if x.strip()}
        raws = [r for r in raws if r in wanted]

    # Planung
    plan = []
    planned_keys = set()
    skipped_done = []
    for raw in raws:
        if raw in done_raw or raw in untestable_raw:
            continue
        t = resolve_asset_target(raw)
        if t.get("untestable") or t.get("source") == "none":
            _add_untestable(state, raw, t.get("untestable") or "Keine Datenquelle")
            continue
        key = _target_key(t)
        if t["symbol"] in done_symbols or key in done_keys or key in planned_keys:
            skipped_done.append((raw, t["symbol"]))
            continue
        planned_keys.add(key)
        plan.append((raw, t, key))
    _save(state)
    if args.limit:
        plan = plan[: args.limit]

    mode_str = "DOWNLOAD-ONLY (8 Timeframes)" if args.download_only else "BACKTEST"
    print(f"📋 [{mode_str}] {len(raws)} Symbole | {len(plan)} im Plan | {len(skipped_done)} übersprungen | "
          f"{len(state['untestable'])} nicht testbar", flush=True)

    new_results = []
    total_bars_downloaded = 0
    assets_with_bars = 0
    max_bars_entry = (0, "", "")
    t0 = time.time()
    for i, (raw, target, key) in enumerate(plan, 1):
        print(f"\n[{i}/{len(plan)}] {raw} -> {target['source']}:{target['symbol']}", flush=True)
        try:
            # Probe: Gibt es überhaupt Tagesdaten? (inkl. Rate-Limit-Retry für Yahoo)
            bars = get_cached_bars(target, interval="1d")
            if not bars and target["source"] == "yahoo":
                print("   ⏳ Yahoo leer – warte 3s und wiederhole einmalig...", flush=True)
                time.sleep(3)
                bars = get_cached_bars(target, interval="1d", force_refresh=True)

            if not bars and target["source"] == "binance":
                base = crypto_base(target["symbol"]) or target["symbol"].replace("USDT", "")
                alt = {"raw_symbol": raw, "symbol": f"{base}-USD", "name": db_names.get(raw, base),
                       "category": "Crypto", "source": "yahoo"}
                bars = get_cached_bars(alt, interval="1d")
                if not bars:
                    time.sleep(3)
                    bars = get_cached_bars(alt, interval="1d", force_refresh=True)
                if bars:
                    print(f"   ↪ Fallback Yahoo {alt['symbol']}", flush=True)
                    save_runtime_override(raw, alt)
                    target, key = alt, _target_key(alt)

            if not bars or len(bars) < 100:
                _add_untestable(state, raw, "Keine ausreichenden Kursdaten in Yahoo/Binance")
                _save(state)
                print("   ⛔ nicht testbar (keine Daten)", flush=True)
                time.sleep(args.sleep)
                continue

            if args.download_only:
                asset_bars_sum = 0
                tf_summary = []
                for tf in TIMEFRAMES:
                    tf_bars = bars if tf == "1d" else get_cached_bars(target, interval=tf)
                    cnt_b = len(tf_bars)
                    asset_bars_sum += cnt_b
                    tf_summary.append(f"{tf}:{cnt_b}")
                    if cnt_b > max_bars_entry[0]:
                        max_bars_entry = (cnt_b, raw, tf)
                total_bars_downloaded += asset_bars_sum
                assets_with_bars += 1
                print(f"   💾 Archiviert ({asset_bars_sum:,} Kerzen): {' | '.join(tf_summary)}", flush=True)
                time.sleep(0.15)
                continue

            res = evaluate_single_symbol(raw)
            if not res.get("detailed_results"):
                _add_untestable(state, raw, "Zu wenig Historie für die Zeitrahmen-Matrix")
                _save(state)
                print("   ⛔ nicht testbar (zu wenig Historie)", flush=True)
            else:
                if res.get("name") == res.get("symbol") and raw in db_names and db_names[raw]:
                    res["name"] = db_names[raw]
                res["target_key"] = key
                res["source_run"] = "bulk"
                state["results"] = [r for r in state["results"] if str(r.get("raw_symbol", "")).upper() != raw]
                state["results"].append(res)
                new_results.append(res)
                _save(state)

            if len(new_results) > 0 and len(new_results) % 10 == 0:
                try:
                    from backtest_export import export_backtest_results
                    export_backtest_results()
                    print("   📤 Zwischenstand nach backtest_results.json exportiert", flush=True)
                except Exception as ex:
                    print(f"   ⚠️ Zwischen-Export fehlgeschlagen: {ex}", file=sys.stderr)
        except Exception as e:
            print(f"   ⚠️ Fehler: {e}", file=sys.stderr)
            traceback.print_exc()
        time.sleep(args.sleep)

    mins = (time.time() - t0) / 60
    if args.download_only:
        avg_bars = round(total_bars_downloaded / assets_with_bars) if assets_with_bars else 0
        print("\n" + "=" * 60)
        print(f"✅ Deep-Download fertig in {mins:.1f} min: {assets_with_bars} Assets archiviert | "
              f"Gesamt-Kerzen: {total_bars_downloaded:,} (Ø {avg_bars:,}/Asset) | "
              f"Rekord: {max_bars_entry[0]:,} Bars ({max_bars_entry[1]} {max_bars_entry[2]}) | "
              f"nicht testbar: {len(state['untestable'])}")
        return

    tiers = {}
    for r in new_results:
        tiers[r["tier"]] = tiers.get(r["tier"], 0) + 1
    print("\n" + "=" * 60)
    print(f"✅ Fertig in {mins:.1f} min: {len(new_results)} neu getestet {tiers} | "
          f"nicht testbar gesamt: {len(state['untestable'])}")

    try:
        from backtest_export import export_backtest_results
        export_backtest_results()
        print("📤 backtest_results.json aktualisiert")
    except Exception as e:
        print(f"⚠️ Export fehlgeschlagen: {e}", file=sys.stderr)

    if new_results and not args.no_notify:
        try:
            from notifications import send_telegram_alert
            pilot = [r for r in new_results if r["tier"] == "PILOT_LIVE"]
            lines = ["📈 <b>Gesamt-Backtest abgeschlossen</b>", "━━━━━━━━━━━━━━━━━━━━━━",
                     f"Neu getestet: <b>{len(new_results)}</b> | PILOT_LIVE: {tiers.get('PILOT_LIVE', 0)} | "
                     f"SHADOW_PAPER: {tiers.get('SHADOW_PAPER', 0)} | INFORMATIV: {tiers.get('INFORMATIV', 0)}",
                     f"Nicht testbar: {len(state['untestable'])}",
                     "Details im Dashboard: Admin → Backtest-Ergebnisse (viele Treffer mit geringer Datenbasis)."]
            if pilot:
                lines.append("Top PILOT_LIVE: " + ", ".join(r["raw_symbol"] for r in pilot[:8]))
            send_telegram_alert("\n".join(lines))
        except Exception as e:
            print(f"Hinweis: Zusammenfassung nicht gesendet: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
