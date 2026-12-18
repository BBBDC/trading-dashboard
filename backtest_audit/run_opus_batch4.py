#!/usr/bin/env python3
"""
backtest_audit/run_opus_batch4.py
===================================
Kausaler Backtest-Runner fuer Batch 4 (STRAT_39 .. STRAT_58) ueber
CRYPTO_1h, CRYPTO_4h und CRYPTO_8h inkl. IS+Val-Gate, Forensik und
One-Shot-Holdout-Audit fuer alle Gate-Passer.
"""

from __future__ import annotations

import bisect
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
from backtest_audit.run_opus_batch2 import compute_adx_di
from backtest_audit.run_opus_batch3 import compute_supertrend_full
from backtest_audit.run_opus_holdout_and_iteration import TS_2023_01, TS_NOW, outlier_forensics
from backtest_audit.run_opus_strategy_lab import (
    CRYPTO_5,
    TS_2018_01,
    TS_2022_END,
    compute_metrics,
)
from data_lake.timeframe_aggregator import load_parquet_bars
from degencoder_engine import calculate_ema as ema


def compute_cci(h: List[float], l: List[float], c: List[float], period: int = 20) -> List[Optional[float]]:
    n = len(c)
    cci: List[Optional[float]] = [None] * n
    tp = [(h[i] + l[i] + c[i]) / 3.0 for i in range(n)]
    for i in range(period - 1, n):
        w = tp[i - period + 1 : i + 1]
        m = sum(w) / period
        md = sum(abs(x - m) for x in w) / period
        cci[i] = ((tp[i] - m) / (0.015 * md)) if md > 1e-12 else 0.0
    return cci


def compute_tsi(c: List[float], r: int = 25, s: int = 13, sig_p: int = 7) -> Tuple[List[Optional[float]], List[Optional[float]]]:
    n = len(c)
    mom = [0.0] * n
    amom = [0.0] * n
    for i in range(1, n):
        d = c[i] - c[i - 1]
        mom[i] = d
        amom[i] = abs(d)
    e1 = ema(mom, r)
    ae1 = ema(amom, r)
    e2 = ema([x if x is not None else 0.0 for x in e1], s)
    ae2 = ema([x if x is not None else 0.0 for x in ae1], s)
    tsi: List[Optional[float]] = [None] * n
    for i in range(r + s, n):
        if ae2[i] is not None and ae2[i] > 1e-12 and e2[i] is not None:
            tsi[i] = 100.0 * e2[i] / ae2[i]
    sig = ema([x if x is not None else 0.0 for x in tsi], sig_p)
    return tsi, sig


def compute_stoch_rsi(c: List[float], rsi_p: int = 14, st_p: int = 14, k_p: int = 3, d_p: int = 3) -> Tuple[List[Optional[float]], List[Optional[float]]]:
    n = len(c)
    r = rsi_wilder(c, rsi_p)
    raw_k: List[Optional[float]] = [None] * n
    for i in range(rsi_p + st_p, n):
        w = [r[j] for j in range(i - st_p + 1, i + 1) if r[j] is not None]
        if len(w) == st_p:
            lo, hi = min(w), max(w)
            raw_k[i] = (100.0 * (r[i] - lo) / (hi - lo)) if (hi - lo) > 1e-12 else 50.0
    k_arr = sma([x if x is not None else 50.0 for x in raw_k], k_p)
    d_arr = sma([x if x is not None else 50.0 for x in k_arr], d_p)
    return k_arr, d_arr


def compute_willr(h: List[float], l: List[float], c: List[float], period: int = 14) -> List[Optional[float]]:
    n = len(c)
    wr: List[Optional[float]] = [None] * n
    for i in range(period - 1, n):
        hh = max(h[i - period + 1 : i + 1])
        ll = min(l[i - period + 1 : i + 1])
        wr[i] = (-100.0 * (hh - c[i]) / (hh - ll)) if (hh - ll) > 1e-12 else -50.0
    return wr


def compute_mfi(h: List[float], l: List[float], c: List[float], v: List[float], period: int = 14) -> List[Optional[float]]:
    n = len(c)
    mfi: List[Optional[float]] = [None] * n
    tp = [(h[i] + l[i] + c[i]) / 3.0 for i in range(n)]
    pos = [0.0] * n
    neg = [0.0] * n
    for i in range(1, n):
        rmf = tp[i] * v[i]
        if tp[i] > tp[i - 1]:
            pos[i] = rmf
        elif tp[i] < tp[i - 1]:
            neg[i] = rmf
    for i in range(period, n):
        ps = sum(pos[i - period + 1 : i + 1])
        ns = sum(neg[i - period + 1 : i + 1])
        mfi[i] = (100.0 - 100.0 / (1.0 + ps / ns)) if ns > 1e-12 else (100.0 if ps > 0 else 50.0)
    return mfi


