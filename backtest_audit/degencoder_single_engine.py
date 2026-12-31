#!/usr/bin/env python3
"""
backtest_audit/degencoder_single_engine.py
==========================================
Self-contained, strictly causal (float64, fastmath=False) engine for testing all
14 fine-grained degencoder & chart-setup single indicators across arbitrary OHLCV series.

- Zero external dependencies beyond numpy (optional numba acceleration on Colab).
- Provides both pure-Python and Numba-compiled kernels so unit tests can assert exact parity.
- Strict bar-by-bar causality: signal at Close(t) uses only bars 0..t, entry executes at Open(t+1),
  intrabar SL is checked BEFORE TP2/TP1, gap-aware stop fills, and open trades at window end
  are closed Mark-to-Market.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Tuple

import numpy as np

try:
    from numba import njit
    HAS_NUMBA = True
except ImportError:
    HAS_NUMBA = False

    def njit(*args, **kwargs):  # type: ignore[misc]
        def _wrap(fn):
            return fn
        return _wrap


INDICATOR_NAMES: List[str] = [
    "DGC_BuySellArea",       # 0
    "DGC_GoodBuySell",       # 1
    "DGC_GoodBuySell_ExNTZ", # 2
    "DGC_NoTradeZone",       # 3
    "DGC_AlignmentEnds",     # 4
    "DGC_ChaosBandBreak",    # 5
    "DGC_InstPocket",        # 6
    "DGC_OB_All",            # 7
    "DGC_OB_GradeA_Sweep",   # 8
    "DGC_FVG",               # 9
    "DGC_VSA_Climax",        # 10
    "DGC_VSA_NoSupply",      # 11
    "COMP_RSIDiv",           # 12
    "COMP_GoldenPocket",     # 13
]

INDICATOR_LABELS: Dict[str, str] = {
    "DGC_BuySellArea": "DGC: Buy / Sell Area (RFE ±1.618σ)",
    "DGC_GoodBuySell": "DGC: Good Buy / Sell (Reversal)",
    "DGC_GoodBuySell_ExNTZ": "DGC: Good Buy / Sell (Ex-NTZ)",
    "DGC_NoTradeZone": "DGC: No Trade Zone (Kontrolle)",
    "DGC_AlignmentEnds": "DGC: Alignment Ends (WMA233 Cross)",
    "DGC_ChaosBandBreak": "DGC: Chaos Band Extreme (t-1)",
    "DGC_InstPocket": "DGC: Institutional Pocket",
    "DGC_OB_All": "DGC OB (Retro): Alle Grade",
    "DGC_OB_GradeA_Sweep": "DGC OB (Retro): Grad A + Sweep",
    "DGC_FVG": "DGC FVGs (1-Tick Wick Rule)",
    "DGC_VSA_Climax": "VSA Wyckoff: Climax (≥1.8×)",
    "DGC_VSA_NoSupply": "VSA Wyckoff: No Supply (≤0.8×)",
    "COMP_RSIDiv": "Companion: RSI(14) Divergenz",
    "COMP_GoldenPocket": "Companion: Golden Pocket (0.618–0.65)",
}

INDICATOR_COUNT = len(INDICATOR_NAMES)
WARMUP_BARS = 233
MIN_SERIES_LEN = 260
RFE_LEN = 233
RFE_MULT = 1.618


def _compute_base_and_signals_impl(
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray]:
    """
    Pure loop kernel (compiled by Numba when available).
    Returns:
      sigs:  int8 array of shape (14, n) with values in {-1, 0, +1}; 0 for t < 233.
      atr14: float64 array of shape (n,) with Wilder ATR(14) (NaN for t < 14).
    """
    n = c.shape[0]
    sigs = np.zeros((14, n), dtype=np.int8)
    atr14 = np.full(n, np.nan, dtype=np.float64)
    if n < 235:
        return sigs, atr14

    # 1. True Range & Wilder ATR(14) — seed at index 14 as mean(tr[1..14])
    tr = np.empty(n, dtype=np.float64)
    tr[0] = h[0] - l[0]
    for i in range(1, n):
        hl = h[i] - l[i]
        hc = abs(h[i] - c[i - 1])
        lc = abs(l[i] - c[i - 1])
        m = hl if hl >= hc else hc
        tr[i] = m if m >= lc else lc

    s_tr = 0.0
    for i in range(1, 15):
        s_tr += tr[i]
    atr14[14] = s_tr / 14.0
    for i in range(15, n):
        atr14[i] = (atr14[i - 1] * 13.0 + tr[i]) / 14.0

    # 2. Quantum Chaos Bands (Donchian 5 ± 1.8 * ATR14), valid from t = 14
    upper_chaos = np.full(n, np.nan, dtype=np.float64)
    lower_chaos = np.full(n, np.nan, dtype=np.float64)
    for i in range(14, n):
        st = i - 4
        if st < 0:
            st = 0
        hi_w = h[st]
        lo_w = l[st]
        for k in range(st + 1, i + 1):
            if h[k] > hi_w:
                hi_w = h[k]
            if l[k] < lo_w:
                lo_w = l[k]
        a = atr14[i]
        upper_chaos[i] = hi_w + 1.8 * a
        lower_chaos[i] = lo_w - 1.8 * a

    # 3. RFE WMA(233) — O(N) sliding with exact periodic recompute every 2000 bars
    rfe_basis = np.full(n, np.nan, dtype=np.float64)
    denom = float(RFE_LEN * (RFE_LEN + 1)) * 0.5
    s_lin = 0.0
    s_w = 0.0
    for k in range(RFE_LEN):
        val = c[k]
        s_lin += val
        s_w += val * float(k + 1)
    rfe_basis[RFE_LEN - 1] = s_w / denom
    for i in range(RFE_LEN, n):
        if (i - (RFE_LEN - 1)) % 2000 == 0:
            s_lin = 0.0
            s_w = 0.0
            base_idx = i - RFE_LEN + 1
            for k in range(RFE_LEN):
                val = c[base_idx + k]
                s_lin += val
                s_w += val * float(k + 1)
        else:
            x_new = c[i]
            x_old = c[i - RFE_LEN]
            s_w = s_w - s_lin + float(RFE_LEN) * x_new
            s_lin = s_lin - x_old + x_new
        rfe_basis[i] = s_w / denom

    # 4. RFE population StDev(233) (ddof=0) — anchored sliding with recompute every 1000 bars
    rfe_upper = np.full(n, np.nan, dtype=np.float64)
    rfe_lower = np.full(n, np.nan, dtype=np.float64)
    anchor = c[RFE_LEN - 1]
    d1 = 0.0
    d2 = 0.0
    for k in range(RFE_LEN):
        df = c[k] - anchor
        d1 += df
        d2 += df * df
    inv_len = 1.0 / float(RFE_LEN)
    var = d2 * inv_len - (d1 * inv_len) ** 2
    if var < 0.0:
        var = 0.0
    sd = math.sqrt(var)
    rb = rfe_basis[RFE_LEN - 1]
    rfe_upper[RFE_LEN - 1] = rb + RFE_MULT * sd
    rfe_lower[RFE_LEN - 1] = rb - RFE_MULT * sd
    for i in range(RFE_LEN, n):
        if (i - (RFE_LEN - 1)) % 1000 == 0:
            anchor = c[i]
            d1 = 0.0
            d2 = 0.0
            base_idx = i - RFE_LEN + 1
            for k in range(RFE_LEN):
                df = c[base_idx + k] - anchor
                d1 += df
                d2 += df * df
        else:
            df_new = c[i] - anchor
            df_old = c[i - RFE_LEN] - anchor
            d1 += df_new - df_old
            d2 += df_new * df_new - df_old * df_old
        var = d2 * inv_len - (d1 * inv_len) ** 2
        if var < 0.0:
            var = 0.0
        sd = math.sqrt(var)
        rb = rfe_basis[i]
        rfe_upper[i] = rb + RFE_MULT * sd
        rfe_lower[i] = rb - RFE_MULT * sd

    # 5. Volume SMA(20)
    vol_sma20 = np.full(n, np.nan, dtype=np.float64)
    vsum = 0.0
    for i in range(20):
        vsum += v[i]
    vol_sma20[19] = vsum / 20.0
    for i in range(20, n):
        vsum += v[i] - v[i - 20]
        vol_sma20[i] = vsum / 20.0

    # 6. Wilder RSI(14) — valid from t = 14
    rsi14 = np.full(n, np.nan, dtype=np.float64)
    gains = 0.0
    losses = 0.0
    for i in range(1, 15):
        diff = c[i] - c[i - 1]
        if diff > 0.0:
            gains += diff
        else:
            losses += -diff
    ag = gains / 14.0
    al = losses / 14.0
    rsi14[14] = 100.0 if al == 0.0 else (100.0 - 100.0 / (1.0 + ag / al))
    for i in range(15, n):
        diff = c[i] - c[i - 1]
        g = diff if diff > 0.0 else 0.0
        ls = -diff if diff < 0.0 else 0.0
        ag = (ag * 13.0 + g) / 14.0
        al = (al * 13.0 + ls) / 14.0
        rsi14[i] = 100.0 if al == 0.0 else (100.0 - 100.0 / (1.0 + ag / al))

    # Fixed-size causal zone buffers for Order Blocks (max 20 per side)
    OB_CAP = 20
    bull_ob_bot = np.zeros(OB_CAP, dtype=np.float64)
    bull_ob_top = np.zeros(OB_CAP, dtype=np.float64)
    bull_ob_ret = np.zeros(OB_CAP, dtype=np.int32)
    bull_ob_gra = np.zeros(OB_CAP, dtype=np.int8)
    n_bull_ob = 0

    bear_ob_bot = np.zeros(OB_CAP, dtype=np.float64)
    bear_ob_top = np.zeros(OB_CAP, dtype=np.float64)
    bear_ob_ret = np.zeros(OB_CAP, dtype=np.int32)
    bear_ob_gra = np.zeros(OB_CAP, dtype=np.int8)
    n_bear_ob = 0

    # Fixed-size causal zone buffers for FVGs (max 5 per side)
    FVG_CAP = 5
    bull_fvg_bot = np.zeros(FVG_CAP, dtype=np.float64)
    bull_fvg_top = np.zeros(FVG_CAP, dtype=np.float64)
    n_bull_fvg = 0

    bear_fvg_bot = np.zeros(FVG_CAP, dtype=np.float64)
    bear_fvg_top = np.zeros(FVG_CAP, dtype=np.float64)
    n_bear_fvg = 0

    # Causal 5-bar fractal swing state (for RSI Div & Golden Pocket)
    has_last_lo = False
    has_prev_lo = False
    last_lo_idx = -1
    last_lo_p = 0.0
    last_lo_rsi = 0.0
    prev_lo_p = 0.0
    prev_lo_rsi = 0.0

    has_last_hi = False
    has_prev_hi = False
    last_hi_idx = -1
    last_hi_p = 0.0
    last_hi_rsi = 0.0
    prev_hi_p = 0.0
    prev_hi_rsi = 0.0

    # Main causal bar-by-bar loop (runs from t=2 so OB/FVG/Swing state is populated before t=233)
    for t in range(2, n):
        ot = o[t]
        ht = h[t]
        lt = l[t]
        ct = c[t]
        vt = v[t]
        emit = t >= WARMUP_BARS

        # --- Update & test active FVGs (1-tick wick removal rule) ---
        bull_fvg_hit = False
        w = 0
        for j in range(n_bull_fvg):
            fb = bull_fvg_bot[j]
            ft = bull_fvg_top[j]
            if lt <= ft:
                # 1-tick wick into zone -> filled & removed immediately
                if ct >= fb:
                    bull_fvg_hit = True
            else:
                bull_fvg_bot[w] = fb
                bull_fvg_top[w] = ft
                w += 1
        n_bull_fvg = w

        bear_fvg_hit = False
        w = 0
        for j in range(n_bear_fvg):
            fb = bear_fvg_bot[j]
            ft = bear_fvg_top[j]
            if ht >= fb:
                if ct <= ft:
                    bear_fvg_hit = True
            else:
                bear_fvg_bot[w] = fb
                bear_fvg_top[w] = ft
                w += 1
        n_bear_fvg = w

        if emit:
            if bull_fvg_hit and not bear_fvg_hit:
                sigs[9, t] = 1
            elif bear_fvg_hit and not bull_fvg_hit:
                sigs[9, t] = -1

        # Append newly confirmed FVGs completing at bar t
        if h[t - 2] < lt:
            if n_bull_fvg == FVG_CAP:
                for j in range(FVG_CAP - 1):
                    bull_fvg_bot[j] = bull_fvg_bot[j + 1]
                    bull_fvg_top[j] = bull_fvg_top[j + 1]
                n_bull_fvg = FVG_CAP - 1
            bull_fvg_bot[n_bull_fvg] = h[t - 2]
            bull_fvg_top[n_bull_fvg] = lt
            n_bull_fvg += 1

        if l[t - 2] > ht:
            if n_bear_fvg == FVG_CAP:
                for j in range(FVG_CAP - 1):
                    bear_fvg_bot[j] = bear_fvg_bot[j + 1]
                    bear_fvg_top[j] = bear_fvg_top[j + 1]
                n_bear_fvg = FVG_CAP - 1
            bear_fvg_bot[n_bear_fvg] = ht
            bear_fvg_top[n_bear_fvg] = l[t - 2]
            n_bear_fvg += 1

        # --- Update & test active Order Blocks (max 20 per side) ---
        bull_ob_hit = False
        bull_ob_a_hit = False
        w = 0
        for j in range(n_bull_ob):
            ob_b = bull_ob_bot[j]
            ob_t = bull_ob_top[j]
            ob_r = bull_ob_ret[j]
            ob_a = bull_ob_gra[j]
            if ct < ob_b:
                continue  # invalidated
            if lt <= ob_t and ht >= ob_b and ob_r < 3:
                ob_r += 1
                if ct >= ob_b:
                    bull_ob_hit = True
                    if ob_a == 1:
                        bull_ob_a_hit = True
            bull_ob_bot[w] = ob_b
            bull_ob_top[w] = ob_t
            bull_ob_ret[w] = ob_r
            bull_ob_gra[w] = ob_a
            w += 1
        n_bull_ob = w

        bear_ob_hit = False
        bear_ob_a_hit = False
        w = 0
        for j in range(n_bear_ob):
            ob_b = bear_ob_bot[j]
            ob_t = bear_ob_top[j]
            ob_r = bear_ob_ret[j]
            ob_a = bear_ob_gra[j]
            if ct > ob_t:
                continue  # invalidated
            if ht >= ob_b and lt <= ob_t and ob_r < 3:
                ob_r += 1
                if ct <= ob_t:
                    bear_ob_hit = True
                    if ob_a == 1:
                        bear_ob_a_hit = True
            bear_ob_bot[w] = ob_b
            bear_ob_top[w] = ob_t
            bear_ob_ret[w] = ob_r
            bear_ob_gra[w] = ob_a
            w += 1
        n_bear_ob = w

        if emit:
            if bull_ob_hit and not bear_ob_hit:
                sigs[7, t] = 1
            elif bear_ob_hit and not bull_ob_hit:
                sigs[7, t] = -1
            elif bull_ob_hit and bear_ob_hit:
                sigs[7, t] = 1 if ct > ot else (-1 if ct < ot else 0)

            if bull_ob_a_hit and not bear_ob_a_hit:
                sigs[8, t] = 1
            elif bear_ob_a_hit and not bull_ob_a_hit:
                sigs[8, t] = -1
            elif bull_ob_a_hit and bear_ob_a_hit:
                sigs[8, t] = 1 if ct > ot else (-1 if ct < ot else 0)

        # Detect newly confirmed OB completing at bar t (ob_i = t - 5)
        if t >= 20:
            ob_i = t - 5
            a_ob = atr14[ob_i]
            if not math.isnan(a_ob):
                if c[ob_i] < o[ob_i]:
                    all_bull = True
                    max_fh = h[ob_i + 1]
                    for k in range(ob_i + 1, t + 1):
                        if c[k] <= o[k]:
                            all_bull = False
                            break
                        if h[k] > max_fh:
                            max_fh = h[k]
                    if all_bull:
                        sw_start = ob_i - 20
                        if sw_start < 0:
                            sw_start = 0
                        min_pl = l[sw_start]
                        for k in range(sw_start + 1, ob_i):
                            if l[k] < min_pl:
                                min_pl = l[k]
                        is_sw = l[ob_i] < min_pl
                        disp = max_fh - l[ob_i]
                        gra = 1 if (is_sw and disp >= 2.0 * a_ob) else 0
                        nb_top = o[ob_i] if o[ob_i] >= c[ob_i] else c[ob_i]
                        nb_bot = l[ob_i]
                        if n_bull_ob == OB_CAP:
                            for j in range(OB_CAP - 1):
                                bull_ob_bot[j] = bull_ob_bot[j + 1]
                                bull_ob_top[j] = bull_ob_top[j + 1]
                                bull_ob_ret[j] = bull_ob_ret[j + 1]
                                bull_ob_gra[j] = bull_ob_gra[j + 1]
                            n_bull_ob = OB_CAP - 1
                        bull_ob_bot[n_bull_ob] = nb_bot
                        bull_ob_top[n_bull_ob] = nb_top
                        bull_ob_ret[n_bull_ob] = 0
                        bull_ob_gra[n_bull_ob] = gra
                        n_bull_ob += 1

                elif c[ob_i] > o[ob_i]:
                    all_bear = True
                    min_fl = l[ob_i + 1]
                    for k in range(ob_i + 1, t + 1):
                        if c[k] >= o[k]:
                            all_bear = False
                            break
                        if l[k] < min_fl:
                            min_fl = l[k]
                    if all_bear:
                        sw_start = ob_i - 20
                        if sw_start < 0:
                            sw_start = 0
                        max_ph = h[sw_start]
                        for k in range(sw_start + 1, ob_i):
                            if h[k] > max_ph:
                                max_ph = h[k]
                        is_sw = h[ob_i] > max_ph
                        disp = h[ob_i] - min_fl
                        gra = 1 if (is_sw and disp >= 2.0 * a_ob) else 0
                        nb_top = h[ob_i]
                        nb_bot = o[ob_i] if o[ob_i] <= c[ob_i] else c[ob_i]
                        if n_bear_ob == OB_CAP:
                            for j in range(OB_CAP - 1):
                                bear_ob_bot[j] = bear_ob_bot[j + 1]
                                bear_ob_top[j] = bear_ob_top[j + 1]
                                bear_ob_ret[j] = bear_ob_ret[j + 1]
                                bear_ob_gra[j] = bear_ob_gra[j + 1]
                            n_bear_ob = OB_CAP - 1
                        bear_ob_bot[n_bear_ob] = nb_bot
                        bear_ob_top[n_bear_ob] = nb_top
                        bear_ob_ret[n_bear_ob] = 0
                        bear_ob_gra[n_bear_ob] = gra
                        n_bear_ob += 1

        # --- Causal 5-bar fractal swings (for RSI Div & Golden Pocket) ---
        if t >= 18:
            piv = t - 2
            rp = rsi14[piv]
            if not math.isnan(rp):
                min_w = l[t - 4]
                max_w = h[t - 4]
                for k in range(t - 3, t + 1):
                    if l[k] < min_w:
                        min_w = l[k]
                    if h[k] > max_w:
                        max_w = h[k]
                new_lo = False
                new_hi = False
                if l[piv] <= min_w:
                    has_prev_lo = has_last_lo
                    prev_lo_p = last_lo_p
                    prev_lo_rsi = last_lo_rsi
                    has_last_lo = True
                    last_lo_idx = piv
                    last_lo_p = l[piv]
                    last_lo_rsi = rp
                    new_lo = True
                if h[piv] >= max_w:
                    has_prev_hi = has_last_hi
                    prev_hi_p = last_hi_p
                    prev_hi_rsi = last_hi_rsi
                    has_last_hi = True
                    last_hi_idx = piv
                    last_hi_p = h[piv]
                    last_hi_rsi = rp
                    new_hi = True

                if emit:
                    bull_div = new_lo and has_prev_lo and (last_lo_p < prev_lo_p) and (last_lo_rsi > prev_lo_rsi)
                    bear_div = new_hi and has_prev_hi and (last_hi_p > prev_hi_p) and (last_hi_rsi < prev_hi_rsi)
                    if bull_div and not bear_div:
                        sigs[12, t] = 1
                    elif bear_div and not bull_div:
                        sigs[12, t] = -1

        if not emit:
            continue

        # --- Golden Pocket (13) ---
        if has_last_lo and has_last_hi and last_hi_p > last_lo_p:
            span = last_hi_p - last_lo_p
            if last_hi_idx > last_lo_idx:
                gp_top = last_hi_p - 0.618 * span
                gp_bot = last_hi_p - 0.650 * span
                if gp_bot * 0.995 <= ct <= gp_top * 1.005:
                    sigs[13, t] = 1
            elif last_lo_idx > last_hi_idx:
                gp_bot = last_lo_p + 0.618 * span
                gp_top = last_lo_p + 0.650 * span
                if gp_bot * 0.995 <= ct <= gp_top * 1.005:
                    sigs[13, t] = -1

        rf_b = rfe_basis[t]
        rf_u = rfe_upper[t]
        rf_l = rfe_lower[t]
        rf_bp = rfe_basis[t - 1]
        if math.isnan(rf_b) or math.isnan(rf_u) or math.isnan(rf_l):
            continue

        # 0: DGC_BuySellArea
        buy_area = (lt < rf_l) and (h[t - 1] > rf_l)
        sell_area = (ht > rf_u) and (l[t - 1] < rf_u)
        if buy_area and not sell_area:
            sigs[0, t] = 1
        elif sell_area and not buy_area:
            sigs[0, t] = -1

        # 3: DGC_NoTradeZone
        ntz = ((lt < rf_b) and (h[t - 1] > rf_b)) or ((ht > rf_b) and (l[t - 1] < rf_b))
        if ntz:
            if ct > ot:
                sigs[3, t] = 1
            elif ct < ot:
                sigs[3, t] = -1

        # 1: DGC_GoodBuySell & 2: DGC_GoodBuySell_ExNTZ
        gb = (lt < l[t - 1] or lt < rf_l) and (ct > ot) and (ct > c[t - 1]) and (ct < rf_b)
        gs = (ht > h[t - 1] or ht > rf_u) and (ct < ot) and (ct < c[t - 1]) and (ct > rf_b)
        if gb and not gs:
            sigs[1, t] = 1
            if not ntz:
                sigs[2, t] = 1
        elif gs and not gb:
            sigs[1, t] = -1
            if not ntz:
                sigs[2, t] = -1

        # 4: DGC_AlignmentEnds (WMA233 cross)
        if not math.isnan(rf_bp):
            bear_end = (c[t - 1] < rf_bp) and (ct > rf_b)
            bull_end = (c[t - 1] > rf_bp) and (ct < rf_b)
            if bear_end and not bull_end:
                sigs[4, t] = 1
            elif bull_end and not bear_end:
                sigs[4, t] = -1

        # 5: DGC_ChaosBandBreak (t-1 band to avoid tautology)
        lc_prev = lower_chaos[t - 1]
        uc_prev = upper_chaos[t - 1]
        if not math.isnan(lc_prev) and not math.isnan(uc_prev):
            lo_brk = lt <= lc_prev
            hi_brk = ht >= uc_prev
            if lo_brk and not hi_brk:
                sigs[5, t] = 1
            elif hi_brk and not lo_brk:
                sigs[5, t] = -1

        # 6: DGC_InstPocket
        lc_cur = lower_chaos[t]
        uc_cur = upper_chaos[t]
        if not math.isnan(lc_cur) and not math.isnan(uc_cur):
            bp = (lc_cur < rf_l) and (lt < rf_l) and (ct > ot)
            sp = (uc_cur > rf_u) and (ht > rf_u) and (ct < ot)
            if bp and not sp:
                sigs[6, t] = 1
            elif sp and not bp:
                sigs[6, t] = -1

        # 10: DGC_VSA_Climax & 11: DGC_VSA_NoSupply
        vs = vol_sma20[t]
        if (not math.isnan(vs)) and vs > 0.0 and vt > 0.0:
            ratio = vt / vs
            if ratio >= 1.8:
                rng = ht - lt
                if rng < 1e-12:
                    rng = 1e-12
                body_lo = ot if ot <= ct else ct
                body_hi = ot if ot >= ct else ct
                low_wick = (body_lo - lt) / rng
                up_wick = (ht - body_hi) / rng
                if ct > ot or low_wick > 0.5:
                    sigs[10, t] = 1
                elif ct < ot or up_wick > 0.5:
                    sigs[10, t] = -1
            elif ratio <= 0.8:
                if ct > rf_b and ct < c[t - 1]:
                    sigs[11, t] = 1
                elif ct < rf_b and ct > c[t - 1]:
                    sigs[11, t] = -1

    return sigs, atr14


def _simulate_window_impl(
    t_arr: np.ndarray,
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    atr14: np.ndarray,
    sig: np.ndarray,
    start_idx: int,
    end_idx: int,
    dir_filter: int,
    cost_rt: float,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Strictly causal single-position trade simulator over [start_idx, end_idx] (inclusive).
    - Signal on Close(t-1) (with t-1 >= start_idx) -> Entry at Open(t).
    - Stop-Loss = 2.0 * ATR14(t-1), active immediately on entry bar.
    - Intrabar order: SL (gap-aware) -> TP2 (3.0R) -> TP1 (1.5R: 50% + BE + 2.0*ATR14 trail).
    - Open position at end_idx is closed Mark-to-Market at Close(end_idx).
    Returns compact arrays (entry_days, net_r_1x, net_r_2x).
    """
    if start_idx < 234:
        start_idx = 234
    max_trades = end_idx - start_idx + 2
    if max_trades <= 0 or end_idx <= start_idx:
        return (
            np.empty(0, dtype=np.int64),
            np.empty(0, dtype=np.float64),
            np.empty(0, dtype=np.float64),
        )

    out_days = np.empty(max_trades, dtype=np.int64)
    out_r1 = np.empty(max_trades, dtype=np.float64)
    out_r2 = np.empty(max_trades, dtype=np.float64)
    cnt = 0

    pos_dir = 0
    entry_p = 0.0
    sl = 0.0
    tp1 = 0.0
    tp2 = 0.0
    init_risk = 0.0
    tp1_done = False
    entry_day = np.int64(0)

    for t in range(start_idx, end_idx + 1):
        op = o[t]
        hp = h[t]
        lp = l[t]
        a = atr14[t]

        # 1. If flat, check signal from Close(t-1) within this window
        if pos_dir == 0 and t > start_idx:
            s_prev = int(sig[t - 1])
            if s_prev != 0 and (dir_filter == 0 or s_prev == dir_filter):
                a_sig = atr14[t - 1]
                if (not math.isnan(a_sig)) and a_sig > 0.0 and op > 0.0:
                    init_risk_cand = 2.0 * a_sig
                    min_risk = 8.0 * cost_rt * op
                    floor_risk = 1e-4 * op
                    if floor_risk > min_risk:
                        min_risk = floor_risk
                    if init_risk_cand >= min_risk:
                        pos_dir = s_prev
                        entry_p = op
                        entry_day = t_arr[t] // np.int64(86400)
                        init_risk = init_risk_cand
                        tp1_done = False
                        if pos_dir == 1:
                            sl = entry_p - init_risk
                            tp1 = entry_p + 1.5 * init_risk
                            tp2 = entry_p + 3.0 * init_risk
                        else:
                            sl = entry_p + init_risk
                            tp1 = entry_p - 1.5 * init_risk
                            tp2 = entry_p - 3.0 * init_risk

        # 2. If in position, evaluate bar t conservatively (SL active on entry bar!)
        if pos_dir == 1:
            if lp <= sl:
                fill = op if op < sl else sl
                rem_r = (fill - entry_p) / init_risk
                gross_r = (0.75 + 0.5 * rem_r) if tp1_done else rem_r
                cost_r = (entry_p * cost_rt) / init_risk
                out_days[cnt] = entry_day
                out_r1[cnt] = gross_r - cost_r
                out_r2[cnt] = gross_r - 2.0 * cost_r
                cnt += 1
                pos_dir = 0
            elif hp >= tp2:
                gross_r = 2.25 if tp1_done else 3.0
                cost_r = (entry_p * cost_rt) / init_risk
                out_days[cnt] = entry_day
                out_r1[cnt] = gross_r - cost_r
                out_r2[cnt] = gross_r - 2.0 * cost_r
                cnt += 1
                pos_dir = 0
            else:
                if (not tp1_done) and hp >= tp1:
                    tp1_done = True
                    if entry_p > sl:
                        sl = entry_p
                if tp1_done and (not math.isnan(a)) and a > 0.0:
                    trail = hp - 2.0 * a
                    if trail > sl:
                        sl = trail
        elif pos_dir == -1:
            if hp >= sl:
                fill = op if op > sl else sl
                rem_r = (entry_p - fill) / init_risk
                gross_r = (0.75 + 0.5 * rem_r) if tp1_done else rem_r
                cost_r = (entry_p * cost_rt) / init_risk
                out_days[cnt] = entry_day
                out_r1[cnt] = gross_r - cost_r
                out_r2[cnt] = gross_r - 2.0 * cost_r
                cnt += 1
                pos_dir = 0
            elif lp <= tp2:
                gross_r = 2.25 if tp1_done else 3.0
                cost_r = (entry_p * cost_rt) / init_risk
                out_days[cnt] = entry_day
                out_r1[cnt] = gross_r - cost_r
                out_r2[cnt] = gross_r - 2.0 * cost_r
                cnt += 1
                pos_dir = 0
            else:
                if (not tp1_done) and lp <= tp1:
                    tp1_done = True
                    if entry_p < sl:
                        sl = entry_p
                if tp1_done and (not math.isnan(a)) and a > 0.0:
                    trail = lp + 2.0 * a
                    if trail < sl:
                        sl = trail

    # 3. Close open position at window end Mark-to-Market
    if pos_dir != 0:
        cp = c[end_idx]
        if pos_dir == 1:
            rem_r = (cp - entry_p) / init_risk
        else:
            rem_r = (entry_p - cp) / init_risk
        gross_r = (0.75 + 0.5 * rem_r) if tp1_done else rem_r
        cost_r = (entry_p * cost_rt) / init_risk
        out_days[cnt] = entry_day
        out_r1[cnt] = gross_r - cost_r
        out_r2[cnt] = gross_r - 2.0 * cost_r
        cnt += 1

    return out_days[:cnt], out_r1[:cnt], out_r2[:cnt]


