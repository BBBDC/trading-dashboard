#!/usr/bin/env python3
"""
backtest_audit/shadow_wma233_8h.py
==================================
Prospektiver Shadow-Paper-Runner fuer den vorab registrierten Holdout-Gewinner:
  CRYPTO_8h | BL_WMA233_Trend (BTCUSDT, ETHUSDT, BNBUSDT, XRPUSDT, SOLUSDT)

Nutzt das isolierte Schattenbuch (knowledge_base/shadow_paper_portfolio.json) aus
shadow_paper_book.py mit identischer Exit-Paritaet (SL vor TP, TP1=+1.5R 50% + BE/Trail,
TP2=+3.0R, 20 bp Round-Turn Friktion) ohne Eingriff in degencoder/triad_whitelist_dynamic.json.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.indicators import atr_wilder
from backtest_audit.run_single_indicator_study import _wma_series
from backtest_data_loader import fetch_binance_klines_chunk
from shadow_paper_book import (
    EXIT_MODEL_VERSION,
    load_shadow_book,
    save_shadow_book,
)

SYMBOLS_8H = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]
COST_RT_FRAC = 0.0020  # 20 bp Round-Turn
ENGINE_VERSION = "wma233_trend_8h_v1"


def fetch_recent_8h_bars(symbol: str, limit: int = 300) -> List[Dict[str, Any]]:
    """Fetch latest closed+live 8h bars from Binance Spot REST API."""
    bars = fetch_binance_klines_chunk(symbol, interval="8h", limit=limit)
    bars.sort(key=lambda x: int(x["t"]))
    # Drop the still-open current 8h bar so signals only evaluate closed bars
    now_ts = int(datetime.now(timezone.utc).timestamp())
    closed = [b for b in bars if int(b["t"]) + 28800 <= now_ts]
    return closed


def evaluate_latest_signal(bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Evaluate WMA(233) cross on the most recently closed 8h bar."""
    if len(bars) < 236:
        return {"signal": 0, "reason": "insufficient_bars"}
    c = [float(b["c"]) for b in bars]
    h = [float(b["h"]) for b in bars]
    l = [float(b["l"]) for b in bars]
    wma233 = _wma_series(c, 233)
    atr14 = atr_wilder(h, l, c, 14)

    t = len(bars) - 1
    if wma233[t] is None or wma233[t - 1] is None or atr14[t] is None:
        return {"signal": 0, "reason": "warmup"}

    sig = 0
    if c[t] > wma233[t] and c[t - 1] <= wma233[t - 1]:
        sig = 1
    elif c[t] < wma233[t] and c[t - 1] >= wma233[t - 1]:
        sig = -1

    return {
        "signal": sig,
        "bar_t": int(bars[t]["t"]),
        "close": c[t],
        "wma233": round(float(wma233[t]), 6),
        "atr14": float(atr14[t]),
    }


def _recompute_metrics(book: Dict[str, Any]) -> None:
    closed = book.get("closed_trades", [])
    active = book.get("active_trades", [])
    total = len(closed)
    wins = sum(1 for x in closed if float(x.get("realized_r", 0.0)) > 0.0)
    losses = total - wins
    tot_r = sum(float(x.get("realized_r", 0.0)) for x in closed)
    book["metrics"] = {
        "total_trades": total,
        "active_count": len(active),
        "wins": wins,
        "losses": losses,
        "win_rate_pct": round((wins / total * 100.0), 1) if total > 0 else 0.0,
        "total_r": round(tot_r, 3),
        "expectancy_r": round(tot_r / total, 4) if total > 0 else 0.0,
    }


