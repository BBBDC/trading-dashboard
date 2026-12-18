#!/usr/bin/env python3
"""
backtest_audit/run_opus_batch2.py
===================================
Kausaler Backtest-Runner fuer Batch 2 (STRAT_09 .. STRAT_20) inkl. automatischem
IS+Val-Gate, Forensik und One-Shot-Holdout-Audit fuer Gate-Passer.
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
from backtest_audit.run_opus_holdout_and_iteration import TS_2023_01, TS_NOW, outlier_forensics
from backtest_audit.run_opus_strategy_lab import (
    CRYPTO_5,
    ETF_12,
    TS_2008_03,
    TS_2018_01,
    TS_2021_END,
    TS_2022_END,
    compute_metrics,
    load_etf_bars,
)
from data_lake.timeframe_aggregator import load_parquet_bars
from degencoder_engine import calculate_ema as ema

TS_2022_01 = int(datetime(2022, 1, 1, tzinfo=timezone.utc).timestamp())


def compute_adx_di(h: List[float], l: List[float], c: List[float], period: int = 14) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    n = len(c)
    adx: List[Optional[float]] = [None] * n
    dip: List[Optional[float]] = [None] * n
    dim: List[Optional[float]] = [None] * n
    if n < 2 * period + 2:
        return adx, dip, dim

    tr = [0.0] * n
    pdm = [0.0] * n
    mdm = [0.0] * n
    for i in range(1, n):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
        up = h[i] - h[i - 1]
        dn = l[i - 1] - l[i]
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0

    atr_s = sum(tr[1 : period + 1])
    pdm_s = sum(pdm[1 : period + 1])
    mdm_s = sum(mdm[1 : period + 1])

    dx_list: List[Tuple[int, float]] = []
    for i in range(period, n):
        if i > period:
            atr_s = atr_s - (atr_s / period) + tr[i]
            pdm_s = pdm_s - (pdm_s / period) + pdm[i]
            mdm_s = mdm_s - (mdm_s / period) + mdm[i]
        if atr_s > 0:
            p_di = 100.0 * pdm_s / atr_s
            m_di = 100.0 * mdm_s / atr_s
        else:
            p_di = m_di = 0.0
        dip[i] = p_di
        dim[i] = m_di
        denom = p_di + m_di
        dx = 100.0 * abs(p_di - m_di) / denom if denom > 0 else 0.0
        dx_list.append((i, dx))

    if len(dx_list) >= period:
        adx_val = sum(x for _, x in dx_list[:period]) / period
        adx[dx_list[period - 1][0]] = adx_val
        for idx in range(period, len(dx_list)):
            bar_i, dx = dx_list[idx]
            adx_val = ((adx_val * (period - 1)) + dx) / period
            adx[bar_i] = adx_val

    return adx, dip, dim


def compute_supertrend(h: List[float], l: List[float], c: List[float], period: int = 10, mult: float = 3.0) -> Tuple[List[int], List[Optional[float]]]:
    n = len(c)
    atr10 = atr_wilder(h, l, c, period)
    trend = [1] * n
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
            continue
        final_up[t] = max(bu, final_up[t - 1]) if c[t - 1] > final_up[t - 1] else bu
        final_dn[t] = min(bd, final_dn[t - 1]) if c[t - 1] < final_dn[t - 1] else bd
        if c[t] > final_dn[t - 1]:
            trend[t] = 1
        elif c[t] < final_up[t - 1]:
            trend[t] = -1
        else:
            trend[t] = trend[t - 1]
    return trend, atr10


def simulate_batch2_strategy(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    strat_id: str,
    direction: str,
    start_ts: int,
    end_ts: int,
    cost_rt: float,
    cost_mult: float = 1.0,
) -> Tuple[List[Dict[str, Any]], List[float]]:
    """Simuliert STRAT_09..STRAT_20 strikt kausal. Gibt (detailed_trades, sl_pcts) zurueck."""
    eff_cost = cost_rt * cost_mult
    trades: List[Dict[str, Any]] = []
    sl_pcts: List[float] = []
    is_long = (direction == "LONG")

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
        atr20 = atr_wilder(h, l, c, 20) if strat_id in ("STRAT_14", "STRAT_19", "STRAT_20") else None
        sma5 = sma(c, 5) if strat_id in ("STRAT_09", "STRAT_19") else None
        sma20 = sma(c, 20) if strat_id == "STRAT_10" else None
        sma50 = sma(c, 50) if strat_id in ("STRAT_18", "STRAT_20") else None
        sma200 = sma(c, 200) if strat_id in ("STRAT_09", "STRAT_10", "STRAT_11", "STRAT_18", "STRAT_19", "STRAT_20") else None
        ema20 = ema(c, 20) if strat_id in ("STRAT_12", "STRAT_14", "STRAT_15", "STRAT_16") else None
        ema50 = ema(c, 50) if strat_id in ("STRAT_12", "STRAT_15", "STRAT_16", "STRAT_17") else None
        ema200 = ema(c, 200) if strat_id in ("STRAT_12", "STRAT_14", "STRAT_17") else None
        rsi2 = rsi_wilder(c, 2) if strat_id == "STRAT_09" else None
        rsi14 = rsi_wilder(c, 14) if strat_id == "STRAT_12" else None

        adx14 = dip14 = dim14 = None
        if strat_id in ("STRAT_13", "STRAT_14"):
            adx14, dip14, dim14 = compute_adx_di(h, l, c, 14)

        st_trend = atr10 = None
        if strat_id == "STRAT_13":
            st_trend, atr10 = compute_supertrend(h, l, c, 10, 3.0)

        # BB Lower fuer STRAT_10
        bb_mid = sma20
        bb_low: List[Optional[float]] = [None] * n
        if strat_id == "STRAT_10":
            for t in range(19, n):
                m = bb_mid[t]
                if m is not None:
                    win = c[t - 19 : t + 1]
                    sd = math.sqrt(sum((x - m) ** 2 for x in win) / 20.0)
                    bb_low[t] = m - 2.0 * sd

        # OBV fuer STRAT_15
        obv = [0.0] * n
        ema_obv: List[Optional[float]] = [None] * n
        if strat_id == "STRAT_15":
            for t in range(1, n):
                sgn = 1.0 if c[t] > c[t - 1] else (-1.0 if c[t] < c[t - 1] else 0.0)
                obv[t] = obv[t - 1] + v[t] * sgn
            ema_obv = ema(obv, 20)

        # CMF20 fuer STRAT_16
        cmf20: List[Optional[float]] = [None] * n
        if strat_id == "STRAT_16":
            mfv = [0.0] * n
            for t in range(n):
                rng = h[t] - l[t]
                mfm = (((c[t] - l[t]) - (h[t] - c[t])) / rng) if rng > 0 else 0.0
                mfv[t] = mfm * v[t]
            for t in range(19, n):
                sv = sum(v[t - 19 : t + 1])
                cmf20[t] = (sum(mfv[t - 19 : t + 1]) / sv) if sv > 0 else 0.0

        # True Range fuer STRAT_19
        tr_arr = [0.0] * n
        if strat_id == "STRAT_19":
            for t in range(1, n):
                tr_arr[t] = max(h[t] - l[t], abs(h[t] - c[t - 1]), abs(l[t] - c[t - 1]))

        pos = False
        entry_p = sl = tp = init_risk = 0.0
        entry_day = 0
        bars_held = 0
        pending_exit = False

        max_hold_map = {
            "STRAT_09": 7, "STRAT_10": 9, "STRAT_11": 60, "STRAT_12": 30,
            "STRAT_13": 90, "STRAT_14": 72, "STRAT_15": 30, "STRAT_16": 45,
            "STRAT_17": 15, "STRAT_18": 10, "STRAT_19": 8, "STRAT_20": 120,
        }
        max_hold = max_hold_map[strat_id]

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

            if pos:
                bars_held += 1
                if pending_exit:
                    gross_r = ((o_p - entry_p) if is_long else (entry_p - o_p)) / init_risk
                    cost_r = (entry_p * eff_cost) / init_risk
                    yr = datetime.fromtimestamp(entry_day * 86400, tz=timezone.utc).year
                    trades.append({"sym": sym, "day": entry_day, "year": yr, "r": gross_r - cost_r})
                    pos = False
                    pending_exit = False
                    continue

                # Intrabar SL vor TP
                if is_long and l_p <= sl:
                    fill = min(o_p, sl)
                    gross_r = (fill - entry_p) / init_risk
                    cost_r = (entry_p * eff_cost) / init_risk
                    yr = datetime.fromtimestamp(entry_day * 86400, tz=timezone.utc).year
                    trades.append({"sym": sym, "day": entry_day, "year": yr, "r": gross_r - cost_r})
                    pos = False
                    continue
                if (not is_long) and h_p >= sl:
                    fill = max(o_p, sl)
                    gross_r = (entry_p - fill) / init_risk
                    cost_r = (entry_p * eff_cost) / init_risk
                    yr = datetime.fromtimestamp(entry_day * 86400, tz=timezone.utc).year
                    trades.append({"sym": sym, "day": entry_day, "year": yr, "r": gross_r - cost_r})
                    pos = False
                    continue

                # Intrabar TP (falls vorhanden)
                if tp > 0:
                    if is_long and h_p >= tp:
                        gross_r = (tp - entry_p) / init_risk
                        cost_r = (entry_p * eff_cost) / init_risk
                        yr = datetime.fromtimestamp(entry_day * 86400, tz=timezone.utc).year
                        trades.append({"sym": sym, "day": entry_day, "year": yr, "r": gross_r - cost_r})
                        pos = False
                        continue
                    if (not is_long) and l_p <= tp:
                        gross_r = (entry_p - tp) / init_risk
                        cost_r = (entry_p * eff_cost) / init_risk
                        yr = datetime.fromtimestamp(entry_day * 86400, tz=timezone.utc).year
                        trades.append({"sym": sym, "day": entry_day, "year": yr, "r": gross_r - cost_r})
                        pos = False
                        continue

                # Close-basierte Exits -> Open(t+1)
                if bars_held >= max_hold:
                    pending_exit = True
                elif strat_id == "STRAT_09" and sma5[t] is not None and c_p > sma5[t]:
                    pending_exit = True
                elif strat_id == "STRAT_10" and bb_mid[t] is not None and c_p >= bb_mid[t]:
                    pending_exit = True
                elif strat_id == "STRAT_11":
                    if c_p > max(h[t - 10 : t]) or (sma200[t] is not None and c_p > sma200[t]):
                        pending_exit = True
                elif strat_id == "STRAT_12" and ema50[t] is not None and c_p > ema50[t]:
                    pending_exit = True
                elif strat_id == "STRAT_13" and st_trend[t] == -1:
                    pending_exit = True
                elif strat_id == "STRAT_14" and ema20[t] is not None and c_p < ema20[t]:
                    pending_exit = True
                elif strat_id == "STRAT_15" and ema_obv[t] is not None and ema20[t] is not None and obv[t] < ema_obv[t] and c_p < ema20[t]:
                    pending_exit = True
                elif strat_id == "STRAT_16" and ((cmf20[t] is not None and cmf20[t] < 0) or (ema50[t] is not None and c_p < ema50[t])):
                    pending_exit = True
                elif strat_id == "STRAT_19" and sma5[t] is not None and c_p > sma5[t]:
                    pending_exit = True
                elif strat_id == "STRAT_20":
                    if c_p > max(h[t - 20 : t]) or (sma50[t] is not None and sma200[t] is not None and sma50[t] > sma200[t]):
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
            tp_cand = 0.0

            if strat_id == "STRAT_09":
                if sma200[s] is not None and rsi2[s] is not None:
                    if c[s] > sma200[s] and rsi2[s] < 10.0:
                        sig = True
                        sl_cand = o_p - 3.0 * a14
            elif strat_id == "STRAT_10":
                if sma200[s] is not None and sma200[s - 10] is not None and bb_low[s] is not None and bb_low[s - 1] is not None:
                    if c[s] > sma200[s] and sma200[s] > sma200[s - 10] and c[s] < bb_low[s] and c[s - 1] >= bb_low[s - 1]:
                        sig = True
                        sl_cand = o_p - 2.5 * a14
            elif strat_id == "STRAT_11":
                if sma200[s] is not None and sma200[s - 20] is not None:
                    if c[s] < min(l[s - 20 : s]) and c[s] < sma200[s] and sma200[s] < sma200[s - 20]:
                        sig = True
                        sl_cand = o_p + 2.5 * a14
            elif strat_id == "STRAT_12":
                if ema50[s] is not None and ema200[s] is not None and ema200[s - 30] is not None and ema20[s] is not None:
                    r_win = [rsi14[k] for k in range(s - 6, s) if rsi14[k] is not None]
                    if r_win and rsi14[s] is not None and rsi14[s - 1] is not None:
                        if ema50[s] < ema200[s] and ema200[s] < ema200[s - 30] and max(r_win) >= 55.0 and rsi14[s - 1] >= 50.0 and rsi14[s] < 50.0 and c[s] < ema20[s]:
                            sig = True
                            sl_cand = max(max(h[s - 6 : s + 1]), o_p + 1.5 * a14)
                            tp_cand = o_p - 3.0 * a14
            elif strat_id == "STRAT_13":
                if atr10[s] is not None and adx14[s] is not None:
                    if st_trend[s - 1] == -1 and st_trend[s] == 1 and adx14[s] > 20.0:
                        sig = True
                        sl_cand = o_p - 3.0 * atr10[s]
            elif strat_id == "STRAT_14":
                a20 = atr20[s]
                if ema20[s] is not None and ema20[s - 1] is not None and a20 is not None and atr20[s - 1] is not None and adx14[s] is not None and ema200[s] is not None:
                    kc_u = ema20[s] + 2.0 * a20
                    kc_u_prev = ema20[s - 1] + 2.0 * atr20[s - 1]
                    if c[s] > kc_u and c[s - 1] <= kc_u_prev and adx14[s] > 25.0 and dip14[s] > dim14[s] and c[s] > ema200[s]:
                        sig = True
                        sl_cand = o_p - max(0.020 * o_p, 3.0 * a14)
            elif strat_id == "STRAT_15":
                if ema50[s] is not None and ema50[s - 10] is not None:
                    if obv[s] > max(obv[s - 50 : s]) and c[s] <= max(h[s - 20 : s]) and c[s] > ema50[s] and ema50[s] > ema50[s - 10]:
                        sig = True
                        sl_cand = o_p - 2.5 * a14
                        tp_cand = o_p + 4.0 * a14
            elif strat_id == "STRAT_16":
                if cmf20[s] is not None and cmf20[s - 1] is not None and ema20[s] is not None and ema50[s] is not None:
                    if cmf20[s - 1] <= 0.10 and cmf20[s] > 0.10 and ema20[s] > ema50[s] and c[s] > ema20[s]:
                        sig = True
                        sl_cand = o_p - 2.5 * a14
            elif strat_id == "STRAT_17":
                if ema50[s] is not None and ema200[s] is not None:
                    inside_prev = (h[s - 1] < h[s - 2]) and (l[s - 1] > l[s - 2])
                    if inside_prev and c[s] > h[s - 2] and ema50[s] > ema200[s] and c[s] > ema50[s]:
                        cand_sl = min(l[s - 1], o_p - 1.0 * a14)
                        if cand_sl < o_p:
                            sig = True
                            sl_cand = cand_sl
                            tp_cand = o_p + 2.0 * (o_p - cand_sl)
            elif strat_id == "STRAT_18":
                if sma50[s] is not None and sma200[s] is not None:
                    rngs = [h[k] - l[k] for k in range(s - 7, s)]
                    nr7 = (h[s - 1] - l[s - 1]) <= min(rngs)
                    if nr7 and c[s] > h[s - 1] and c[s] > sma50[s] and sma50[s] > sma200[s]:
                        cand_sl = min(l[s - 1], o_p - 1.0 * a14)
                        if cand_sl < o_p:
                            sig = True
                            sl_cand = cand_sl
                            tp_cand = o_p + 2.0 * a14
            elif strat_id == "STRAT_19":
                a20_2 = atr20[s - 2]
                a20_s = atr20[s]
                if a20_2 is not None and a20_s is not None and sma200[s - 2] is not None and sma200[s] is not None and sma200[s - 20] is not None:
                    if c[s] < c[s - 2] - 2.0 * a20_2 and max(tr_arr[s], tr_arr[s - 1]) > 1.5 * a20_2 and c[s - 2] > sma200[s - 2] and sma200[s] > sma200[s - 20]:
                        sig = True
                        sl_cand = o_p - 2.5 * a20_s
            elif strat_id == "STRAT_20":
                a20_s = atr20[s]
                if a20_s is not None and sma50[s] is not None and sma200[s] is not None and sma200[s - 20] is not None:
                    if c[s] < min(l[s - 55 : s]) and sma50[s] < sma200[s] and sma200[s] < sma200[s - 20]:
                        sig = True
                        sl_cand = o_p + 3.0 * a20_s

            if sig:
                risk = (o_p - sl_cand) if is_long else (sl_cand - o_p)
                if risk <= 0 or (risk / o_p) < 0.002:
                    continue
                pos = True
                entry_p = o_p
                sl = sl_cand
                tp = tp_cand
                init_risk = risk
                entry_day = bt // 86400
                bars_held = 0
                pending_exit = False
                sl_pcts.append(risk / o_p)

    return trades, sl_pcts


def main() -> None:
    print("Lade Universen (ETF_1d, CRYPTO_8h, CRYPTO_4h, CRYPTO_1h)...")
    etf_bars = load_etf_bars(ETF_12)
    crypto_8h = {s: load_parquet_bars(s, "8h") for s in CRYPTO_5}
    crypto_4h = {s: load_parquet_bars(s, "4h") for s in CRYPTO_5}
    crypto_1h = {s: load_parquet_bars(s, "1h") for s in CRYPTO_5}

    u_map = {
        "ETF_1d": (etf_bars, TS_2008_03, TS_2021_END, TS_2022_01, TS_NOW, 0.0010),
        "CRYPTO_8h": (crypto_8h, TS_2018_01, TS_2022_END, TS_2023_01, TS_NOW, 0.0020),
        "CRYPTO_4h": (crypto_4h, TS_2018_01, TS_2022_END, TS_2023_01, TS_NOW, 0.0020),
        "CRYPTO_1h": (crypto_1h, TS_2018_01, TS_2022_END, TS_2023_01, TS_NOW, 0.0020),
    }

    batch = json.loads((AUDIT_CACHE_DIR / "opus_batch2_prescreen.json").read_text(encoding="utf-8"))
    candidates = batch["candidates"]

    rows: List[Dict[str, Any]] = []
    for c in candidates:
        sid = c["id"]
        uname = c["universe"]
        direction = c["direction"]
        bars_map, is_s, is_e, ho_s, ho_e, cost_rt = u_map[uname]

        det1, sl_pcts = simulate_batch2_strategy(bars_map, sid, direction, is_s, is_e, cost_rt, 1.0)
        det2, _ = simulate_batch2_strategy(bars_map, sid, direction, is_s, is_e, cost_rt, 2.0)

        tr1 = [(t["day"], t["r"]) for t in det1]
        tr2 = [(t["day"], t["r"]) for t in det2]
        m = compute_metrics(tr1, tr2)
        med_sl = statistics.median(sl_pcts) * 100.0 if sl_pcts else 0.0

        row: Dict[str, Any] = {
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
        }
        rows.append(row)

    apply_bh_fdr(rows)

    print("\n=== BATCH 2: IS+Val ERGEBNISSE (12 Strategien) ===")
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

    # One-Shot Holdout fuer alle IS+Val Gate-Passer
    print("\n=== BATCH 2: ONE-SHOT HOLDOUT AUDIT ===")
    for r in rows:
        if not r["gate_pass"]:
            continue
        bars_map, _, _, ho_s, ho_e, cost_rt = u_map[r["universe"]]
        h1, _ = simulate_batch2_strategy(bars_map, r["id"], r["direction"], ho_s, ho_e, cost_rt, 1.0)
        h2, _ = simulate_batch2_strategy(bars_map, r["id"], r["direction"], ho_s, ho_e, cost_rt, 2.0)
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

    out_p = AUDIT_CACHE_DIR / "opus_batch2_results.json"
    out_p.write_text(json.dumps({"generated_at": datetime.now(timezone.utc).isoformat(), "results": rows}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nGespeichert: {out_p}")


if __name__ == "__main__":
    main()
