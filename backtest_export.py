#!/usr/bin/env python3
"""
Backtest-Export für den Admin-Bereich des Dashboards.
=====================================================
Führt die beiden Backtest-Quellen zu EINER kompakten, rein aggregierten Datei zusammen:

  1. knowledge_base/matrix_backtest_summary.json   (Matrix-Engine: Assets x 8 TF x 4 Modi)
  2. knowledge_base/asset_evaluations.json         (Onboarding neuer Watchlist-Assets)

Ausgabe: dashboard/backtest_results.json

Sichtbarkeits-Entscheidung: Das Dashboard liegt öffentlich. Deshalb werden NUR Aggregate
exportiert (pro Asset: Tier, bestes Setup, Verdict-Zähler, 8-Zeitrahmen-Streifen).
Keine Einzeltrades, keine Rohdaten pro Modus, keine Zugangsdaten.

Fehlertoleranz: Fehlende/defekte Quelldateien führen nie zum Abbruch der Pipeline.
"""

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent
KB_DIR = BASE_DIR / "knowledge_base"
MATRIX_SUMMARY = KB_DIR / "matrix_backtest_summary.json"
ONBOARDING_LOG = KB_DIR / "asset_evaluations.json"
BULK_LOG = KB_DIR / "asset_evaluations_bulk.json"
OUT_FILE = BASE_DIR / "dashboard" / "backtest_results.json"

TF_ORDER = ["15m", "30m", "1h", "4h", "8h", "1D", "3d", "1w"]
VERDICT_RANK = {"ROBUST_EDGE": 3, "NEUTRAL_UNCERTAIN": 2, "TOXIC_BLEED": 1, "NO_TRADES": 0}

# Schwellen für die Markierung "geringe Datenbasis"
MIN_TRADES = 30
MIN_OOS_TRADES = 10
NEW_ASSET_DAYS = 7


