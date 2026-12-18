#!/usr/bin/env python3
"""
backtest_audit/run_htf_reversal_is_val.py
=========================================
Kausale IS+Val Simulation fuer Thema 3 (HTF Major Reversal Override V0-V3)
gemaess Claude Opus Validierung.
- Strikt Bar-by-Bar kausal (Einstieg zum Open(t) nach Signal am Close(t-1)).
- Holdouts bleiben strikt gesperrt (ETF <= 2021-12-31, Crypto <= 2022-12-31).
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

from degencoder_ablation import (
    AUDIT_CACHE_DIR,
    BT_CACHE_DIR,
    CRYPTO_UNIVERSE,
    ETF_UNIVERSE,
    compute_causal_block_signals,
)
from indicators import atr_wilder


def load_bars(path: Path, max_ts: int) -> List[Dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [b for b in raw if int(b["t"]) <= max_ts]

ETF_IS_START = int(datetime(2008, 3, 1, tzinfo=timezone.utc).timestamp())
ETF_IS_END = int(datetime(2016, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())
ETF_VAL_START = int(datetime(2017, 1, 1, tzinfo=timezone.utc).timestamp())
ETF_VAL_END = int(datetime(2021, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())

CRYPTO_IS_START = int(datetime(2018, 1, 1, tzinfo=timezone.utc).timestamp())
CRYPTO_IS_END = int(datetime(2020, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())
CRYPTO_VAL_START = int(datetime(2021, 1, 1, tzinfo=timezone.utc).timestamp())
CRYPTO_VAL_END = int(datetime(2022, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())


def ema_series(values: List[float], period: int) -> List[Optional[float]]:
    """Kausaler EMA (alpha = 2 / (period + 1)), initialisiert mit SMA(period)."""
    n = len(values)
    out: List[Optional[float]] = [None] * n
    if n < period or period <= 0:
        return out
    sma_init = sum(values[:period]) / period
    out[period - 1] = sma_init
    alpha = 2.0 / (period + 1.0)
    prev = sma_init
    for i in range(period, n):
        prev = alpha * values[i] + (1.0 - alpha) * prev
        out[i] = prev
    return out


def compute_causal_swings(
    highs: List[float], lows: List[float]
) -> Tuple[List[Optional[float]], List[Optional[float]]]:
    """Kausales letztes Swing-High / Swing-Low (2-Bar-Bestaetigung: t-2 ist Extremum von [t-4..t])."""
    n = len(highs)
    sh: List[Optional[float]] = [None] * n
    sl: List[Optional[float]] = [None] * n
    cur_h: Optional[float] = None
    cur_l: Optional[float] = None
    for t in range(4, n):
        idx = t - 2
        if highs[idx] == max(highs[t - 4 : t + 1]):
            cur_h = highs[idx]
        if lows[idx] == min(lows[t - 4 : t + 1]):
            cur_l = lows[idx]
        sh[t] = cur_h
        sl[t] = cur_l
    return sh, sl


def simulate_variant(
    bars_by_sym: Dict[str, List[Dict[str, Any]]],
    sigs_by_sym: Dict[str, Dict[str, List[int]]],
    variant: str,
    start_ts: int,
    end_ts: int,
    cost_rt_frac: float,
) -> Dict[str, Any]:
    """
    Simuliert V0, V1, V2 oder V3 strikt kausal.
    Alle R-Werte sind in R-Einheiten (1.0R Standard, 0.5R Pilot bei V3-Override).
    """
    trades: List[Dict[str, Any]] = []

    for sym, bars in bars_by_sym.items():
        n = len(bars)
        if n < 260:
            continue
        o = [float(b["o"]) for b in bars]
        h = [float(b["h"]) for b in bars]
        l = [float(b["l"]) for b in bars]
        c = [float(b["c"]) for b in bars]

        atr14 = atr_wilder(h, l, c, 14)
        ema50 = ema_series(c, 50)
        ema233 = ema_series(c, 233)
        swing_h, swing_l = compute_causal_swings(h, l)
        sb = sigs_by_sym[sym]

        pos_dir = 0
        pos_risk_mult = 1.0
        is_override_pos = False
        scaled_up = False
        entry_p = sl = tp1 = tp2 = init_risk = 0.0
        tp1_done = False

        # Cooldown pro Zyklus: nach Override erst wieder erlaubt, wenn EMA233 gekreuzt wurde
        long_override_cooldown = False
        short_override_cooldown = False

        for t in range(250, n):
            bt = int(bars[t]["t"])
            if bt < start_ts or bt > end_ts:
                continue

            e233_prev = ema233[t - 1]
            if e233_prev is not None:
                if c[t - 1] > e233_prev:
                    long_override_cooldown = False
                if c[t - 1] < e233_prev:
                    short_override_cooldown = False

            o_p, h_p, l_p, c_p = o[t], h[t], l[t], c[t]
            a = atr14[t]
            if a is None or a <= 0:
                continue

            # --- OFFENE POSITION MANAGEN ---
            if pos_dir != 0:
                # V3 Staged Risk Aufstockung bei Kreuzung ueber/unter EMA233 (am Close(t-1))
                if variant == "V3" and is_override_pos and not scaled_up and e233_prev is not None:
                    if pos_dir == 1 and c[t - 1] > e233_prev and c[t - 1] > entry_p:
                        pos_risk_mult = 1.0
                        scaled_up = True
                    elif pos_dir == -1 and c[t - 1] < e233_prev and c[t - 1] < entry_p:
                        pos_risk_mult = 1.0
                        scaled_up = True

                if pos_dir == 1:
                    if l_p <= sl:
                        fill = min(o_p, sl)
                        gross_r = (0.5 * 1.5 + 0.5 * ((fill - entry_p) / init_risk)) if tp1_done else ((fill - entry_p) / init_risk)
                        cost_r = (entry_p * cost_rt_frac) / init_risk
                        trades.append({"ts": bt, "sym": sym, "dir": 1, "override": is_override_pos, "r": (gross_r - cost_r) * pos_risk_mult})
                        pos_dir = 0
                        continue
                    if h_p >= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        cost_r = (entry_p * cost_rt_frac) / init_risk
                        trades.append({"ts": bt, "sym": sym, "dir": 1, "override": is_override_pos, "r": (gross_r - cost_r) * pos_risk_mult})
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
                        trades.append({"ts": bt, "sym": sym, "dir": -1, "override": is_override_pos, "r": (gross_r - cost_r) * pos_risk_mult})
                        pos_dir = 0
                        continue
                    if l_p <= tp2:
                        gross_r = 2.25 if tp1_done else 3.0
                        cost_r = (entry_p * cost_rt_frac) / init_risk
                        trades.append({"ts": bt, "sym": sym, "dir": -1, "override": is_override_pos, "r": (gross_r - cost_r) * pos_risk_mult})
                        pos_dir = 0
                        continue
                    if not tp1_done and l_p <= tp1:
                        tp1_done = True
                        sl = min(sl, entry_p)
                    if tp1_done:
                        sl = min(sl, l_p + 2.0 * a)

            # --- NEUEINSTIEG AM OPEN(t) BASIEREND AUF CLOSE(t-1) ---
            if pos_dir == 0 and t > 255 and int(bars[t - 1]["t"]) >= start_ts:
                st = t - 1
                e50 = ema50[st]
                e50_prev5 = ema50[st - 5]
                e233 = ema233[st]
                a_sig = atr14[st]
                sh_st = swing_h[st]
                sl_st = swing_l[st]
                if e50 is None or e50_prev5 is None or e233 is None or a_sig is None or a_sig <= 0:
                    continue

                # Zonen im Fenster [st-4 .. st]
                w_zone = slice(max(0, st - 4), st + 1)
                w_trig = slice(max(0, st - 5), st + 1)
                w_vsa = slice(max(0, st - 7), st + 1)  # VSA am Pivot/jüngst

                def has_dir(sig_name: str, slc: slice, d: int) -> bool:
                    return d in sb[sig_name][slc]

                bull_zone = any(has_dir(k, w_zone, 1) for k in ("B1_BandSig", "B2_FVG", "B3_OB", "B6_GoldPkt"))
                bear_zone = any(has_dir(k, w_zone, -1) for k in ("B1_BandSig", "B2_FVG", "B3_OB", "B6_GoldPkt"))

                bull_f1 = has_dir("B1_BandSig", w_trig, 1)
                bull_f2 = has_dir("B5_RSIDiv", w_trig, 1)
                bull_f3 = has_dir("B4_VSA", w_vsa, 1)
                bull_factors = int(bull_f1) + int(bull_f2) + int(bull_f3)

                bear_f1 = has_dir("B1_BandSig", w_trig, -1)
                bear_f2 = has_dir("B5_RSIDiv", w_trig, -1)
                bear_f3 = has_dir("B4_VSA", w_vsa, -1)
                bear_factors = int(bear_f1) + int(bear_f2) + int(bear_f3)

                dir_sig = 0
                ov_used = False

                # 1. Standard Trend-Following (V0 Baseline)
                if c[st] > e233 and bull_zone and bull_factors >= 1:
                    dir_sig = 1
                elif c[st] < e233 and bear_zone and bear_factors >= 1:
                    dir_sig = -1

                # 2. HTF Major Reversal Override (V1, V2, V3)
                if dir_sig == 0 and variant in ("V1", "V2", "V3"):
                    # Bullish Override (unter EMA233)
                    if c[st] < e233 and not long_override_cooldown and bull_zone and bull_factors >= 2:
                        if variant == "V1":
                            if c[st] > e50:
                                dir_sig = 1
                                ov_used = True
                        else:  # V2 / V3 strict
                            if (
                                bull_f2  # Divergenz Pflicht
                                and c[st] > e50
                                and (e50 - e50_prev5) >= 0.0
                                and (sh_st is not None and c[st] > sh_st)
                            ):
                                dir_sig = 1
                                ov_used = True

                    # Bearish Override (ueber EMA233)
                    elif c[st] > e233 and not short_override_cooldown and bear_zone and bear_factors >= 2:
                        if variant == "V1":
                            if c[st] < e50:
                                dir_sig = -1
                                ov_used = True
                        else:  # V2 / V3 strict
                            if (
                                bear_f2  # Divergenz Pflicht
                                and c[st] < e50
                                and (e50 - e50_prev5) <= 0.0
                                and (sl_st is not None and c[st] < sl_st)
                            ):
                                dir_sig = -1
                                ov_used = True

                if dir_sig != 0 and o_p > 0:
                    pos_dir = dir_sig
                    is_override_pos = ov_used
                    scaled_up = False
                    pos_risk_mult = 0.5 if (variant == "V3" and ov_used) else 1.0
                    if ov_used and dir_sig == 1:
                        long_override_cooldown = True
                    if ov_used and dir_sig == -1:
                        short_override_cooldown = True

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

    return summarize_trades(trades)


def summarize_trades(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    trades_sorted = sorted(trades, key=lambda x: x["ts"])
    r_list = [x["r"] for x in trades_sorted]
    m = len(r_list)
    if m == 0:
        return {"trades": 0, "overrides": 0, "wr": 0.0, "exp_r": 0.0, "pf": 0.0, "total_r": 0.0, "max_dd_r": 0.0}
    wins = [r for r in r_list if r > 0]
    losses = [r for r in r_list if r < 0]
    gw, gl = sum(wins), -sum(losses)
    pf = (gw / gl) if gl > 1e-12 else 99.0
    eq = peak = max_dd = 0.0
    for r in r_list:
        eq += r
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > max_dd:
            max_dd = dd
    return {
        "trades": m,
        "overrides": sum(1 for x in trades_sorted if x["override"]),
        "wr": round(len(wins) / m * 100.0, 1),
        "exp_r": round(sum(r_list) / m, 3),
        "pf": round(pf, 3),
        "total_r": round(sum(r_list), 2),
        "max_dd_r": round(max_dd, 2),
    }


def main() -> None:
    etf_bars: Dict[str, List[Dict[str, Any]]] = {}
    etf_sigs: Dict[str, Dict[str, List[int]]] = {}
    for sym in ETF_UNIVERSE:
        bars = load_bars(AUDIT_CACHE_DIR / f"{sym}_1d.json", max_ts=ETF_VAL_END)
        etf_bars[sym] = bars
        etf_sigs[sym] = compute_causal_block_signals(bars)

    crypto_bars: Dict[str, List[Dict[str, Any]]] = {}
    crypto_sigs: Dict[str, Dict[str, List[int]]] = {}
    for sym in CRYPTO_UNIVERSE:
        bars = load_bars(BT_CACHE_DIR / f"binance_{sym}_1d.json", max_ts=CRYPTO_VAL_END)
        crypto_bars[sym] = bars
        crypto_sigs[sym] = compute_causal_block_signals(bars)

    variants = ["V0", "V1", "V2", "V3"]
    report: Dict[str, Any] = {"etf_1d": {}, "crypto_1d": {}, "combined": {}}

    print("=== ETF 1D (IS: 2008-2016 | VAL: 2017-2021 | Holdout >= 2022 LOCKED) ===")
    for v in variants:
        r_is = simulate_variant(etf_bars, etf_sigs, v, ETF_IS_START, ETF_IS_END, 0.001)
        r_val = simulate_variant(etf_bars, etf_sigs, v, ETF_VAL_START, ETF_VAL_END, 0.001)
        r_all = simulate_variant(etf_bars, etf_sigs, v, ETF_IS_START, ETF_VAL_END, 0.001)
        report["etf_1d"][v] = {"is": r_is, "val": r_val, "is_val": r_all}
        print(f"{v} | IS: {r_is} | VAL: {r_val} | ALL: {r_all}")

    print("\n=== CRYPTO 1D (IS: 2018-2020 | VAL: 2021-2022 | Holdout >= 2023 LOCKED) ===")
    for v in variants:
        r_is = simulate_variant(crypto_bars, crypto_sigs, v, CRYPTO_IS_START, CRYPTO_IS_END, 0.002)
        r_val = simulate_variant(crypto_bars, crypto_sigs, v, CRYPTO_VAL_START, CRYPTO_VAL_END, 0.002)
        r_all = simulate_variant(crypto_bars, crypto_sigs, v, CRYPTO_IS_START, CRYPTO_VAL_END, 0.002)
        report["crypto_1d"][v] = {"is": r_is, "val": r_val, "is_val": r_all}
        print(f"{v} | IS: {r_is} | VAL: {r_val} | ALL: {r_all}")

    out_path = AUDIT_CACHE_DIR / "htf_reversal_is_val_report.json"
    with open(out_path, "w") as f:
        json.dump(report, f, indent=2)
    print(f"\nReport gespeichert: {out_path}")


if __name__ == "__main__":
    main()
