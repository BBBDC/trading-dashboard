#!/usr/bin/env python3
"""
run_us_is_pivots.py
===================
Stufe-1 IS Screening der neuen US-Hypothesen gemaess US_PROTOCOL_AMENDMENT.md:
  Kurz-TF US (IS 2020-08 .. 2022-12, Stop >= 2.0%, Entry-Timing fuer Swing):
    - K1: Trend-Pullback + 1h VWAP-Reclaim Swing vs. K1_ABL_1D (blinder Open-Entry)
    - K2: News-Gap 2x2 Interaktion (High/Low RVOL x Continuation/Fade, 30m, 2x Basiskosten)
    - K3: Residual-Dispersion Aktie vs. SPY (1h, beta-gehedgt, 20 bp Kosten)
  Groß-TF US (IS 2007-03 .. 2018-12 auf rollfreien audit_cache ETFs & liquiden Large-Caps):
    - G1: Multi-Asset 12-ETF Time-Series Momentum mit Vol-Targeting (woechentlich)
    - G2: IBS / RSI(2) Mean-Reversion auf 6 Index-ETFs im Aufwaertstrend
    - G3: Woechentlicher Residual-Reversal Long-Minus-Short Spread (inkl. SPY-Vol-Regime)
"""

from __future__ import annotations

import json
import math
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backtest_audit.custom_lab.data_loader import (
    US_ALL_46,
    US_EQUITIES_39,
    US_SPLITS,
    extract_ny_session_arrays,
    load_universe,
    ts_utc,
)
from backtest_audit.custom_lab.engine import apply_bh_fdr, compute_full_metrics, simulate_symbol_signals
from backtest_audit.custom_lab.indicators import atr_wilder_np, ema_np, rolling_max_np, rolling_min_np, sma_np

BASE_DIR = Path(__file__).resolve().parent.parent.parent
AUDIT_CACHE = BASE_DIR / "knowledge_base" / "audit_cache"
BACKTEST_CACHE = BASE_DIR / "knowledge_base" / "backtest_cache"
OUT_FILE = AUDIT_CACHE / "custom_lab_us_is_pivots.json"


# ---------------------------------------------------------------------------
# Hilfsfunktionen fuer Tages-Indikatoren
# ---------------------------------------------------------------------------

def rsi_wilder_np(c: np.ndarray, period: int = 2) -> np.ndarray:
    n = len(c)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < period + 1:
        return out
    gains, losses = 0.0, 0.0
    for i in range(1, period + 1):
        d = float(c[i] - c[i - 1])
        if d > 0:
            gains += d
        else:
            losses += -d
    ag, al = gains / period, losses / period
    out[period] = 100.0 if al == 0.0 else 100.0 - 100.0 / (1.0 + ag / al)
    alpha = 1.0 / period
    for i in range(period + 1, n):
        d = float(c[i] - c[i - 1])
        g = d if d > 0 else 0.0
        l = -d if d < 0 else 0.0
        ag = (1.0 - alpha) * ag + alpha * g
        al = (1.0 - alpha) * al + alpha * l
        out[i] = 100.0 if al == 0.0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def build_ny_daily_table(bars_1h_or_30m: Dict[str, np.ndarray]) -> Tuple[np.ndarray, Dict[str, np.ndarray], Dict[int, int]]:
    """Aggregiert Intraday-NY-Bars kausal zu NY-Tagesbars."""
    day_int, mod, _ = extract_ny_session_arrays(bars_1h_or_30m["t"])
    o, h, l, c, v = bars_1h_or_30m["o"], bars_1h_or_30m["h"], bars_1h_or_30m["l"], bars_1h_or_30m["c"], bars_1h_or_30m["v"]
    days: List[int] = []
    do, dh, dl, dc, dv = [], [], [], [], []
    cur_d = -1
    for i in range(len(day_int)):
        di = int(day_int[i])
        if di != cur_d:
            cur_d = di
            days.append(di)
            do.append(float(o[i]))
            dh.append(float(h[i]))
            dl.append(float(l[i]))
            dc.append(float(c[i]))
            dv.append(float(v[i]))
        else:
            if h[i] > dh[-1]:
                dh[-1] = float(h[i])
            if l[i] < dl[-1]:
                dl[-1] = float(l[i])
            dc[-1] = float(c[i])
            dv[-1] += float(v[i])
    d_arr = {
        "o": np.array(do, dtype=np.float64),
        "h": np.array(dh, dtype=np.float64),
        "l": np.array(dl, dtype=np.float64),
        "c": np.array(dc, dtype=np.float64),
        "v": np.array(dv, dtype=np.float64),
    }
    d_to_idx = {d: idx for idx, d in enumerate(days)}
    return day_int, d_arr, d_to_idx


# ---------------------------------------------------------------------------
# K1: Trend-Pullback + 1h VWAP-Reclaim Swing vs K1_ABL_1D
# ---------------------------------------------------------------------------

