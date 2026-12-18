#!/usr/bin/env python3
"""
backtest_audit/run_opus_batch5.py
===================================
Kausaler Backtest-Runner fuer Batch 5 (STRAT_59 .. STRAT_74) ueber
CRYPTO_4h und CRYPTO_8h inkl. IS+Val-Gate, Forensik und One-Shot-Holdout-Audit.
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
from backtest_audit.indicators import atr_wilder, sma
from backtest_audit.run_opus_batch2 import compute_adx_di
from backtest_audit.run_opus_batch4 import compute_mfi
from backtest_audit.run_opus_holdout_and_iteration import TS_2023_01, TS_NOW, outlier_forensics
from backtest_audit.run_opus_strategy_lab import (
    CRYPTO_5,
    TS_2018_01,
    TS_2022_END,
    compute_metrics,
)
from data_lake.timeframe_aggregator import load_parquet_bars
from degencoder_engine import calculate_ema as ema


def _wma(vals: List[float], length: int) -> List[Optional[float]]:
    n = len(vals)
    out: List[Optional[float]] = [None] * n
    denom = length * (length + 1) / 2.0
    w = list(range(1, length + 1))
    for i in range(length - 1, n):
        out[i] = sum(a * b for a, b in zip(w, vals[i - length + 1 : i + 1])) / denom
    return out


def _roc(c: List[float], p: int) -> List[float]:
    return [((c[i] / c[i - p]) - 1.0) * 100.0 if (i >= p and c[i - p] > 0) else 0.0 for i in range(len(c))]


def _tema(c: List[float], p: int) -> List[Optional[float]]:
    e1 = ema(c, p)
    e2 = ema([x if x is not None else 0.0 for x in e1], p)
    e3 = ema([x if x is not None else 0.0 for x in e2], p)
    return [(3 * e1[i] - 3 * e2[i] + e3[i]) if (e1[i] is not None and e2[i] is not None and e3[i] is not None) else None for i in range(len(c))]


def simulate_batch5_strategy(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    strat_id: str,
    start_ts: int,
    end_ts: int,
    cost_rt: float,
    cost_mult: float = 1.0,
) -> Tuple[List[Dict[str, Any]], List[float]]:
    eff_cost = cost_rt * cost_mult
    trades: List[Dict[str, Any]] = []
    sl_pcts: List[float] = []

    max_hold_map = {
        "STRAT_59": 60, "STRAT_60": 45, "STRAT_61": 60, "STRAT_62": 45,
        "STRAT_63": 45, "STRAT_64": 60, "STRAT_65": 45, "STRAT_66": 45,
        "STRAT_67": 60, "STRAT_68": 45, "STRAT_69": 60, "STRAT_70": 45,
        "STRAT_71": 45, "STRAT_72": 30, "STRAT_73": 45, "STRAT_74": 40,
    }
    max_hold = max_hold_map[strat_id]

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
        sma20 = sma(c, 20)
        sma200 = sma(c, 200)
        ema50 = ema(c, 50)
        ema200 = ema(c, 200)
        sma20_v = sma(v, 20)

        vwma20 = [None] * n
        if strat_id in ("STRAT_59", "STRAT_60"):
            for i in range(19, n):
                sv = sum(v[i - 19 : i + 1])
                vwma20[i] = (sum(c[k] * v[k] for k in range(i - 19, i + 1)) / sv) if sv > 0 else c[i]

        adl = [0.0] * n
        if strat_id in ("STRAT_61", "STRAT_62"):
            for i in range(n):
                rng = h[i] - l[i]
                clv = (((c[i] - l[i]) - (h[i] - c[i])) / rng) if rng > 0 else 0.0
                adl[i] = (adl[i - 1] if i > 0 else 0.0) + clv * v[i]

        cmo14 = [None] * n
        if strat_id == "STRAT_63":
            for i in range(14, n):
                su = sum(max(0.0, c[k] - c[k - 1]) for k in range(i - 13, i + 1))
                sd = sum(max(0.0, c[k - 1] - c[k]) for k in range(i - 13, i + 1))
                cmo14[i] = (100.0 * (su - sd) / (su + sd)) if (su + sd) > 0 else 0.0

        trix = trix_sig = None
        if strat_id in ("STRAT_64", "STRAT_65"):
            e1 = ema(c, 15)
            e2 = ema([x if x is not None else 0.0 for x in e1], 15)
            e3 = ema([x if x is not None else 0.0 for x in e2], 15)
            trix = [10000.0 * (e3[i] / e3[i - 1] - 1.0) if (i > 0 and e3[i] is not None and e3[i - 1] is not None and e3[i - 1] > 0) else 0.0 for i in range(n)]
            trix_sig = ema(trix, 9)

        kst = ksig = coppock = None
        if strat_id == "STRAT_66":
            r10 = sma(_roc(c, 10), 10)
            r15 = sma(_roc(c, 15), 10)
            r20 = sma(_roc(c, 20), 10)
            r30 = sma(_roc(c, 30), 15)
            kst = [((r10[i] or 0) + 2 * (r15[i] or 0) + 3 * (r20[i] or 0) + 4 * (r30[i] or 0)) for i in range(n)]
            ksig = sma(kst, 9)
            r14 = _roc(c, 14)
            r11 = _roc(c, 11)
            coppock = _wma([r14[i] + r11[i] for i in range(n)], 10)

        ao = None
        if strat_id in ("STRAT_67", "STRAT_68"):
            mp = [0.5 * (h[i] + l[i]) for i in range(n)]
            s5 = sma(mp, 5)
            s34 = sma(mp, 34)
            ao = [(s5[i] - s34[i]) if (s5[i] is not None and s34[i] is not None) else None for i in range(n)]

        uo = None
        if strat_id == "STRAT_69":
            uo = [None] * n
            bp = [0.0] * n
            tr_u = [0.0] * n
            for i in range(1, n):
                tl = min(l[i], c[i - 1])
                th = max(h[i], c[i - 1])
                bp[i] = c[i] - tl
                tr_u[i] = th - tl
            for i in range(28, n):
                a7 = sum(bp[i - 6 : i + 1]) / max(sum(tr_u[i - 6 : i + 1]), 1e-12)
                a14 = sum(bp[i - 13 : i + 1]) / max(sum(tr_u[i - 13 : i + 1]), 1e-12)
                a28 = sum(bp[i - 27 : i + 1]) / max(sum(tr_u[i - 27 : i + 1]), 1e-12)
                uo[i] = 100.0 * (4 * a7 + 2 * a14 + a28) / 7.0

        t21 = t55 = adx14 = dip14 = dim14 = None
        if strat_id == "STRAT_70":
            t21 = _tema(c, 21)
            t55 = _tema(c, 55)
            adx14, dip14, dim14 = compute_adx_di(h, l, c, 14)

        ha_bull = ha_red = None
        if strat_id == "STRAT_71":
            ha_bull = [False] * n
            ha_red = [False] * n
            ha_o = 0.5 * (o[0] + c[0])
            for i in range(n):
                ha_c = 0.25 * (o[i] + h[i] + l[i] + c[i])
                if i > 0:
                    ha_o = 0.5 * (ha_o + ha_c_prev)
                ha_l = min(l[i], ha_o, ha_c)
                a = atr14[i] or 0.0
                ha_bull[i] = (ha_c > ha_o) and ((ha_o - ha_l) <= 0.02 * a)
                ha_red[i] = ha_c < ha_o
                ha_c_prev = ha_c

        mfi14 = compute_mfi(h, l, c, v, 14) if strat_id == "STRAT_73" else None

        bb_up = bb_w = None
        if strat_id == "STRAT_74":
            bb_up = [None] * n
            bb_w = [None] * n
            for i in range(19, n):
                m = sma20[i]
                if m is not None and m > 0:
                    sd = math.sqrt(sum((x - m) ** 2 for x in c[i - 19 : i + 1]) / 20.0)
                    bb_up[i] = m + 2.0 * sd
                    bb_w[i] = (4.0 * sd) / m

        pos = False
        entry_p = sl = init_risk = 0.0
        entry_day = 0
        bars_held = 0
        pending_exit = False
        vwma_below_cnt = ao_neg_cnt = ha_red_cnt = 0

        for t in range(220, n):
            bt = ts[t]
            if bt < start_ts or bt > end_ts:
                if pos and bt > end_ts:
                    gross_r = (o[t] - entry_p) / init_risk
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
                    gross_r = (o_p - entry_p) / init_risk
                    cost_r = (entry_p * eff_cost) / init_risk
                    yr = datetime.fromtimestamp(entry_day * 86400, tz=timezone.utc).year
                    trades.append({"sym": sym, "day": entry_day, "year": yr, "r": gross_r - cost_r})
                    pos = False
                    pending_exit = False
                    continue

                if l_p <= sl:
                    fill = min(o_p, sl)
                    gross_r = (fill - entry_p) / init_risk
                    cost_r = (entry_p * eff_cost) / init_risk
                    yr = datetime.fromtimestamp(entry_day * 86400, tz=timezone.utc).year
                    trades.append({"sym": sym, "day": entry_day, "year": yr, "r": gross_r - cost_r})
                    pos = False
                    continue

                # Chandelier Trail
                if a14_t is not None and strat_id != "STRAT_74":
                    win_len = 14 if strat_id in ("STRAT_62", "STRAT_72") else 21
                    sl = max(sl, max(h[max(0, t - win_len + 1) : t + 1]) - 3.0 * a14_t)

                # Close-basierte Signal-Exits -> Open(t+1)
                if bars_held >= max_hold:
                    pending_exit = True
                elif strat_id in ("STRAT_59", "STRAT_60"):
                    vwma_below_cnt = (vwma_below_cnt + 1) if (vwma20[t] is not None and sma20[t] is not None and vwma20[t] < sma20[t]) else 0
                    if c_p < min(l[t - 10 : t]) or vwma_below_cnt >= 2:
                        pending_exit = True
                elif strat_id in ("STRAT_61", "STRAT_62"):
                    if adl[t] < min(adl[t - 10 : t]) or (ema50[t] is not None and c_p < ema50[t]):
                        pending_exit = True
                elif strat_id == "STRAT_63":
                    if (cmo14[t] is not None and cmo14[t] < 0) or (ema50[t] is not None and c_p < ema50[t]):
                        pending_exit = True
                elif strat_id in ("STRAT_64", "STRAT_65"):
                    if trix_sig[t] is not None and trix[t] < trix_sig[t] and trix[t] < trix[t - 1]:
                        pending_exit = True
                elif strat_id == "STRAT_66":
                    if ksig[t] is not None and coppock[t] is not None and coppock[t - 1] is not None and kst[t] < ksig[t] and coppock[t] < coppock[t - 1]:
                        pending_exit = True
                elif strat_id in ("STRAT_67", "STRAT_68"):
                    ao_neg_cnt = (ao_neg_cnt + 1) if (ao[t] is not None and ao[t] < 0) else 0
                    if ao_neg_cnt >= 2 or (ema50[t] is not None and c_p < ema50[t]):
                        pending_exit = True
                elif strat_id == "STRAT_69":
                    if c_p < min(l[t - 10 : t]) or (uo[t] is not None and uo[t] < 40.0):
                        pending_exit = True
                elif strat_id == "STRAT_70":
                    if t21[t] is not None and t55[t] is not None and t21[t] < t55[t]:
                        pending_exit = True
                elif strat_id == "STRAT_71":
                    ha_red_cnt = (ha_red_cnt + 1) if ha_red[t] else 0
                    if ha_red_cnt >= 2 or (ema50[t] is not None and c_p < ema50[t]):
                        pending_exit = True
                elif strat_id == "STRAT_72":
                    hh = max(h[t - 6 : t])
                    hc = max(c[t - 6 : t])
                    lc = min(c[t - 6 : t])
                    ll = min(l[t - 6 : t])
                    rng = max(hh - lc, hc - ll)
                    if c_p < (o_p - 0.6 * rng) or (ema50[t] is not None and c_p < ema50[t]):
                        pending_exit = True
                elif strat_id == "STRAT_73":
                    if mfi14[t] is not None and mfi14[t] < 40.0:
                        pending_exit = True
                elif strat_id == "STRAT_74":
                    if sma20[t] is not None and c_p < sma20[t]:
                        pending_exit = True
                continue

            # Entry Signal auf Bar s = t - 1 -> Entry Open(t)
            s = t - 1
            if ts[s] < start_ts or o_p <= 0:
                continue
            a14 = atr14[s]
            if a14 is None or a14 <= 0:
                continue

            sig = False
            sl_cand = 0.0

            if strat_id in ("STRAT_59", "STRAT_60"):
                if vwma20[s] is not None and sma20[s] is not None and ema200[s] is not None and ema50[s] is not None:
                    if vwma20[s] > sma20[s] and c[s] > max(h[s - 20 : s]) and c[s] > ema200[s] and ema50[s] > ema200[s]:
                        sig = True
                        sl_cand = min(o_p - (2.0 if strat_id == "STRAT_59" else 2.5) * a14, o_p * (0.985 if strat_id == "STRAT_59" else 0.98))
            elif strat_id in ("STRAT_61", "STRAT_62"):
                if ema200[s] is not None and ema50[s] is not None:
                    if adl[s] > max(adl[s - 20 : s]) and c[s] > max(h[s - 20 : s]) and c[s] > ema200[s] and ema50[s] > ema200[s]:
                        sig = True
                        sl_cand = min(o_p - (2.0 if strat_id == "STRAT_61" else 2.5) * a14, o_p * (0.985 if strat_id == "STRAT_61" else 0.98))
            elif strat_id == "STRAT_63":
                if cmo14[s] is not None and cmo14[s - 1] is not None and ema200[s] is not None and ema50[s] is not None and ema50[s - 6] is not None:
                    if cmo14[s] > 40.0 and cmo14[s - 1] <= 40.0 and cmo14[s] < 80.0 and c[s] > ema200[s] and ema50[s] > ema200[s] and ema50[s] > ema50[s - 6]:
                        sig = True
                        sl_cand = min(o_p - 2.5 * a14, o_p * 0.98)
            elif strat_id in ("STRAT_64", "STRAT_65"):
                if trix_sig[s] is not None and trix_sig[s - 1] is not None and ema200[s] is not None and ema50[s] is not None:
                    if trix[s] > trix_sig[s] and trix[s - 1] <= trix_sig[s - 1] and trix[s] > 0 and c[s] > ema200[s] and ema50[s] > ema200[s]:
                        sig = True
                        sl_cand = min(o_p - (2.0 if strat_id == "STRAT_64" else 2.5) * a14, o_p * (0.985 if strat_id == "STRAT_64" else 0.98))
            elif strat_id == "STRAT_66":
                if ksig[s] is not None and ksig[s - 1] is not None and coppock[s] is not None and sma200[s] is not None and ema50[s] is not None:
                    if kst[s] > ksig[s] and kst[s - 1] <= ksig[s - 1] and kst[s] > 0 and coppock[s] > 0 and c[s] > sma200[s] and ema50[s] > sma200[s]:
                        sig = True
                        sl_cand = min(o_p - 2.5 * a14, o_p * 0.98)
            elif strat_id in ("STRAT_67", "STRAT_68"):
                if ao[s] is not None and ao[s - 1] is not None and ema200[s] is not None and ema50[s] is not None:
                    if ao[s] > 0 and ao[s - 1] <= 0 and ao[s] > ao[s - 1] and c[s] > ema200[s] and ema50[s] > ema200[s]:
                        sig = True
                        sl_cand = min(o_p - (2.0 if strat_id == "STRAT_67" else 2.5) * a14, o_p * (0.985 if strat_id == "STRAT_67" else 0.98))
            elif strat_id == "STRAT_69":
                if uo[s] is not None and ema200[s] is not None and ema50[s] is not None:
                    if 60.0 < uo[s] < 80.0 and c[s] > max(h[s - 20 : s]) and c[s] > ema200[s] and ema50[s] > ema200[s]:
                        sig = True
                        sl_cand = min(o_p - 2.0 * a14, o_p * 0.985)
            elif strat_id == "STRAT_70":
                if t21[s] is not None and t55[s] is not None and t21[s - 1] is not None and t55[s - 1] is not None and adx14[s] is not None and ema200[s] is not None:
                    if t21[s] > t55[s] and t21[s - 1] <= t55[s - 1] and adx14[s] > 20.0 and dip14[s] > dim14[s] and c[s] > ema200[s]:
                        sig = True
                        sl_cand = min(o_p - 2.5 * a14, o_p * 0.98)
            elif strat_id == "STRAT_71":
                if ema200[s] is not None and ema50[s] is not None:
                    if ha_bull[s] and ha_bull[s - 1] and ha_bull[s - 2] and not (ha_bull[s - 3] and ha_bull[s - 2] and ha_bull[s - 1]) and c[s] > ema200[s] and ema50[s] > ema200[s]:
                        sig = True
                        sl_cand = min(o_p - 2.5 * a14, min(l[s - 2 : s + 1]), o_p * 0.98)
            elif strat_id == "STRAT_72":
                if ema200[s] is not None and ema50[s] is not None and sma20_v[s] is not None:
                    hh = max(h[s - 6 : s])
                    hc = max(c[s - 6 : s])
                    lc = min(c[s - 6 : s])
                    ll = min(l[s - 6 : s])
                    rng = max(hh - lc, hc - ll)
                    if c[s] > o[s] + 0.6 * rng and c[s] > ema200[s] and ema50[s] > ema200[s] and v[s] > sma20_v[s]:
                        sig = True
                        sl_cand = min(o_p - 0.6 * rng, o_p - 1.5 * a14, o_p * 0.985)
            elif strat_id == "STRAT_73":
                if mfi14[s] is not None and mfi14[s - 1] is not None and ema50[s] is not None and sma200[s] is not None:
                    if 60.0 < mfi14[s] < 85.0 and mfi14[s - 1] <= 60.0 and c[s] > ema50[s] and ema50[s] > sma200[s]:
                        sig = True
                        sl_cand = o_p - 2.5 * a14
            elif strat_id == "STRAT_74":
                if bb_up[s] is not None and bb_up[s - 1] is not None and bb_w[s - 1] is not None and ema200[s] is not None and ema50[s] is not None and sma20_v[s] is not None:
                    if c[s] > bb_up[s] and c[s - 1] <= bb_up[s - 1] and c[s] > ema200[s] and ema50[s] > ema200[s] and v[s] > sma20_v[s]:
                        bw = [bb_w[k] for k in range(s - 100, s) if bb_w[k] is not None]
                        if bw and bb_w[s - 1] < statistics.median(bw):
                            cand = min(sma20[s], o_p - 1.5 * a14, o_p * 0.985)
                            if cand < o_p:
                                sig = True
                                sl_cand = cand

            if sig and sl_cand < o_p:
                risk = o_p - sl_cand
                if (risk / o_p) < 0.002:
                    continue
                pos = True
                entry_p = o_p
                sl = sl_cand
                init_risk = risk
                entry_day = bt // 86400
                bars_held = 0
                pending_exit = False
                vwma_below_cnt = ao_neg_cnt = ha_red_cnt = 0
                sl_pcts.append(risk / o_p)

    return trades, sl_pcts


def main() -> None:
    print("Lade Universen fuer Batch 5 (CRYPTO_4h, CRYPTO_8h)...")
    crypto_4h = {s: load_parquet_bars(s, "4h") for s in CRYPTO_5}
    crypto_8h = {s: load_parquet_bars(s, "8h") for s in CRYPTO_5}

    u_map = {
        "CRYPTO_4h": (crypto_4h, TS_2018_01, TS_2022_END, TS_2023_01, TS_NOW, 0.0020),
        "CRYPTO_8h": (crypto_8h, TS_2018_01, TS_2022_END, TS_2023_01, TS_NOW, 0.0020),
    }

    batch = json.loads((AUDIT_CACHE_DIR / "opus_batch5_prescreen.json").read_text(encoding="utf-8"))
    candidates = batch["candidates"]

    rows: List[Dict[str, Any]] = []
    for c in candidates:
        sid = c["id"]
        uname = c["universe"]
        bars_map, is_s, is_e, _, _, cost_rt = u_map[uname]

        det1, sl_pcts = simulate_batch5_strategy(bars_map, sid, is_s, is_e, cost_rt, 1.0)
        det2, _ = simulate_batch5_strategy(bars_map, sid, is_s, is_e, cost_rt, 2.0)

        m = compute_metrics([(t["day"], t["r"]) for t in det1], [(t["day"], t["r"]) for t in det2])
        med_sl = statistics.median(sl_pcts) * 100.0 if sl_pcts else 0.0

        rows.append({
            "id": sid,
            "name": c["name"],
            "family": c["family"],
            "universe": uname,
            "direction": "LONG",
            "median_sl_pct": round(med_sl, 2),
            "cost_fragile": bool(sl_pcts and (med_sl / 100.0) < 10.0 * cost_rt),
            **m,
            "is_forensics": outlier_forensics(det1) if det1 else None,
            "gate_pass": False,
            "holdout": None,
        })

    apply_bh_fdr(rows)

    print("\n=== BATCH 5: IS+Val ERGEBNISSE (16 Strategien) ===")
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
            f"  {r['id']} | {r['universe']:9s} | tr={r['trades']:4d} WR={r['wr']:4.1f}% "
            f"PF={r['pf']:5.3f} E[R]={r['exp_r']:+6.3f} (2x={r['exp_r_2x_cost']:+6.3f}) "
            f"t_cl={r['t_clustered']:+5.2f} q={r['q_fdr']:.4f} SL={r['median_sl_pct']:.2f}% | GATE={r['gate_pass']}"
        )

    print("\n=== BATCH 5: ONE-SHOT HOLDOUT AUDIT ===")
    for r in rows:
        if not r["gate_pass"]:
            continue
        bars_map, _, _, ho_s, ho_e, cost_rt = u_map[r["universe"]]
        h1, _ = simulate_batch5_strategy(bars_map, r["id"], ho_s, ho_e, cost_rt, 1.0)
        h2, _ = simulate_batch5_strategy(bars_map, r["id"], ho_s, ho_e, cost_rt, 2.0)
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
            f"  {r['id']} | {r['universe']:9s} | tr={hm['trades']:3d} WR={hm['wr']:4.1f}% "
            f"PF={hm['pf']:5.3f} E[R]={hm['exp_r']:+6.3f} (2x={hm['exp_r_2x_cost']:+6.3f}) "
            f"t_cl={hm['t_clustered']:+5.2f} MaxAsset={hfor.get('best_asset')}({hfor.get('best_asset_share_pct')}%) "
            f"| HOLDOUT_PASS={ho_pass}"
        )

    out_p = AUDIT_CACHE_DIR / "opus_batch5_results.json"
    out_p.write_text(json.dumps({"generated_at": datetime.now(timezone.utc).isoformat(), "results": rows}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nGespeichert: {out_p}")


if __name__ == "__main__":
    main()
