#!/usr/bin/env python3
"""
backtest_audit/scanner_nearmiss_shadow.py
=========================================
Kontrafaktisches SHADOW_PAPER-Logging fuer Scanner-"Beinahe-Signale" (Opus-Audit):
- Protokolliert Assets mit Score >= 65, denen genau EINE Bedingung der 7-fachen UND-Kette fehlt
  (ohne Kapital, isoliert in knowledge_base/scanner_nearmiss_shadow.json).
- Verwendet exakt dasselbe konservative Exit-Modell wie shadow_paper_book.py
  (SL vor TP, TP1=+1.5R 50% + BE/Trailing, TP2=+3.0R, 20 bp Krypto / 10 bp Aktien RT).
- Festes Abbruchkriterium / Auswertungs-Gate vorab definiert: Auswertung nach 50 geschlossenen Signalen.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from shadow_paper_book import (
    EXIT_MODEL_VERSION,
    _calc_atr14_series,
    _fetch_ohlc_for_shadow,
    _tf_seconds,
    get_round_turn_friction_frac,
)

NEARMISS_FILE = BASE_DIR / "knowledge_base" / "scanner_nearmiss_shadow.json"
EVALUATION_TARGET = 50
SYMBOL_COOLDOWN_SEC = 7 * 86400  # 7 Tage Cooldown pro Symbol+Richtung nach Exit
MIN_CAND_POINTS_NEARMISS = 50    # Richtungs-Punkte muessen mind. 50 erreichen (und > Gegenrichtung)


def load_nearmiss_book() -> Dict[str, Any]:
    if NEARMISS_FILE.exists():
        try:
            d = json.loads(NEARMISS_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                d.setdefault("active_trades", [])
                d.setdefault("closed_trades", [])
                d.setdefault("evaluation_target", EVALUATION_TARGET)
                return d
        except Exception:
            pass
    return {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "protocol": "Score >= 65 & len(missing_conditions) == 1 (Evaluations-Ziel: 50 geschlossene Signale)",
        "evaluation_target": EVALUATION_TARGET,
        "evaluation_reached": False,
        "active_trades": [],
        "closed_trades": [],
        "metrics": {"active_count": 0, "closed_count": 0, "wins": 0, "losses": 0, "win_rate_pct": 0.0, "total_r": 0.0, "expectancy_r": 0.0},
    }


def save_nearmiss_book(book: Dict[str, Any]) -> None:
    NEARMISS_FILE.parent.mkdir(parents=True, exist_ok=True)
    book["updated_at"] = datetime.now(timezone.utc).isoformat()
    tmp = NEARMISS_FILE.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(book, f, indent=2, ensure_ascii=False)
    os.replace(tmp, NEARMISS_FILE)


def _recompute_nearmiss_metrics(book: Dict[str, Any]) -> Dict[str, Any]:
    closed = book.get("closed_trades", [])
    active = book.get("active_trades", [])
    n = len(closed)
    wins = sum(1 for x in closed if float(x.get("realized_r", 0.0)) > 0.0)
    tot_r = sum(float(x.get("realized_r", 0.0)) for x in closed)
    target = int(book.get("evaluation_target", EVALUATION_TARGET))
    book["evaluation_reached"] = bool(n >= target)
    metrics = {
        "active_count": len(active),
        "closed_count": n,
        "evaluation_target": target,
        "evaluation_reached": book["evaluation_reached"],
        "wins": wins,
        "losses": n - wins,
        "win_rate_pct": round((wins / n * 100.0), 1) if n > 0 else 0.0,
        "total_r": round(tot_r, 3),
        "expectancy_r": round(tot_r / n, 4) if n > 0 else 0.0,
    }
    book["metrics"] = metrics
    return metrics


def update_and_log_nearmisses(analyzed_assets: List[Dict[str, Any]], now_dt: datetime | None = None) -> Dict[str, Any]:
    """Update open near-miss shadow trades and log new Score >= 65 (1 missing condition) signals."""
    if now_dt is None:
        now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    now_ts = int(now_dt.timestamp())

    book = load_nearmiss_book()
    active: List[Dict[str, Any]] = book.get("active_trades", [])
    closed: List[Dict[str, Any]] = book.get("closed_trades", [])

    # 1. Update open near-miss trades on closed 4h bars (conservatively SL before TP)
    remaining_active: List[Dict[str, Any]] = []
    for t in active:
        sym = t["symbol"]
        tf = str(t.get("timeframe") or "4h").lower()
        bars = _fetch_ohlc_for_shadow(sym, tf)
        if not bars:
            remaining_active.append(t)
            continue

        atr14 = _calc_atr14_series(bars)
        tf_sec = _tf_seconds(tf)
        last_ts = int(t.get("last_processed_ts") or t.get("entry_timestamp") or 0)
        entry_p = float(t["entry_price"])
        direction = str(t.get("direction", "LONG")).upper()
        sl = float(t["stop_loss"])
        tp1 = float(t["take_profit_1"])
        tp2 = float(t["take_profit_2"])
        init_risk = max(float(t.get("initial_risk_dist") or abs(entry_p - sl)), entry_p * 0.005, 1e-6)

        exit_triggered = False
        exit_price = entry_p
        exit_reason = ""
        exit_ts = now_ts

        for idx, b in enumerate(bars):
            bt = int(b["t"])
            if bt <= last_ts or (bt + tf_sec) > now_ts:
                continue
            o, h, l, c = float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"])
            a = atr14[idx] if atr14[idx] is not None else (init_risk * 0.5)
            t["last_processed_ts"] = bt
            t["current_price"] = c

            if direction == "LONG":
                if l <= sl:
                    exit_triggered = True
                    exit_price = min(sl, o)
                    exit_reason = "NEARMISS_TRAIL_BE_EXIT" if t.get("tp1_partial_closed") else "NEARMISS_SL_EXIT"
                    exit_ts = bt
                    break
                if h >= tp2:
                    exit_triggered = True
                    exit_price = tp2
                    exit_reason = "NEARMISS_TP2_EXIT"
                    exit_ts = bt
                    break
                if not t.get("tp1_partial_closed") and h >= tp1:
                    t["tp1_partial_closed"] = True
                    t["partial_tp_price"] = tp1
                    sl = max(sl, entry_p)
                if t.get("tp1_partial_closed"):
                    sl = max(sl, h - 2.0 * a)
                t["stop_loss"] = sl
            else:
                if h >= sl:
                    exit_triggered = True
                    exit_price = max(sl, o)
                    exit_reason = "NEARMISS_TRAIL_BE_EXIT" if t.get("tp1_partial_closed") else "NEARMISS_SL_EXIT"
                    exit_ts = bt
                    break
                if l <= tp2:
                    exit_triggered = True
                    exit_price = tp2
                    exit_reason = "NEARMISS_TP2_EXIT"
                    exit_ts = bt
                    break
                if not t.get("tp1_partial_closed") and l <= tp1:
                    t["tp1_partial_closed"] = True
                    t["partial_tp_price"] = tp1
                    sl = min(sl, entry_p)
                if t.get("tp1_partial_closed"):
                    sl = min(sl, l + 2.0 * a)
                t["stop_loss"] = sl

        if exit_triggered:
            move_rem = (exit_price - entry_p) if direction == "LONG" else (entry_p - exit_price)
            if t.get("tp1_partial_closed"):
                tp1_p = float(t.get("partial_tp_price") or tp1)
                move_tp1 = (tp1_p - entry_p) if direction == "LONG" else (entry_p - tp1_p)
                gross_r = 0.5 * (move_tp1 / init_risk) + 0.5 * (move_rem / init_risk)
            else:
                gross_r = move_rem / init_risk
            rt_frac = get_round_turn_friction_frac(sym, t.get("category", ""))
            cost_r = (entry_p * rt_frac) / init_risk
            net_r = round(gross_r - cost_r, 4)
            t.update({
                "status": "CLOSED",
                "exit_price": round(exit_price, 6),
                "exit_time": datetime.fromtimestamp(exit_ts, timezone.utc).isoformat(),
                "exit_timestamp": exit_ts,
                "exit_reason": exit_reason,
                "realized_r": net_r,
                "cost_r": round(cost_r, 4),
            })
            closed.insert(0, t)
        else:
            remaining_active.append(t)

    # 2. Log new near-miss signals if total (open + closed) < evaluation_target (50)
    target = int(book.get("evaluation_target", EVALUATION_TARGET))
    opened_now = 0
    if (len(remaining_active) + len(closed)) < target:
        open_keys = {str(x.get("cell_key", "")).upper() for x in remaining_active}
        last_closed_by_key: Dict[str, int] = {}
        for x in closed:
            ck = str(x.get("cell_key", "")).upper()
            ex_ts = int(x.get("exit_timestamp") or 0)
            if ex_ts == 0 and x.get("exit_time"):
                try:
                    ex_ts = int(datetime.fromisoformat(str(x["exit_time"])).timestamp())
                except Exception:
                    ex_ts = 0
            if ex_ts > last_closed_by_key.get(ck, 0):
                last_closed_by_key[ck] = ex_ts

        for a in analyzed_assets:
            if (len(remaining_active) + len(closed)) >= target:
                break
            if a.get("signal") != "NEUTRAL":
                continue
            cand_pts = int(a.get("cand_points") or 0)
            opp_pts = int(a.get("opp_points") or 0)
            missing = a.get("missing_conditions") or []
            cand_dir = str(a.get("near_miss_direction") or "").upper()
            if len(missing) != 1 or cand_dir not in ("LONG", "SHORT"):
                continue
            if cand_pts < MIN_CAND_POINTS_NEARMISS or cand_pts <= opp_pts:
                continue

            sym = a.get("symbol", "")
            cell_key = f"NEARMISS_{sym}_{cand_dir}".upper()
            if cell_key in open_keys:
                continue
            if (now_ts - last_closed_by_key.get(cell_key, 0)) < SYMBOL_COOLDOWN_SEC:
                continue

            price = float(a.get("price") or 0.0)
            if price <= 0.0:
                continue
            cat = a.get("category", "")
            tf = "4h"
            bars = _fetch_ohlc_for_shadow(sym, tf)
            atr14 = _calc_atr14_series(bars) if bars else []
            last_atr = next((x for x in reversed(atr14) if x is not None), None)
            init_risk = (2.0 * float(last_atr)) if (last_atr and last_atr > 0) else (price * 0.03)
            if cand_dir == "LONG":
                sl = price - init_risk
                tp1 = price + 1.5 * init_risk
                tp2 = price + 3.0 * init_risk
            else:
                sl = price + init_risk
                tp1 = price - 1.5 * init_risk
                tp2 = price - 3.0 * init_risk

            remaining_active.append({
                "cell_key": cell_key,
                "symbol": sym,
                "name": a.get("name", sym),
                "category": cat,
                "tier": "SHADOW_PAPER_NEARMISS",
                "timeframe": tf,
                "direction": cand_dir,
                "score": int(a.get("score") or 0),
                "cand_points": cand_pts,
                "opp_points": opp_pts,
                "missing_condition": missing[0],
                "block_reason": a.get("block_reason", ""),
                "entry_price": price,
                "current_price": price,
                "initial_stop_loss": round(sl, 6),
                "stop_loss": round(sl, 6),
                "initial_risk_dist": round(init_risk, 6),
                "take_profit_1": round(tp1, 6),
                "take_profit_2": round(tp2, 6),
                "entry_time": now_iso,
                "entry_timestamp": now_ts,
                "last_processed_ts": now_ts,
                "status": "OPEN",
                "exit_model_version": EXIT_MODEL_VERSION,
            })
            open_keys.add(cell_key)
            opened_now += 1

    book["active_trades"] = remaining_active
    book["closed_trades"] = closed
    metrics = _recompute_nearmiss_metrics(book)
    save_nearmiss_book(book)
    if opened_now or len(closed) > 0:
        print(f"   🔭 [Beinahe-Shadow] +{opened_now} neu | aktiv={metrics['active_count']} | geschlossen={metrics['closed_count']}/{target} (E[R]={metrics['expectancy_r']:+.3f})")
    return metrics