def sync_shadow_wma233_8h(dry_run: bool = False) -> Dict[str, Any]:
    book = load_shadow_book()
    active: List[Dict[str, Any]] = book.setdefault("active_trades", [])
    closed: List[Dict[str, Any]] = book.setdefault("closed_trades", [])
    now_iso = datetime.now(timezone.utc).isoformat()

    summary: Dict[str, Any] = {"checked": [], "opened": [], "closed": [], "dry_run": dry_run}

    for sym in SYMBOLS_8H:
        bars = fetch_recent_8h_bars(sym, limit=300)
        if not bars:
            continue
        cell_key = f"WMA233_8H_{sym}"

        # 1. Update any active shadow trade for this cell_key on closed 8h bars
        still_active = []
        has_open = False
        for tr in active:
            if tr.get("cell_key") != cell_key:
                still_active.append(tr)
                continue

            last_proc_t = int(tr.get("last_processed_bar_t", tr.get("entry_bar_t", 0)))
            atr_vals = atr_wilder(
                [float(b["h"]) for b in bars],
                [float(b["l"]) for b in bars],
                [float(b["c"]) for b in bars],
                14,
            )
            closed_now = False
            for idx, b in enumerate(bars):
                bt = int(b["t"])
                if bt <= last_proc_t:
                    continue
                o_p, h_p, l_p = float(b["o"]), float(b["h"]), float(b["l"])
                a = atr_vals[idx] or float(tr["init_risk"]) / 2.0
                init_risk = float(tr["init_risk"])
                entry_p = float(tr["entry_price"])
                sl = float(tr["sl"])
                tp1 = float(tr["tp1"])
                tp2 = float(tr["tp2"])
                tp1_done = bool(tr.get("tp1_done", False))

                if tr["direction"] == "LONG":
                    if l_p <= sl:
                        fill = min(o_p, sl)
                        gross_r = (0.5 * 1.5 + 0.5 * ((fill - entry_p) / init_risk)) if tp1_done else ((fill - entry_p) / init_risk)
                        net_r = gross_r - (entry_p * COST_RT_FRAC) / init_risk
                        tr.update({"status": "CLOSED", "exit_price": fill, "exit_reason": "SL", "realized_r": round(net_r, 4), "closed_at": now_iso, "last_processed_bar_t": bt})
                        closed.append(tr)
                        summary["closed"].append({"cell_key": cell_key, "net_r": tr["realized_r"], "reason": "SL"})
                        closed_now = True
                        break
                    if h_p >= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        net_r = gross_r - (entry_p * COST_RT_FRAC) / init_risk
                        tr.update({"status": "CLOSED", "exit_price": tp2, "exit_reason": "TP2", "realized_r": round(net_r, 4), "closed_at": now_iso, "last_processed_bar_t": bt})
                        closed.append(tr)
                        summary["closed"].append({"cell_key": cell_key, "net_r": tr["realized_r"], "reason": "TP2"})
                        closed_now = True
                        break
                    if not tp1_done and h_p >= tp1:
                        tp1_done = True
                        sl = max(sl, entry_p)
                    if tp1_done:
                        sl = max(sl, h_p - 2.0 * a)
                else:
                    if h_p >= sl:
                        fill = max(o_p, sl)
                        gross_r = (0.5 * 1.5 + 0.5 * ((entry_p - fill) / init_risk)) if tp1_done else ((entry_p - fill) / init_risk)
                        net_r = gross_r - (entry_p * COST_RT_FRAC) / init_risk
                        tr.update({"status": "CLOSED", "exit_price": fill, "exit_reason": "SL", "realized_r": round(net_r, 4), "closed_at": now_iso, "last_processed_bar_t": bt})
                        closed.append(tr)
                        summary["closed"].append({"cell_key": cell_key, "net_r": tr["realized_r"], "reason": "SL"})
                        closed_now = True
                        break
                    if l_p <= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        net_r = gross_r - (entry_p * COST_RT_FRAC) / init_risk
                        tr.update({"status": "CLOSED", "exit_price": tp2, "exit_reason": "TP2", "realized_r": round(net_r, 4), "closed_at": now_iso, "last_processed_bar_t": bt})
                        closed.append(tr)
                        summary["closed"].append({"cell_key": cell_key, "net_r": tr["realized_r"], "reason": "TP2"})
                        closed_now = True
                        break
                    if not tp1_done and l_p <= tp1:
                        tp1_done = True
                        sl = min(sl, entry_p)
                    if tp1_done:
                        sl = min(sl, l_p + 2.0 * a)

                tr["sl"] = sl
                tr["tp1_done"] = tp1_done
                tr["last_processed_bar_t"] = bt

            if not closed_now:
                still_active.append(tr)
                has_open = True
        active = still_active

        # 2. Check for new WMA233 cross on most recently closed 8h bar
        ev = evaluate_latest_signal(bars)
        summary["checked"].append({"symbol": sym, **ev, "has_open": has_open})

        if ev.get("signal", 0) != 0 and not has_open:
            entry_p = float(ev["close"])
            init_risk = 2.0 * float(ev["atr14"])
            direction = "LONG" if ev["signal"] == 1 else "SHORT"
            if direction == "LONG":
                sl, tp1, tp2 = entry_p - init_risk, entry_p + 1.5 * init_risk, entry_p + 3.0 * init_risk
            else:
                sl, tp1, tp2 = entry_p + init_risk, entry_p - 1.5 * init_risk, entry_p - 3.0 * init_risk

            new_tr = {
                "cell_key": cell_key,
                "symbol": sym,
                "timeframe": "8h",
                "direction": direction,
                "entry_price": entry_p,
                "init_risk": init_risk,
                "sl": sl,
                "tp1": tp1,
                "tp2": tp2,
                "tp1_done": False,
                "entry_bar_t": ev["bar_t"],
                "last_processed_bar_t": ev["bar_t"],
                "opened_at": now_iso,
                "status": "OPEN",
                "signal_engine_version": ENGINE_VERSION,
                "exit_model_version": EXIT_MODEL_VERSION,
                "tier": "SHADOW_PAPER",
            }
            active.append(new_tr)
            summary["opened"].append({"cell_key": cell_key, "direction": direction, "entry": entry_p})

    book["active_trades"] = active
    book["closed_trades"] = closed
    _recompute_metrics(book)
    if not dry_run:
        save_shadow_book(book)
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="Prospective Shadow-Paper sync for CRYPTO_8h | BL_WMA233_Trend.")
    ap.add_argument("--dry-run", action="store_true", help="Evaluate without writing shadow_paper_portfolio.json")
    args = ap.parse_args()

    res = sync_shadow_wma233_8h(dry_run=args.dry_run)
    print(f"=== SHADOW PAPER SYNC: CRYPTO_8h | BL_WMA233_Trend (dry_run={res['dry_run']}) ===")
    for c in res["checked"]:
        sig_lbl = {1: "LONG_CROSS", -1: "SHORT_CROSS", 0: "HOLD"}.get(c.get("signal", 0), "N/A")
        print(f"  {c['symbol']:8s} | close={c.get('close')} wma233={c.get('wma233')} | sig={sig_lbl} | open={c.get('has_open')}")
    print(f"Opened: {len(res['opened'])} | Closed: {len(res['closed'])}")


if __name__ == "__main__":
    main()