def build_4h_regime_lookup(bars_4h: List[Dict[str, Any]]) -> Tuple[List[int], List[int], List[int]]:
    """Gibt (close_ts_4h, bull_flag, bear_flag, adx_ok) fuer strikt kausalen 1h-Lookup zurueck."""
    c = [float(b["c"]) for b in bars_4h]
    h = [float(b["h"]) for b in bars_4h]
    l = [float(b["l"]) for b in bars_4h]
    e50 = ema(c, 50)
    e200 = ema(c, 200)
    adx14, _, _ = compute_adx_di(h, l, c, 14)
    close_ts: List[int] = []
    bull_adx: List[int] = []
    bear: List[int] = []
    bull: List[int] = []
    for i, b in enumerate(bars_4h):
        close_ts.append(int(b["t"]) + 14400)
        is_bull = 1 if (e50[i] is not None and e200[i] is not None and c[i] > e200[i] and e50[i] > e200[i]) else 0
        is_bear = 1 if (e50[i] is not None and e200[i] is not None and c[i] < e200[i] and e50[i] < e200[i]) else 0
        is_adx = 1 if (is_bull and adx14[i] is not None and adx14[i] > 18.0) else 0
        bull.append(is_bull)
        bear.append(is_bear)
        bull_adx.append(is_adx)
    return close_ts, bull, bear, bull_adx


