#!/usr/bin/env python3
"""
opus_portfolio_incubator.py
===========================
Prospektiver Shadow-/Paper-Inkubator fuer die von Claude Opus 5.5 empfohlenen
KI-Portfolio-Strategien:
- Crypto-Kern (5 Strategien, 4h & 8h, 5 Majors, 0.5x Zielgroesse):
  STRAT_01 (25%), STRAT_23 (22%), STRAT_43 (22%), STRAT_42 (16%), STRAT_16 (15%)
- Aktien-/ETF-Inkubator (2 Cross-Asset-Strategien, 1D, 16 liquide Titel ohne RHM.DE, 0.5x Groesse):
  STRAT_01 (50%), STRAT_69 (50%)

Harte Opus-Risikoregeln:
- Halbe Zielgroesse (0.25% Basisrisiko pro Trade)
- Crypto Beta-Cap: max. 5 gleichzeitige Crypto-Positionen
- Asset-Konzentrations-Cap: max. 35% des offenen Crypto-Risikobudgets pro Einzel-Coin
- Portfolio-Drawdown Kill-Switch bei >= 10% Drawdown
- Strikte Kausalitaet: Signal auf geschlossener Kerze bars[-2], Entry zu Open(bars[-1])
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ai_incubator import fetch_binance_klines, fetch_yahoo_chart
from backtest_audit.indicators import atr_wilder, sma
from db_store import atomic_write_json, file_lock, load_json_strict
from degencoder_engine import calculate_ema as ema

BASE_DIR = Path(__file__).resolve().parent
KB_DIR = BASE_DIR / "knowledge_base"
STATE_FILE = KB_DIR / "opus_portfolio_incubator.json"

CRYPTO_UNIVERSE = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]
# Kuratierte liquide US/DE Aktien & ETFs (explizit ohne RHM.DE gemaess Opus-Auflage)
EQUITY_UNIVERSE = [
    "SPY", "QQQ", "DIA", "GLD",
    "AAPL", "MSFT", "NVDA", "AMZN", "AVGO", "COST", "AMD",
    "ALV.DE", "SAP.DE", "SIE.DE", "DTE.DE", "AIR.DE",
]

CRYPTO_STRATEGIES = [
    {"id": "STRAT_01", "name": "Regime-Donchian-20/10", "tf": "4h", "weight_pct": 25, "max_hold": 120, "cost_rt": 0.0020},
    {"id": "STRAT_23", "name": "OBV-Breakout", "tf": "8h", "weight_pct": 22, "max_hold": 45, "cost_rt": 0.0020},
    {"id": "STRAT_43", "name": "Keltner-Breakout", "tf": "8h", "weight_pct": 22, "max_hold": 45, "cost_rt": 0.0020},
    {"id": "STRAT_42", "name": "BB-Narrow-Breakout + Vol", "tf": "4h", "weight_pct": 16, "max_hold": 40, "cost_rt": 0.0020},
    {"id": "STRAT_16", "name": "CMF > 0.10 Trend", "tf": "8h", "weight_pct": 15, "max_hold": 45, "cost_rt": 0.0020},
]

EQUITY_STRATEGIES = [
    {"id": "STRAT_01", "name": "Regime-Donchian-20/10", "tf": "1d", "weight_pct": 50, "max_hold": 120, "cost_rt": 0.0010},
    {"id": "STRAT_69", "name": "Ultimate-Oscillator-Breakout", "tf": "1d", "weight_pct": 50, "max_hold": 60, "cost_rt": 0.0010},
]

RISK_CONFIG = {
    "virtual_capital": 10000.0,
    "base_risk_pct": 0.25,       # 0.5x Zielgroesse (statt 0.50%)
    "max_crypto_open": 5,        # Beta-Cap <= 1.0x
    "max_equity_open": 6,
    "max_single_asset_share": 0.35,  # Max 35% pro Coin im Crypto-Risikobudget
    "kill_switch_dd_pct": 10.0,
}


def compute_incubator_freeze_hash() -> str:
    """Deterministischer SHA-256-Hash ueber eingefrorene Universen, Strategien & Risikoregeln."""
    payload = {
        "crypto_universe": CRYPTO_UNIVERSE,
        "equity_universe": EQUITY_UNIVERSE,
        "crypto_strategies": CRYPTO_STRATEGIES,
        "equity_strategies": EQUITY_STRATEGIES,
        "risk_config": RISK_CONFIG,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _default_incubator_state() -> Dict[str, Any]:
    return {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "virtual_capital": RISK_CONFIG["virtual_capital"],
        "peak_capital": RISK_CONFIG["virtual_capital"],
        "kill_switch_active": False,
        "risk_config": RISK_CONFIG,
        "crypto_strategies": CRYPTO_STRATEGIES,
        "equity_strategies": EQUITY_STRATEGIES,
        "active_trades": [],
        "closed_trades": [],
        "metrics": {},
    }


def load_incubator_portfolio() -> Dict[str, Any]:
    data = load_json_strict(STATE_FILE, default_factory=_default_incubator_state, expected_type=dict)
    data.setdefault("active_trades", [])
    data.setdefault("closed_trades", [])
    return data


def save_incubator_portfolio(state: Dict[str, Any]) -> None:
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    with file_lock(STATE_FILE):
        atomic_write_json(STATE_FILE, state, indent=2)


def evaluate_signal_and_exit(
    bars: List[Dict[str, Any]],
    strat_id: str,
    idx: int,
    next_open: float,
) -> Dict[str, Any]:
    """
    Prueft strikt kausal auf abgeschlossener Bar `idx` (bars[idx]):
    - entry_sig: bool
    - sl_cand: initialer SL bezogen auf `next_open`
    - exit_sig: bool (Close-basierter Signal-Exit fuer offene Positionen)
    - trail_sl_floor: Optional[float] (Chandelier-Nachzug auf geschlossener Bar)
    """
    if idx < 205 or idx >= len(bars):
        return {"entry_sig": False, "sl_cand": 0.0, "exit_sig": False, "trail_sl_floor": None}

    h = [float(b["h"]) for b in bars]
    l = [float(b["l"]) for b in bars]
    c = [float(b["c"]) for b in bars]
    v = [float(b.get("v", 0.0)) for b in bars]

    atr14 = atr_wilder(h, l, c, 14)
    a14 = atr14[idx]
    if a14 is None or a14 <= 0 or next_open <= 0:
        return {"entry_sig": False, "sl_cand": 0.0, "exit_sig": False, "trail_sl_floor": None}

    entry_sig = False
    sl_cand = 0.0
    exit_sig = False
    trail_floor: Optional[float] = None

    if strat_id == "STRAT_01":
        sma200 = sma(c, 200)
        if sma200[idx] is not None and sma200[idx - 20] is not None:
            if c[idx] > max(h[idx - 20 : idx]) and c[idx] > sma200[idx] and sma200[idx] > sma200[idx - 20]:
                entry_sig = True
                sl_cand = next_open - 2.0 * a14
        if c[idx] < min(l[idx - 10 : idx]):
            exit_sig = True

    elif strat_id == "STRAT_16":
        ema20 = ema(c, 20)
        ema50 = ema(c, 50)
        mfv = [((((c[i] - l[i]) - (h[i] - c[i])) / (h[i] - l[i])) if (h[i] - l[i]) > 0 else 0.0) * v[i] for i in range(idx + 1)]
        sv_now = sum(v[idx - 19 : idx + 1])
        sv_prev = sum(v[idx - 20 : idx])
        cmf_now = (sum(mfv[idx - 19 : idx + 1]) / sv_now) if sv_now > 0 else 0.0
        cmf_prev = (sum(mfv[idx - 20 : idx]) / sv_prev) if sv_prev > 0 else 0.0
        if ema20[idx] is not None and ema50[idx] is not None:
            if cmf_prev <= 0.10 and cmf_now > 0.10 and ema20[idx] > ema50[idx] and c[idx] > ema20[idx]:
                entry_sig = True
                sl_cand = next_open - 2.5 * a14
            if cmf_now < 0 or c[idx] < ema50[idx]:
                exit_sig = True

    elif strat_id == "STRAT_23":
        sma100 = sma(c, 100)
        ema20 = ema(c, 20)
        obv = [0.0] * (idx + 1)
        for i in range(1, idx + 1):
            obv[i] = obv[i - 1] + v[i] * (1.0 if c[i] > c[i - 1] else (-1.0 if c[i] < c[i - 1] else 0.0))
        sma_obv = sma(obv, 20)
        if sma100[idx] is not None:
            if obv[idx] > max(obv[idx - 30 : idx]) and c[idx] > max(h[idx - 20 : idx]) * 0.98 and c[idx] > sma100[idx]:
                entry_sig = True
                sl_cand = next_open - min(2.5 * a14, 0.10 * next_open)
        if sma_obv[idx] is not None and ema20[idx] is not None and obv[idx] < sma_obv[idx] and c[idx] < ema20[idx]:
            exit_sig = True
        trail_floor = max(h[idx - 14 : idx + 1]) - 3.0 * a14

    elif strat_id == "STRAT_42":
        bb_mid = sma(c, 20)
        ema50 = ema(c, 50)
        ema200 = ema(c, 200)
        sma20_v = sma(v, 20)
        bb_up = [None] * (idx + 1)
        bb_w = [None] * (idx + 1)
        for i in range(19, idx + 1):
            m = bb_mid[i]
            if m is not None and m > 0:
                sd = math.sqrt(sum((x - m) ** 2 for x in c[i - 19 : i + 1]) / 20.0)
                bb_up[i] = m + 2.0 * sd
                bb_w[i] = (4.0 * sd) / m
        if bb_up[idx] is not None and bb_up[idx - 1] is not None and ema200[idx] is not None and ema50[idx] is not None and sma20_v[idx] is not None:
            if c[idx] > bb_up[idx] and c[idx - 1] <= bb_up[idx - 1] and c[idx] > ema200[idx] and ema50[idx] > ema200[idx] and v[idx] > sma20_v[idx]:
                bw = [bb_w[k] for k in range(idx - 100, idx) if bb_w[k] is not None]
                if bw and bb_w[idx - 1] is not None and bb_w[idx - 1] < statistics.median(bw):
                    cand = min(bb_mid[idx], next_open - 1.5 * a14, next_open * 0.985)
                    if cand < next_open:
                        entry_sig = True
                        sl_cand = cand
        if bb_mid[idx] is not None and c[idx] < bb_mid[idx]:
            exit_sig = True

    elif strat_id == "STRAT_43":
        ema20 = ema(c, 20)
        ema50 = ema(c, 50)
        ema200 = ema(c, 200)
        atr10 = atr_wilder(h, l, c, 10)
        if ema20[idx] is not None and ema20[idx - 1] is not None and atr10[idx] is not None and atr10[idx - 1] is not None and ema200[idx] is not None and ema50[idx] is not None and ema50[idx - 6] is not None:
            kcu = ema20[idx] + 2.0 * atr10[idx]
            kcup = ema20[idx - 1] + 2.0 * atr10[idx - 1]
            if c[idx] > kcu and c[idx - 1] <= kcup and c[idx] > ema200[idx] and ema50[idx] > ema50[idx - 6]:
                entry_sig = True
                sl_cand = min(next_open - 2.5 * a14, next_open * 0.98)
        if ema20[idx] is not None and c[idx] < ema20[idx]:
            exit_sig = True
        trail_floor = max(h[max(0, idx - 21) : idx + 1]) - 3.5 * a14

    elif strat_id == "STRAT_69":
        ema50 = ema(c, 50)
        ema200 = ema(c, 200)
        bp = [0.0] * (idx + 1)
        tr_u = [0.0] * (idx + 1)
        for i in range(1, idx + 1):
            tl = min(l[i], c[i - 1])
            th = max(h[i], c[i - 1])
            bp[i] = c[i] - tl
            tr_u[i] = th - tl
        a7 = sum(bp[idx - 6 : idx + 1]) / max(sum(tr_u[idx - 6 : idx + 1]), 1e-12)
        a14_u = sum(bp[idx - 13 : idx + 1]) / max(sum(tr_u[idx - 13 : idx + 1]), 1e-12)
        a28 = sum(bp[idx - 27 : idx + 1]) / max(sum(tr_u[idx - 27 : idx + 1]), 1e-12)
        uo_val = 100.0 * (4 * a7 + 2 * a14_u + a28) / 7.0
        if ema200[idx] is not None and ema50[idx] is not None:
            if 60.0 < uo_val < 80.0 and c[idx] > max(h[idx - 20 : idx]) and c[idx] > ema200[idx] and ema50[idx] > ema200[idx]:
                entry_sig = True
                sl_cand = min(next_open - 2.0 * a14, next_open * 0.985)
        if c[idx] < min(l[idx - 10 : idx]) or uo_val < 40.0:
            exit_sig = True
        trail_floor = max(h[max(0, idx - 21) : idx + 1]) - 3.0 * a14

    return {
        "entry_sig": entry_sig,
        "sl_cand": round(sl_cand, 6) if sl_cand > 0 else 0.0,
        "exit_sig": exit_sig,
        "trail_sl_floor": round(trail_floor, 6) if trail_floor is not None else None,
    }


def _recalculate_metrics(state: Dict[str, Any]) -> None:
    closed = state.get("closed_trades", [])
    active = state.get("active_trades", [])
    cap = RISK_CONFIG["virtual_capital"]
    total_pnl = sum(float(t.get("pnl_usd", 0.0)) for t in closed)
    cur_cap = cap + total_pnl
    peak_cap = max(float(state.get("peak_capital", cap)), cur_cap)
    dd_pct = max(0.0, (peak_cap - cur_cap) / peak_cap * 100.0) if peak_cap > 0 else 0.0

    wins = [t for t in closed if float(t.get("net_r", 0.0)) > 0]
    losses = [t for t in closed if float(t.get("net_r", 0.0)) <= 0]
    gw = sum(float(t["net_r"]) for t in wins)
    gl = abs(sum(float(t["net_r"]) for t in losses))
    pf = round(gw / gl, 2) if gl > 1e-9 else (round(gw, 2) if gw > 0 else 0.0)

    state["virtual_capital"] = round(cur_cap, 2)
    state["peak_capital"] = round(peak_cap, 2)
    state["drawdown_pct"] = round(dd_pct, 2)
    state["kill_switch_active"] = bool(dd_pct >= RISK_CONFIG["kill_switch_dd_pct"])
    state["metrics"] = {
        "active_count": len(active),
        "active_crypto": sum(1 for t in active if t.get("asset_class") == "CRYPTO"),
        "active_equity": sum(1 for t in active if t.get("asset_class") == "EQUITY"),
        "total_closed": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(100.0 * len(wins) / len(closed), 1) if closed else 0.0,
        "profit_factor": pf,
        "total_r": round(sum(float(t.get("net_r", 0.0)) for t in closed), 3),
        "total_pnl_usd": round(total_pnl, 2),
    }


def _close_trade(trade: Dict[str, Any], exit_price: float, exit_ts: int, reason: str) -> Dict[str, Any]:
    entry_p = float(trade["entry_price"])
    init_risk = float(trade["init_risk"])
    cost_rt = float(trade.get("cost_rt", 0.002))
    gross_r = (exit_price - entry_p) / init_risk if init_risk > 0 else 0.0
    cost_r = (entry_p * cost_rt) / init_risk if init_risk > 0 else 0.0
    net_r = gross_r - cost_r
    risk_usd = float(trade.get("risk_usd", 25.0))
    pnl_usd = net_r * risk_usd

    closed = dict(trade)
    closed.update({
        "status": "CLOSED",
        "exit_price": round(exit_price, 6),
        "exit_ts": exit_ts,
        "exit_at": datetime.fromtimestamp(exit_ts, tz=timezone.utc).isoformat(),
        "exit_reason": reason,
        "net_r": round(net_r, 3),
        "pnl_usd": round(pnl_usd, 2),
    })
    return closed


def run_opus_portfolio_incubator(fetch_equities: bool = True) -> Dict[str, Any]:
    """Aktualisiert offene Paper-Trades und prueft neue Signale fuer Crypto (4h/8h) & Aktien (1D)."""
    state = load_incubator_portfolio()
    state["freeze_hash"] = compute_incubator_freeze_hash()
    bars_cache: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    fetch_errors: List[str] = []
    bar_counts: Dict[str, int] = {}

    for sym in CRYPTO_UNIVERSE:
        for tf in ("4h", "8h"):
            try:
                kl = fetch_binance_klines(sym, tf, limit=300)
            except Exception as exc:
                kl = []
                fetch_errors.append(f"{sym}_{tf}: {exc}")
            bars_cache[(sym, tf)] = kl
            bar_counts[f"{sym}_{tf}"] = len(kl)
            if len(kl) < 210:
                fetch_errors.append(f"{sym}_{tf}: only {len(kl)} bars")

    if fetch_equities:
        for sym in EQUITY_UNIVERSE:
            try:
                kl = fetch_yahoo_chart(sym, interval="1d", range_str="2y")
            except Exception as exc:
                kl = []
                fetch_errors.append(f"{sym}_1d: {exc}")
            bars_cache[(sym, "1d")] = kl
            bar_counts[f"{sym}_1d"] = len(kl)
            if len(kl) < 210:
                fetch_errors.append(f"{sym}_1d: only {len(kl)} bars")

    strat_meta = {(s["id"], s["tf"]): s for s in CRYPTO_STRATEGIES + EQUITY_STRATEGIES}

    # 1. Offene Trades bar-by-bar aktualisieren (bis zur letzten abgeschlossenen Kerze)
    still_active: List[Dict[str, Any]] = []
    for tr in state.get("active_trades", []):
        sym = tr["symbol"]
        tf = tr["tf"]
        sid = tr["strategy_id"]
        bars = bars_cache.get((sym, tf), [])
        if len(bars) < 210:
            still_active.append(tr)
            continue

        last_ts = int(tr.get("last_checked_ts", tr["entry_ts"]))
        max_hold = int(strat_meta.get((sid, tf), {}).get("max_hold", 60))
        closed_trade = None

        # bars[-1] ist noch laufend; wir pruefen abgeschlossene Bars bis len(bars)-2
        for i in range(205, len(bars) - 1):
            bt = int(bars[i]["t"])
            if bt <= last_ts:
                continue
            tr["bars_held"] = int(tr.get("bars_held", 0)) + 1
            o_p = float(bars[i]["o"])
            h_p = float(bars[i]["h"])
            l_p = float(bars[i]["l"])
            c_p = float(bars[i]["c"])

            # Pending Signal-Exit vom Schluss der Vorbar zu Open(i)
            if tr.get("pending_exit"):
                closed_trade = _close_trade(tr, o_p, bt, tr.get("pending_reason", "SIGNAL_EXIT"))
                break

            # Intrabar SL vor allem anderen
            if l_p <= float(tr["sl"]):
                fill = min(o_p, float(tr["sl"]))
                closed_trade = _close_trade(tr, fill, bt, "STOP_LOSS")
                break

            # Signal-Exit & Trailing-Stop auf geschlossener Bar i
            ev = evaluate_signal_and_exit(bars, sid, i, float(bars[i + 1]["o"]))
            if ev["trail_sl_floor"] is not None:
                tr["sl"] = round(max(float(tr["sl"]), float(ev["trail_sl_floor"])), 6)

            if tr["bars_held"] >= max_hold:
                tr["pending_exit"] = True
                tr["pending_reason"] = "TIME_STOP"
            elif ev["exit_sig"]:
                tr["pending_exit"] = True
                tr["pending_reason"] = "SIGNAL_EXIT"

            tr["last_checked_ts"] = bt
            tr["last_price"] = c_p

        if closed_trade is not None:
            state["closed_trades"].append(closed_trade)
        else:
            # Aktuellen Live-Preis fuer unrealized R merken
            cur_p = float(bars[-1]["c"])
            tr["last_price"] = cur_p
            if float(tr["init_risk"]) > 0:
                tr["unrealized_r"] = round((cur_p - float(tr["entry_price"])) / float(tr["init_risk"]), 3)
            still_active.append(tr)

    state["active_trades"] = still_active
    _recalculate_metrics(state)

    crypto_checked = 0
    crypto_triggered = 0
    equity_checked = 0
    equity_triggered = 0

    # 2. Neue Signale auf letzter abgeschlossener Bar (len(bars) - 2) -> Entry Open(bars[-1])
    if not state.get("kill_switch_active", False):
        cur_cap = float(state.get("virtual_capital", RISK_CONFIG["virtual_capital"]))
        open_keys = {(t["strategy_id"], t["symbol"], t["tf"]) for t in state["active_trades"]}

        # Crypto-Kern-Signale (mit Beta-Cap & 35%-Asset-Cap)
        for s_cfg in CRYPTO_STRATEGIES:
            sid, tf = s_cfg["id"], s_cfg["tf"]
            for sym in CRYPTO_UNIVERSE:
                if (sid, sym, tf) in open_keys:
                    continue
                crypto_open = [t for t in state["active_trades"] if t.get("asset_class") == "CRYPTO"]
                if len(crypto_open) >= RISK_CONFIG["max_crypto_open"]:
                    break
                bars = bars_cache.get((sym, tf), [])
                if len(bars) < 210:
                    continue
                crypto_checked += 1
                sig_idx = len(bars) - 2
                entry_open = float(bars[-1]["o"])
                entry_ts = int(bars[-1]["t"])
                ev = evaluate_signal_and_exit(bars, sid, sig_idx, entry_open)
                if not ev["entry_sig"] or ev["sl_cand"] <= 0 or ev["sl_cand"] >= entry_open:
                    continue
                risk = entry_open - ev["sl_cand"]
                if risk / entry_open < 0.005:
                    continue

                # 35%-Asset-Cap pruefen
                sym_count = sum(1 for t in crypto_open if t["symbol"] == sym)
                if len(crypto_open) >= 2 and (sym_count + 1) / (len(crypto_open) + 1) > RISK_CONFIG["max_single_asset_share"]:
                    continue

                risk_usd = cur_cap * (RISK_CONFIG["base_risk_pct"] / 100.0) * (s_cfg["weight_pct"] / 20.0)
                trade = {
                    "trade_id": f"{sid}_{sym}_{tf}_{entry_ts}",
                    "strategy_id": sid,
                    "strategy_name": s_cfg["name"],
                    "asset_class": "CRYPTO",
                    "symbol": sym,
                    "tf": tf,
                    "weight_pct": s_cfg["weight_pct"],
                    "entry_price": round(entry_open, 6),
                    "sl": round(ev["sl_cand"], 6),
                    "init_risk": round(risk, 6),
                    "cost_rt": s_cfg["cost_rt"],
                    "risk_usd": round(risk_usd, 2),
                    "entry_ts": entry_ts,
                    "entry_at": datetime.fromtimestamp(entry_ts, tz=timezone.utc).isoformat(),
                    "last_checked_ts": int(bars[sig_idx]["t"]),
                    "last_price": float(bars[-1]["c"]),
                    "bars_held": 0,
                    "unrealized_r": 0.0,
                    "status": "OPEN",
                }
                state["active_trades"].append(trade)
                open_keys.add((sid, sym, tf))
                crypto_triggered += 1

        # Aktien-/ETF-Signale (halbe Positionsgroesse)
        if fetch_equities:
            for s_cfg in EQUITY_STRATEGIES:
                sid, tf = s_cfg["id"], s_cfg["tf"]
                for sym in EQUITY_UNIVERSE:
                    if (sid, sym, tf) in open_keys:
                        continue
                    eq_open = [t for t in state["active_trades"] if t.get("asset_class") == "EQUITY"]
                    if len(eq_open) >= RISK_CONFIG["max_equity_open"]:
                        break
                    bars = bars_cache.get((sym, tf), [])
                    if len(bars) < 210:
                        continue
                    equity_checked += 1
                    sig_idx = len(bars) - 2
                    entry_open = float(bars[-1]["o"])
                    entry_ts = int(bars[-1]["t"])
                    ev = evaluate_signal_and_exit(bars, sid, sig_idx, entry_open)
                    if not ev["entry_sig"] or ev["sl_cand"] <= 0 or ev["sl_cand"] >= entry_open:
                        continue
                    risk = entry_open - ev["sl_cand"]
                    if risk / entry_open < 0.005:
                        continue

                    risk_usd = cur_cap * (RISK_CONFIG["base_risk_pct"] / 100.0)
                    trade = {
                        "trade_id": f"{sid}_{sym}_{tf}_{entry_ts}",
                        "strategy_id": sid,
                        "strategy_name": s_cfg["name"],
                        "asset_class": "EQUITY",
                        "symbol": sym,
                        "tf": tf,
                        "weight_pct": s_cfg["weight_pct"],
                        "entry_price": round(entry_open, 6),
                        "sl": round(ev["sl_cand"], 6),
                        "init_risk": round(risk, 6),
                        "cost_rt": s_cfg["cost_rt"],
                        "risk_usd": round(risk_usd, 2),
                        "entry_ts": entry_ts,
                        "entry_at": datetime.fromtimestamp(entry_ts, tz=timezone.utc).isoformat(),
                        "last_checked_ts": int(bars[sig_idx]["t"]),
                        "last_price": float(bars[-1]["c"]),
                        "bars_held": 0,
                        "unrealized_r": 0.0,
                        "status": "OPEN",
                    }
                    state["active_trades"].append(trade)
                    open_keys.add((sid, sym, tf))
                    equity_triggered += 1

    crypto_ok = sum(1 for sym in CRYPTO_UNIVERSE for tf in ("4h", "8h") if bar_counts.get(f"{sym}_{tf}", 0) >= 210)
    equity_ok = sum(1 for sym in EQUITY_UNIVERSE if bar_counts.get(f"{sym}_1d", 0) >= 210) if fetch_equities else 0
    state["last_run_health"] = {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "status": ("OK" if not fetch_errors else ("DEGRADED" if crypto_ok > 0 else "FETCH_ERROR")),
        "crypto_ok_pairs": crypto_ok,
        "crypto_total_pairs": len(CRYPTO_UNIVERSE) * 2,
        "equity_ok_pairs": equity_ok,
        "equity_total_pairs": len(EQUITY_UNIVERSE) if fetch_equities else 0,
        "signals_checked": {"crypto": crypto_checked, "equity": equity_checked},
        "signals_triggered": {"crypto": crypto_triggered, "equity": equity_triggered},
        "fetch_errors": fetch_errors[:25],
    }

    _recalculate_metrics(state)
    save_incubator_portfolio(state)
    return state


if __name__ == "__main__":
    res = run_opus_portfolio_incubator(fetch_equities=True)
    print("Opus Portfolio Incubator Status:", json.dumps(res["metrics"], indent=2))
