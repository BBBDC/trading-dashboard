#!/usr/bin/env python3
"""
backtest_audit/run_opus_batch3.py
===================================
Kausaler Backtest-Runner fuer Batch 3 (STRAT_21 .. STRAT_38) inkl.
IS+Val-Gate, Forensik und One-Shot-Holdout-Audit fuer alle Gate-Passer.
"""

from __future__ import annotations

import json
import math
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest_audit.degencoder_ablation import AUDIT_CACHE_DIR, apply_bh_fdr
from backtest_audit.indicators import atr_wilder, rsi_wilder, sma
from backtest_audit.run_opus_batch2 import TS_2022_01, compute_adx_di
from backtest_audit.run_opus_holdout_and_iteration import TS_2023_01, TS_NOW, outlier_forensics
from backtest_audit.run_opus_strategy_lab import (
    CRYPTO_5,
    TS_2008_03,
    TS_2018_01,
    TS_2021_END,
    TS_2022_END,
    compute_metrics,
    load_etf_bars,
)
from data_lake.timeframe_aggregator import load_parquet_bars
from degencoder_engine import calculate_ema as ema

ETF_EQ_6 = ["SPY", "QQQ", "DIA", "EWG", "EWJ", "EWU"]


def compute_supertrend_full(h: List[float], l: List[float], c: List[float], period: int = 10, mult: float = 3.0) -> Tuple[List[int], List[Optional[float]], List[Optional[float]]]:
    n = len(c)
    atr10 = atr_wilder(h, l, c, period)
    trend = [1] * n
    st_line: List[Optional[float]] = [None] * n
    final_up: List[Optional[float]] = [None] * n
    final_dn: List[Optional[float]] = [None] * n

    for t in range(period, n):
        a = atr10[t]
        if a is None:
            continue
        hl2 = 0.5 * (h[t] + l[t])
        bu = hl2 - mult * a
        bd = hl2 + mult * a
        if final_up[t - 1] is None:
            final_up[t] = bu
            final_dn[t] = bd
            trend[t] = 1
            st_line[t] = bu
            continue
        final_up[t] = max(bu, final_up[t - 1]) if c[t - 1] > final_up[t - 1] else bu
        final_dn[t] = min(bd, final_dn[t - 1]) if c[t - 1] < final_dn[t - 1] else bd
        if c[t] > final_dn[t - 1]:
            trend[t] = 1
        elif c[t] < final_up[t - 1]:
            trend[t] = -1
        else:
            trend[t] = trend[t - 1]
        st_line[t] = final_up[t] if trend[t] == 1 else final_dn[t]
    return trend, st_line, atr10


def compute_vortex(h: List[float], l: List[float], c: List[float], period: int = 14) -> Tuple[List[Optional[float]], List[Optional[float]]]:
    n = len(c)
    vip: List[Optional[float]] = [None] * n
    vim: List[Optional[float]] = [None] * n
    tr = [0.0] * n
    vmp = [0.0] * n
    vmm = [0.0] * n
    for t in range(1, n):
        tr[t] = max(h[t] - l[t], abs(h[t] - c[t - 1]), abs(l[t] - c[t - 1]))
        vmp[t] = abs(h[t] - l[t - 1])
        vmm[t] = abs(l[t] - h[t - 1])
    for t in range(period, n):
        str_v = sum(tr[t - period + 1 : t + 1])
        if str_v > 0:
            vip[t] = sum(vmp[t - period + 1 : t + 1]) / str_v
            vim[t] = sum(vmm[t - period + 1 : t + 1]) / str_v
    return vip, vim


def compute_aroon(h: List[float], l: List[float], period: int = 25) -> Tuple[List[Optional[float]], List[Optional[float]]]:
    n = len(h)
    a_up: List[Optional[float]] = [None] * n
    a_dn: List[Optional[float]] = [None] * n
    for t in range(period, n):
        wh = h[t - period : t + 1]
        wl = l[t - period : t + 1]
        hi_idx = max(range(len(wh)), key=lambda i: wh[i])
        lo_idx = min(range(len(wl)), key=lambda i: wl[i])
        a_up[t] = 100.0 * hi_idx / period
        a_dn[t] = 100.0 * lo_idx / period
    return a_up, a_dn