def _forward_event_arrays_impl(
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    sig: np.ndarray,
    start_idx: int,
    end_idx: int,
    dir_filter: int,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """
    Collects directional forward returns (%) from actionable entry Open(t+1) for k in (1, 3, 5, 10)
    plus MFE_5 (%) and MAE_5 (%) over [t+1 .. t+5] within [start_idx, end_idx].
    Missing horizons (near end_idx) are stored as NaN.
    """
    if start_idx < 233:
        start_idx = 233
    cap = end_idx - start_idx + 1
    if cap <= 0 or end_idx <= start_idx:
        empty = np.empty(0, dtype=np.float64)
        return empty, empty, empty, empty, empty, empty

    r1 = np.full(cap, np.nan, dtype=np.float64)
    r3 = np.full(cap, np.nan, dtype=np.float64)
    r5 = np.full(cap, np.nan, dtype=np.float64)
    r10 = np.full(cap, np.nan, dtype=np.float64)
    mfe5 = np.full(cap, np.nan, dtype=np.float64)
    mae5 = np.full(cap, np.nan, dtype=np.float64)
    cnt = 0

    for t in range(start_idx, end_idx):
        d = int(sig[t])
        if d == 0 or (dir_filter != 0 and d != dir_filter):
            continue
        ep = o[t + 1]
        if ep <= 0.0:
            continue
        fd = float(d)
        r1[cnt] = fd * (c[t + 1] - ep) / ep * 100.0
        if t + 3 <= end_idx:
            r3[cnt] = fd * (c[t + 3] - ep) / ep * 100.0
        if t + 5 <= end_idx:
            r5[cnt] = fd * (c[t + 5] - ep) / ep * 100.0
            mx = h[t + 1]
            mn = l[t + 1]
            for k in range(t + 2, t + 6):
                if h[k] > mx:
                    mx = h[k]
                if l[k] < mn:
                    mn = l[k]
            if d == 1:
                mf = (mx - ep) / ep * 100.0
                ma = (ep - mn) / ep * 100.0
            else:
                mf = (ep - mn) / ep * 100.0
                ma = (mx - ep) / ep * 100.0
            mfe5[cnt] = mf if mf > 0.0 else 0.0
            mae5[cnt] = ma if ma > 0.0 else 0.0
        if t + 10 <= end_idx:
            r10[cnt] = fd * (c[t + 10] - ep) / ep * 100.0
        cnt += 1

    return r1[:cnt], r3[:cnt], r5[:cnt], r10[:cnt], mfe5[:cnt], mae5[:cnt]


# Compiled versions (identical code paths)
_compute_base_and_signals_nb = njit(fastmath=False)(_compute_base_and_signals_impl) if HAS_NUMBA else _compute_base_and_signals_impl
_simulate_window_nb = njit(fastmath=False)(_simulate_window_impl) if HAS_NUMBA else _simulate_window_impl
_forward_event_arrays_nb = njit(fastmath=False)(_forward_event_arrays_impl) if HAS_NUMBA else _forward_event_arrays_impl


def compute_base_and_signals(
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
    use_numba: bool = True,
) -> Tuple[np.ndarray, np.ndarray]:
    o = np.ascontiguousarray(o, dtype=np.float64)
    h = np.ascontiguousarray(h, dtype=np.float64)
    l = np.ascontiguousarray(l, dtype=np.float64)
    c = np.ascontiguousarray(c, dtype=np.float64)
    v = np.ascontiguousarray(v, dtype=np.float64)
    fn = _compute_base_and_signals_nb if (use_numba and HAS_NUMBA) else _compute_base_and_signals_impl
    return fn(o, h, l, c, v)


def simulate_indicator_window(
    t_arr: np.ndarray,
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    atr14: np.ndarray,
    sig: np.ndarray,
    start_idx: int,
    end_idx: int,
    dir_filter: int,
    cost_rt: float,
    use_numba: bool = True,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    fn = _simulate_window_nb if (use_numba and HAS_NUMBA) else _simulate_window_impl
    return fn(
        np.ascontiguousarray(t_arr, dtype=np.int64),
        np.ascontiguousarray(o, dtype=np.float64),
        np.ascontiguousarray(h, dtype=np.float64),
        np.ascontiguousarray(l, dtype=np.float64),
        np.ascontiguousarray(c, dtype=np.float64),
        np.ascontiguousarray(atr14, dtype=np.float64),
        np.ascontiguousarray(sig, dtype=np.int8),
        int(start_idx),
        int(end_idx),
        int(dir_filter),
        float(cost_rt),
    )


def compute_forward_arrays(
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    sig: np.ndarray,
    start_idx: int,
    end_idx: int,
    dir_filter: int,
    use_numba: bool = True,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    fn = _forward_event_arrays_nb if (use_numba and HAS_NUMBA) else _forward_event_arrays_impl
    return fn(
        np.ascontiguousarray(o, dtype=np.float64),
        np.ascontiguousarray(h, dtype=np.float64),
        np.ascontiguousarray(l, dtype=np.float64),
        np.ascontiguousarray(c, dtype=np.float64),
        np.ascontiguousarray(sig, dtype=np.int8),
        int(start_idx),
        int(end_idx),
        int(dir_filter),
    )


def _clean_float(val: float, digits: int = 4) -> float:
    if not math.isfinite(val):
        return 0.0
    return round(float(val), digits)


def summarize_trades(
    entry_days: np.ndarray,
    r1: np.ndarray,
    r2: np.ndarray,
    compute_clustered: bool = True,
) -> Dict[str, Any]:
    """Computes clean JSON-safe trade metrics (no NaN/Inf) from compact trade arrays."""
    m = int(r1.shape[0])
    if m == 0:
        return {
            "trades": 0, "wr": 0.0, "pf": 0.0, "exp_r": 0.0, "exp_r_2x": 0.0,
            "total_r": 0.0, "max_dd_r": 0.0, "t_stat": 0.0, "t_clustered": 0.0, "p_val": 1.0,
        }

    wins = r1 > 0.0
    gw = float(np.sum(r1[wins]))
    gl = float(-np.sum(r1[r1 < 0.0]))
    if gl > 1e-12:
        pf = min(99.0, gw / gl)
    else:
        pf = 99.0 if gw > 0.0 else 0.0

    wr = float(np.sum(wins)) / float(m) * 100.0
    mean_r = float(np.mean(r1))
    mean_r2 = float(np.mean(r2))
    tot_r = float(np.sum(r1))

    # Max drawdown in R
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for val in r1:
        cum += float(val)
        if cum > peak:
            peak = cum
        dd = peak - cum
        if dd > max_dd:
            max_dd = dd

    t_stat = 0.0
    t_cl = 0.0
    p_val = 1.0
    if m >= 2:
        sd = float(np.std(r1, ddof=1))
        if sd > 1e-12:
            t_stat = mean_r / (sd / math.sqrt(float(m)))
        if compute_clustered:
            # Date-clustered t-statistic by entry day (handles simultaneous cross-asset signals)
            uniq_days, inv = np.unique(entry_days, return_inverse=True)
            g = int(uniq_days.shape[0])
            if g >= 5:
                diffs = r1 - mean_r
                cluster_sums = np.bincount(inv, weights=diffs)
                cl_var = float(np.sum(cluster_sums * cluster_sums))
                se_cl = math.sqrt((float(g) / float(g - 1)) * cl_var) / float(m)
                t_cl = (mean_r / se_cl) if se_cl > 1e-12 else 0.0
            else:
                t_cl = t_stat
            p_val = 0.5 * math.erfc(t_cl / math.sqrt(2.0))
        else:
            t_cl = t_stat
            p_val = 0.5 * math.erfc(t_stat / math.sqrt(2.0))

    return {
        "trades": m,
        "wr": _clean_float(wr, 1),
        "pf": _clean_float(pf, 3),
        "exp_r": _clean_float(mean_r, 4),
        "exp_r_2x": _clean_float(mean_r2, 4),
        "total_r": _clean_float(tot_r, 2),
        "max_dd_r": _clean_float(max_dd, 2),
        "t_stat": _clean_float(t_stat, 2),
        "t_clustered": _clean_float(t_cl, 2),
        "p_val": _clean_float(p_val, 6),
    }


def summarize_forward(
    r1: np.ndarray,
    r3: np.ndarray,
    r5: np.ndarray,
    r10: np.ndarray,
    mfe5: np.ndarray,
    mae5: np.ndarray,
) -> Dict[str, Any]:
    """Summarizes forward event-study arrays cleanly (no NaN/Inf)."""
    n_sig = int(r1.shape[0])
    if n_sig == 0:
        return {
            "n_sig": 0,
            "hit_1": 0.0, "hit_3": 0.0, "hit_5": 0.0, "hit_10": 0.0,
            "avg_ret_1": 0.0, "avg_ret_3": 0.0, "avg_ret_5": 0.0, "avg_ret_10": 0.0,
            "med_ret_5": 0.0, "avg_mfe_5": 0.0, "avg_mae_5": 0.0, "asym_5": 0.0,
        }

    def _stats(arr: np.ndarray) -> Tuple[float, float]:
        valid = arr[np.isfinite(arr)]
        if valid.shape[0] == 0:
            return 0.0, 0.0
        return float(np.mean(valid > 0.0) * 100.0), float(np.mean(valid))

    h1, a1 = _stats(r1)
    h3, a3 = _stats(r3)
    h5, a5 = _stats(r5)
    h10, a10 = _stats(r10)

    v_r5 = r5[np.isfinite(r5)]
    med5 = float(np.median(v_r5)) if v_r5.shape[0] > 0 else 0.0
    v_mf = mfe5[np.isfinite(mfe5)]
    v_ma = mae5[np.isfinite(mae5)]
    avg_mf = float(np.mean(v_mf)) if v_mf.shape[0] > 0 else 0.0
    avg_ma = float(np.mean(v_ma)) if v_ma.shape[0] > 0 else 0.0
    asym = min(99.0, avg_mf / avg_ma) if avg_ma > 1e-9 else (99.0 if avg_mf > 0.0 else 0.0)

    return {
        "n_sig": n_sig,
        "hit_1": _clean_float(h1, 1),
        "hit_3": _clean_float(h3, 1),
        "hit_5": _clean_float(h5, 1),
        "hit_10": _clean_float(h10, 1),
        "avg_ret_1": _clean_float(a1, 3),
        "avg_ret_3": _clean_float(a3, 3),
        "avg_ret_5": _clean_float(a5, 3),
        "avg_ret_10": _clean_float(a10, 3),
        "med_ret_5": _clean_float(med5, 3),
        "avg_mfe_5": _clean_float(avg_mf, 3),
        "avg_mae_5": _clean_float(avg_ma, 3),
        "asym_5": _clean_float(asym, 3),
    }


def apply_bh_fdr(rows: List[Dict[str, Any]], p_key: str = "p_val", q_key: str = "q_fdr") -> None:
    """In-place Benjamini-Hochberg FDR adjustment."""
    m = len(rows)
    if m == 0:
        return
    indexed = sorted(enumerate(rows), key=lambda x: float(x[1].get(p_key, 1.0)))
    prev_q = 1.0
    for rank_rev in range(m - 1, -1, -1):
        orig_i, row = indexed[rank_rev]
        rank = rank_rev + 1
        q = min(prev_q, float(row.get(p_key, 1.0)) * float(m) / float(rank))
        rows[orig_i][q_key] = _clean_float(q, 6)
        prev_q = q


def run_causality_and_parity_self_test(bars_list: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Runs both Rule-0 truncation causality test and Python-vs-Numba parity test
    on real OHLCV bars (must be len >= 360). Raises AssertionError on any violation.
    """
    assert len(bars_list) >= 360, "Self-test requires at least 360 bars"
    sample = bars_list[:360]
    t_arr = np.array([int(b["t"]) for b in sample], dtype=np.int64)
    o = np.array([float(b["o"]) for b in sample], dtype=np.float64)
    h = np.array([float(b["h"]) for b in sample], dtype=np.float64)
    l = np.array([float(b["l"]) for b in sample], dtype=np.float64)
    c = np.array([float(b["c"]) for b in sample], dtype=np.float64)
    v = np.array([float(b.get("v") or 0.0) for b in sample], dtype=np.float64)

    full_py, atr_py = compute_base_and_signals(o, h, l, c, v, use_numba=False)
    for t_cut in (260, 300, 340):
        tr_py, _ = compute_base_and_signals(o[: t_cut + 1], h[: t_cut + 1], l[: t_cut + 1], c[: t_cut + 1], v[: t_cut + 1], use_numba=False)
        for idx, name in enumerate(INDICATOR_NAMES):
            assert int(tr_py[idx, t_cut]) == int(full_py[idx, t_cut]), (
                f"Lookahead detected (Python) in {name} at bar {t_cut}"
            )

    max_atr_diff = 0.0
    max_r_diff = 0.0
    if HAS_NUMBA:
        full_nb, atr_nb = compute_base_and_signals(o, h, l, c, v, use_numba=True)
        assert np.array_equal(full_py, full_nb), "Signal mismatch between pure-Python and Numba!"
        valid = np.isfinite(atr_py) & np.isfinite(atr_nb)
        max_atr_diff = float(np.max(np.abs(atr_py[valid] - atr_nb[valid])))
        assert max_atr_diff < 1e-10, f"ATR parity mismatch: {max_atr_diff}"
        for idx in range(INDICATOR_COUNT):
            d_py, r1_py, r2_py = simulate_indicator_window(t_arr, o, h, l, c, atr_py, full_py[idx], 234, 359, 0, 0.0010, use_numba=False)
            d_nb, r1_nb, r2_nb = simulate_indicator_window(t_arr, o, h, l, c, atr_nb, full_nb[idx], 234, 359, 0, 0.0010, use_numba=True)
            assert np.array_equal(d_py, d_nb), f"Trade day mismatch in {INDICATOR_NAMES[idx]}"
            if r1_py.shape[0] > 0:
                rd = float(max(np.max(np.abs(r1_py - r1_nb)), np.max(np.abs(r2_py - r2_nb))))
                if rd > max_r_diff:
                    max_r_diff = rd
                assert rd < 1e-10, f"Trade R parity mismatch in {INDICATOR_NAMES[idx]}: {rd}"

    return {
        "has_numba": HAS_NUMBA,
        "causality_ok": True,
        "parity_ok": True,
        "max_atr_diff": max_atr_diff,
        "max_r_diff": max_r_diff,
    }
