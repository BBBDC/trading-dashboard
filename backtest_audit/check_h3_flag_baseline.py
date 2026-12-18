#!/usr/bin/env python3
"""
backtest_audit/check_h3_flag_baseline.py
========================================
Strict IS+Val (2018-01-01..2022-12-31, Holdout locked) comparison for
CRYPTO_4H H3_FLAG + HTF_TREND against:
  1. Simple Trend + Donchian-20 Breakout (EMA50/200 + 20-bar breakout)
  2. 200x Permutation Null (random trend-aligned entries with matched risk)
"""

from __future__ import annotations

import json
import math
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.run_pattern_pilot_is_val import CRYPTO_UNIVERSE, IntrabarResolver1m, _ts_utc
from data_lake.timeframe_aggregator import TF_SECONDS, load_parquet_bars
from degencoder_engine import calculate_ema
from pattern_detector import compute_causal_atr, detect_patterns


def _sim_trade(
    bars: List[Dict[str, Any]],
    sym: str,
    entry_bar: int,
    direction: int,
    raw_risk: float,
    a_sig: float,
    val_end: int,
    tp_r: float,
    time_stop: int,
    cost_1x: float,
    sl_slip_atr: float,
    tf_sec: int,
    resolver: IntrabarResolver1m,
) -> Tuple[int, float, int]:
    n = len(bars)
    entry_p = float(bars[entry_bar]["o"])
    sl = entry_p - raw_risk if direction == 1 else entry_p + raw_risk
    tp = entry_p + tp_r * raw_risk if direction == 1 else entry_p - tp_r * raw_risk
    end_bar = min(n - 1, entry_bar + time_stop - 1)
    exit_r = 0.0
    exit_bar = entry_bar

    for b_idx in range(entry_bar, end_bar + 1):
        bt_b = int(bars[b_idx]["t"])
        if bt_b > val_end:
            break
        o_b = float(bars[b_idx]["o"])
        h_b = float(bars[b_idx]["h"])
        l_b = float(bars[b_idx]["l"])
        c_b = float(bars[b_idx]["c"])

        if direction == 1:
            if o_b <= sl:
                exit_r = ((o_b - sl_slip_atr * a_sig) - entry_p) / raw_risk
                exit_bar = b_idx
                break
            if o_b >= tp and b_idx > entry_bar:
                exit_r = (o_b - entry_p) / raw_risk
                exit_bar = b_idx
                break
            hit_sl, hit_tp = l_b <= sl, h_b >= tp
        else:
            if o_b >= sl:
                exit_r = (entry_p - (o_b + sl_slip_atr * a_sig)) / raw_risk
                exit_bar = b_idx
                break
            if o_b <= tp and b_idx > entry_bar:
                exit_r = (entry_p - o_b) / raw_risk
                exit_bar = b_idx
                break
            hit_sl, hit_tp = h_b >= sl, l_b <= tp

        if hit_sl and hit_tp:
            which = resolver.resolve(sym, bt_b, tf_sec, direction, sl, tp)
            if which == "TP":
                exit_r = tp_r
            else:
                fill = (sl - sl_slip_atr * a_sig) if direction == 1 else (sl + sl_slip_atr * a_sig)
                exit_r = ((fill - entry_p) / raw_risk) if direction == 1 else ((entry_p - fill) / raw_risk)
            exit_bar = b_idx
            break
        if hit_sl:
            fill = (sl - sl_slip_atr * a_sig) if direction == 1 else (sl + sl_slip_atr * a_sig)
            exit_r = ((fill - entry_p) / raw_risk) if direction == 1 else ((entry_p - fill) / raw_risk)
            exit_bar = b_idx
            break
        if hit_tp:
            exit_r = tp_r
            exit_bar = b_idx
            break
        if b_idx == end_bar:
            exit_r = ((c_b - entry_p) / raw_risk) if direction == 1 else ((entry_p - c_b) / raw_risk)
            exit_bar = b_idx
            break

    cost_r = (entry_p * cost_1x) / raw_risk
    day = int(bars[entry_bar]["t"]) // 86400
    return day, exit_r - cost_r, exit_bar


def _stats(records: List[Tuple[int, float]]) -> Dict[str, float]:
    m = len(records)
    rs = [r for _, r in records]
    mean_r = sum(rs) / m
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r < 0]
    pf = sum(wins) / (-sum(losses)) if losses else 99.0
    by_day: Dict[int, List[float]] = {}
    for d, r in records:
        by_day.setdefault(d, []).append(r)
    g = len(by_day)
    c_var = sum((sum(r - mean_r for r in ds)) ** 2 for ds in by_day.values())
    se = math.sqrt((g / (g - 1)) * c_var) / m
    t_cl = mean_r / se if se > 1e-12 else 0.0
    return {"n": m, "wr": round(len(wins) / m * 100, 1), "pf": round(pf, 3), "exp_r": round(mean_r, 4), "t_cl": round(t_cl, 2)}