def run_k1(u_1h: Dict[str, Dict[str, np.ndarray]], u0: int, u1: int, use_1h_trigger: bool) -> List[Any]:
    spy = u_1h["SPY"]
    _, spy_d, spy_map = build_ny_daily_table(spy)
    spy_ema100 = ema_np(spy_d["c"], 100)

    trades = []
    for sym in US_EQUITIES_39:
        b = u_1h.get(sym)
        if not b:
            continue
        day_int, mod, bid = extract_ny_session_arrays(b["t"])
        _, sd, smap = build_ny_daily_table(b)
        d_ema100 = ema_np(sd["c"], 100)
        d_rsi2 = rsi_wilder_np(sd["c"], 2)
        d_atr14 = atr_wilder_np(sd["h"], sd["l"], sd["c"], 14)
        d_lo5 = rolling_min_np(sd["l"], 5)

        c1h = b["c"]
        o1h = b["o"]
        h1h = b["h"]
        l1h = b["l"]
        v1h = b["v"]
        ema8 = ema_np(c1h, 8)
        # Kausaler Session-VWAP
        vwap = np.empty(len(c1h), dtype=np.float64)
        vn, vd, cur_d = 0.0, 0.0, -1
        for i in range(len(c1h)):
            di = int(day_int[i])
            tp = (float(h1h[i]) + float(l1h[i]) + float(c1h[i])) / 3.0
            vi = float(v1h[i])
            if di != cur_d:
                cur_d, vn, vd = di, tp * vi, vi
            else:
                vn += tp * vi
                vd += vi
            vwap[i] = vn / vd if vd > 1e-12 else float(c1h[i])

        traded_day = [-1]

        def sig_fn(i: int, pos: Optional[Dict[str, Any]]) -> Dict[str, Any]:
            di = int(day_int[i])
            d_idx = smap.get(di, -1)
            if d_idx < 105:
                return {"side": 0, "exit": False}
            prev_idx = d_idx - 1

            if pos is not None:
                # Exit pruefen ueber abgeschlossenen Vortag oder End-of-Day Close > Vortageshoch
                # Falls wir heute am letzten Bar vor Tageswechsel sind bzw. gestern Close > High[vorgestern]:
                # Kausal: am Close von Bar i auf Vortages-High pruefen falls mod >= 900 (15:00+ NY)
                if int(mod[i]) >= 900 and prev_idx >= 1 and float(c1h[i]) > float(sd["h"][prev_idx]):
                    return {"exit": True, "reason": "DAY_HIGH_EXIT"}
                return {"exit": False}

            if traded_day[0] == di:
                return {"side": 0}
            s_idx = spy_map.get(di, -1)
            if s_idx < 105:
                return {"side": 0}
            s_prev = s_idx - 1

            # Abgeschlossenes Vortages-Setup (strictly prev_idx!)
            p_c = float(sd["c"][prev_idx])
            p_e = float(d_ema100[prev_idx])
            sp_c = float(spy_d["c"][s_prev])
            sp_e = float(spy_ema100[s_prev])
            p_r2 = float(d_rsi2[prev_idx])
            p_lo5 = float(d_lo5[prev_idx])
            p_atr = float(d_atr14[prev_idx])
            if not (math.isfinite(p_e) and math.isfinite(sp_e) and math.isfinite(p_r2) and math.isfinite(p_atr)):
                return {"side": 0}

            if not (p_c > p_e and sp_c > sp_e and (p_r2 < 15.0 or p_c <= p_lo5 * 1.002)):
                return {"side": 0}

            sl_dist = max(2.5 * p_atr, 0.02 * float(c1h[i]))
            if not use_1h_trigger:
                # Blinde Ablation: Signal auf letztem Bar des Vortags -> Entry zu 09:30 Open!
                if int(bid[i]) == 0:
                    return {"side": 0}
                # Pruefe ob naechster Bar neuer Tag waere? Nein, wir pruefen einfach ersten Bar des Tages
                # Kausal sauber: Signal auf bar_in_day == 0 geht nicht fuer 09:30 Open.
                # Stattdessen: fuer 1d Open-Entry am Tag d triggert bar_in_day == 0 (oder letzter Bar von d-1):
                # Wir emittieren Signal am 15:30 Bar von d-1! -> Entry am 09:30 Open von d!
                return {"side": 0}
            else:
                if int(mod[i]) < 10 * 60 + 30 or int(mod[i]) >= 15 * 60:
                    return {"side": 0}
                if float(c1h[i]) > float(vwap[i]) and float(c1h[i]) > float(ema8[i]) and float(c1h[i]) > float(o1h[i]):
                    traded_day[0] = di
                    return {"side": 1, "sl_dist": sl_dist, "tp_dist": 0.0}
            return {"side": 0}

        if not use_1h_trigger:
            # Sauberes 1d-Setup auf Tagesbars fuer Ablation (Signal Close[d] -> Entry Open[d+1])
            d_bars = {"t": np.array([int(b["t"][np.where(day_int == d)[0][0]]) for d in sorted(smap.keys())], dtype=np.int64), **sd}
            spy_c_aligned = {d: (float(spy_d["c"][idx]), float(spy_ema100[idx])) for d, idx in spy_map.items()}
            d_keys = sorted(smap.keys())

            def abl_fn(di_idx: int, pos: Optional[Dict[str, Any]]) -> Dict[str, Any]:
                if di_idx < 105:
                    return {"side": 0, "exit": False}
                if pos is not None:
                    if float(sd["c"][di_idx]) > float(sd["h"][di_idx - 1]):
                        return {"exit": True, "reason": "DAY_HIGH_EXIT"}
                    return {"exit": False}
                dk = d_keys[di_idx]
                sc_pair = spy_c_aligned.get(dk)
                if not sc_pair or not math.isfinite(sc_pair[1]):
                    return {"side": 0}
                if float(sd["c"][di_idx]) > float(d_ema100[di_idx]) and sc_pair[0] > sc_pair[1]:
                    if float(d_rsi2[di_idx]) < 15.0 or float(sd["c"][di_idx]) <= float(d_lo5[di_idx]) * 1.002:
                        sl_d = max(2.5 * float(d_atr14[di_idx]), 0.02 * float(sd["c"][di_idx]))
                        return {"side": 1, "sl_dist": sl_d, "tp_dist": 0.0}
                return {"side": 0}

            trades.extend(simulate_symbol_signals(sym, d_bars, abl_fn, u0, u1, 0.0010, 1.0, 0.020, max_hold=5))
        else:
            trades.extend(simulate_symbol_signals(sym, b, sig_fn, u0, u1, 0.0010, 1.0, 0.020, max_hold=35))

    return trades