def compute_kama(c: List[float], er_p: int = 10, fast: int = 2, slow: int = 30) -> Tuple[List[Optional[float]], List[Optional[float]]]:
    n = len(c)
    kama: List[Optional[float]] = [None] * n
    er_arr: List[Optional[float]] = [None] * n
    sc_fast = 2.0 / (fast + 1.0)
    sc_slow = 2.0 / (slow + 1.0)
    for t in range(er_p, n):
        chg = abs(c[t] - c[t - er_p])
        vol = sum(abs(c[k] - c[k - 1]) for k in range(t - er_p + 1, t + 1))
        er = (chg / vol) if vol > 0 else 0.0
        er_arr[t] = er
        sc = (er * (sc_fast - sc_slow) + sc_slow) ** 2
        if kama[t - 1] is None:
            kama[t] = c[t]
        else:
            kama[t] = kama[t - 1] + sc * (c[t] - kama[t - 1])
    return kama, er_arr


def compute_psar(h: List[float], l: List[float], step: float = 0.02, max_af: float = 0.2) -> List[float]:
    n = len(h)
    psar = [l[0]] * n
    if n < 2:
        return psar
    bull = True
    af = step
    ep = h[0]
    sar = l[0]
    for t in range(1, n):
        prev_sar = sar
        if bull:
            sar = prev_sar + af * (ep - prev_sar)
            if t >= 2:
                sar = min(sar, l[t - 1], l[t - 2])
            else:
                sar = min(sar, l[t - 1])
            if l[t] < sar:
                bull = False
                sar = ep
                ep = l[t]
                af = step
            else:
                if h[t] > ep:
                    ep = h[t]
                    af = min(af + step, max_af)
        else:
            sar = prev_sar + af * (ep - prev_sar)
            if t >= 2:
                sar = max(sar, h[t - 1], h[t - 2])
            else:
                sar = max(sar, h[t - 1])
            if h[t] > sar:
                bull = True
                sar = ep
                ep = h[t]
                af = step
            else:
                if l[t] < ep:
                    ep = l[t]
                    af = min(af + step, max_af)
        psar[t] = sar
    return psar


def compute_mfi(h: List[float], l: List[float], c: List[float], v: List[float], period: int = 14) -> List[Optional[float]]:
    n = len(c)
    mfi: List[Optional[float]] = [None] * n
    tp = [(h[i] + l[i] + c[i]) / 3.0 for i in range(n)]
    pos_mf = [0.0] * n
    neg_mf = [0.0] * n
    for i in range(1, n):
        rmf = tp[i] * v[i]
        if tp[i] > tp[i - 1]:
            pos_mf[i] = rmf
        elif tp[i] < tp[i - 1]:
            neg_mf[i] = rmf
    for i in range(period, n):
        ps = sum(pos_mf[i - period + 1 : i + 1])
        ns = sum(neg_mf[i - period + 1 : i + 1])
        if ns <= 1e-12:
            mfi[i] = 100.0 if ps > 0 else 50.0
        else:
            mr = ps / ns
            mfi[i] = 100.0 - (100.0 / (1.0 + mr))
    return mfi


