#!/usr/bin/env python3
"""
backtest_audit/run_pullback_reentry_is_val.py
=============================================
Kausale Simulation fuer Thema 1: Pullback-Re-Entry (Trend-Continuation)
auf 4h-Daten (24 Binance-Krypto-Paare, 2022-04-29 .. 2022-12-31; Holdout >= 2023 GESPERRT).
Vergleicht B0 (4h Trend-Baseline), P1 (Zone + 0.38-0.786 Retrace + Micro-CHOCH + EMA233-Slope)
und P2 (P1 + alternativer Trigger Hidden-Div & EMA21-Cross).
"""

import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from degencoder_ablation import BT_CACHE_DIR, compute_causal_block_signals
from indicators import atr_wilder, rsi_wilder
from run_htf_reversal_is_val import compute_causal_swings, ema_series, summarize_trades

CRY_START = int(datetime(2022, 4, 29, tzinfo=timezone.utc).timestamp())
CRY_END = int(datetime(2022, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())


def build_daily_trend_map(bars_1d: List[Dict[str, Any]]) -> List[Tuple[int, int, int]]:
    """
    Liefert kausale (ts, trend_dir, slope_dir) auf Basis abgeschlossener 1D-Kerzen.
    trend_dir: +1 (Close > EMA233), -1 (Close < EMA233), 0 (unbekannt).
    slope_dir: +1 (EMA233[i] > EMA233[i-20]), -1 (<), 0.
    """
    c = [float(b["c"]) for b in bars_1d]
    e233 = ema_series(c, 233)
    out: List[Tuple[int, int, int]] = []
    for i, b in enumerate(bars_1d):
        if i < 253 or e233[i] is None or e233[i - 20] is None:
            continue
        td = 1 if c[i] > e233[i] else -1
        sd = 1 if e233[i] > e233[i - 20] else (-1 if e233[i] < e233[i - 20] else 0)
        # Verfuegbar ab Naechster Kerze (ts + 86400)
        out.append((int(b["t"]) + 86400, td, sd))
    return out


def align_daily_to_4h(bars_4h: List[Dict[str, Any]], d_map: List[Tuple[int, int, int]]) -> List[Tuple[int, int]]:
    """Ordnet jedem 4h-Bar strikt kausal den zuletzt abgeschlossenen 1D-Trend & -Slope zu."""
    out: List[Tuple[int, int]] = []
    j = 0
    m = len(d_map)
    cur = (0, 0)
    for b in bars_4h:
        bt = int(b["t"])
        while j < m and d_map[j][0] <= bt:
            cur = (d_map[j][1], d_map[j][2])
            j += 1
        out.append(cur)
    return out


def compute_causal_hidden_div(
    highs: List[float], lows: List[float], rsi: List[Optional[float]]
) -> Tuple[List[bool], List[bool]]:
    """Kausale Hidden Bullish / Bearish Divergence auf 2-Bar-Swings."""
    n = len(highs)
    hid_bull = [False] * n
    hid_bear = [False] * n
    last_low: Optional[Tuple[float, float]] = None
    prev_low: Optional[Tuple[float, float]] = None
    last_high: Optional[Tuple[float, float]] = None
    prev_high: Optional[Tuple[float, float]] = None

    for t in range(4, n):
        idx = t - 2
        r = rsi[idx]
        if r is None:
            continue
        if lows[idx] == min(lows[t - 4 : t + 1]):
            prev_low = last_low
            last_low = (lows[idx], r)
            if prev_low is not None and last_low[0] > prev_low[0] and last_low[1] < prev_low[1]:
                hid_bull[t] = True
        if highs[idx] == max(highs[t - 4 : t + 1]):
            prev_high = last_high
            last_high = (highs[idx], r)
            if prev_high is not None and last_high[0] < prev_high[0] and last_high[1] > prev_high[1]:
                hid_bear[t] = True
    return hid_bull, hid_bear


def simulate_pullback(
    data: Dict[str, Dict[str, Any]],
    variant: str,
    cost_rt_frac: float = 0.002,
) -> Dict[str, Any]:
    trades: List[Dict[str, Any]] = []

    for sym, d in data.items():
        bars = d["bars_4h"]
        n = len(bars)
        if n < 260:
            continue
        o = [float(b["o"]) for b in bars]
        h = [float(b["h"]) for b in bars]
        l = [float(b["l"]) for b in bars]
        c = [float(b["c"]) for b in bars]
        atr14 = d["atr14"]
        ema21 = d["ema21"]
        rsi14 = d["rsi14"]
        sh, sl_arr = d["sh"], d["sl"]
        hid_bull, hid_bear = d["hid_bull"], d["hid_bear"]
        sb = d["sb"]
        d_align = d["d_align"]

        pos_dir = 0
        entry_p = sl = tp1 = tp2 = init_risk = 0.0
        tp1_done = False

        for t in range(255, n):
            bt = int(bars[t]["t"])
            if bt < CRY_START or bt > CRY_END:
                continue
            o_p, h_p, l_p = o[t], h[t], l[t]
            a = atr14[t]
            if a is None or a <= 0:
                continue

            if pos_dir != 0:
                if pos_dir == 1:
                    if l_p <= sl:
                        fill = min(o_p, sl)
                        gross_r = (0.5 * 1.5 + 0.5 * ((fill - entry_p) / init_risk)) if tp1_done else ((fill - entry_p) / init_risk)
                        cost_r = (entry_p * cost_rt_frac) / init_risk
                        trades.append({"ts": bt, "sym": sym, "dir": 1, "override": False, "r": gross_r - cost_r})
                        pos_dir = 0
                        continue
                    if h_p >= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        cost_r = (entry_p * cost_rt_frac) / init_risk
                        trades.append({"ts": bt, "sym": sym, "dir": 1, "override": False, "r": gross_r - cost_r})
                        pos_dir = 0
                        continue
                    if not tp1_done and h_p >= tp1:
                        tp1_done = True
                        sl = max(sl, entry_p)
                    if tp1_done:
                        sl = max(sl, h_p - 2.0 * a)
                else:
                    if h_p >= sl:
                        fill = max(o_p, sl)
                        gross_r = (0.5 * 1.5 + 0.5 * ((entry_p - fill) / init_risk)) if tp1_done else ((entry_p - fill) / init_risk)
                        cost_r = (entry_p * cost_rt_frac) / init_risk
                        trades.append({"ts": bt, "sym": sym, "dir": -1, "override": False, "r": gross_r - cost_r})
                        pos_dir = 0
                        continue
                    if l_p <= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        cost_r = (entry_p * cost_rt_frac) / init_risk
                        trades.append({"ts": bt, "sym": sym, "dir": -1, "override": False, "r": gross_r - cost_r})
                        pos_dir = 0
                        continue
                    if not tp1_done and l_p <= tp1:
                        tp1_done = True
                        sl = min(sl, entry_p)
                    if tp1_done:
                        sl = min(sl, l_p + 2.0 * a)

            if pos_dir == 0 and int(bars[t - 1]["t"]) >= CRY_START:
                st = t - 1
                trend_1d, slope_1d = d_align[st]
                if trend_1d == 0:
                    continue
                a_sig = atr14[st]
                e21 = ema21[st]
                r_cur, r_prev = rsi14[st], rsi14[st - 1]
                sh_st, sl_st = sh[st], sl_arr[st]
                if a_sig is None or a_sig <= 0 or e21 is None or r_cur is None or r_prev is None:
                    continue

                w_zone = slice(max(0, st - 4), st + 1)
                w_trig = slice(max(0, st - 3), st + 1)

                def has_dir(sig_name: str, slc: slice, d_val: int) -> bool:
                    return d_val in sb[sig_name][slc]

                bull_zone = any(has_dir(k, w_zone, 1) for k in ("B1_BandSig", "B2_FVG", "B3_OB", "B6_GoldPkt"))
                bear_zone = any(has_dir(k, w_zone, -1) for k in ("B1_BandSig", "B2_FVG", "B3_OB", "B6_GoldPkt"))

                dir_sig = 0

                if variant == "B0":
                    bull_trig = any(has_dir(k, w_trig, 1) for k in ("B1_BandSig", "B4_VSA", "B5_RSIDiv"))
                    bear_trig = any(has_dir(k, w_trig, -1) for k in ("B1_BandSig", "B4_VSA", "B5_RSIDiv"))
                    if trend_1d == 1 and bull_zone and bull_trig:
                        dir_sig = 1
                    elif trend_1d == -1 and bear_zone and bear_trig:
                        dir_sig = -1
                else:
                    # Pullback-Tiefe über letztes 4h-Swing-Paar [0.38 .. 0.786]
                    in_bull_retrace = False
                    in_bear_retrace = False
                    if sh_st is not None and sl_st is not None and sh_st > sl_st:
                        rng = sh_st - sl_st
                        retrace_long = (sh_st - l[st]) / rng
                        retrace_short = (h[st] - sl_st) / rng
                        in_bull_retrace = 0.38 <= retrace_long <= 0.786
                        in_bear_retrace = 0.38 <= retrace_short <= 0.786

                    # Micro-CHOCH auf 4h: Schlusskurs ueber/unter letztem Swing
                    choch_bull = (sh_st is not None) and (c[st] > sh_st) and (c[st - 1] <= sh_st)
                    choch_bear = (sl_st is not None) and (c[st] < sl_st) and (c[st - 1] >= sl_st)

                    # Alternativer Trigger (P2): Hidden Div + RSI-Dreh + EMA21-Cross
                    alt_bull = any(hid_bull[max(0, st - 4) : st + 1]) and (r_cur > r_prev) and (c[st] > e21) and (c[st - 1] <= e21)
                    alt_bear = any(hid_bear[max(0, st - 4) : st + 1]) and (r_cur < r_prev) and (c[st] < e21) and (c[st - 1] >= e21)

                    if trend_1d == 1 and slope_1d == 1 and bull_zone and in_bull_retrace:
                        if choch_bull or (variant == "P2" and alt_bull):
                            dir_sig = 1
                    elif trend_1d == -1 and slope_1d == -1 and bear_zone and in_bear_retrace:
                        if choch_bear or (variant == "P2" and alt_bear):
                            dir_sig = -1

                if dir_sig != 0 and o_p > 0:
                    pos_dir = dir_sig
                    entry_p = o_p
                    init_risk = 2.0 * a_sig
                    tp1_done = False
                    if pos_dir == 1:
                        sl = entry_p - init_risk
                        tp1 = entry_p + 1.5 * init_risk
                        tp2 = entry_p + 3.0 * init_risk
                    else:
                        sl = entry_p + init_risk
                        tp1 = entry_p - 1.5 * init_risk
                        tp2 = entry_p - 3.0 * init_risk

    res = summarize_trades(trades)
    res["long_trades"] = sum(1 for x in trades if x["dir"] == 1)
    res["short_trades"] = sum(1 for x in trades if x["dir"] == -1)
    return res


def main() -> None:
    files_4h = sorted(BT_CACHE_DIR.glob("binance_*_4h.json"))
    data: Dict[str, Dict[str, Any]] = {}

    for p4 in files_4h:
        sym = p4.name.replace("binance_", "").replace("_4h.json", "")
        p1d = BT_CACHE_DIR / f"binance_{sym}_1d.json"
        if not p1d.exists():
            continue
        bars_4h = [b for b in json.loads(p4.read_text(encoding="utf-8")) if int(b["t"]) <= CRY_END]
        bars_1d = [b for b in json.loads(p1d.read_text(encoding="utf-8")) if int(b["t"]) <= CRY_END]
        if len(bars_4h) < 300 or len(bars_1d) < 260:
            continue

        h = [float(b["h"]) for b in bars_4h]
        l = [float(b["l"]) for b in bars_4h]
        c = [float(b["c"]) for b in bars_4h]
        rsi14 = rsi_wilder(c, 14)
        sh, sl_arr = compute_causal_swings(h, l)
        hid_bull, hid_bear = compute_causal_hidden_div(h, l, rsi14)
        d_map = build_daily_trend_map(bars_1d)

        data[sym] = {
            "bars_4h": bars_4h,
            "atr14": atr_wilder(h, l, c, 14),
            "ema21": ema_series(c, 21),
            "rsi14": rsi14,
            "sh": sh,
            "sl": sl_arr,
            "hid_bull": hid_bull,
            "hid_bear": hid_bear,
            "sb": compute_causal_block_signals(bars_4h),
            "d_align": align_daily_to_4h(bars_4h, d_map),
        }

    print(f"Geladene 4h+1D Krypto-Paare (2022-04-29 .. 2022-12-31, Holdout >= 2023 GESPERRT): {len(data)}")
    report: Dict[str, Any] = {"symbols": len(data), "variants": {}}
    for v in ["B0", "P1", "P2"]:
        res = simulate_pullback(data, v, cost_rt_frac=0.002)
        report["variants"][v] = res
        print(f"{v}: {res}")

    out_p = BT_CACHE_DIR.parent / "audit_cache" / "pullback_reentry_val_report.json"
    out_p.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Gespeichert: {out_p}")


if __name__ == "__main__":
    main()