def simulate_batch4_strategy(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    bars_4h_by_sym: Dict[str, List[Dict[str, Any]]],
    strat_id: str,
    direction: str,
    start_ts: int,
    end_ts: int,
    cost_rt: float,
    cost_mult: float = 1.0,
) -> Tuple[List[Dict[str, Any]], List[float]]:
    eff_cost = cost_rt * cost_mult
    trades: List[Dict[str, Any]] = []
    sl_pcts: List[float] = []
    is_long = (direction == "LONG")

    max_hold_map = {
        "STRAT_39": 60, "STRAT_40": 45, "STRAT_41": 60, "STRAT_42": 40,
        "STRAT_43": 45, "STRAT_44": 120, "STRAT_45": 240, "STRAT_46": 30,
        "STRAT_47": 30, "STRAT_48": 45, "STRAT_49": 72, "STRAT_50": 168,
        "STRAT_51": 120, "STRAT_52": 120, "STRAT_53": 96, "STRAT_54": 120,
        "STRAT_55": 60, "STRAT_56": 72, "STRAT_57": 60, "STRAT_58": 72,
    }
    max_hold = max_hold_map[strat_id]
    cooldown_map = {"STRAT_50": 6, "STRAT_51": 12, "STRAT_52": 12, "STRAT_53": 12, "STRAT_58": 12}
    cooldown_bars = cooldown_map.get(strat_id, 0)

    # BTC 4h Regime fuer STRAT_57 / STRAT_58
    btc_4h_ts: List[int] = []
    btc_4h_bear: List[int] = []
    if strat_id in ("STRAT_57", "STRAT_58") and "BTCUSDT" in bars_4h_by_sym:
        btc_4h = bars_4h_by_sym["BTCUSDT"]
        bc4 = [float(b["c"]) for b in btc_4h]
        be200_4 = ema(bc4, 200)
        btc_4h_ts = [int(b["t"]) + 14400 for b in btc_4h]
        btc_4h_bear = [1 if (be200_4[i] is not None and bc4[i] < be200_4[i]) else 0 for i in range(len(btc_4h))]

    regime_4h_cache: Dict[str, Tuple[List[int], List[int], List[int], List[int]]] = {}
    if strat_id in ("STRAT_45", "STRAT_50", "STRAT_51", "STRAT_52", "STRAT_53", "STRAT_54", "STRAT_56", "STRAT_58"):
        for s_name, b4 in bars_4h_by_sym.items():
            regime_4h_cache[s_name] = build_4h_regime_lookup(b4)

    for sym, bars in bars_by_sym.items():
        n = len(bars)
        if n < 260:
            continue
        o = [float(b["o"]) for b in bars]
        h = [float(b["h"]) for b in bars]
        l = [float(b["l"]) for b in bars]
        c = [float(b["c"]) for b in bars]
        v = [float(b.get("v", 0.0)) for b in bars]
        ts = [int(b["t"]) for b in bars]

        atr14 = atr_wilder(h, l, c, 14)
        atr10 = atr_wilder(h, l, c, 10) if strat_id in ("STRAT_43", "STRAT_55") else None
        atr20 = atr_wilder(h, l, c, 20) if strat_id == "STRAT_44" else None
        ema20 = ema(c, 20) if strat_id in ("STRAT_41", "STRAT_43", "STRAT_49", "STRAT_55", "STRAT_58") else None
        ema50 = ema(c, 50) if strat_id in ("STRAT_39", "STRAT_40", "STRAT_41", "STRAT_42", "STRAT_43", "STRAT_44", "STRAT_46", "STRAT_47", "STRAT_48", "STRAT_49", "STRAT_51", "STRAT_52", "STRAT_53", "STRAT_55", "STRAT_57", "STRAT_58") else None
        ema200 = ema(c, 200) if strat_id not in ("STRAT_45", "STRAT_52") else None
        rsi14 = rsi_wilder(c, 14) if strat_id == "STRAT_58" else None

        cci20 = compute_cci(h, l, c, 20) if strat_id == "STRAT_39" else None
        tsi25 = tsi_sig = None
        if strat_id == "STRAT_40":
            tsi25, tsi_sig = compute_tsi(c, 25, 13, 7)

        efi13 = efi_sd = None
        if strat_id == "STRAT_41":
            efi_raw = [0.0] + [(c[i] - c[i - 1]) * v[i] for i in range(1, n)]
            efi13 = ema(efi_raw, 13)
            efi_sd = [None] * n
            for i in range(115, n):
                w = [efi13[k] for k in range(i - 99, i + 1) if efi13[k] is not None]
                if len(w) >= 80:
                    m = sum(w) / len(w)
                    efi_sd[i] = math.sqrt(sum((x - m) ** 2 for x in w) / len(w))

        bb_mid = bb_up = bb_w = None
        if strat_id in ("STRAT_42", "STRAT_56"):
            bb_mid = sma(c, 20)
            bb_up = [None] * n
            bb_w = [None] * n
            for i in range(19, n):
                m = bb_mid[i]
                if m is not None and m > 0:
                    sd = math.sqrt(sum((x - m) ** 2 for x in c[i - 19 : i + 1]) / 20.0)
                    bb_up[i] = m + 2.0 * sd
                    bb_w[i] = (4.0 * sd) / m
        sma20_v = sma(v, 20) if strat_id in ("STRAT_42", "STRAT_55") else None
        sma24_v = sma(v, 24) if strat_id == "STRAT_56" else None

        sk = sd_sr = None
        if strat_id == "STRAT_46":
            sk, sd_sr = compute_stoch_rsi(c, 14, 14, 3, 3)

        wr14 = compute_willr(h, l, c, 14) if strat_id == "STRAT_47" else None
        roc20 = [((c[i] / c[i - 20]) - 1.0) if (i >= 20 and c[i - 20] > 0) else None for i in range(n)] if strat_id == "STRAT_48" else None
        adx14 = dip14 = dim14 = None
        if strat_id == "STRAT_49":
            adx14, dip14, dim14 = compute_adx_di(h, l, c, 14)

        cmf40 = None
        if strat_id == "STRAT_51":
            cmf40 = [None] * n
            mfv = [((((c[i] - l[i]) - (h[i] - c[i])) / (h[i] - l[i])) if (h[i] - l[i]) > 0 else 0.0) * v[i] for i in range(n)]
            for i in range(39, n):
                sv = sum(v[i - 39 : i + 1])
                cmf40[i] = (sum(mfv[i - 39 : i + 1]) / sv) if sv > 0 else 0.0

        obv = ema_obv50 = None
        if strat_id == "STRAT_52":
            obv = [0.0] * n
            for i in range(1, n):
                obv[i] = obv[i - 1] + v[i] * (1.0 if c[i] > c[i - 1] else (-1.0 if c[i] < c[i - 1] else 0.0))
            ema_obv50 = ema(obv, 50)

        mfi14 = compute_mfi(h, l, c, v, 14) if strat_id == "STRAT_53" else None
        st_trend = st_line = None
        if strat_id == "STRAT_54":
            st_trend, st_line, _ = compute_supertrend_full(h, l, c, 10, 3.0)

        r4_ts, r4_bull, r4_bear, r4_adx = regime_4h_cache.get(sym, ([], [], [], []))

        def _get_4h_regime(bar_ts: int, kind: str) -> bool:
            # Letzte geschlossene 4h-Bar vor/mit Abschluss dieser 1h-Bar (bar_ts + 3600)
            idx = bisect.bisect_right(r4_ts, bar_ts + 3600) - 1
            if idx < 0:
                return False
            if kind == "bull":
                return r4_bull[idx] == 1
            if kind == "bear":
                return r4_bear[idx] == 1
            return r4_adx[idx] == 1

        def _get_btc_bear(bar_ts: int, is_1h: bool) -> bool:
            t_check = (bar_ts + 3600) if is_1h else (bar_ts + 14400)
            idx = bisect.bisect_right(btc_4h_ts, t_check) - 1
            return (idx >= 0 and btc_4h_bear[idx] == 1)

        pos = False
        entry_p = sl = init_risk = 0.0
        entry_day = 0
        bars_held = 0
        pending_exit = False
        tp1_done = False
        trail_active = False
        last_exit_t = -999999
        below_ema50_cnt = 0
        below_bbmid_cnt = 0
        above_ema50_cnt = 0
        efi_neg_cnt = 0
        highest_close = 0.0

        start_idx = 505 if strat_id == "STRAT_56" else 220

        for t in range(start_idx, n):
            bt = ts[t]
            if bt < start_ts or bt > end_ts:
                if pos and bt > end_ts:
                    raw_r = ((o[t] - entry_p) if is_long else (entry_p - o[t])) / init_risk
                    gross_r = (0.5 * 2.0 + 0.5 * raw_r) if tp1_done else raw_r
                    cost_r = (entry_p * eff_cost) / init_risk
                    yr = datetime.fromtimestamp(entry_day * 86400, tz=timezone.utc).year
                    trades.append({"sym": sym, "day": entry_day, "year": yr, "r": gross_r - cost_r})
                    pos = False
                continue

            o_p, h_p, l_p, c_p = o[t], h[t], l[t], c[t]
            a14_t = atr14[t]

            if pos:
                bars_held += 1
                highest_close = max(highest_close, c_p)
                if pending_exit:
                    raw_r = ((o_p - entry_p) if is_long else (entry_p - o_p)) / init_risk
                    if strat_id == "STRAT_56" and tp1_done:
                        gross_r = 0.5 * 2.5 + 0.5 * raw_r
                    elif tp1_done:
                        gross_r = 0.5 * 2.0 + 0.5 * raw_r
                    else:
                        gross_r = raw_r
                    cost_r = (entry_p * eff_cost) / init_risk
                    yr = datetime.fromtimestamp(entry_day * 86400, tz=timezone.utc).year
                    trades.append({"sym": sym, "day": entry_day, "year": yr, "r": gross_r - cost_r})
                    pos = False
                    pending_exit = False
                    last_exit_t = t
                    continue

                if is_long and l_p <= sl:
                    fill = min(o_p, sl)
                    raw_r = (fill - entry_p) / init_risk
                    if strat_id == "STRAT_56" and tp1_done:
                        gross_r = 0.5 * 2.5 + 0.5 * raw_r
                    elif tp1_done:
                        gross_r = 0.5 * 2.0 + 0.5 * raw_r
                    else:
                        gross_r = raw_r
                    cost_r = (entry_p * eff_cost) / init_risk
                    yr = datetime.fromtimestamp(entry_day * 86400, tz=timezone.utc).year
                    trades.append({"sym": sym, "day": entry_day, "year": yr, "r": gross_r - cost_r})
                    pos = False
                    last_exit_t = t
                    continue
                if (not is_long) and h_p >= sl:
                    fill = max(o_p, sl)
                    raw_r = (entry_p - fill) / init_risk
                    gross_r = (0.5 * 2.0 + 0.5 * raw_r) if tp1_done else raw_r
                    cost_r = (entry_p * eff_cost) / init_risk
                    yr = datetime.fromtimestamp(entry_day * 86400, tz=timezone.utc).year
                    trades.append({"sym": sym, "day": entry_day, "year": yr, "r": gross_r - cost_r})
                    pos = False
                    last_exit_t = t
                    continue

                # TP1 Checks
                if strat_id == "STRAT_46" and not tp1_done and h_p >= entry_p + 2.0 * init_risk:
                    tp1_done = True
                elif strat_id == "STRAT_56" and not tp1_done and h_p >= entry_p + 2.5 * init_risk:
                    tp1_done = True
                elif strat_id == "STRAT_58" and not tp1_done and l_p <= entry_p - 2.0 * init_risk:
                    tp1_done = True

                if strat_id in ("STRAT_47", "STRAT_51", "STRAT_53") and not trail_active and h_p >= entry_p + init_risk:
                    trail_active = True

                # Trailing SL updates (closed bar)
                if a14_t is not None:
                    if strat_id in ("STRAT_39", "STRAT_41", "STRAT_49", "STRAT_55"):
                        sl = max(sl, max(h[max(0, t - bars_held + 1) : t + 1]) - 3.0 * a14_t)
                    elif strat_id == "STRAT_40":
                        sl = max(sl, highest_close - 3.0 * a14_t)
                    elif strat_id in ("STRAT_43", "STRAT_48"):
                        sl = max(sl, max(h[max(0, t - bars_held + 1) : t + 1]) - 3.5 * a14_t)
                    elif strat_id == "STRAT_46" and tp1_done:
                        sl = max(sl, max(h[max(0, t - bars_held + 1) : t + 1]) - 2.5 * a14_t)
                    elif strat_id == "STRAT_47" and trail_active:
                        sl = max(sl, max(h[max(0, t - bars_held + 1) : t + 1]) - 3.0 * a14_t)
                    elif strat_id in ("STRAT_51", "STRAT_53") and trail_active:
                        sl = max(sl, max(h[max(0, t - bars_held + 1) : t + 1]) - 4.0 * a14_t)
                    elif strat_id == "STRAT_52":
                        sl = max(sl, max(h[max(0, t - bars_held + 1) : t + 1]) - 4.0 * a14_t)
                    elif strat_id == "STRAT_56" and tp1_done:
                        sl = max(sl, max(h[max(0, t - bars_held + 1) : t + 1]) - 3.0 * a14_t)
                    elif strat_id == "STRAT_57":
                        sl = min(sl, min(l[max(0, t - bars_held + 1) : t + 1]) + 3.0 * a14_t)
                    elif strat_id == "STRAT_58" and tp1_done:
                        sl = min(sl, min(l[max(0, t - bars_held + 1) : t + 1]) + 3.0 * a14_t)

                # Signal Exits -> Open(t+1)
                if bars_held >= max_hold:
                    pending_exit = True
                elif strat_id == "STRAT_39" and ((ema50[t] is not None and c_p < ema50[t]) or (cci20[t] is not None and cci20[t] < -100.0)):
                    pending_exit = True
                elif strat_id == "STRAT_40" and ((tsi25[t] is not None and tsi_sig[t] is not None and tsi25[t - 3] is not None and tsi25[t] < tsi_sig[t] and tsi25[t] < tsi25[t - 3]) or (ema50[t] is not None and c_p < ema50[t])):
                    pending_exit = True
                elif strat_id == "STRAT_41":
                    efi_neg_cnt = (efi_neg_cnt + 1) if (efi13[t] is not None and efi13[t] < 0) else 0
                    if efi_neg_cnt >= 2 or (ema50[t] is not None and c_p < ema50[t]):
                        pending_exit = True
                elif strat_id == "STRAT_42" and bb_mid[t] is not None and c_p < bb_mid[t]:
                    pending_exit = True
                elif strat_id in ("STRAT_43", "STRAT_55") and ema20[t] is not None and c_p < ema20[t]:
                    pending_exit = True
                elif strat_id == "STRAT_44" and c_p < min(l[t - 20 : t]):
                    pending_exit = True
                elif strat_id == "STRAT_45" and (c_p < min(l[t - 20 : t]) or not _get_4h_regime(bt, "bull")):
                    pending_exit = True
                elif strat_id == "STRAT_46":
                    below_ema50_cnt = (below_ema50_cnt + 1) if (ema50[t] is not None and c_p < ema50[t]) else 0
                    if below_ema50_cnt >= 2:
                        pending_exit = True
                elif strat_id == "STRAT_47" and ((ema200[t] is not None and c_p < ema200[t]) or (trail_active and wr14[t] is not None and wr14[t] < -80.0)):
                    pending_exit = True
                elif strat_id == "STRAT_48" and ((roc20[t] is not None and roc20[t] < 0) or (ema50[t] is not None and c_p < ema50[t])):
                    pending_exit = True
                elif strat_id == "STRAT_49" and ((ema20[t] is not None and ema50[t] is not None and ema20[t] < ema50[t]) or c_p < min(l[t - 10 : t])):
                    pending_exit = True
                elif strat_id == "STRAT_50" and (c_p < min(l[t - 10 : t]) or not _get_4h_regime(bt, "bull")):
                    pending_exit = True
                elif strat_id == "STRAT_51" and ((cmf40[t] is not None and cmf40[t] < -0.05) or (ema200[t] is not None and c_p < ema200[t])):
                    pending_exit = True
                elif strat_id == "STRAT_52" and ema_obv50[t] is not None and ema50[t] is not None and obv[t] < ema_obv50[t] and c_p < ema50[t]:
                    pending_exit = True
                elif strat_id == "STRAT_53" and ((mfi14[t] is not None and mfi14[t] < 40.0) or (ema200[t] is not None and c_p < ema200[t])):
                    pending_exit = True
                elif strat_id == "STRAT_54" and st_trend[t] == -1 and (c_p < entry_p * 0.99 or c_p > entry_p + init_risk):
                    pending_exit = True
                elif strat_id == "STRAT_56":
                    below_bbmid_cnt = (below_bbmid_cnt + 1) if (bb_mid[t] is not None and c_p < bb_mid[t]) else 0
                    if below_bbmid_cnt >= 3:
                        pending_exit = True
                elif strat_id == "STRAT_57" and c_p > max(h[t - 10 : t]):
                    pending_exit = True
                elif strat_id == "STRAT_58":
                    above_ema50_cnt = (above_ema50_cnt + 1) if (ema50[t] is not None and c_p > ema50[t]) else 0
                    if above_ema50_cnt >= 2 or not _get_4h_regime(bt, "bear"):
                        pending_exit = True
                continue

            # Entry Signal auf Bar s = t - 1 -> Entry Open(t)
            s = t - 1
            if ts[s] < start_ts or o_p <= 0 or (t - last_exit_t) < cooldown_bars:
                continue
            a14 = atr14[s]
            if a14 is None or a14 <= 0:
                continue

            sig = False
            sl_cand = 0.0

            if strat_id == "STRAT_39":
                if ema200[s] is not None and ema50[s] is not None and cci20[s] is not None and cci20[s - 1] is not None:
                    if c[s] > ema200[s] and ema50[s] > ema200[s] and cci20[s] > 100.0 and cci20[s - 1] <= 100.0 and c[s] > max(h[s - 10 : s]):
                        sig = True
                        sl_cand = min(o_p - 2.0 * a14, o_p * 0.985)
            elif strat_id == "STRAT_40":
                if tsi25[s] is not None and tsi_sig[s] is not None and tsi25[s - 1] is not None and tsi_sig[s - 1] is not None and ema200[s] is not None and ema50[s] is not None and ema50[s - 6] is not None:
                    if tsi25[s] > tsi_sig[s] and tsi25[s - 1] <= tsi_sig[s - 1] and tsi25[s] > 0 and c[s] > ema200[s] and ema50[s] > ema50[s - 6]:
                        sig = True
                        sl_cand = min(o_p - 2.5 * a14, o_p * 0.98)
            elif strat_id == "STRAT_41":
                if efi13[s] is not None and efi13[s - 1] is not None and efi_sd[s] is not None and ema200[s] is not None and ema20[s] is not None and ema50[s] is not None:
                    if efi13[s] > 0 and efi13[s - 1] <= 0 and efi13[s] > 0.5 * efi_sd[s] and c[s] > ema200[s] and ema20[s] > ema50[s]:
                        sig = True
                        sl_cand = min(o_p - 2.0 * a14, o_p * 0.985)
            elif strat_id == "STRAT_42":
                if bb_up[s] is not None and bb_up[s - 1] is not None and bb_w[s - 1] is not None and ema200[s] is not None and ema50[s] is not None and sma20_v[s] is not None:
                    if c[s] > bb_up[s] and c[s - 1] <= bb_up[s - 1] and c[s] > ema200[s] and ema50[s] > ema200[s] and v[s] > sma20_v[s]:
                        bw_win = [bb_w[k] for k in range(s - 100, s) if bb_w[k] is not None]
                        if bw_win and bb_w[s - 1] < statistics.median(bw_win):
                            cand = min(bb_mid[s], o_p - 1.5 * a14)
                            sl_cand = min(cand, o_p * 0.985)
                            if sl_cand < o_p:
                                sig = True
            elif strat_id == "STRAT_43":
                if ema20[s] is not None and ema20[s - 1] is not None and atr10[s] is not None and atr10[s - 1] is not None and ema200[s] is not None and ema50[s] is not None and ema50[s - 6] is not None:
                    kcu = ema20[s] + 2.0 * atr10[s]
                    kcup = ema20[s - 1] + 2.0 * atr10[s - 1]
                    if c[s] > kcu and c[s - 1] <= kcup and c[s] > ema200[s] and ema50[s] > ema50[s - 6]:
                        sig = True
                        sl_cand = min(o_p - 2.5 * a14, o_p * 0.98)
            elif strat_id == "STRAT_44":
                if ema200[s] is not None and ema50[s] is not None and atr20[s] is not None:
                    if c[s] > max(h[s - 55 : s]) and c[s] > ema200[s] and ema50[s] > ema200[s]:
                        sig = True
                        sl_cand = min(o_p - 2.0 * atr20[s], o_p * 0.98)
            elif strat_id == "STRAT_45":
                if c[s] > max(h[s - 55 : s]) and (a14 / c[s]) >= 0.006 and _get_4h_regime(ts[s], "bull"):
                    sig = True
                    sl_cand = o_p * (1.0 - max(0.025, 2.0 * a14 / c[s]))
            elif strat_id == "STRAT_46":
                if ema200[s] is not None and ema50[s] is not None and ema50[s - 10] is not None and sk[s] is not None and sd_sr[s] is not None and sk[s - 1] is not None and sd_sr[s - 1] is not None:
                    k_win = [sk[k] for k in range(s - 3, s) if sk[k] is not None]
                    if k_win and c[s] > ema200[s] and ema50[s] > ema200[s] and ema50[s] > ema50[s - 10] and min(k_win) < 20.0 and sk[s] > sd_sr[s] and sk[s - 1] <= sd_sr[s - 1] and min(l[s - 3 : s + 1]) > ema200[s]:
                        cand = min(l[s - 5 : s + 1]) - 0.5 * a14
                        sl_cand = max(min(cand, o_p * 0.985), o_p - 3.0 * a14)
                        if sl_cand < o_p:
                            sig = True
            elif strat_id == "STRAT_47":
                if ema200[s] is not None and ema50[s] is not None and wr14[s] is not None and wr14[s - 1] is not None:
                    wr_win = [wr14[k] for k in range(s - 5, s) if wr14[k] is not None]
                    if wr_win and c[s] > ema200[s] and ema50[s] > ema200[s] and min(wr_win) < -80.0 and wr14[s] > -50.0 and wr14[s - 1] <= -50.0 and c[s] > ema50[s] * 0.97:
                        cand = min(l[s - 6 : s + 1]) - 0.5 * a14
                        sl_cand = min(cand, o_p * 0.98)
                        if sl_cand < o_p:
                            sig = True
            elif strat_id == "STRAT_48":
                if roc20[s] is not None and roc20[s - 1] is not None and ema200[s] is not None:
                    if roc20[s] > 0 and c[s] > ema200[s] and c[s] >= max(c[s - 20 : s]):
                        rw = sorted([roc20[k] for k in range(s - 180, s) if roc20[k] is not None])
                        rw_p = sorted([roc20[k] for k in range(s - 181, s - 1) if roc20[k] is not None])
                        if rw and rw_p:
                            q80 = rw[int(0.8 * (len(rw) - 1))]
                            q80p = rw_p[int(0.8 * (len(rw_p) - 1))]
                            if roc20[s] > q80 and roc20[s - 1] <= q80p:
                                sig = True
                                sl_cand = min(o_p - 2.5 * a14, o_p * 0.98)
            elif strat_id == "STRAT_49":
                if ema20[s] is not None and ema50[s] is not None and ema200[s] is not None and adx14[s] is not None and adx14[s - 3] is not None:
                    if ema20[s] > ema50[s] and c[s] > ema200[s] and adx14[s] > 20.0 and adx14[s] > adx14[s - 3] and dip14[s] > dim14[s] and c[s] > max(h[s - 20 : s]):
                        sig = True
                        sl_cand = min(o_p - 2.0 * a14, o_p * 0.985)
            elif strat_id == "STRAT_50":
                if ema200[s] is not None and c[s] > max(h[s - 20 : s]) and c[s] > ema200[s] and _get_4h_regime(ts[s], "bull"):
                    sig = True
                    sl_cand = o_p * (1.0 - max(0.025, 2.0 * a14 / c[s]))
            elif strat_id == "STRAT_51":
                if cmf40[s] is not None and cmf40[s - 1] is not None and ema50[s] is not None and ema200[s] is not None:
                    if cmf40[s] > 0.10 and cmf40[s - 1] <= 0.10 and c[s] > ema50[s] and ema50[s] > ema200[s] and _get_4h_regime(ts[s], "bull"):
                        sig = True
                        sl_cand = o_p * (1.0 - max(0.025, 2.0 * a14 / c[s]))
            elif strat_id == "STRAT_52":
                if ema_obv50[s] is not None and obv[s] > max(obv[s - 48 : s]) and c[s] > max(h[s - 24 : s]) and obv[s] > ema_obv50[s] and _get_4h_regime(ts[s], "bull"):
                    sig = True
                    sl_cand = o_p * (1.0 - max(0.025, 2.0 * a14 / c[s]))
            elif strat_id == "STRAT_53":
                if mfi14[s] is not None and mfi14[s - 1] is not None and ema50[s] is not None and ema50[s - 12] is not None:
                    if mfi14[s] > 60.0 and mfi14[s - 1] <= 60.0 and mfi14[s] < 85.0 and c[s] > ema50[s] and ema50[s] > ema50[s - 12] and _get_4h_regime(ts[s], "bull"):
                        sig = True
                        sl_cand = o_p * (1.0 - max(0.025, 2.0 * a14 / c[s]))
            elif strat_id == "STRAT_54":
                if ema200[s] is not None and st_trend[s] == 1 and st_trend[s - 1] == -1 and c[s] > ema200[s] and _get_4h_regime(ts[s], "bull_adx"):
                    dist = max(0.025, (o_p - st_line[s]) / o_p) if st_line[s] is not None else 0.025
                    sig = True
                    sl_cand = o_p * (1.0 - min(dist, 0.12))
            elif strat_id == "STRAT_55":
                if ema20[s] is not None and ema20[s - 1] is not None and atr10[s] is not None and atr10[s - 1] is not None and sma20_v[s] is not None and ema200[s] is not None and ema50[s] is not None:
                    kcu = ema20[s] + 2.0 * atr10[s]
                    kcup = ema20[s - 1] + 2.0 * atr10[s - 1]
                    if c[s] > kcu and c[s - 1] <= kcup and v[s] > 1.3 * sma20_v[s] and c[s] > ema200[s] and ema50[s] > ema200[s]:
                        sig = True
                        sl_cand = min(o_p - 2.0 * a14, o_p * 0.985)
            elif strat_id == "STRAT_56":
                if bb_up[s] is not None and bb_w[s - 1] is not None and sma24_v[s] is not None:
                    if c[s] > bb_up[s] and c[s] > max(h[s - 24 : s]) and v[s] > 1.5 * sma24_v[s] and _get_4h_regime(ts[s], "bull"):
                        bw = sorted([bb_w[k] for k in range(s - 500, s) if bb_w[k] is not None])
                        if bw and bb_w[s - 1] < bw[int(0.2 * (len(bw) - 1))]:
                            sig = True
                            sl_cand = o_p * (1.0 - max(0.025, 2.0 * a14 / c[s]))
            elif strat_id == "STRAT_57":
                if ema200[s] is not None and ema50[s] is not None and ema50[s - 10] is not None:
                    if c[s] < min(l[s - 20 : s]) and c[s] < ema200[s] and ema50[s] < ema200[s] and ema50[s] < ema50[s - 10] and _get_btc_bear(ts[s], False):
                        sig = True
                        sl_cand = max(o_p + 2.0 * a14, o_p * 1.02)
            elif strat_id == "STRAT_58":
                if ema20[s] is not None and ema50[s] is not None and rsi14[s] is not None:
                    if ema20[s] < ema50[s] and h[s] >= ema50[s] and c[s] < ema20[s] and c[s] < o[s] and rsi14[s] < 50.0 and _get_4h_regime(ts[s], "bear") and _get_btc_bear(ts[s], True):
                        cand = max(h[s - 3 : s + 1]) + 0.5 * a14
                        dist = max(0.025, (cand / o_p) - 1.0)
                        sig = True
                        sl_cand = o_p * (1.0 + min(dist, 0.10))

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
                trail_active = False
                below_ema50_cnt = below_bbmid_cnt = above_ema50_cnt = efi_neg_cnt = 0
                highest_close = c_p
                sl_pcts.append(risk / o_p)

    return trades, sl_pcts