def simulate_batch3_strategy(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    strat_id: str,
    direction: str,
    start_ts: int,
    end_ts: int,
    cost_rt: float,
    cost_mult: float = 1.0,
    btc_bars: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], List[float]]:
    eff_cost = cost_rt * cost_mult
    trades: List[Dict[str, Any]] = []
    sl_pcts: List[float] = []
    is_long = (direction == "LONG")

    # BTC Regime-Map (ts -> bull/bear) falls benoetigt fuer STRAT_33/34
    btc_regime: Dict[int, int] = {}
    if btc_bars and strat_id in ("STRAT_33", "STRAT_34"):
        bc = [float(b["c"]) for b in btc_bars]
        bsma = sma(bc, 200)
        for i, b in enumerate(btc_bars):
            if bsma[i] is not None:
                btc_regime[int(b["t"])] = 1 if bc[i] > bsma[i] else -1

    max_hold_map = {
        "STRAT_21": 60, "STRAT_22": 72, "STRAT_23": 45, "STRAT_24": 45,
        "STRAT_25": 12, "STRAT_26": 9, "STRAT_27": 60, "STRAT_28": 60,
        "STRAT_29": 60, "STRAT_30": 72, "STRAT_31": 60, "STRAT_32": 60,
        "STRAT_33": 75, "STRAT_34": 48, "STRAT_35": 30, "STRAT_36": 45,
        "STRAT_37": 7, "STRAT_38": 120,
    }
    max_hold = max_hold_map[strat_id]

    for sym, bars in bars_by_sym.items():
        n = len(bars)
        if n < 250:
            continue
        o = [float(b["o"]) for b in bars]
        h = [float(b["h"]) for b in bars]
        l = [float(b["l"]) for b in bars]
        c = [float(b["c"]) for b in bars]
        v = [float(b.get("v", 0.0)) for b in bars]
        ts = [int(b["t"]) for b in bars]

        atr14 = atr_wilder(h, l, c, 14)
        atr20 = atr_wilder(h, l, c, 20) if strat_id == "STRAT_38" else None
        sma5 = sma(c, 5) if strat_id in ("STRAT_25", "STRAT_37") else None
        sma20 = sma(c, 20) if strat_id == "STRAT_26" else None
        sma50 = sma(c, 50) if strat_id in ("STRAT_36", "STRAT_38") else None
        sma100 = sma(c, 100) if strat_id in ("STRAT_23", "STRAT_29") else None
        sma200 = sma(c, 200)
        ema20 = ema(c, 20) if strat_id in ("STRAT_23", "STRAT_35") else None
        ema50 = ema(c, 50) if strat_id in ("STRAT_22", "STRAT_25", "STRAT_32", "STRAT_35") else None
        rsi2 = rsi_wilder(c, 2) if strat_id in ("STRAT_25", "STRAT_37") else None

        st_trend = st_line = None
        if strat_id in ("STRAT_21", "STRAT_34"):
            st_trend, st_line, _ = compute_supertrend_full(h, l, c, 10, 3.0)

        adx14 = dip14 = dim14 = None
        if strat_id in ("STRAT_21", "STRAT_31", "STRAT_34"):
            adx14, dip14, dim14 = compute_adx_di(h, l, c, 14)

        cmf20: List[Optional[float]] = [None] * n
        if strat_id == "STRAT_22":
            mfv = [((((c[i] - l[i]) - (h[i] - c[i])) / (h[i] - l[i])) if (h[i] - l[i]) > 0 else 0.0) * v[i] for i in range(n)]
            for i in range(19, n):
                sv = sum(v[i - 19 : i + 1])
                cmf20[i] = (sum(mfv[i - 19 : i + 1]) / sv) if sv > 0 else 0.0

        obv = [0.0] * n
        sma_obv: List[Optional[float]] = [None] * n
        if strat_id == "STRAT_23":
            for i in range(1, n):
                obv[i] = obv[i - 1] + v[i] * (1.0 if c[i] > c[i - 1] else (-1.0 if c[i] < c[i - 1] else 0.0))
            sma_obv = sma(obv, 20)

        bb_up: List[Optional[float]] = [None] * n
        if strat_id == "STRAT_26":
            for i in range(19, n):
                m = sma20[i]
                if m is not None:
                    sd = math.sqrt(sum((x - m) ** 2 for x in c[i - 19 : i + 1]) / 20.0)
                    bb_up[i] = m + 2.0 * sd

        tenkan = kijun = senkou_a = senkou_b = None
        if strat_id == "STRAT_27":
            tenkan = [None] * n
            kijun = [None] * n
            senkou_a = [None] * n
            senkou_b = [None] * n
            for i in range(52, n):
                tenkan[i] = 0.5 * (max(h[i - 8 : i + 1]) + min(l[i - 8 : i + 1]))
                kijun[i] = 0.5 * (max(h[i - 25 : i + 1]) + min(l[i - 25 : i + 1]))
                # Kumo bei Bar i kommt aus i-26
                if i >= 78 and tenkan[i - 26] is not None and kijun[i - 26] is not None:
                    senkou_a[i] = 0.5 * (tenkan[i - 26] + kijun[i - 26])
                    senkou_b[i] = 0.5 * (max(h[i - 26 - 51 : i - 26 + 1]) + min(l[i - 26 - 51 : i - 26 + 1]))

        vip = vim = None
        if strat_id == "STRAT_28":
            vip, vim = compute_vortex(h, l, c, 14)

        a_up = a_dn = None
        if strat_id in ("STRAT_29", "STRAT_36"):
            a_up, a_dn = compute_aroon(h, l, 25)

        kama = er_arr = None
        if strat_id == "STRAT_30":
            kama, er_arr = compute_kama(c, 10, 2, 30)

        psar = compute_psar(h, l, 0.02, 0.2) if strat_id == "STRAT_31" else None
        mfi14 = compute_mfi(h, l, c, v, 14) if strat_id == "STRAT_32" else None

        macd_line = macd_hist = None
        if strat_id == "STRAT_33":
            e12 = ema(c, 12)
            e26 = ema(c, 26)
            macd_raw = [(e12[i] - e26[i]) if (e12[i] is not None and e26[i] is not None) else 0.0 for i in range(n)]
            sig9 = ema(macd_raw, 9)
            macd_line = macd_raw
            macd_hist = [(macd_raw[i] - sig9[i]) if sig9[i] is not None else 0.0 for i in range(n)]

        pos = False
        entry_p = sl = init_risk = 0.0
        entry_day = 0
        bars_held = 0
        pending_exit = False
        tp1_done = False

        for t in range(210, n):
            bt = ts[t]
            if bt < start_ts or bt > end_ts:
                if pos and bt > end_ts:
                    gross_r = ((o[t] - entry_p) if is_long else (entry_p - o[t])) / init_risk
                    cost_r = (entry_p * eff_cost) / init_risk
                    yr = datetime.fromtimestamp(entry_day * 86400, tz=timezone.utc).year
                    trades.append({"sym": sym, "day": entry_day, "year": yr, "r": gross_r - cost_r})
                    pos = False
                continue

            o_p, h_p, l_p, c_p = o[t], h[t], l[t], c[t]
            a14_t = atr14[t]

            if pos:
                bars_held += 1
                if pending_exit:
                    raw_r = ((o_p - entry_p) if is_long else (entry_p - o_p)) / init_risk
                    gross_r = (0.5 * 2.0 + 0.5 * raw_r) if tp1_done else raw_r
                    cost_r = (entry_p * eff_cost) / init_risk
                    yr = datetime.fromtimestamp(entry_day * 86400, tz=timezone.utc).year
                    trades.append({"sym": sym, "day": entry_day, "year": yr, "r": gross_r - cost_r})
                    pos = False
                    pending_exit = False
                    continue

                # Intrabar SL
                if is_long and l_p <= sl:
                    fill = min(o_p, sl)
                    raw_r = (fill - entry_p) / init_risk
                    gross_r = (0.5 * 2.0 + 0.5 * raw_r) if tp1_done else raw_r
                    cost_r = (entry_p * eff_cost) / init_risk
                    yr = datetime.fromtimestamp(entry_day * 86400, tz=timezone.utc).year
                    trades.append({"sym": sym, "day": entry_day, "year": yr, "r": gross_r - cost_r})
                    pos = False
                    continue
                if (not is_long) and h_p >= sl:
                    fill = max(o_p, sl)
                    raw_r = (entry_p - fill) / init_risk
                    gross_r = (0.5 * 2.0 + 0.5 * raw_r) if tp1_done else raw_r
                    cost_r = (entry_p * eff_cost) / init_risk
                    yr = datetime.fromtimestamp(entry_day * 86400, tz=timezone.utc).year
                    trades.append({"sym": sym, "day": entry_day, "year": yr, "r": gross_r - cost_r})
                    pos = False
                    continue

                # TP1 fuer STRAT_35 (+2R 50% Teilverkauf)
                if strat_id == "STRAT_35" and not tp1_done and h_p >= entry_p + 2.0 * init_risk:
                    tp1_done = True

                # Closed-bar Trailing SL Update (nie gesenkt bei Long / nie gehoben bei Short)
                if strat_id == "STRAT_21" and st_line[t] is not None:
                    sl = max(sl, st_line[t])
                elif strat_id in ("STRAT_22", "STRAT_28", "STRAT_32", "STRAT_33") and a14_t is not None:
                    sl = max(sl, max(h[t - 21 : t + 1]) - 3.0 * a14_t)
                elif strat_id == "STRAT_23" and a14_t is not None:
                    sl = max(sl, max(h[t - 14 : t + 1]) - 3.0 * a14_t)
                elif strat_id == "STRAT_24" and a14_t is not None:
                    sl = min(sl, min(l[t - 9 : t + 1]) + 3.0 * a14_t)
                elif strat_id == "STRAT_27" and kijun[t] is not None:
                    sl = max(sl, kijun[t])
                elif strat_id == "STRAT_29" and a14_t is not None:
                    sl = max(sl, max(h[t - 19 : t + 1]) - 3.0 * a14_t)
                elif strat_id == "STRAT_30" and kama[t] is not None and a14_t is not None:
                    sl = max(sl, kama[t] - a14_t)
                elif strat_id == "STRAT_31" and psar[t] < c_p:
                    sl = max(sl, psar[t])
                elif strat_id == "STRAT_34" and st_line[t] is not None:
                    sl = min(sl, st_line[t])
                elif strat_id == "STRAT_35" and tp1_done and ema20[t] is not None and a14_t is not None:
                    sl = max(sl, ema20[t] - 0.5 * a14_t)
                elif strat_id == "STRAT_36" and a14_t is not None:
                    sl = min(sl, min(l[t - 19 : t + 1]) + 3.0 * a14_t)
                elif strat_id == "STRAT_38" and atr20[t] is not None:
                    sl = max(sl, max(h[t - 21 : t + 1]) - 3.5 * atr20[t])

                # Close-basierte Signal-Exits -> Open(t+1)
                if bars_held >= max_hold:
                    pending_exit = True
                elif strat_id == "STRAT_21" and st_line[t] is not None and c_p < st_line[t]:
                    pending_exit = True
                elif strat_id == "STRAT_22" and ((cmf20[t] is not None and cmf20[t] < -0.05) or (ema50[t] is not None and c_p < ema50[t])):
                    pending_exit = True
                elif strat_id == "STRAT_23" and sma_obv[t] is not None and ema20[t] is not None and obv[t] < sma_obv[t] and c_p < ema20[t]:
                    pending_exit = True
                elif strat_id == "STRAT_24" and c_p > max(h[t - 10 : t]):
                    pending_exit = True
                elif strat_id == "STRAT_25" and ((sma5[t] is not None and c_p < sma5[t]) or (rsi2[t] is not None and rsi2[t] < 30.0)):
                    pending_exit = True
                elif strat_id == "STRAT_26" and sma20[t] is not None and c_p <= sma20[t]:
                    pending_exit = True
                elif strat_id == "STRAT_27" and kijun[t] is not None and c_p < kijun[t]:
                    pending_exit = True
                elif strat_id == "STRAT_28" and vip[t] is not None and vim[t] is not None and vip[t - 1] is not None and vim[t - 1] is not None and vim[t] > vip[t] and vim[t - 1] > vip[t - 1]:
                    pending_exit = True
                elif strat_id == "STRAT_29" and a_up[t] is not None and a_dn[t] is not None and a_dn[t] > a_up[t]:
                    pending_exit = True
                elif strat_id == "STRAT_30" and kama[t] is not None and kama[t - 1] is not None and c_p < kama[t] and kama[t] < kama[t - 1]:
                    pending_exit = True
                elif strat_id == "STRAT_31" and c_p < psar[t]:
                    pending_exit = True
                elif strat_id == "STRAT_32" and mfi14[t] is not None and mfi14[t] < 40.0:
                    pending_exit = True
                elif strat_id == "STRAT_33" and macd_line[t] < 0:
                    pending_exit = True
                elif strat_id == "STRAT_34" and st_line[t] is not None and c_p > st_line[t]:
                    pending_exit = True
                elif strat_id == "STRAT_36" and a_up[t] is not None and a_dn[t] is not None and a_up[t] > a_dn[t]:
                    pending_exit = True
                elif strat_id == "STRAT_37" and sma5[t] is not None and c_p > sma5[t]:
                    pending_exit = True
                elif strat_id == "STRAT_38" and c_p < min(l[t - 20 : t]):
                    pending_exit = True
                continue

            # Signal auf Bar s = t - 1 -> Entry zu Open(t)
            s = t - 1
            if ts[s] < start_ts or o_p <= 0:
                continue
            a14 = atr14[s]
            if a14 is None or a14 <= 0:
                continue

            sig = False
            sl_cand = 0.0

            if strat_id == "STRAT_21":
                if st_line[s] is not None and st_line[s - 1] is not None and adx14[s] is not None and adx14[s - 3] is not None and sma200[s] is not None:
                    if c[s] > st_line[s] and c[s - 1] <= st_line[s - 1] and adx14[s] > 20.0 and adx14[s] > adx14[s - 3] and c[s] > sma200[s]:
                        sig = True
                        sl_cand = o_p - min(2.5 * a14, 0.10 * o_p)
            elif strat_id == "STRAT_22":
                if cmf20[s] is not None and cmf20[s - 1] is not None and ema50[s] is not None and ema50[s - 5] is not None:
                    if cmf20[s] > 0.10 and cmf20[s - 1] <= 0.10 and c[s] > ema50[s] and ema50[s] > ema50[s - 5]:
                        sig = True
                        sl_cand = o_p - 2.5 * a14
            elif strat_id == "STRAT_23":
                if sma100[s] is not None:
                    if obv[s] > max(obv[s - 30 : s]) and c[s] > max(h[s - 20 : s]) * 0.98 and c[s] > sma100[s]:
                        sig = True
                        sl_cand = o_p - min(2.5 * a14, 0.10 * o_p)
            elif strat_id == "STRAT_24":
                if sma200[s] is not None and sma200[s - 10] is not None:
                    if c[s] < min(l[s - 20 : s]) and c[s] < sma200[s] and sma200[s] < sma200[s - 10]:
                        sig = True
                        sl_cand = o_p + min(2.5 * a14, 0.10 * o_p)
            elif strat_id == "STRAT_25":
                if sma200[s] is not None and sma200[s - 20] is not None and rsi2[s] is not None and ema50[s] is not None:
                    if c[s] < sma200[s] and sma200[s] < sma200[s - 20] and rsi2[s] > 90.0 and c[s] < ema50[s]:
                        sig = True
                        sl_cand = o_p + min(2.0 * a14, 0.08 * o_p)
            elif strat_id == "STRAT_26":
                if sma200[s] is not None and bb_up[s] is not None:
                    if c[s] < sma200[s] and h[s] >= bb_up[s] and c[s] < bb_up[s] and c[s] < o[s]:
                        sig = True
                        sl_cand = min(max(h[s], o_p + 1.5 * a14), o_p * 1.08)
            elif strat_id == "STRAT_27":
                if senkou_a[s] is not None and senkou_b[s] is not None and senkou_a[s - 1] is not None and senkou_b[s - 1] is not None:
                    k_top = max(senkou_a[s], senkou_b[s])
                    k_top_p = max(senkou_a[s - 1], senkou_b[s - 1])
                    if c[s] > k_top and c[s - 1] <= k_top_p and tenkan[s] > kijun[s] and c[s] > c[s - 26]:
                        cand = min(kijun[s], o_p - 2.5 * a14)
                        sl_cand = max(cand, o_p * 0.90)
                        if sl_cand < o_p:
                            sig = True
            elif strat_id == "STRAT_28":
                if vip[s] is not None and vim[s] is not None and vip[s - 1] is not None and vim[s - 1] is not None and sma200[s] is not None:
                    if vip[s] > vim[s] and vip[s - 1] <= vim[s - 1] and (vip[s] - vim[s]) > 0.05 and c[s] > sma200[s]:
                        sig = True
                        sl_cand = o_p - 2.5 * a14
            elif strat_id == "STRAT_29":
                if a_up[s] is not None and a_dn[s] is not None and a_up[s - 1] is not None and sma100[s] is not None:
                    if a_up[s] >= 90.0 and a_dn[s] <= 30.0 and a_up[s - 1] < 90.0 and c[s] > sma100[s]:
                        sig = True
                        sl_cand = o_p - min(2.5 * a14, 0.10 * o_p)
            elif strat_id == "STRAT_30":
                if kama[s] is not None and kama[s - 3] is not None and kama[s - 1] is not None and er_arr[s] is not None and sma200[s] is not None:
                    if kama[s] > kama[s - 3] and c[s] > kama[s] and c[s - 1] <= kama[s - 1] and er_arr[s] > 0.30 and c[s] > sma200[s]:
                        sig = True
                        sl_cand = o_p - 2.0 * a14
            elif strat_id == "STRAT_31":
                if adx14[s] is not None and sma200[s] is not None:
                    if psar[s] < l[s] and psar[s - 1] > h[s - 1] and adx14[s] > 22.0 and dip14[s] > dim14[s] and c[s] > sma200[s]:
                        sl_cand = max(max(psar[s], o_p - 3.0 * a14), o_p * 0.90)
                        if sl_cand < o_p:
                            sig = True
            elif strat_id == "STRAT_32":
                if mfi14[s] is not None and mfi14[s - 1] is not None and ema50[s] is not None and sma200[s] is not None:
                    if mfi14[s] > 60.0 and mfi14[s - 1] <= 60.0 and mfi14[s] < 85.0 and c[s] > ema50[s] and ema50[s] > sma200[s]:
                        sig = True
                        sl_cand = o_p - 2.5 * a14
            elif strat_id == "STRAT_33":
                if sma200[s] is not None and btc_regime.get(ts[s], 0) == 1:
                    if macd_line[s] > 0 and macd_line[s - 1] <= 0 and macd_hist[s] > 0 and c[s] > sma200[s]:
                        sig = True
                        sl_cand = o_p - min(2.5 * a14, 0.10 * o_p)
            elif strat_id == "STRAT_34":
                if st_line[s] is not None and st_line[s - 1] is not None and adx14[s] is not None and sma200[s] is not None and btc_regime.get(ts[s], 0) == -1:
                    if c[s] < st_line[s] and c[s - 1] >= st_line[s - 1] and adx14[s] > 20.0 and c[s] < sma200[s]:
                        sig = True
                        sl_cand = o_p + min(2.5 * a14, 0.10 * o_p)
            elif strat_id == "STRAT_35":
                if ema50[s] is not None and sma200[s] is not None:
                    inside_prev = (h[s - 1] < h[s - 2]) and (l[s - 1] > l[s - 2])
                    if inside_prev and c[s] > h[s - 2] and c[s] > ema50[s] and ema50[s] > sma200[s]:
                        cand = min(l[s - 1], o_p - 1.5 * a14)
                        sl_cand = max(cand, o_p * 0.94)
                        if sl_cand < o_p:
                            sig = True
            elif strat_id == "STRAT_36":
                if a_up[s] is not None and a_dn[s] is not None and a_dn[s - 1] is not None and sma200[s] is not None and sma50[s] is not None:
                    if a_dn[s] >= 90.0 and a_up[s] <= 30.0 and a_dn[s - 1] < 90.0 and c[s] < sma200[s] and sma50[s] < sma200[s]:
                        sig = True
                        sl_cand = o_p + min(2.5 * a14, 0.10 * o_p)
            elif strat_id == "STRAT_37":
                if sma200[s] is not None and rsi2[s] is not None and sma5[s] is not None:
                    if c[s] > sma200[s] and rsi2[s] < 10.0 and c[s] < sma5[s]:
                        sig = True
                        sl_cand = o_p - 3.0 * a14
            elif strat_id == "STRAT_38":
                if sma200[s] is not None and sma50[s] is not None and atr20[s] is not None:
                    if c[s] > max(h[s - 50 : s]) and c[s] > sma200[s] and sma50[s] > sma200[s]:
                        sig = True
                        sl_cand = o_p - 3.0 * atr20[s]

            if sig:
                risk = (o_p - sl_cand) if is_long else (sl_cand - o_p)
                if risk <= 0 or (risk / o_p) < 0.002:
                    continue
                pos = True
                entry_p = o_p
                sl = sl_cand
                init_risk = risk
                entry_day = bt // 86400
                bars_held = 0
                pending_exit = False
                tp1_done = False
                sl_pcts.append(risk / o_p)

    return trades, sl_pcts