def _load_json(path: Path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _tf_key(tf: str) -> str:
    """Normalisiert Zeitrahmen-Schreibweisen (z.B. '1W' -> '1w', '3D' -> '3d')."""
    t = str(tf)
    low = t.lower()
    if low in ("1w", "3d", "15m", "30m", "1h", "4h", "8h"):
        return low
    if low == "1d":
        return "1D"
    return t


def _is_robust(row: Dict[str, Any]) -> bool:
    """Gleiche Kriterien wie asset_onboarding_evaluator (robustes Setup)."""
    return (
        row.get("verdict") == "ROBUST_EDGE"
        and (row.get("oos_trades") or 0) >= 5
        and (row.get("oos_r") or 0) > 1.0
    )


def _derive_tier(robust: List[Dict[str, Any]], total_r: float, total_trades: int) -> str:
    """Gleiche Tier-Regeln wie asset_onboarding_evaluator.evaluate_single_symbol."""
    if len(robust) >= 2 or (len(robust) >= 1 and any((s.get("profit_factor") or 0) >= 1.5 for s in robust)):
        return "PILOT_LIVE"
    if total_r > 0 and total_trades >= 10:
        return "SHADOW_PAPER"
    return "INFORMATIV"


def _pick_best(rows: List[Dict[str, Any]], robust: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Bestes Setup: robuste Setups nach OOS-R, sonst bestes E(R) mit mindestens 10 Trades."""
    if robust:
        return max(robust, key=lambda r: r.get("oos_r") or 0)
    traded = [r for r in rows if (r.get("trades") or 0) >= 10]
    if traded:
        return max(traded, key=lambda r: r.get("expectancy_r") or -999)
    traded_any = [r for r in rows if (r.get("trades") or 0) > 0]
    if traded_any:
        return max(traded_any, key=lambda r: r.get("expectancy_r") or -999)
    return None


def _aggregate_rows(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Aggregiert alle TF x Modus Zeilen eines Assets."""
    counts = {"ROBUST_EDGE": 0, "NEUTRAL_UNCERTAIN": 0, "TOXIC_BLEED": 0, "NO_TRADES": 0}
    strip: Dict[str, str] = {}
    total_trades = 0
    total_r = 0.0
    for r in rows:
        v = r.get("verdict", "NO_TRADES")
        counts[v] = counts.get(v, 0) + 1
        tf = _tf_key(r.get("timeframe", ""))
        cur = strip.get(tf)
        if cur is None or VERDICT_RANK.get(v, 0) > VERDICT_RANK.get(cur, 0):
            strip[tf] = v
        total_trades += int(r.get("trades") or 0)
        total_r += float(r.get("total_r") or 0.0)

    robust = [r for r in rows if _is_robust(r)]
    best = _pick_best(rows, robust)
    best_out = None
    low_data = True
    if best:
        best_out = {
            "timeframe": _tf_key(best.get("timeframe", "")),
            "mode": best.get("mode"),
            "trades": int(best.get("trades") or 0),
            "win_rate": best.get("win_rate"),
            "profit_factor": best.get("profit_factor"),
            "expectancy_r": best.get("expectancy_r"),
            "oos_trades": int(best.get("oos_trades") or 0),
            "oos_r": best.get("oos_r"),
            "max_dd_pct": best.get("max_dd_pct"),
            "verdict": best.get("verdict"),
        }
        low_data = best_out["trades"] < MIN_TRADES or best_out["oos_trades"] < MIN_OOS_TRADES

    return {
        "tier": _derive_tier(robust, total_r, total_trades),
        "combos": len(rows),
        "verdicts": counts,
        "robust_count": len(robust),
        "total_trades": total_trades,
        "total_r": round(total_r, 2),
        "tf_strip": [strip.get(tf, "NO_TRADES") for tf in TF_ORDER],
        "best": best_out,
        "low_data": low_data,
    }


def _active_matrix_whitelist_targets() -> set:
    """Aktive Watchlist-Ziele + TRIAD_WHITELIST-Symbole (um verwaiste Matrix-Altlasten auszublenden)."""
    keep = set()
    db = _load_json(BASE_DIR / "dashboard" / "market_analysis_db.json", {})
    try:
        from asset_onboarding_evaluator import resolve_asset_target
    except Exception:
        resolve_asset_target = None

    for a in (db.get("assets") or []):
        sym = a.get("symbol")
        if sym:
            keep.add(str(sym).upper())
            if resolve_asset_target:
                t = resolve_asset_target(sym)
                if t.get("symbol"):
                    keep.add(str(t["symbol"]).upper())

    try:
        from circuit_breaker import TRIAD_WHITELIST
        for cell in TRIAD_WHITELIST.values():
            for s in cell.get("symbols", []):
                keep.add(str(s).upper())
    except Exception:
        pass
    return keep


def _from_matrix() -> Dict[str, Dict[str, Any]]:
    data = _load_json(MATRIX_SUMMARY, [])
    if not isinstance(data, list):
        return {}
    keep_targets = _active_matrix_whitelist_targets()
    try:
        stamp = datetime.fromtimestamp(os.path.getmtime(MATRIX_SUMMARY), tz=timezone.utc).isoformat()
    except Exception:
        stamp = None
    by_sym: Dict[str, List[Dict[str, Any]]] = {}
    meta: Dict[str, Dict[str, Any]] = {}
    for row in data:
        if not isinstance(row, dict) or not row.get("symbol"):
            continue
        s = str(row["symbol"])
        if keep_targets and s.upper() not in keep_targets:
            continue
        by_sym.setdefault(s, []).append(row)
        meta.setdefault(s, {"name": row.get("name") or s, "category": row.get("category") or ""})
    out = {}
    for s, rows in by_sym.items():
        agg = _aggregate_rows(rows)
        agg.update({"symbol": s, "name": meta[s]["name"], "category": meta[s]["category"],
                    "source": "matrix", "evaluated_at": stamp})
        out[s] = agg
    return out


def _from_onboarding(data=None, source: str = "onboarding") -> Dict[str, Dict[str, Any]]:
    if data is None:
        data = _load_json(ONBOARDING_LOG, [])
    if not isinstance(data, list):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for ev in data:  # Liste ist neueste-zuerst: erster Treffer pro Symbol gewinnt
        if not isinstance(ev, dict):
            continue
        key = ev.get("raw_symbol") or ev.get("symbol")
        if not key or key in out:
            continue
        rows: List[Dict[str, Any]] = []
        for tf, modes in (ev.get("detailed_results") or {}).items():
            if not isinstance(modes, dict):
                continue
            for mode, res in modes.items():
                if isinstance(res, dict):
                    r = dict(res)
                    r["timeframe"] = tf
                    r["mode"] = mode
                    rows.append(r)
        agg = _aggregate_rows(rows)
        # Das beim Onboarding gespeicherte Tier ist maßgeblich
        if ev.get("tier"):
            agg["tier"] = ev["tier"]
        agg.update({"symbol": key, "data_symbol": ev.get("symbol") or key,
                    "name": ev.get("name") or key, "category": ev.get("category") or "",
                    "source": source, "evaluated_at": ev.get("evaluated_at"),
                    "recommendation": ev.get("recommendation")})
        out[key] = agg
    return out


def _mark_new(entry: Dict[str, Any], now: datetime) -> bool:
    if entry.get("source") != "onboarding" or not entry.get("evaluated_at"):
        return False
    try:
        dt = datetime.fromisoformat(str(entry["evaluated_at"]))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (now - dt).days < NEW_ASSET_DAYS
    except Exception:
        return False


def export_backtest_results() -> Optional[Path]:
    """Schreibt dashboard/backtest_results.json. Gibt den Pfad zurück oder None bei Fehler."""
    try:
        merged = _from_matrix()
        bulk = _load_json(BULK_LOG, {})
        bulk_results = bulk.get("results", []) if isinstance(bulk, dict) else []
        raw_untestable = bulk.get("untestable", []) if isinstance(bulk, dict) else []
        untest_map: Dict[str, Dict[str, Any]] = {}
        for u in raw_untestable:
            if isinstance(u, dict) and u.get("raw_symbol"):
                rk = str(u["raw_symbol"]).upper()
                untest_map[rk] = {"raw_symbol": rk, "reason": u.get("reason") or "Keine Datenquelle"}
        untestable = sorted(untest_map.values(), key=lambda x: x["raw_symbol"])

        bulk_map = _from_onboarding(bulk_results, "bulk")
        onb_map = _from_onboarding(None, "onboarding")
        # Cross-Source & Tradegate-Deduplizierung:
        # 1. Falls bulk/onboarding ein Matrix-Data-Symbol abdeckt, Matrix-Duplikat entfernen
        for src_map in (bulk_map, onb_map):
            for entry in src_map.values():
                dsym = entry.get("data_symbol")
                if dsym and dsym in merged and dsym != entry.get("symbol"):
                    merged.pop(dsym, None)
            merged.update(src_map)  # Onboarding-Ergebnis ersetzt Matrix-/Bulk-Eintrag gleichen Symbols

        # 2. Kollidieren mehrere Einträge auf dasselbe data_symbol (z.B. NYSE:PG und TRADEGATE:PRG -> PG):
        #    Primär-Listing (nicht TRADEGATE:) schlägt TRADEGATE:, bei Gleichstand onboarding > bulk > matrix
        src_rank = {"onboarding": 3, "bulk": 2, "matrix": 1}

        def _entry_prio(entry: Dict[str, Any]) -> tuple:
            sym_u = str(entry.get("symbol", "")).upper()
            not_tg = 0 if sym_u.startswith("TRADEGATE:") else 1
            return (not_tg, src_rank.get(entry.get("source", ""), 0))

        dedup_by_data: Dict[str, Dict[str, Any]] = {}
        for entry in merged.values():
            dkey = str(entry.get("data_symbol") or entry.get("symbol") or "").upper()
            prev = dedup_by_data.get(dkey)
            if prev is None or _entry_prio(entry) > _entry_prio(prev):
                dedup_by_data[dkey] = entry

        now = datetime.now(timezone.utc)
        assets = list(dedup_by_data.values())
        for a in assets:
            a.pop("data_symbol", None)
            a["is_new"] = _mark_new(a, now)

        tier_order = {"PILOT_LIVE": 0, "SHADOW_PAPER": 1, "INFORMATIV": 2}
        assets.sort(key=lambda a: (tier_order.get(a["tier"], 3), -(a["robust_count"]), -(a["total_r"])))

        payload = {
            "generated_at": now.isoformat(),
            "tf_order": TF_ORDER,
            "thresholds": {"min_trades": MIN_TRADES, "min_oos_trades": MIN_OOS_TRADES},
            "totals": {
                "assets": len(assets),
                "pilot_live": sum(1 for a in assets if a["tier"] == "PILOT_LIVE"),
                "shadow_paper": sum(1 for a in assets if a["tier"] == "SHADOW_PAPER"),
                "informativ": sum(1 for a in assets if a["tier"] == "INFORMATIV"),
                "new": sum(1 for a in assets if a["is_new"]),
                "low_data": sum(1 for a in assets if a["low_data"]),
                "untestable": len(untestable),
            },
            "untestable": untestable,
            "assets": assets,
        }

        OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = OUT_FILE.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, OUT_FILE)
        return OUT_FILE
    except Exception as e:  # nie die Pipeline gefährden
        print(f"⚠️ Backtest-Export fehlgeschlagen: {e}", file=sys.stderr)
        return None


if __name__ == "__main__":
    p = export_backtest_results()
    if p:
        print(f"✅ Backtest-Export: {p} ({p.stat().st_size / 1024:.1f} KB)")
    else:
        sys.exit(1)
