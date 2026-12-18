#!/usr/bin/env python3
"""
Gedrosselter täglicher TradingView-MCP Deep-History Batch-Downloader.
======================================================================
Holt abseits der kostenlosen Yahoo/Binance-Quellen nach und nach bis zu
5.000 Intraday-Kerzen (1h, 30m, 15m) über `mcp-tv-get-ohlcv` für nicht-Krypto
Watchlist-Assets, mergt sie dauerhaft ins Archiv, aktualisiert aggregierte
Timeframes (4h, 8h) und rechnet sofort den Backtest + Dashboard-Export neu.

Sicherheits- & Quota-Regeln:
- Hard Cap: max. 45 Calls pro Lauf (15 Assets x 3 Timeframes) und
  max. 60 MCP-Calls pro Tag gesamt.
- Prüft vor jedem Call tv_mcp_quota.is_suspended().
- 2.5s Pause zwischen Calls; bei jedem Cooldown/Limit sofortiger sauberer Abbruch.
"""

import argparse
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
KB_DIR = BASE_DIR / "knowledge_base"
DB_FILE = BASE_DIR / "dashboard" / "market_analysis_db.json"
STATE_FILE = KB_DIR / "tv_deep_history_state.json"
BULK_FILE = KB_DIR / "asset_evaluations_bulk.json"


from db_store import atomic_write_json, file_lock, load_json_strict, update_json


_EXACT_INDEX_TARGETS = {
    "SP:SPX": "^GSPC",
    "TVC:DJI": "^DJI",
    "TVC:NDX": "^NDX",
    "TVC:UKX": "^FTSE",
    "TVC:NI225": "^N225",
}


def is_primary_yahoo_match(raw: str, target_src: str, target_sym: str) -> bool:
    """True nur dann, wenn TradingView-Symbol und Yahoo-Target exakt derselben Boerse & Waehrung entsprechen."""
    if target_src != "yahoo":
        return False
    pref, _, ticker = raw.upper().partition(":")
    if not ticker:
        pref, ticker = "", raw.upper()
    if pref in ("NASDAQ", "NYSE", "AMEX", "OTC"):
        return target_sym == ticker
    if pref == "XETR":
        return target_sym == f"{ticker}.DE" or (ticker == "DAX" and target_sym == "^GDAXI")
    if pref == "FWB":
        return target_sym in (f"{ticker}.F", f"{ticker}.DE") or (ticker == "DAX" and target_sym == "^GDAXI")
    return _EXACT_INDEX_TARGETS.get(raw.upper()) == target_sym


def _load(path: Path, default):
    path = Path(path)
    if path == STATE_FILE:
        with file_lock(path):
            return load_json_strict(path, lambda: default, expected_type=dict)
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return default


def _save_state(st: Dict[str, Any]) -> None:
    st["updated_at"] = datetime.now(timezone.utc).isoformat()
    atomic_write_json(STATE_FILE, st, indent=2)


