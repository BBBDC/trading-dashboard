#!/usr/bin/env python3
"""
backtest_audit/shadow_wma233_8h.py
==================================
Prospektiver Shadow-Paper-Runner fuer den vorab registrierten Holdout-Gewinner:
  CRYPTO_8h | BL_WMA233_Trend (BTCUSDT, ETHUSDT, BNBUSDT, XRPUSDT, SOLUSDT)

Protokoll (knowledge_base/SHADOW_PROTOCOL_WMA233_8H.md):
- Exit-Paritaet: SL vor TP, TP1=+1.5R (50% + BE + 2.0*ATR14 Trail), TP2=+3.0R.
- Friktion: 20 bp Round-Turn + 1 bp je gehaltener 8h-Kerze auf SHORTs (Perpetual-Funding).
- Portfolio-Cap: Maximal 2 gleichgerichtete Positionen (<= 2R Netto-Richtungsrisiko).
- Kill-Switch: Keine neuen Einstiege bei DD > 17.0R oder (Trades >= 50 und E[R] < 0).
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
from backtest_audit.monte_carlo_bootstrap import max_drawdown_r
from backtest_audit.run_single_indicator_study import _wma_series
from backtest_data_loader import fetch_binance_klines_chunk
from db_store import file_lock
from shadow_paper_book import (
    EXIT_MODEL_VERSION,
    SHADOW_PAPER_FILE,
    load_shadow_book,
    save_shadow_book,
)

SYMBOLS_8H = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]
COST_RT_FRAC = 0.0020          # 20 bp Round-Turn
FUNDING_PER_8H_SHORT = 0.0001  # 1 bp je 8h-Kerze auf SHORTs
MAX_SAME_DIR = 2               # <= 2R Netto-Richtungsrisiko
KILL_MAX_DD_R = 17.0
KILL_MIN_TRADES = 50
PILOT_MIN_TRADES = 60
PILOT_MIN_EXP_R = 0.10
ENGINE_VERSION = "wma233_trend_8h_v2"


def fetch_recent_8h_bars(symbol: str, limit: int = 300) -> List[Dict[str, Any]]:
    """Fetch latest closed 8h bars from Binance Spot REST API."""
    bars = fetch_binance_klines_chunk(symbol, interval="8h", limit=limit)
    bars.sort(key=lambda x: int(x["t"]))
    now_ts = int(datetime.now(timezone.utc).timestamp())
    return [b for b in bars if int(b["t"]) + 28800 <= now_ts]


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


def evaluate_strategy_health(closed_trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Evaluate WMA233_8H_* closed trades against Kill-Switch and Pilot-Gate."""
    own = [
        tr for tr in closed_trades
        if str(tr.get("cell_key", "")).startswith("WMA233_8H_")
    ]
    r_seq = [float(tr.get("realized_r", 0.0)) for tr in own]
    n = len(r_seq)
    tot_r = round(sum(r_seq), 3) if n else 0.0
    exp_r = round(tot_r / n, 4) if n else 0.0
    mdd_r = round(max_drawdown_r(r_seq), 2) if n else 0.0

    kill_triggered = bool(
        mdd_r > KILL_MAX_DD_R or (n >= KILL_MIN_TRADES and exp_r < 0.0)
    )
    pilot_eligible = bool(
        not kill_triggered and n >= PILOT_MIN_TRADES and exp_r >= PILOT_MIN_EXP_R
    )
    return {
        "n_closed": n,
        "total_r": tot_r,
        "expectancy_r": exp_r,
        "max_dd_r": mdd_r,
        "kill_switch_triggered": kill_triggered,
        "pilot_eligible": pilot_eligible,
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


def sync_shadow_wma233_8h(dry_run: bool = False, bars_override: Dict[str, List[Dict[str, Any]]] | None = None) -> Dict[str, Any]:
    # 1. Externe 8h-Kerzen ZUERST ohne Dateilock laden
    bars_cache: Dict[str, List[Dict[str, Any]]] = {}
    for sym in SYMBOLS_8H:
        bars_cache[sym] = bars_override[sym] if (bars_override and sym in bars_override) else fetch_recent_8h_bars(sym, limit=300)

    now_iso = datetime.now(timezone.utc).isoformat()
    summary: Dict[str, Any] = {"checked": [], "opened": [], "closed": [], "blocked_cap": [], "dry_run": dry_run}

    # 2. Buch unter exklusivem Lock auf SHADOW_PAPER_FILE aktualisieren (schuetzt vor parallelem shadow_paper_book)
    with file_lock(SHADOW_PAPER_FILE):
        book = load_shadow_book()
        active: List[Dict[str, Any]] = book.setdefault("active_trades", [])
        closed: List[Dict[str, Any]] = book.setdefault("closed_trades", [])

        # Bestehende WMA233_8H_* Positionen zuerst aktualisieren (Exits geben Cap frei)
        still_active: List[Dict[str, Any]] = []
        open_by_cell: Dict[str, Dict[str, Any]] = {}

        for tr in active:
            ck = str(tr.get("cell_key", ""))
            if not ck.startswith("WMA233_8H_"):
                still_active.append(tr)
                continue
            sym = str(tr.get("symbol", ""))
            bars = bars_cache.get(sym, [])
            if not bars:
                still_active.append(tr)
                open_by_cell[ck] = tr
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
                tr["bars_held"] = int(tr.get("bars_held", 0)) + 1
                o_p, h_p, l_p = float(b["o"]), float(b["h"]), float(b["l"])
                a = atr_vals[idx] or float(tr["init_risk"]) / 2.0
                init_risk = float(tr["init_risk"])
                entry_p = float(tr["entry_price"])
                sl = float(tr["sl"])
                tp1 = float(tr["tp1"])
                tp2 = float(tr["tp2"])
                tp1_done = bool(tr.get("tp1_done", False))
                cost_r = (entry_p * COST_RT_FRAC) / init_risk
                fund_r = (entry_p * FUNDING_PER_8H_SHORT * tr["bars_held"]) / init_risk if tr["direction"] == "SHORT" else 0.0

                if tr["direction"] == "LONG":
                    if l_p <= sl:
                        fill = min(o_p, sl)
                        gross_r = (0.5 * 1.5 + 0.5 * ((fill - entry_p) / init_risk)) if tp1_done else ((fill - entry_p) / init_risk)
                        net_r = gross_r - cost_r
                        tr.update({"status": "CLOSED", "exit_price": fill, "exit_reason": "SL", "realized_r": round(net_r, 4), "closed_at": now_iso, "last_processed_bar_t": bt})
                        closed.insert(0, tr)
                        summary["closed"].append({"cell_key": ck, "net_r": tr["realized_r"], "reason": "SL"})
                        closed_now = True
                        break
                    if h_p >= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        net_r = gross_r - cost_r
                        tr.update({"status": "CLOSED", "exit_price": tp2, "exit_reason": "TP2", "realized_r": round(net_r, 4), "closed_at": now_iso, "last_processed_bar_t": bt})
                        closed.insert(0, tr)
                        summary["closed"].append({"cell_key": ck, "net_r": tr["realized_r"], "reason": "TP2"})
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
                        net_r = gross_r - cost_r - fund_r
                        tr.update({"status": "CLOSED", "exit_price": fill, "exit_reason": "SL", "realized_r": round(net_r, 4), "funding_r": round(fund_r, 4), "closed_at": now_iso, "last_processed_bar_t": bt})
                        closed.insert(0, tr)
                        summary["closed"].append({"cell_key": ck, "net_r": tr["realized_r"], "reason": "SL"})
                        closed_now = True
                        break
                    if l_p <= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        net_r = gross_r - cost_r - fund_r
                        tr.update({"status": "CLOSED", "exit_price": tp2, "exit_reason": "TP2", "realized_r": round(net_r, 4), "funding_r": round(fund_r, 4), "closed_at": now_iso, "last_processed_bar_t": bt})
                        closed.insert(0, tr)
                        summary["closed"].append({"cell_key": ck, "net_r": tr["realized_r"], "reason": "TP2"})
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
                open_by_cell[ck] = tr

        active = still_active

        # Check Kill-Switch before opening any new positions
        health = evaluate_strategy_health(closed)
        summary["health"] = health

        # Evaluate new entries respecting <= MAX_SAME_DIR (2R) directional cap
        for sym in SYMBOLS_8H:
            bars = bars_cache.get(sym, [])
            if not bars:
                continue
            ck = f"WMA233_8H_{sym}"
            has_open = ck in open_by_cell
            ev = evaluate_latest_signal(bars)
            summary["checked"].append({"symbol": sym, **ev, "has_open": has_open})

            if ev.get("signal", 0) != 0 and not has_open:
                if health["kill_switch_triggered"]:
                    summary["blocked_cap"].append({"cell_key": ck, "reason": "KILL_SWITCH"})
                    continue
                direction = "LONG" if ev["signal"] == 1 else "SHORT"
                same_dir_cnt = sum(
                    1 for t_act in active
                    if str(t_act.get("cell_key", "")).startswith("WMA233_8H_") and t_act.get("direction") == direction
                )
                if same_dir_cnt >= MAX_SAME_DIR:
                    summary["blocked_cap"].append({"cell_key": ck, "reason": f"CAP_{MAX_SAME_DIR}R_{direction}"})
                    continue

                entry_p = float(ev["close"])
                init_risk = 2.0 * float(ev["atr14"])
                if init_risk <= 0 or entry_p <= 0:
                    continue
                if direction == "LONG":
                    sl, tp1, tp2 = entry_p - init_risk, entry_p + 1.5 * init_risk, entry_p + 3.0 * init_risk
                else:
                    sl, tp1, tp2 = entry_p + init_risk, entry_p - 1.5 * init_risk, entry_p - 3.0 * init_risk

                new_tr = {
                    "cell_key": ck,
                    "symbol": sym,
                    "timeframe": "8h",
                    "direction": direction,
                    "entry_price": entry_p,
                    "init_risk": init_risk,
                    "sl": sl,
                    "tp1": tp1,
                    "tp2": tp2,
                    "tp1_done": False,
                    "bars_held": 0,
                    "entry_bar_t": ev["bar_t"],
                    "last_processed_bar_t": ev["bar_t"],
                    "opened_at": now_iso,
                    "status": "OPEN",
                    "signal_engine_version": ENGINE_VERSION,
                    "exit_model_version": EXIT_MODEL_VERSION,
                    "tier": "SHADOW_PAPER",
                }
                active.append(new_tr)
                open_by_cell[ck] = new_tr
                summary["opened"].append({"cell_key": ck, "direction": direction, "entry": entry_p})

        book["active_trades"] = active
        book["closed_trades"] = closed
        book["wma233_8h_health"] = health
        _recompute_metrics(book)
        if not dry_run:
            save_shadow_book(book)
        return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="Prospective Shadow-Paper sync for CRYPTO_8h | BL_WMA233_Trend.")
    ap.add_argument("--dry-run", action="store_true", help="Evaluate without writing shadow_paper_portfolio.json")
    args = ap.parse_args()

    res = sync_shadow_wma233_8h(dry_run=args.dry_run)
    h = res["health"]
    print(f"=== SHADOW PAPER SYNC: CRYPTO_8h | BL_WMA233_Trend (dry_run={res['dry_run']}, Cap={MAX_SAME_DIR}R) ===")
    print(f"  Health: closed={h['n_closed']} tot={h['total_r']:+.2f}R E[R]={h['expectancy_r']:+.4f} DD={h['max_dd_r']}R kill={h['kill_switch_triggered']} pilot={h['pilot_eligible']}")
    for c in res["checked"]:
        sig_lbl = {1: "LONG_CROSS", -1: "SHORT_CROSS", 0: "HOLD"}.get(c.get("signal", 0), "N/A")
        print(f"  {c['symbol']:8s} | close={c.get('close')} wma233={c.get('wma233')} | sig={sig_lbl} | open={c.get('has_open')}")
    print(f"Opened: {len(res['opened'])} | Closed: {len(res['closed'])} | Blocked: {res['blocked_cap']}")


if __name__ == "__main__":
    main()
