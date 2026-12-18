#!/usr/bin/env python3
"""
engine.py
=========
Deterministische, strikt kausale Backtest- & Statistik-Engine fuer das
4-Setup Research Lab (Kurz-TF & Groß-TF x Crypto & US).

Garantien (Gate 0 & Gate 1):
- Signal auf abgeschlossener Bar i -> Entry zu Open(i+1)
- Stop-Distanz >= min_stop_pct (10x Base-RT) pro Trade erzwungen
- Konservative Bar-Reihenfolge: SL immer vor TP/Exit geprueft
- Gap-Through-SL wird zum unguenstigeren Gap-Open gefuellt
- Stop-Exits erhalten zusaetzlichen +1x Base-RT Slippage-Zuschlag
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np


@dataclass
class TradeRecord:
    symbol: str
    direction: int  # +1 Long, -1 Short
    entry_idx: int
    exit_idx: int
    entry_ts: int
    exit_ts: int
    entry_price: float
    exit_price: float
    sl_price: float
    sl_dist: float
    gross_r: float
    net_r: float
    exit_reason: str  # SL, TP, TRAIL, SIGNAL, TIME, EOD
    size_mult: float = 1.0


def simulate_symbol_signals(
    symbol: str,
    bars: Dict[str, np.ndarray],
    signal_fn: Callable[[int, Optional[Dict[str, Any]]], Dict[str, Any]],
    start_ts: int,
    end_ts: int,
    base_cost_rt: float,
    cost_mult: float = 1.0,
    min_stop_pct: float = 0.0,
    max_hold: int = 120,
    entry_delay_bars: int = 0,
) -> List[TradeRecord]:
    """
    `signal_fn(i, pos_dict)` wird auf jeder Bar `i` (geschlossen) aufgerufen:
      - Wenn `pos_dict is None`:
          darf zurueckgeben {"side": +1/-1/0, "sl_dist": float, "tp_dist": float (0=kein TP),
                             "size_mult": float (default 1.0)}
      - Wenn `pos_dict` offen ist:
          darf zurueckgeben {"exit": bool, "trail_sl": Optional[float]}
    """
    t = bars["t"]
    o = bars["o"]
    h = bars["h"]
    l = bars["l"]
    c = bars["c"]
    n = len(t)
    if n < 30:
        return []

    eff_cost_normal = base_cost_rt * cost_mult
    eff_cost_stop = base_cost_rt * (cost_mult + 1.0)  # +1x Base-RT Market-Order Slippage auf SL

    trades: List[TradeRecord] = []
    pos: Optional[Dict[str, Any]] = None
    pending_entry: Optional[Dict[str, Any]] = None
    pending_exit_reason: Optional[str] = None
    delayed_queue: List[Tuple[int, Dict[str, Any]]] = []

    for i in range(n - 1):
        ti = int(t[i])

        # 1. Offene Position an Bar i verwalten (Entry war fruehestens zu Open[i])
        if pos is not None:
            direction = pos["direction"]
            ep = pos["entry_price"]
            sl = pos["sl_price"]
            tp = pos["tp_price"]
            sl_dist = pos["sl_dist"]
            oi = float(o[i])
            hi = float(h[i])
            li = float(l[i])

            exited = False
            exit_p = 0.0
            reason = ""

            # 1a. Falls ein Signal-Exit vom Vortag anstand -> Fill zu Open[i] (ausser SL gappt schon davor)
            if pending_exit_reason is not None:
                if direction == 1 and oi <= sl:
                    exit_p = oi
                    reason = "SL"
                elif direction == -1 and oi >= sl:
                    exit_p = oi
                    reason = "SL"
                else:
                    exit_p = oi
                    reason = pending_exit_reason
                exited = True
                pending_exit_reason = None

            # 1b. Konservative Intrabar-Pruefung: SL IMMER vor TP
            if not exited:
                if direction == 1:
                    if oi <= sl:
                        exit_p, reason, exited = oi, "SL", True
                    elif li <= sl:
                        exit_p, reason, exited = sl, "SL", True
                    elif tp > 0.0 and hi >= tp:
                        exit_p, reason, exited = (oi if oi >= tp else tp), "TP", True
                else:
                    if oi >= sl:
                        exit_p, reason, exited = oi, "SL", True
                    elif hi >= sl:
                        exit_p, reason, exited = sl, "SL", True
                    elif tp > 0.0 and li <= tp:
                        exit_p, reason, exited = (oi if oi <= tp else tp), "TP", True

            if exited:
                gross_ret = direction * (exit_p - ep) / ep
                cost_rt_used = eff_cost_stop if reason == "SL" else eff_cost_normal
                net_ret = gross_ret - cost_rt_used
                risk_pct = sl_dist / ep
                gross_r = gross_ret / risk_pct
                net_r = net_ret / risk_pct
                trades.append(TradeRecord(
                    symbol=symbol,
                    direction=direction,
                    entry_idx=pos["entry_idx"],
                    exit_idx=i,
                    entry_ts=pos["entry_ts"],
                    exit_ts=ti,
                    entry_price=ep,
                    exit_price=exit_p,
                    sl_price=sl,
                    sl_dist=sl_dist,
                    gross_r=gross_r * pos["size_mult"],
                    net_r=net_r * pos["size_mult"],
                    exit_reason=reason,
                    size_mult=pos["size_mult"],
                ))
                pos = None
            else:
                # Position lebt am Close von Bar i weiter -> Signal/Trail/MaxHold fuer Open(i+1) pruefen
                hold_bars = i - pos["entry_idx"] + 1
                sig_out = signal_fn(i, pos)
                if sig_out.get("trail_sl") is not None:
                    tsl = float(sig_out["trail_sl"])
                    if direction == 1 and tsl > pos["sl_price"] and tsl < float(c[i]):
                        pos["sl_price"] = tsl
                    elif direction == -1 and tsl < pos["sl_price"] and tsl > float(c[i]):
                        pos["sl_price"] = tsl
                if sig_out.get("exit"):
                    pending_exit_reason = str(sig_out.get("reason", "SIGNAL"))
                elif hold_bars >= max_hold:
                    pending_exit_reason = "TIME"

        # 2. Signal am Close von Bar i generieren (nur wenn flach)
        if pos is None and pending_entry is None:
            sig = signal_fn(i, None)
            side = int(sig.get("side", 0))
            if side in (1, -1):
                sl_dist = float(sig.get("sl_dist", 0.0))
                tp_dist = float(sig.get("tp_dist", 0.0))
                size_mult = float(sig.get("size_mult", 1.0))
                if sl_dist > 0.0:
                    exec_idx = i + 1 + entry_delay_bars
                    if exec_idx < n:
                        payload = {
                            "direction": side,
                            "sl_dist": sl_dist,
                            "tp_dist": tp_dist,
                            "size_mult": size_mult,
                            "exec_idx": exec_idx,
                        }
                        if entry_delay_bars == 0:
                            pending_entry = payload
                        else:
                            delayed_queue.append((exec_idx, payload))

        # Verzoegerte Orders auf exec_idx == i+1 aktivieren
        if delayed_queue and pos is None and pending_entry is None:
            while delayed_queue and delayed_queue[0][0] < i + 1:
                delayed_queue.pop(0)
            if delayed_queue and delayed_queue[0][0] == i + 1:
                _, pending_entry = delayed_queue.pop(0)

        # 3. Pending Entry an Open[i+1] ausfuehren
        if pos is None and pending_entry is not None:
            next_idx = i + 1
            next_ts = int(t[next_idx])
            if start_ts <= next_ts <= end_ts:
                ep = float(o[next_idx])
                sl_dist = pending_entry["sl_dist"]
                if ep > 0.0 and (sl_dist / ep) >= min_stop_pct:
                    d = pending_entry["direction"]
                    tp_dist = pending_entry["tp_dist"]
                    pos = {
                        "direction": d,
                        "entry_idx": next_idx,
                        "entry_ts": next_ts,
                        "entry_price": ep,
                        "sl_dist": sl_dist,
                        "sl_price": ep - d * sl_dist,
                        "tp_price": (ep + d * tp_dist) if tp_dist > 0.0 else 0.0,
                        "size_mult": pending_entry["size_mult"],
                        "max_fav": ep,
                    }
            pending_entry = None

    return trades


# ---------------------------------------------------------------------------
# Statistik & Falsifikations-Metriken
# ---------------------------------------------------------------------------

def _utc_day(ts: int) -> int:
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    return dt.year * 10000 + dt.month * 100 + dt.day


def _basic_trade_stats(r_list: List[float]) -> Dict[str, Any]:
    n = len(r_list)
    if n == 0:
        return {"trades": 0, "wr": 0.0, "pf": 0.0, "exp_r": 0.0, "total_r": 0.0}
    wins = [r for r in r_list if r > 0.0]
    losses = [r for r in r_list if r <= 0.0]
    gw = sum(wins)
    gl = abs(sum(losses))
    pf = gw / gl if gl > 1e-12 else (99.0 if gw > 0.0 else 0.0)
    return {
        "trades": n,
        "wr": round(100.0 * len(wins) / n, 1),
        "pf": round(pf, 3),
        "exp_r": round(sum(r_list) / n, 4),
        "total_r": round(sum(r_list), 2),
    }


def stationary_bootstrap_p(daily_means: List[float], n_boot: int = 2000, mean_block: int = 10, seed: int = 42) -> float:
    m = len(daily_means)
    if m < 5:
        return 1.0
    obs_mean = sum(daily_means) / m
    if obs_mean <= 0.0:
        return 1.0
    rng = random.Random(seed)
    p_stop = 1.0 / max(1, mean_block)
    centered = [x - obs_mean for x in daily_means]
    ge_count = 0
    for _ in range(n_boot):
        idx = rng.randrange(m)
        s = 0.0
        for _k in range(m):
            s += centered[idx]
            if rng.random() < p_stop:
                idx = rng.randrange(m)
            else:
                idx = (idx + 1) % m
        if (s / m) >= obs_mean:
            ge_count += 1
    return round(ge_count / n_boot, 4)


def compute_full_metrics(
    trades: List[TradeRecord],
    n_boot: int = 1000,
) -> Dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {
            "trades": 0, "wr": 0.0, "pf": 0.0, "exp_r": 0.0,
            "gross_pf": 0.0, "gross_exp_r": 0.0,
            "trimmed_exp_r_95": 0.0, "cvar_5_r": 0.0,
            "total_r": 0.0, "max_dd_r": 0.0,
            "t_stat": 0.0, "t_clustered": 0.0, "p_val": 1.0,
            "boot_p": 1.0, "long_stats": _basic_trade_stats([]),
            "short_stats": _basic_trade_stats([]),
            "max_asset_share_pct": 100.0, "max_year_share_pct": 100.0,
            "leave_one_asset_out_min_exp_r": 0.0,
            "leave_one_year_out_min_exp_r": 0.0,
            "per_asset": {}, "per_year": {}, "daily_r": {},
        }

    net_r = [t.net_r for t in trades]
    gross_r = [t.gross_r for t in trades]
    base = _basic_trade_stats(net_r)
    gross_base = _basic_trade_stats(gross_r)

    mean_r = sum(net_r) / n
    sd = math.sqrt(sum((r - mean_r) ** 2 for r in net_r) / max(n - 1, 1))
    t_stat = (mean_r / (sd / math.sqrt(n))) if sd > 1e-12 else 0.0

    # Trimmed E[R] ohne Top 5% & Bottom-5%-CVaR
    sorted_r = sorted(net_r)
    k_top = max(1, int(math.floor(0.05 * n)))
    trimmed = sorted_r[:-k_top] if n > k_top else sorted_r
    trimmed_exp_r = sum(trimmed) / len(trimmed)
    bot = sorted_r[:k_top]
    cvar_5 = sum(bot) / len(bot)

    # Max-DD in R (chronologisch nach Exit-Zeitpunkt)
    ordered = sorted(trades, key=lambda tr: (tr.exit_ts, tr.entry_ts))
    eq = 0.0
    pk = 0.0
    max_dd = 0.0
    for tr in ordered:
        eq += tr.net_r
        if eq > pk:
            pk = eq
        if pk - eq > max_dd:
            max_dd = pk - eq

    # Datum-Clusterung (Einstiegsdatum UTC)
    buckets: Dict[int, List[float]] = {}
    for tr in trades:
        buckets.setdefault(_utc_day(tr.entry_ts), []).append(tr.net_r)
    sorted_days = sorted(buckets.keys())
    daily_means = [sum(buckets[d]) / len(buckets[d]) for d in sorted_days]
    daily_sums = {d: sum(buckets[d]) for d in sorted_days}
    nb = len(daily_means)
    # 1) Exakte Petersen / Cameron-Gelbach-Miller Cluster-t-Statistik auf Trade-Level E[R]
    if nb >= 3:
        cluster_resid_sq = sum((sum(r - mean_r for r in buckets[d])) ** 2 for d in sorted_days)
        var_mean_cl = (nb / (nb - 1)) * cluster_resid_sq / (n * n)
        se_cl = math.sqrt(var_mean_cl) if var_mean_cl > 0.0 else 0.0
        t_cl = (mean_r / se_cl) if se_cl > 1e-12 else 0.0

        bm = sum(daily_means) / nb
        bsd = math.sqrt(sum((x - bm) ** 2 for x in daily_means) / (nb - 1))
        t_daymean = (bm / (bsd / math.sqrt(nb))) if bsd > 1e-12 else 0.0
    else:
        t_cl = t_stat
        t_daymean = t_stat

    p_val = 0.5 * math.erfc(t_cl / math.sqrt(2.0)) if t_cl > 0.0 else 1.0
    boot_p = stationary_bootstrap_p(daily_means, n_boot=n_boot) if n_boot > 0 else p_val

    # Long / Short getrennt
    long_r = [t.net_r for t in trades if t.direction == 1]
    short_r = [t.net_r for t in trades if t.direction == -1]

    # Asset- & Jahres-Konzentration
    by_asset: Dict[str, List[float]] = {}
    by_year: Dict[int, List[float]] = {}
    for tr in trades:
        by_asset.setdefault(tr.symbol, []).append(tr.net_r)
        yr = datetime.fromtimestamp(tr.entry_ts, tz=timezone.utc).year
        by_year.setdefault(yr, []).append(tr.net_r)

    tot_r = sum(net_r)
    per_asset = {s: _basic_trade_stats(v) for s, v in sorted(by_asset.items())}
    per_year = {str(y): _basic_trade_stats(v) for y, v in sorted(by_year.items())}

    if tot_r > 0:
        max_asset_share = max((sum(v) / tot_r) * 100.0 for v in by_asset.values())
        max_year_share = max((sum(v) / tot_r) * 100.0 for v in by_year.values())
    else:
        max_asset_share = 100.0
        max_year_share = 100.0

    # Leave-one-asset-out & Leave-one-year-out
    if len(by_asset) > 1:
        loao = min(
            (sum(r for s2, v in by_asset.items() if s2 != s for r in v) /
             max(1, sum(len(v) for s2, v in by_asset.items() if s2 != s)))
            for s in by_asset
        )
    else:
        loao = mean_r

    if len(by_year) > 1:
        loyo = min(
            (sum(r for y2, v in by_year.items() if y2 != y for r in v) /
             max(1, sum(len(v) for y2, v in by_year.items() if y2 != y)))
            for y in by_year
        )
    else:
        loyo = mean_r

    return {
        **base,
        "gross_pf": gross_base["pf"],
        "gross_exp_r": gross_base["exp_r"],
        "trimmed_exp_r_95": round(trimmed_exp_r, 4),
        "cvar_5_r": round(cvar_5, 4),
        "max_dd_r": round(max_dd, 2),
        "t_stat": round(t_stat, 2),
        "t_clustered": round(t_cl, 2),
        "t_daymean": round(t_daymean, 2),
        "p_val": round(p_val, 6),
        "boot_p": boot_p,
        "long_stats": _basic_trade_stats(long_r),
        "short_stats": _basic_trade_stats(short_r),
        "max_asset_share_pct": round(max_asset_share, 1),
        "max_year_share_pct": round(max_year_share, 1),
        "leave_one_asset_out_min_exp_r": round(loao, 4),
        "leave_one_year_out_min_exp_r": round(loyo, 4),
        "per_asset": per_asset,
        "per_year": per_year,
        "daily_r": daily_sums,
    }


def apply_bh_fdr(rows: List[Dict[str, Any]], p_key: str = "p_val", out_key: str = "q_fdr") -> None:
    m = len(rows)
    if m == 0:
        return
    indexed = sorted(enumerate(rows), key=lambda x: float(x[1].get(p_key, 1.0)))
    q_vals = [1.0] * m
    min_q = 1.0
    for rank_idx in range(m - 1, -1, -1):
        orig_idx, row = indexed[rank_idx]
        p = float(row.get(p_key, 1.0))
        q = min(min_q, p * m / (rank_idx + 1))
        min_q = q
        q_vals[orig_idx] = min(1.0, q)
    for i, q in enumerate(q_vals):
        rows[i][out_key] = round(q, 6)