def main() -> None:
    is_start = _ts_utc("2018-01-01")
    val_end = _ts_utc("2022-12-31", end_of_day=True)
    cost_1x = 0.0020
    sl_slip_atr = 0.10
    tp_r = 2.0
    time_stop = 48
    tf_sec = TF_SECONDS["4h"]

    resolver = IntrabarResolver1m()
    rng = random.Random(42)

    try:
        bars_map: Dict[str, List[Dict[str, Any]]] = {}
        atr_map: Dict[str, List[float]] = {}
        ema50_map: Dict[str, List[float]] = {}
        ema200_map: Dict[str, List[float]] = {}
        flag_risk_atrs: List[float] = []
        flag_records: List[Tuple[int, float]] = []

        for sym in CRYPTO_UNIVERSE:
            bs = [b for b in load_parquet_bars(sym, "4h", complete_only=True) if int(b["t"]) <= val_end]
            bars_map[sym] = bs
            atr_map[sym] = compute_causal_atr(bs, 14)
            closes = [float(b["c"]) for b in bs]
            ema50_map[sym] = calculate_ema(closes, 50)
            ema200_map[sym] = calculate_ema(closes, 200)

            evs = [e for e in detect_patterns(bs, include_families=("H3_FLAG",)) if e.status == "confirmed" and e.confirmed_at is not None]
            by_cb = {}
            for e in evs:
                by_cb.setdefault(int(e.confirmed_at), e)

            busy = -1
            for sig_t, ev in sorted(by_cb.items()):
                if sig_t <= busy or sig_t < 200 or sig_t + 1 >= len(bs):
                    continue
                bt = int(bs[sig_t]["t"])
                if bt < is_start or bt > val_end or ev.stop_ref is None:
                    continue
                d_dir = 1 if ev.direction == "LONG" else -1
                if d_dir == 1 and ema50_map[sym][sig_t] <= ema200_map[sym][sig_t]:
                    continue
                if d_dir == -1 and ema50_map[sym][sig_t] >= ema200_map[sym][sig_t]:
                    continue
                ent = sig_t + 1
                ep = float(bs[ent]["o"])
                a = max(atr_map[sym][sig_t], 1e-12)
                rr = (ep - float(ev.stop_ref)) if d_dir == 1 else (float(ev.stop_ref) - ep)
                if rr < 0.25 * a or ep <= 0:
                    continue
                flag_risk_atrs.append(rr / a)
                day, net_r, ex = _sim_trade(bs, sym, ent, d_dir, rr, a, val_end, tp_r, time_stop, cost_1x, sl_slip_atr, tf_sec, resolver)
                flag_records.append((day, net_r))
                busy = ex

        # 1. Baseline: Trend (EMA50/200) + Donchian-20 Breakout (matched median risk_atr)
        med_risk_atr = sorted(flag_risk_atrs)[len(flag_risk_atrs) // 2]
        donchian_records: List[Tuple[int, float]] = []
        trend_pool: List[Tuple[str, int, int]] = []  # (sym, sig_t, dir)

        for sym, bs in bars_map.items():
            busy = -1
            for t in range(200, len(bs) - 1):
                bt = int(bs[t]["t"])
                if bt < is_start or bt > val_end:
                    continue
                e50, e200 = ema50_map[sym][t], ema200_map[sym][t]
                if e50 > e200:
                    trend_pool.append((sym, t, 1))
                elif e50 < e200:
                    trend_pool.append((sym, t, -1))

                if t <= busy:
                    continue
                hi20 = max(float(b["h"]) for b in bs[t - 20 : t])
                lo20 = min(float(b["l"]) for b in bs[t - 20 : t])
                c_t = float(bs[t]["c"])
                d_dir = 0
                if e50 > e200 and c_t > hi20:
                    d_dir = 1
                elif e50 < e200 and c_t < lo20:
                    d_dir = -1
                if d_dir == 0:
                    continue
                a = max(atr_map[sym][t], 1e-12)
                rr = med_risk_atr * a
                day, net_r, ex = _sim_trade(bs, sym, t + 1, d_dir, rr, a, val_end, tp_r, time_stop, cost_1x, sl_slip_atr, tf_sec, resolver)
                donchian_records.append((day, net_r))
                busy = ex

        # 2. 200x Permutation Null: sample N=len(flag_records) trend-aligned bars with matched risk_atr
        n_target = len(flag_records)
        perm_means: List[float] = []
        for _ in range(200):
            picks = rng.sample(trend_pool, min(n_target, len(trend_pool)))
            rs = []
            for sym, t, d_dir in picks:
                bs = bars_map[sym]
                a = max(atr_map[sym][t], 1e-12)
                rr = rng.choice(flag_risk_atrs) * a
                _, net_r, _ = _sim_trade(bs, sym, t + 1, d_dir, rr, a, val_end, tp_r, time_stop, cost_1x, sl_slip_atr, tf_sec, resolver)
                rs.append(net_r)
            perm_means.append(sum(rs) / len(rs))

        flag_s = _stats(flag_records)
        don_s = _stats(donchian_records)
        perm_mean = sum(perm_means) / len(perm_means)
        p_perm = sum(1 for x in perm_means if x >= flag_s["exp_r"]) / len(perm_means)

        print(f"H3_FLAG + HTF_TREND : {flag_s}")
        print(f"TREND + DONCHIAN-20 : {don_s} (risk={med_risk_atr:.2f} ATR)")
        print(f"PERMUTATION_NULL_200: mean_E[R]={perm_mean:+.4f}, max={max(perm_means):+.4f}, p_perm={p_perm:.4f}")
    finally:
        resolver.close()


if __name__ == "__main__":
    main()