# ---------------------------------------------------------------------------
# K2: News-Gap 2x2 Interaktion auf 30m (2x Kosten = 20 bp als Basisfall)
# ---------------------------------------------------------------------------

def run_k2(u_30m: Dict[str, Dict[str, np.ndarray]], u0: int, u1: int, high_rvol: bool, fade: bool) -> List[Any]:
    trades = []
    for sym in US_EQUITIES_39:
        b = u_30m.get(sym)
        if not b:
            continue
        day_int, mod, bid = extract_ny_session_arrays(b["t"])
        _, sd, smap = build_ny_daily_table(b)
        d_atr20 = atr_wilder_np(sd["h"], sd["l"], sd["c"], 20)
        o, h, l, c, v = b["o"], b["h"], b["l"], b["c"], b["v"]

        # Slot-0 RVOL (09:30-10:00 30m Bar) kausal gegen die letzten 20 Tage
        slot0_hist: List[float] = []
        slot0_rvol = np.full(len(c), np.nan, dtype=np.float64)
        for i in range(len(c)):
            if int(bid[i]) == 0:
                vi = float(v[i])
                if len(slot0_hist) >= 10:
                    med = sorted(slot0_hist[-20:])[min(len(slot0_hist), 20) // 2]
                    slot0_rvol[i] = vi / med if med > 1e-12 else 1.0
                slot0_hist.append(vi)

        def sig_fn(i: int, pos: Optional[Dict[str, Any]]) -> Dict[str, Any]:
            di = int(day_int[i])
            d_idx = smap.get(di, -1)
            if d_idx < 25:
                return {"side": 0, "exit": False}
            prev_idx = d_idx - 1
            datr = float(d_atr20[prev_idx])
            pdc = float(sd["c"][prev_idx])

            if pos is not None:
                if math.isfinite(datr):
                    if pos["direction"] == 1:
                        pos["max_fav"] = max(pos["max_fav"], float(h[i]))
                        return {"exit": False, "trail_sl": pos["max_fav"] - 2.5 * datr}
                    else:
                        pos["max_fav"] = min(pos["max_fav"], float(l[i]))
                        return {"exit": False, "trail_sl": pos["max_fav"] + 2.5 * datr}
                return {"exit": False}

            # Trigger exakt am Abschluss der ersten 30m-Bar (bid == 0) -> Entry Open 10:00 NY
            if int(bid[i]) != 0 or not (math.isfinite(datr) and pdc > 0):
                return {"side": 0}
            rv = float(slot0_rvol[i])
            if not math.isfinite(rv):
                return {"side": 0}

            gap = float(o[i]) - pdc
            gap_pct = abs(gap) / pdc
            if gap_pct < max(0.03, 1.5 * datr / pdc):
                return {"side": 0}

            if high_rvol and rv < 2.5:
                return {"side": 0}
            if (not high_rvol) and rv >= 1.5:
                return {"side": 0}

            gap_dir = 1 if gap > 0 else -1
            # Bei Continuation muss erste 30m Bar in Gap-Richtung schliessen; bei Fade dagegen
            bar_dir = 1 if float(c[i]) > float(o[i]) else -1
            if (not fade) and bar_dir != gap_dir:
                return {"side": 0}
            if fade and bar_dir == gap_dir:
                return {"side": 0}

            side = (-gap_dir) if fade else gap_dir
            sl_dist = max(float(h[i] - l[i]) * 1.2, 1.5 * datr, 0.02 * float(c[i]))
            return {"side": side, "sl_dist": sl_dist, "tp_dist": 0.0}

        # 2x Basiskosten (20 bp) bei Gap-Tagen!
        trades.extend(simulate_symbol_signals(sym, b, sig_fn, u0, u1, 0.0020, 1.0, 0.020, max_hold=7 * 13))
    return trades


# ---------------------------------------------------------------------------
# K3: Beta-gehedgte Residual-Dispersion Aktie vs SPY (1h, 20 bp 2-Leg-Kosten)
# ---------------------------------------------------------------------------

def run_k3(u_1h: Dict[str, Dict[str, np.ndarray]], u0: int, u1: int, z_thresh: float = 2.5) -> Dict[str, Any]:
    spy = u_1h["SPY"]
    st_map = {int(t): idx for idx, t in enumerate(spy["t"].tolist())}
    so, sc = spy["o"], spy["c"]

    gross_bps_list: List[float] = []
    net_r_list: List[float] = []
    spy_r_1 = np.zeros(len(sc), dtype=np.float64)
    spy_r_1[1:] = sc[1:] / sc[:-1] - 1.0

    for sym in US_EQUITIES_39:
        b = u_1h.get(sym)
        if not b:
            continue
        bt, bo, bc = b["t"], b["o"], b["c"]
        n = len(bt)
        # Align SPY auf Stock timestamps
        s_idx_arr = np.array([st_map.get(int(x), -1) for x in bt.tolist()], dtype=np.int32)
        valid_s = s_idx_arr >= 0
        sr = np.zeros(n, dtype=np.float64)
        ar = np.zeros(n, dtype=np.float64)
        ar[1:] = bc[1:] / bc[:-1] - 1.0
        for i in range(1, n):
            if valid_s[i] and valid_s[i - 1] and sc[s_idx_arr[i - 1]] > 0:
                sr[i] = sc[s_idx_arr[i]] / sc[s_idx_arr[i - 1]] - 1.0

        in_pos = False
        entry_i = 0
        beta_h = 1.0
        cum_sp = 0.0
        side = 1
        for i in range(70, n - 1):
            ti_next = int(bt[i + 1])
            if in_pos:
                # Hedge Spread Return von Bar i-1 -> i (Open[entry_i] -> Close[i])
                idx_s = s_idx_arr[i]
                idx_sp = s_idx_arr[i - 1]
                r_a = bc[i] / (bo[i] if i == entry_i else bc[i - 1]) - 1.0
                r_s = (sc[idx_s] / (so[idx_s] if i == entry_i else sc[idx_sp]) - 1.0) if (idx_s >= 0 and idx_sp >= 0) else 0.0
                cum_sp += side * (r_a - beta_h * r_s)
                if cum_sp <= -0.020 or cum_sp >= 0.020 or (i - entry_i) >= 14:
                    gross_bps_list.append(cum_sp * 10000.0)
                    net_r_list.append((cum_sp - 0.0020) / 0.020)
                    in_pos = False
                continue

            if not (u0 <= ti_next <= u1) or not valid_s[i] or not valid_s[i + 1]:
                continue
            aw = ar[i - 60: i]
            sw = sr[i - 60: i]
            vs = float(np.var(sw))
            if vs < 1e-12:
                continue
            beta = max(0.0, min(2.5, float(np.mean((aw - np.mean(aw)) * (sw - np.mean(sw)))) / vs))
            resid = aw - beta * sw
            sd_res = float(np.std(resid, ddof=1))
            if sd_res < 1e-6:
                continue
            # 6-Bar Residual z-Score
            r6 = float(np.sum(ar[i - 5: i + 1] - beta * sr[i - 5: i + 1]))
            z = r6 / (sd_res * math.sqrt(6.0))
            if abs(z) >= z_thresh:
                side = 1 if z <= -z_thresh else -1
                beta_h = beta
                entry_i = i + 1
                cum_sp = 0.0
                in_pos = True

    n_tr = len(net_r_list)
    mean_bps = sum(gross_bps_list) / n_tr if n_tr else 0.0
    mean_r = sum(net_r_list) / n_tr if n_tr else 0.0
    return {
        "trades": n_tr,
        "gross_mean_bps": round(mean_bps, 2),
        "net_exp_r_20bp": round(mean_r, 4),
        "kill_below_30bp": bool(mean_bps < 30.0),
    }


# ---------------------------------------------------------------------------
# G1: Multi-Asset 12-ETF TSMOM mit Vol-Targeting (audit_cache, IS 2007-2018)
# ---------------------------------------------------------------------------

def load_audit_1d(syms: List[str]) -> Dict[str, Dict[str, np.ndarray]]:
    out = {}
    for s in syms:
        raw = json.loads((AUDIT_CACHE / f"{s}_1d.json").read_text(encoding="utf-8"))
        t = np.array([int(datetime.fromisoformat(b["date"]).replace(tzinfo=timezone.utc).timestamp()) for b in raw], dtype=np.int64)
        o = np.array([float(b["o"]) for b in raw], dtype=np.float64)
        h = np.array([float(b["h"]) for b in raw], dtype=np.float64)
        l = np.array([float(b["l"]) for b in raw], dtype=np.float64)
        c = np.array([float(b["c"]) for b in raw], dtype=np.float64)
        v = np.array([float(b.get("v", 0.0)) for b in raw], dtype=np.float64)
        out[s] = {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v, "qv": v * c, "trades": np.zeros_like(c)}
    return out


def run_g1(etf_map: Dict[str, Dict[str, np.ndarray]], irx: Dict[str, np.ndarray], start_ts: int, end_ts: int, cost_mult: float = 1.0) -> Dict[str, Any]:
    spy = etf_map["SPY"]
    st = spy["t"]
    n = len(st)
    syms = sorted(etf_map.keys())

    # Align IRX
    irx_map = {int(t): max(0.0, float(c) / 100.0) for t, c in zip(irx["t"].tolist(), irx["c"].tolist())}
    rf_d = np.zeros(n, dtype=np.float64)
    last_rf = 0.04
    for i in range(n):
        if int(st[i]) in irx_map:
            last_rf = irx_map[int(st[i])]
        rf_d[i] = last_rf / 252.0

    # Align ETF closes/opens auf SPY-Kalender
    t_idx = {int(x): idx for idx, x in enumerate(st.tolist())}
    o_mat = np.full((len(syms), n), np.nan)
    c_mat = np.full((len(syms), n), np.nan)
    for si, s in enumerate(syms):
        b = etf_map[s]
        for k in range(len(b["t"])):
            j = t_idx.get(int(b["t"][k]))
            if j is not None:
                o_mat[si, j] = float(b["o"][k])
                c_mat[si, j] = float(b["c"][k])
        # Forward fill fehlender Einzeltage
        for j in range(1, n):
            if not math.isfinite(c_mat[si, j]) and math.isfinite(c_mat[si, j - 1]):
                c_mat[si, j] = o_mat[si, j] = c_mat[si, j - 1]

    r_mat = np.zeros((len(syms), n), dtype=np.float64)
    r_mat[:, 1:] = np.where(c_mat[:, :-1] > 0, c_mat[:, 1:] / c_mat[:, :-1] - 1.0, 0.0)

    target_vol = 0.10  # 10% p.a. Portfolio-Ziel-Vol
    w_cur = np.zeros(len(syms), dtype=np.float64)
    eff_cost_ow = 0.5 * 0.0010 * cost_mult
    port_ex_rets: List[float] = []
    spy_ex_rets: List[float] = []
    rets_60_40_ex: List[float] = []
    yr_rets: Dict[int, List[float]] = {}

    spy_i = syms.index("SPY")
    ief_i = syms.index("IEF")

    for i in range(260, n - 1):
        t_next = int(st[i + 1])
        in_win = (start_ts <= t_next <= end_ts)

        # Halte-Return Close[i] -> Open[i+1]
        r_co = 0.0
        for si in range(len(syms)):
            if w_cur[si] != 0.0 and c_mat[si, i] > 0 and math.isfinite(o_mat[si, i + 1]):
                r_co += w_cur[si] * (o_mat[si, i + 1] / c_mat[si, i] - 1.0)

        turnover = 0.0
        if i % 5 == 0:
            w_tgt = np.zeros(len(syms), dtype=np.float64)
            for si in range(len(syms)):
                if not (math.isfinite(c_mat[si, i]) and math.isfinite(c_mat[si, i - 252]) and c_mat[si, i - 252] > 0):
                    continue
                # Blend 21/63/252 Excess Sign
                sig_sum = 0.0
                for L in (21, 63, 252):
                    ex_L = (c_mat[si, i] / c_mat[si, i - L] - 1.0) - float(np.sum(rf_d[i - L + 1: i + 1]))
                    sig_sum += (1.0 if ex_L > 0 else -1.0)
                sig = sig_sum / 3.0
                vol60 = float(np.std(r_mat[si, i - 59: i + 1], ddof=1)) * math.sqrt(252.0)
                if vol60 > 0.01:
                    w_tgt[si] = sig * (target_vol / len(syms)) / vol60
            # Cap Gross Exposure auf <= 1.5x
            gross = float(np.sum(np.abs(w_tgt)))
            if gross > 1.5:
                w_tgt *= (1.5 / gross)
            turnover = float(np.sum(np.abs(w_tgt - w_cur)))
            w_cur = w_tgt

        r_oc = 0.0
        for si in range(len(syms)):
            if w_cur[si] != 0.0 and o_mat[si, i + 1] > 0 and math.isfinite(c_mat[si, i + 1]):
                r_oc += w_cur[si] * (c_mat[si, i + 1] / o_mat[si, i + 1] - 1.0)

        # Excess Return ueber T-Bill (ungehebelt bleibt Cash verzinst)
        port_ex = (1.0 + r_co) * (1.0 + r_oc) - 1.0 - turnover * eff_cost_ow - float(np.sum(w_cur)) * rf_d[i + 1]
        spy_ex = float(r_mat[spy_i, i + 1] - rf_d[i + 1])
        r6040_ex = float(0.6 * r_mat[spy_i, i + 1] + 0.4 * r_mat[ief_i, i + 1] - rf_d[i + 1])

        if in_win:
            port_ex_rets.append(port_ex)
            spy_ex_rets.append(spy_ex)
            rets_60_40_ex.append(r6040_ex)
            yr = datetime.fromtimestamp(t_next, tz=timezone.utc).year
            yr_rets.setdefault(yr, []).append(port_ex)

    def _pstats(arr: List[float]) -> Dict[str, Any]:
        v = np.array(arr, dtype=np.float64)
        m, s = float(np.mean(v)), float(np.std(v, ddof=1))
        sr = (m / s * math.sqrt(252.0)) if s > 1e-12 else 0.0
        eq = np.cumprod(1.0 + v)
        pk = np.maximum.accumulate(eq)
        dd = float(np.max((pk - eq) / pk) * 100.0)
        cagr = (float(eq[-1]) ** (252.0 / len(v)) - 1.0) * 100.0
        return {"excess_sharpe": round(sr, 3), "excess_cagr_pct": round(cagr, 2), "max_dd_pct": round(dd, 2)}

    # Leave-One-Year-Out Min Sharpe
    loyo_sr = min(
        _pstats([r for y2, vr in yr_rets.items() if y2 != y for r in vr])["excess_sharpe"]
        for y in yr_rets
    )
    return {
        "days": len(port_ex_rets),
        "tsmom": _pstats(port_ex_rets),
        "spy": _pstats(spy_ex_rets),
        "60_40": _pstats(rets_60_40_ex),
        "loyo_min_sharpe": round(loyo_sr, 3),
        "per_year_sharpe": {str(y): _pstats(v)["excess_sharpe"] for y, v in sorted(yr_rets.items())},
    }


# ---------------------------------------------------------------------------
# G2: IBS / RSI(2) Mean-Reversion auf 6 Index-ETFs (audit_cache, IS 2007-2018)
# ---------------------------------------------------------------------------

def run_g2(etf_map: Dict[str, Dict[str, np.ndarray]], start_ts: int, end_ts: int) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    spy = etf_map["SPY"]
    spy_sma200 = sma_np(spy["c"], 200)
    spy_by_t = {int(t): (float(c), float(s)) for t, c, s in zip(spy["t"].tolist(), spy["c"].tolist(), spy_sma200.tolist())}

    trs_1x, trs_2x = [], []
    for sym in ["SPY", "QQQ", "DIA", "EWG", "EWJ", "EWU"]:
        b = etf_map[sym]
        h, l, c, t = b["h"], b["l"], b["c"], b["t"]
        sma200 = sma_np(c, 200)
        rsi2 = rsi_wilder_np(c, 2)
        atr14 = atr_wilder_np(h, l, c, 14)

        def make_fn():
            def fn(i: int, pos: Optional[Dict[str, Any]]) -> Dict[str, Any]:
                if i < 205:
                    return {"side": 0, "exit": False}
                if pos is not None:
                    if float(c[i]) > float(h[i - 1]):
                        return {"exit": True, "reason": "PREV_HIGH"}
                    return {"exit": False}
                sp = spy_by_t.get(int(t[i]))
                if not sp or not (math.isfinite(sp[1]) and math.isfinite(sma200[i]) and math.isfinite(rsi2[i]) and math.isfinite(atr14[i])):
                    return {"side": 0}
                if sp[0] <= sp[1] or float(c[i]) <= float(sma200[i]):
                    return {"side": 0}
                rng = float(h[i] - l[i])
                ibs = (float(c[i]) - float(l[i])) / rng if rng > 1e-12 else 0.5
                if ibs < 0.20 and float(rsi2[i]) < 15.0:
                    sl_dist = max(3.5 * float(atr14[i]), 0.04 * float(c[i]))
                    return {"side": 1, "sl_dist": sl_dist, "tp_dist": 0.0}
                return {"side": 0}
            return fn

        trs_1x.extend(simulate_symbol_signals(sym, b, make_fn(), start_ts, end_ts, 0.0010, 1.0, 0.010, max_hold=5))
        trs_2x.extend(simulate_symbol_signals(sym, b, make_fn(), start_ts, end_ts, 0.0010, 2.0, 0.010, max_hold=5))

    m1 = compute_full_metrics(trs_1x, n_boot=500)
    m2 = compute_full_metrics(trs_2x, n_boot=0)
    m1.pop("daily_r", None)
    return m1, m2


# ---------------------------------------------------------------------------
# G3: Woechentlicher Residual-Reversal Spread (Long Q1 - Short Q5, 2007-2018)
# ---------------------------------------------------------------------------

def run_g3(start_ts: int, end_ts: int, cost_mult: float = 1.0) -> Dict[str, Any]:
    # Lade 30 grosse liquide US-Einzeltitel mit voller Historie >= 4500 Bars aus yahoo cache
    cands = ["AAPL", "ACN", "AMD", "AMT", "AMZN", "CAG", "COST", "DIA", "DUK", "IBM", "INTC", "JNJ",
             "KO", "LMT", "MCD", "MSFT", "NEE", "NFLX", "NOC", "NVDA", "ORCL", "PG", "TSLA", "XLU", "XOM"]
    spy_raw = json.loads((AUDIT_CACHE / "SPY_1d.json").read_text(encoding="utf-8"))
    dates = [b["date"] for b in spy_raw]
    d_to_i = {d: i for i, d in enumerate(dates)}
    n = len(dates)
    spy_c = np.array([float(b["c"]) for b in spy_raw], dtype=np.float64)
    spy_t = np.array([int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp()) for d in dates], dtype=np.int64)
    spy_r = np.zeros(n)
    spy_r[1:] = spy_c[1:] / spy_c[:-1] - 1.0

    mats_o, mats_c, syms_ok = [], [], []
    for s in cands:
        p = BACKTEST_CACHE / f"yahoo_{s}_1d.json"
        if not p.exists():
            continue
        raw = json.loads(p.read_text(encoding="utf-8"))
        bars = raw.get("bars", raw) if isinstance(raw, dict) else raw
        o_a = np.full(n, np.nan)
        c_a = np.full(n, np.nan)
        for b in bars:
            dt = b.get("date") or datetime.fromtimestamp(int(b["t"]), tz=timezone.utc).strftime("%Y-%m-%d")
            j = d_to_i.get(dt)
            if j is not None:
                o_a[j] = float(b["o"])
                c_a[j] = float(b["c"])
        if np.sum(np.isfinite(c_a)) >= 3500:
            mats_o.append(o_a)
            mats_c.append(c_a)
            syms_ok.append(s)

    o_mat = np.array(mats_o, dtype=np.float64)
    c_mat = np.array(mats_c, dtype=np.float64)
    r_mat = np.full_like(c_mat, np.nan)
    r_mat[:, 1:] = c_mat[:, 1:] / c_mat[:, :-1] - 1.0

    k_leg = max(3, len(syms_ok) // 5)
    eff_cost_ow = 0.5 * 0.0010 * cost_mult
    w_cur = np.zeros(len(syms_ok), dtype=np.float64)
    spread_rets: List[float] = []
    high_vol_rets: List[float] = []
    low_vol_rets: List[float] = []

    for i in range(70, n - 1):
        t_next = int(spy_t[i + 1])
        in_win = (start_ts <= t_next <= end_ts)

        r_co = 0.0
        for si in range(len(syms_ok)):
            if w_cur[si] != 0 and math.isfinite(c_mat[si, i]) and math.isfinite(o_mat[si, i + 1]) and c_mat[si, i] > 0:
                r_co += w_cur[si] * (o_mat[si, i + 1] / c_mat[si, i] - 1.0)

        turnover = 0.0
        if i % 5 == 0:
            w_tgt = np.zeros(len(syms_ok), dtype=np.float64)
            sw = spy_r[i - 59: i + 1]
            vs = float(np.var(sw))
            ms = float(np.mean(sw))
            scores = []
            for si in range(len(syms_ok)):
                rw = r_mat[si, i - 59: i + 1]
                if np.all(np.isfinite(rw)) and math.isfinite(o_mat[si, i + 1]) and vs > 1e-12:
                    beta = max(0.0, min(2.5, float(np.mean((rw - np.mean(rw)) * (sw - ms))) / vs))
                    res5 = float(np.sum(r_mat[si, i - 4: i + 1] - beta * spy_r[i - 4: i + 1]))
                    scores.append((si, res5))
            if len(scores) >= 2 * k_leg:
                scores.sort(key=lambda x: x[1])  # niedrigste = ueberverkaufte zuerst
                for si, _ in scores[:k_leg]:
                    w_tgt[si] = 0.5 / k_leg
                for si, _ in scores[-k_leg:]:
                    w_tgt[si] = -0.5 / k_leg
            turnover = float(np.sum(np.abs(w_tgt - w_cur)))
            w_cur = w_tgt

        r_oc = 0.0
        for si in range(len(syms_ok)):
            if w_cur[si] != 0 and math.isfinite(o_mat[si, i + 1]) and math.isfinite(c_mat[si, i + 1]) and o_mat[si, i + 1] > 0:
                r_oc += w_cur[si] * (c_mat[si, i + 1] / o_mat[si, i + 1] - 1.0)

        day_r = (1.0 + r_co) * (1.0 + r_oc) - 1.0 - turnover * eff_cost_ow
        if in_win:
            spread_rets.append(day_r)
            vol20 = float(np.std(spy_r[i - 19: i + 1], ddof=1)) * math.sqrt(252.0)
            if vol20 > 0.18:
                high_vol_rets.append(day_r)
            else:
                low_vol_rets.append(day_r)

    def _st(arr: List[float]) -> Dict[str, float]:
        if len(arr) < 10:
            return {"sharpe": 0.0, "cagr_pct": 0.0, "max_dd_pct": 0.0}
        v = np.array(arr, dtype=np.float64)
        m, s = float(np.mean(v)), float(np.std(v, ddof=1))
        sr = (m / s * math.sqrt(252.0)) if s > 1e-12 else 0.0
        eq = np.cumprod(1.0 + v)
        pk = np.maximum.accumulate(eq)
        dd = float(np.max((pk - eq) / pk) * 100.0)
        cagr = (float(eq[-1]) ** (252.0 / len(v)) - 1.0) * 100.0
        return {"sharpe": round(sr, 3), "cagr_pct": round(cagr, 2), "max_dd_pct": round(dd, 2)}

    return {
        "n_stocks": len(syms_ok),
        "days": len(spread_rets),
        "all": _st(spread_rets),
        "high_vol_spy_gt_18pct": _st(high_vol_rets),
        "low_vol_spy_le_18pct": _st(low_vol_rets),
    }


def main() -> None:
    t0 = time.time()
    u0, u1 = US_SPLITS["IS"]
    print("=== RUNNING US KURZ-TF PIVOTS (IS 2020-08 .. 2022-12) ===", flush=True)
    u_1h = load_universe("US", US_ALL_46, "1h", max_ts=u1)
    u_30m = load_universe("US", US_ALL_46, "30m", max_ts=u1)

    k1_trs = run_k1(u_1h, u0, u1, use_1h_trigger=True)
    k1_abl_trs = run_k1(u_1h, u0, u1, use_1h_trigger=False)

    k2_hr_cont = run_k2(u_30m, u0, u1, high_rvol=True, fade=False)
    k2_hr_fade = run_k2(u_30m, u0, u1, high_rvol=True, fade=True)
    k2_lr_cont = run_k2(u_30m, u0, u1, high_rvol=False, fade=False)
    k2_lr_fade = run_k2(u_30m, u0, u1, high_rvol=False, fade=True)

    k3_res = run_k3(u_1h, u0, u1)

    sig_rows: List[Dict[str, Any]] = []
    for nm, trs in [
        ("K1_US_1h_VWAP_PULLBACK", k1_trs),
        ("K1_ABL_1D_OPEN", k1_abl_trs),
        ("K2_US_30m_HighRVOL_Cont", k2_hr_cont),
        ("K2_US_30m_HighRVOL_Fade", k2_hr_fade),
        ("K2_US_30m_LowRVOL_Cont", k2_lr_cont),
        ("K2_US_30m_LowRVOL_Fade", k2_lr_fade),
    ]:
        m = compute_full_metrics(trs, n_boot=500)
        m.pop("daily_r", None)
        first_dt = datetime.fromtimestamp(min(t.entry_ts for t in trs), tz=timezone.utc).strftime("%Y-%m-%d") if trs else "N/A"
        sig_rows.append({"name": nm, "first_signal_date": first_dt, **m})

    print("=== RUNNING US GROSS-TF PIVOTS (IS 2007-03 .. 2018-12) ===", flush=True)
    g0, g1 = ts_utc(2007, 3, 1), ts_utc(2018, 12, 31, 23, 59, 59)
    etf_12 = load_audit_1d(["SPY", "QQQ", "DIA", "EWG", "EWJ", "EWU", "TLT", "IEF", "GLD", "DBC", "FXE", "FXY"])
    irx = load_audit_1d(["IRX"])["IRX"]

    g1_1x = run_g1(etf_12, irx, g0, g1, cost_mult=1.0)
    g1_2x = run_g1(etf_12, irx, g0, g1, cost_mult=2.0)
    g2_1x, g2_2x = run_g2(etf_12, g0, g1)
    g2_first = "2007-03+"
    sig_rows.append({"name": "G2_US_1d_ETF_IBS_RSI2", "first_signal_date": g2_first, **g2_1x, "exp_r_2x_cost": g2_2x["exp_r"]})

    g3_1x = run_g3(g0, g1, cost_mult=1.0)
    g3_2x = run_g3(g0, g1, cost_mult=2.0)

    apply_bh_fdr(sig_rows, p_key="p_val", out_key="q_fdr")

    report = {
        "runtime_sec": round(time.time() - t0, 1),
        "signal_strategies": sig_rows,
        "K3_US_1h_Residual_Hedged": k3_res,
        "G1_US_1d_TSMOM_1x": g1_1x,
        "G1_US_1d_TSMOM_2x": g1_2x,
        "G3_US_1d_ResRev_1x": g3_1x,
        "G3_US_1d_ResRev_2x": g3_2x,
    }
    OUT_FILE.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("\n=== US PIVOTS IS SUMMARY ===")
    for r in sig_rows:
        print(
            f"  {r['name']:26s} | start={r['first_signal_date']} | tr={r['trades']:4d} WR={r['wr']:4.1f}% "
            f"PF={r['pf']:5.3f} E[R]={r['exp_r']:+6.3f} Trim={r['trimmed_exp_r_95']:+6.3f} CVaR5={r['cvar_5_r']:+6.2f} "
            f"t_cl={r['t_clustered']:+5.2f} q={r['q_fdr']:.3f}"
        )
    print("  K3_US_1h_Residual_Hedged:", k3_res)
    print("  G1_US_1d_TSMOM_1x:", g1_1x["tsmom"], "| SPY:", g1_1x["spy"], "| 60/40:", g1_1x["60_40"], "| LOYO min SR:", g1_1x["loyo_min_sharpe"], "| 2x SR:", g1_2x["tsmom"]["excess_sharpe"])
    print("  G3_US_1d_ResRev_1x:", g3_1x, "| 2x:", g3_2x["all"])


if __name__ == "__main__":
    main()