def main() -> None:
    print("Lade Universen fuer Batch 4 (CRYPTO_1h, CRYPTO_4h, CRYPTO_8h)...")
    crypto_1h = {s: load_parquet_bars(s, "1h") for s in CRYPTO_5}
    crypto_4h = {s: load_parquet_bars(s, "4h") for s in CRYPTO_5}
    crypto_8h = {s: load_parquet_bars(s, "8h") for s in CRYPTO_5}

    u_map = {
        "CRYPTO_1h": (crypto_1h, TS_2018_01, TS_2022_END, TS_2023_01, TS_NOW, 0.0020),
        "CRYPTO_4h": (crypto_4h, TS_2018_01, TS_2022_END, TS_2023_01, TS_NOW, 0.0020),
        "CRYPTO_8h": (crypto_8h, TS_2018_01, TS_2022_END, TS_2023_01, TS_NOW, 0.0020),
    }

    batch = json.loads((AUDIT_CACHE_DIR / "opus_batch4_prescreen.json").read_text(encoding="utf-8"))
    candidates = batch["candidates"]

    rows: List[Dict[str, Any]] = []
    for c in candidates:
        sid = c["id"]
        uname = c["universe"]
        direction = c["direction"]
        bars_map, is_s, is_e, _, _, cost_rt = u_map[uname]

        det1, sl_pcts = simulate_batch4_strategy(bars_map, crypto_4h, sid, direction, is_s, is_e, cost_rt, 1.0)
        det2, _ = simulate_batch4_strategy(bars_map, crypto_4h, sid, direction, is_s, is_e, cost_rt, 2.0)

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

    print("\n=== BATCH 4: IS+Val ERGEBNISSE (20 Strategien) ===")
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

    print("\n=== BATCH 4: ONE-SHOT HOLDOUT AUDIT ===")
    for r in rows:
        if not r["gate_pass"]:
            continue
        bars_map, _, _, ho_s, ho_e, cost_rt = u_map[r["universe"]]
        h1, _ = simulate_batch4_strategy(bars_map, crypto_4h, r["id"], r["direction"], ho_s, ho_e, cost_rt, 1.0)
        h2, _ = simulate_batch4_strategy(bars_map, crypto_4h, r["id"], r["direction"], ho_s, ho_e, cost_rt, 2.0)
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

    out_p = AUDIT_CACHE_DIR / "opus_batch4_results.json"
    out_p.write_text(json.dumps({"generated_at": datetime.now(timezone.utc).isoformat(), "results": rows}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nGespeichert: {out_p}")


if __name__ == "__main__":
    main()