def main() -> None:
    print("Lade Universen fuer Batch 3 (CRYPTO_4h, CRYPTO_8h, ETF_EQ_1d)...")
    crypto_4h = {s: load_parquet_bars(s, "4h") for s in CRYPTO_5}
    crypto_8h = {s: load_parquet_bars(s, "8h") for s in CRYPTO_5}
    etf_eq = load_etf_bars(ETF_EQ_6)

    u_map = {
        "CRYPTO_4h": (crypto_4h, TS_2018_01, TS_2022_END, TS_2023_01, TS_NOW, 0.0020, crypto_4h["BTCUSDT"]),
        "CRYPTO_8h": (crypto_8h, TS_2018_01, TS_2022_END, TS_2023_01, TS_NOW, 0.0020, crypto_8h["BTCUSDT"]),
        "ETF_EQ_1d": (etf_eq, TS_2008_03, TS_2021_END, TS_2022_01, TS_NOW, 0.0010, None),
    }

    batch = json.loads((AUDIT_CACHE_DIR / "opus_batch3_prescreen.json").read_text(encoding="utf-8"))
    candidates = batch["candidates"]

    rows: List[Dict[str, Any]] = []
    for c in candidates:
        sid = c["id"]
        uname = c["universe"]
        direction = c["direction"]
        bars_map, is_s, is_e, ho_s, ho_e, cost_rt, btc_b = u_map[uname]

        det1, sl_pcts = simulate_batch3_strategy(bars_map, sid, direction, is_s, is_e, cost_rt, 1.0, btc_b)
        det2, _ = simulate_batch3_strategy(bars_map, sid, direction, is_s, is_e, cost_rt, 2.0, btc_b)

        m = compute_metrics([(t["day"], t["r"]) for t in det1], [(t["day"], t["r"]) for t in det2])
        med_sl = statistics.median(sl_pcts) * 100.0 if sl_pcts else 0.0

        rows.append({
            "id": sid,
            "name": c["name"],
            "family": c["family"],
            "universe": uname,
            "direction": direction,
            "median_sl_pct": round(med_sl, 2),
            "cost_fragile": bool(sl_pcts and (med_sl / 100.0) < 10.0 * cost_rt),
            **m,
            "is_forensics": outlier_forensics(det1) if det1 else None,
            "gate_pass": False,
            "holdout": None,
        })

    apply_bh_fdr(rows)

    print("\n=== BATCH 3: IS+Val ERGEBNISSE (18 Strategien) ===")
    for r in rows:
        r["gate_pass"] = bool(
            (not r["cost_fragile"])
            and r["trades"] >= 100
            and r["pf"] >= 1.25
            and r["exp_r"] >= 0.12
            and r["exp_r_2x_cost"] > 0.0
            and r["t_clustered"] >= 2.5
            and r["q_fdr"] < 0.05
        )
        print(
            f"  {r['id']} | {r['universe']:9s} {r['direction']:5s} | tr={r['trades']:4d} WR={r['wr']:4.1f}% "
            f"PF={r['pf']:5.3f} E[R]={r['exp_r']:+6.3f} (2x={r['exp_r_2x_cost']:+6.3f}) "
            f"t_cl={r['t_clustered']:+5.2f} q={r['q_fdr']:.4f} SL={r['median_sl_pct']:.2f}% | GATE={r['gate_pass']}"
        )

    print("\n=== BATCH 3: ONE-SHOT HOLDOUT AUDIT ===")
    for r in rows:
        if not r["gate_pass"]:
            continue
        bars_map, _, _, ho_s, ho_e, cost_rt, btc_b = u_map[r["universe"]]
        h1, _ = simulate_batch3_strategy(bars_map, r["id"], r["direction"], ho_s, ho_e, cost_rt, 1.0, btc_b)
        h2, _ = simulate_batch3_strategy(bars_map, r["id"], r["direction"], ho_s, ho_e, cost_rt, 2.0, btc_b)
        hm = compute_metrics([(t["day"], t["r"]) for t in h1], [(t["day"], t["r"]) for t in h2])
        hfor = outlier_forensics(h1) if h1 else {}
        ho_pass = bool(
            hm["trades"] >= 40
            and hm["pf"] > 1.25
            and hm["exp_r_2x_cost"] > 0.0
            and hm["t_clustered"] >= 1.8
        )
        r["holdout"] = {**hm, "forensics": hfor, "holdout_pass": ho_pass}
        print(
            f"  {r['id']} | {r['universe']:9s} {r['direction']:5s} | tr={hm['trades']:3d} WR={hm['wr']:4.1f}% "
            f"PF={hm['pf']:5.3f} E[R]={hm['exp_r']:+6.3f} (2x={hm['exp_r_2x_cost']:+6.3f}) "
            f"t_cl={hm['t_clustered']:+5.2f} MaxAsset={hfor.get('best_asset')}({hfor.get('best_asset_share_pct')}%) "
            f"| HOLDOUT_PASS={ho_pass}"
        )

    out_p = AUDIT_CACHE_DIR / "opus_batch3_results.json"
    out_p.write_text(json.dumps({"generated_at": datetime.now(timezone.utc).isoformat(), "results": rows}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nGespeichert: {out_p}")


if __name__ == "__main__":
    main()