def fetch_tv_ohlcv_bars(symbol: str, interval: str, count: int = 5000, token: str = "") -> List[Dict[str, Any]]:
    import tv_mcp_quota
    if tv_mcp_quota.is_suspended():
        return []
    tv_mcp_quota.record_mcp_call("ohlcv")
    req_data = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "mcp-tv-get-ohlcv",
            "arguments": {"symbol": symbol, "interval": interval, "count": count}
        }
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream, application/json"
    }
    req = urllib.request.Request("https://mcp.tradingview.com/mcp", data=json.dumps(req_data).encode("utf-8"), headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = resp.read().decode("utf-8")
        try:
            res = json.loads(body)
        except Exception:
            lines = [l[5:] for l in body.splitlines() if l.startswith("data:")]
            res = json.loads(lines[0]) if lines else {}
        result = res.get("result") or {}
        content = result.get("content") or []
        txt = content[0].get("text", "") if content and isinstance(content, list) else ""
        if result.get("isError") or "TOOL_QUOTA_EXCEEDED" in txt or "cooldown" in txt.lower() or "suspended" in txt.lower():
            tv_mcp_quota.mark_suspended(txt or "TV MCP error")
            raise RuntimeError(f"MCP_QUOTA_OR_ERROR: {txt[:180]}")
        parsed = json.loads(txt)
        raw_bars = parsed.get("bars", [])
        norm = []
        for b in raw_bars:
            if isinstance(b, dict) and "t" in b and "c" in b:
                norm.append({
                    "t": int(b["t"]),
                    "o": float(b.get("o", b["c"])),
                    "h": float(b.get("h", b["c"])),
                    "l": float(b.get("l", b["c"])),
                    "c": float(b["c"]),
                    "v": float(b.get("v") or 0.0),
                })
        return norm


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-calls", type=int, default=45, help="Max MCP-Calls in diesem Lauf (Standard: 45 = 15 Assets x 3 TF)")
    ap.add_argument("--daily-cap", type=int, default=60, help="Harter Tagesdeckel über alle Tools (Standard: 60)")
    ap.add_argument("--sleep", type=float, default=2.5, help="Pause zwischen MCP-Calls in Sekunden")
    args = ap.parse_args()

    import tv_mcp_quota
    from fetch_real_ohlcv_cache import refresh_access_token
    from asset_onboarding_evaluator import resolve_asset_target, evaluate_single_symbol
    from backtest_data_loader import merge_and_save_bars, aggregate_bars
    from backtest_symbol_map import CRYPTO_YAHOO_MAP

    if tv_mcp_quota.is_suspended():
        st_q = tv_mcp_quota.get_status_summary()
        print(f"⏸️ TV MCP Quota-Pause aktiv bis {st_q.get('suspended_until_iso')}. Überspringe Deep-Batch.")
        return

    st_q = tv_mcp_quota.get_status_summary()
    if st_q["calls_today_total"] >= args.daily_cap:
        print(f"⏸️ Tagesdeckel ({st_q['calls_today_total']}/{args.daily_cap}) bereits erreicht.")
        return

    token = refresh_access_token()
    if not token:
        print("⚠️ Kein gültiges TradingView MCP Token verfügbar.")
        return

    state = _load(STATE_FILE, {"completed_symbols": {}, "last_run": ""})
    completed = state.setdefault("completed_symbols", {})

    db = _load(DB_FILE, {})
    raw_candidates = []
    for a in (db.get("assets") or []):
        raw = str(a.get("symbol") or "").upper()
        if not raw or raw in completed:
            continue
        t = resolve_asset_target(raw)
        if t.get("untestable") or t.get("source") in ("none", "binance") or raw in CRYPTO_YAHOO_MAP:
            continue
        prio = 0 if is_primary_yahoo_match(raw, t["source"], t["symbol"]) else (2 if raw.startswith("TRADEGATE:") else 1)
        raw_candidates.append((prio, raw, t))

    raw_candidates.sort(key=lambda x: x[0])
    candidates = []
    seen_arch_targets = set()
    for prio, raw, t in raw_candidates:
        arch_src, arch_sym = (t["source"], t["symbol"]) if prio == 0 else ("tv", raw)
        arch_key = f"{arch_src}:{arch_sym}"
        if arch_key in seen_arch_targets:
            continue
        seen_arch_targets.add(arch_key)
        candidates.append((prio, raw, t))
    if not candidates:
        print("✅ Alle testbaren Nicht-Krypto-Assets haben bereits ihre tiefe TV-Intraday-Historie!")
        return

    calls_used_here = 0
    updated_assets = []
    print(f"📡 Starte gedrosselten TV-MCP Deep-Batch (Kandidaten offen: {len(candidates)} | Budget: max {args.max_calls} Calls, Tagescap {args.daily_cap})")

    for _, raw, target in candidates:
        cur_today = tv_mcp_quota.get_status_summary()["calls_today_total"]
        if calls_used_here + 3 > args.max_calls or cur_today + 3 > args.daily_cap or tv_mcp_quota.is_suspended():
            print(f"🛑 Budget/Cap erreicht (Lauf: {calls_used_here}, Heute: {cur_today}/{args.daily_cap}). Rest morgen.")
            break

        src, sym = target["source"], target["symbol"]
        if is_primary_yahoo_match(raw, src, sym):
            arch_src, arch_sym = src, sym
        else:
            # Cross-Listings (z. B. TRADEGATE EUR), Spot/CFD-Proxies oder abweichende Kontrakte
            # strikt im eigenen tv-Archiv halten, niemals in yahoo:* mischen (TR-11).
            arch_src, arch_sym = "tv", raw

        bars_added_info = {}
        aborted = False
        for tf in ("1h", "30m", "15m"):
            try:
                tv_bars = fetch_tv_ohlcv_bars(raw, tf, count=5000, token=token)
                calls_used_here += 1
                if tv_bars:
                    merged = merge_and_save_bars(arch_src, arch_sym, tf, tv_bars)
                    bars_added_info[tf] = len(merged)
                time.sleep(args.sleep)
            except Exception as e:
                print(f"⚠️ Abbruch bei {raw} ({tf}): {e}")
                aborted = True
                break

        if aborted:
            break

        # 4h & 8h automatisch aus neuem tiefem 1h-Archiv neu aggregieren
        h1_bars = merge_and_save_bars(arch_src, arch_sym, "1h", [])
        if h1_bars:
            merge_and_save_bars(arch_src, arch_sym, "4h", aggregate_bars(h1_bars, 4))
            merge_and_save_bars(arch_src, arch_sym, "8h", aggregate_bars(h1_bars, 8))

        completed[raw] = {
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "target": f"{arch_src}:{arch_sym}",
            "bars": bars_added_info,
        }
        state["last_run"] = datetime.now(timezone.utc).isoformat()
        _save_state(state)

        # Sofort Re-Backtest für genau dieses aktualisierte Asset anstoßen (auf derselben Quelle wie das geladene Archiv!)
        if bars_added_info:
            eval_override = None
            if arch_src == "tv":
                base_target = resolve_asset_target(raw)
                eval_override = {
                    "raw_symbol": raw,
                    "symbol": arch_sym,
                    "source": "tv",
                    "name": base_target.get("name", raw),
                    "category": base_target.get("category", "Tradegate / EU"),
                    "untestable": None,
                }
            res = evaluate_single_symbol(raw, target_override=eval_override)
            if res.get("detailed_results"):
                res["target_key"] = f"{arch_src}:{arch_sym}"
                res["source_run"] = "tv_deep_batch"

                def _update_bulk(bulk_data):
                    results = [r for r in bulk_data.get("results", []) if str(r.get("raw_symbol", "")).upper() != raw]
                    results.append(res)
                    bulk_data["results"] = results
                    bulk_data.setdefault("untestable", [])
                    bulk_data["updated_at"] = datetime.now(timezone.utc).isoformat()

                update_json(BULK_FILE, _update_bulk, default_factory=lambda: {"results": [], "untestable": []}, indent=1)
                updated_assets.append((raw, res["tier"], bars_added_info))

    if updated_assets:
        try:
            from backtest_export import export_backtest_results
            export_backtest_results()
            print(f"📤 backtest_results.json nach {len(updated_assets)} Deep-Updates aktualisiert.")
        except Exception as e:
            print(f"⚠️ Export-Warnung: {e}", file=sys.stderr)

    print(f"✅ TV Deep-Batch beendet: {len(updated_assets)} Assets aktualisiert ({calls_used_here} MCP-Calls verbraucht).")


if __name__ == "__main__":
    main()
