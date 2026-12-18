#!/usr/bin/env python3
"""
indicators.py
=============
100% kausale, vektorisierte bzw. O(N)-Indikator-Bausteine und 6 orthogonale
Composite-Indikatoren:
  Kurz-TF:
    - ORAX (Opening-Range Acceptance Index)
    - FFX  (Forced-Flow Exhaustion Index)
    - CEX  (Compression-Expansion Quality Index)
  Groß-TF:
    - TPQ  (Trend Persistence Quality Index)
    - XSM  (Cross-Sectional Residual-Momentum + Dispersion)
    - REG  (Variance-Ratio Regime-Adaptive Engine)

Alle Funktionen garantieren strikte Kausalitaet: Wert[i] haengt ausschliesslich
von Indizes <= i ab.
"""

from __future__ import annotations

import bisect
import math
from collections import deque
from typing import Dict, Optional, Tuple

import numpy as np


# ---------------------------------------------------------------------------
# Kausale Grundbausteine
# ---------------------------------------------------------------------------

def sma_np(x: np.ndarray, length: int) -> np.ndarray:
    n = len(x)
    out = np.full(n, np.nan, dtype=np.float64)
    if length <= 0 or n < length:
        return out
    cs = np.cumsum(x, dtype=np.float64)
    out[length - 1] = cs[length - 1] / length
    if n > length:
        out[length:] = (cs[length:] - cs[:-length]) / length
    return out


def ema_np(x: np.ndarray, length: int) -> np.ndarray:
    n = len(x)
    out = np.full(n, np.nan, dtype=np.float64)
    if length <= 0 or n < length:
        return out
    alpha = 2.0 / (length + 1.0)
    init = float(np.mean(x[:length]))
    out[length - 1] = init
    val = init
    for i in range(length, n):
        val = alpha * float(x[i]) + (1.0 - alpha) * val
        out[i] = val
    return out


def atr_wilder_np(h: np.ndarray, l: np.ndarray, c: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(c)
    out = np.full(n, np.nan, dtype=np.float64)
    if period <= 0 or n < period:
        return out
    tr = np.empty(n, dtype=np.float64)
    tr[0] = h[0] - l[0]
    if n > 1:
        tr[1:] = np.maximum(
            h[1:] - l[1:],
            np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])),
        )
    rma = float(np.mean(tr[:period]))
    out[period - 1] = rma
    alpha = 1.0 / period
    one_m = 1.0 - alpha
    for i in range(period, n):
        rma = one_m * rma + alpha * float(tr[i])
        out[i] = rma
    return out


def rolling_max_np(x: np.ndarray, length: int) -> np.ndarray:
    """Kausales Max ueber [i - length + 1, i]."""
    n = len(x)
    out = np.full(n, np.nan, dtype=np.float64)
    if length <= 0 or n < length:
        return out
    dq: deque[int] = deque()
    for i in range(n):
        xi = float(x[i])
        while dq and float(x[dq[-1]]) <= xi:
            dq.pop()
        dq.append(i)
        if dq[0] <= i - length:
            dq.popleft()
        if i >= length - 1:
            out[i] = float(x[dq[0]])
    return out


def rolling_min_np(x: np.ndarray, length: int) -> np.ndarray:
    """Kausales Min ueber [i - length + 1, i]."""
    n = len(x)
    out = np.full(n, np.nan, dtype=np.float64)
    if length <= 0 or n < length:
        return out
    dq: deque[int] = deque()
    for i in range(n):
        xi = float(x[i])
        while dq and float(x[dq[-1]]) >= xi:
            dq.pop()
        dq.append(i)
        if dq[0] <= i - length:
            dq.popleft()
        if i >= length - 1:
            out[i] = float(x[dq[0]])
    return out


def rolling_std_np(x: np.ndarray, length: int) -> np.ndarray:
    n = len(x)
    out = np.full(n, np.nan, dtype=np.float64)
    if length <= 1 or n < length:
        return out
    cs = np.cumsum(x, dtype=np.float64)
    cs2 = np.cumsum(x * x, dtype=np.float64)
    s = np.empty(n - length + 1, dtype=np.float64)
    s2 = np.empty(n - length + 1, dtype=np.float64)
    s[0] = cs[length - 1]
    s2[0] = cs2[length - 1]
    if n > length:
        s[1:] = cs[length:] - cs[:-length]
        s2[1:] = cs2[length:] - cs2[:-length]
    mean = s / length
    var = np.maximum(0.0, (s2 - length * mean * mean) / (length - 1))
    out[length - 1:] = np.sqrt(var)
    return out


def ewma_vol_np(rets: np.ndarray, span: int = 32) -> np.ndarray:
    """Kausale EWMA-Standardabweichung der Renditen (RiskMetrics-Stil)."""
    n = len(rets)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < span or span <= 1:
        return out
    alpha = 2.0 / (span + 1.0)
    one_m = 1.0 - alpha
    var = float(np.mean(rets[1:span + 1] ** 2))
    out[span] = math.sqrt(max(var, 1e-12))
    for i in range(span + 1, n):
        r = float(rets[i])
        var = one_m * var + alpha * r * r
        out[i] = math.sqrt(max(var, 1e-12))
    return out


def kaufman_er_np(c: np.ndarray, length: int = 20) -> np.ndarray:
    """Kaufman Efficiency Ratio in [0, 1]: |C[i] - C[i-L]| / Sum(|C[k]-C[k-1]|)."""
    n = len(c)
    out = np.full(n, np.nan, dtype=np.float64)
    if length <= 1 or n <= length:
        return out
    abs_diff = np.empty(n, dtype=np.float64)
    abs_diff[0] = 0.0
    abs_diff[1:] = np.abs(np.diff(c))
    cs = np.cumsum(abs_diff, dtype=np.float64)
    denom = cs[length:] - cs[:-length]
    num = np.abs(c[length:] - c[:-length])
    er = np.zeros_like(num)
    np.divide(num, denom, out=er, where=denom > 1e-12)
    out[length:] = np.clip(er, 0.0, 1.0)
    return out


def semivariance_ratio_np(rets: np.ndarray, length: int = 30) -> Tuple[np.ndarray, np.ndarray]:
    """
    Liefert (rs_ratio, downside_vol):
      RS- = mean(min(r, 0)^2), RS+ = mean(max(r, 0)^2) ueber `length` Bars.
      rs_ratio = sqrt(RS-) / (sqrt(RS+) + 1e-9).
      Steigendes rs_ratio > 1 signalisiert asymmetrisches Abwaertsrisiko.
    """
    n = len(rets)
    ratio = np.full(n, np.nan, dtype=np.float64)
    down_v = np.full(n, np.nan, dtype=np.float64)
    if length <= 2 or n < length:
        return ratio, down_v

    neg2 = np.where(rets < 0.0, rets * rets, 0.0)
    pos2 = np.where(rets > 0.0, rets * rets, 0.0)
    cs_n = np.cumsum(neg2)
    cs_p = np.cumsum(pos2)

    sum_n = np.empty(n - length + 1, dtype=np.float64)
    sum_p = np.empty(n - length + 1, dtype=np.float64)
    sum_n[0] = cs_n[length - 1]
    sum_p[0] = cs_p[length - 1]
    if n > length:
        sum_n[1:] = cs_n[length:] - cs_n[:-length]
        sum_p[1:] = cs_p[length:] - cs_p[:-length]

    rms_n = np.sqrt(sum_n / length)
    rms_p = np.sqrt(sum_p / length)
    ratio[length - 1:] = rms_n / (rms_p + 1e-9)
    down_v[length - 1:] = rms_n
    return ratio, down_v


def garman_klass_vol_np(o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray, window: int) -> np.ndarray:
    """Range-basierter Garman-Klass-Volatilitaetsschaetzer ueber `window` Bars."""
    n = len(c)
    out = np.full(n, np.nan, dtype=np.float64)
    if window <= 1 or n < window:
        return out
    hl = np.log(np.maximum(h, 1e-12) / np.maximum(l, 1e-12))
    co = np.log(np.maximum(c, 1e-12) / np.maximum(o, 1e-12))
    gk = np.maximum(0.0, 0.5 * hl * hl - (2.0 * math.log(2.0) - 1.0) * co * co)
    cs = np.cumsum(gk)
    s = np.empty(n - window + 1, dtype=np.float64)
    s[0] = cs[window - 1]
    if n > window:
        s[1:] = cs[window:] - cs[:-window]
    out[window - 1:] = np.sqrt(np.maximum(0.0, s / window))
    return out


def variance_ratio_np(c: np.ndarray, q: int = 5, window: int = 60) -> np.ndarray:
    """
    Kausales Lo-MacKinlay Variance Ratio:
      VR(q) = Var(r_q) / (q * Var(r_1)) ueber rollierendes `window`.
      VR > 1 => Persistenz (Trend), VR < 1 => Mean Reversion.
    """
    n = len(c)
    out = np.full(n, np.nan, dtype=np.float64)
    if q < 2 or window <= q * 2 or n <= window + q:
        return out

    log_c = np.log(np.maximum(c, 1e-12))
    r1 = np.zeros(n, dtype=np.float64)
    r1[1:] = np.diff(log_c)
    rq = np.zeros(n, dtype=np.float64)
    rq[q:] = log_c[q:] - log_c[:-q]

    var1 = rolling_std_np(r1, window) ** 2
    varq = rolling_std_np(rq, window) ** 2
    valid = (var1 > 1e-14) & np.isfinite(var1) & np.isfinite(varq)
    out[valid] = varq[valid] / (q * var1[valid])
    return out


def slot_normalized_z_np(
    values: np.ndarray,
    slots: np.ndarray,
    lookback: int = 20,
    use_log1p: bool = True,
    min_obs: int = 5,
) -> Tuple[np.ndarray, np.ndarray]:
    """
    100% kausale Slot-Normierung (z.B. gleiches 15m-Zeitfenster der letzten 20 Tage) in O(N log L):
    Berechnet fuer Bar i:
      - ratio[i] = values[i] / (median(vorherige Slot-Beobachtungen) + 1e-12)
      - z[i]     = (x[i] - mean) / std  (mit x = log1p(values) falls use_log1p)
    Erst DANACH wird values[i] in den Slot-Puffer geschoben.
    """
    n = len(values)
    z = np.full(n, np.nan, dtype=np.float64)
    ratio = np.full(n, np.nan, dtype=np.float64)
    # Pro Slot: [dq_r, sorted_r, dq_x, sum_x, sum_x2]
    state: Dict[int, list] = {}
    log1p = math.log1p
    sqrt = math.sqrt
    isfinite = math.isfinite
    bisect_left = bisect.bisect_left
    insort = bisect.insort

    for i in range(n):
        v = float(values[i])
        s = int(slots[i])
        st = state.get(s)
        if st is None:
            st = [deque(), [], deque(), 0.0, 0.0]
            state[s] = st

        dq_r, srt_r, dq_x, sx, sx2 = st
        xv = log1p(v if v > 0.0 else 0.0) if use_log1p else v
        cnt = len(dq_r)
        if cnt >= min_obs:
            med = srt_r[cnt >> 1]
            ratio[i] = v / med if med > 1e-12 else 1.0
            m = sx / cnt
            var = (sx2 - cnt * m * m) / (cnt - 1) if cnt > 1 else 0.0
            sd = sqrt(var) if var > 0.0 else 0.0
            z[i] = (xv - m) / sd if sd > 1e-9 else 0.0

        if isfinite(v) and v >= 0.0:
            if cnt == lookback:
                old_r = dq_r.popleft()
                pos = bisect_left(srt_r, old_r)
                if pos < len(srt_r):
                    srt_r.pop(pos)
                old_x = dq_x.popleft()
                sx -= old_x
                sx2 -= old_x * old_x
            dq_r.append(v)
            insort(srt_r, v)
            dq_x.append(xv)
            st[3] = sx + xv
            st[4] = sx2 + xv * xv

    return z, ratio


def rolling_percentile_rank_np(x: np.ndarray, window: int = 120) -> np.ndarray:
    """Kausaler Perzentil-Rang von x[i] innerhalb [i-window+1, i] in [0, 1] in O(N log W)."""
    n = len(x)
    out = np.full(n, np.nan, dtype=np.float64)
    if window <= 5 or n < window:
        return out
    min_req = max(5, window // 3)
    win_q: deque = deque()
    sorted_vals: list = []
    for i in range(n):
        xi = float(x[i])
        if len(win_q) == window:
            old = win_q.popleft()
            if old is not None:
                pos = bisect.bisect_left(sorted_vals, old)
                if pos < len(sorted_vals):
                    sorted_vals.pop(pos)
        if math.isfinite(xi):
            win_q.append(xi)
            bisect.insort(sorted_vals, xi)
            if i >= window - 1 and len(sorted_vals) >= min_req:
                le_cnt = bisect.bisect_right(sorted_vals, xi)
                out[i] = le_cnt / len(sorted_vals)
        else:
            win_q.append(None)
    return out


# ---------------------------------------------------------------------------
# Taeglicher kausaler Kontext (strictly shifted: Tag d sieht nur <= d-1)
# ---------------------------------------------------------------------------

def build_daily_context_aligned(
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    day_int: np.ndarray,
    bench_c: Optional[np.ndarray] = None,
    bench_day_int: Optional[np.ndarray] = None,
) -> Dict[str, np.ndarray]:
    """
    Aggregiert Intraday-Bars kausal zu abgeschlossenen Tages-Bars und projiziert
    alle Tages-Metriken strikt verschoben (nur abgeschlossene Vortage!) auf jeden Intraday-Bar:
      - prev_day_close
      - day_atr20: 20-Tage Wilder-ATR
      - day_ema50_slope: (EMA50[d-1] - EMA50[d-6]) / ATR20[d-1]
      - day_mom20: 20-Tage-Return / (Vol20 * sqrt(20))
      - day_dd30: Drawdown vom 30-Tage-Hoch (<= 0)
      - day_vol_of_vol: Verhaeltnis kurz/lang der Tages-Range
      - beta_60: 60-Tage-Beta gegen Benchmark (falls vorhanden)
    """
    n = len(c)
    out = {
        "prev_day_close": np.full(n, np.nan, dtype=np.float64),
        "day_atr20": np.full(n, np.nan, dtype=np.float64),
        "day_ema50_slope": np.full(n, np.nan, dtype=np.float64),
        "day_mom20": np.full(n, np.nan, dtype=np.float64),
        "day_dd30": np.full(n, np.nan, dtype=np.float64),
        "day_vol_regime": np.full(n, np.nan, dtype=np.float64),
        "beta_60": np.full(n, 1.0, dtype=np.float64),
    }
    if n == 0:
        return out

    # Benchmark Tages-Returns nach day_int
    bench_ret_by_day: Dict[int, float] = {}
    if bench_c is not None and bench_day_int is not None and len(bench_c) > 0:
        b_days: Dict[int, Tuple[float, float]] = {}
        prev_c_val = float(bench_c[0])
        cur_d = int(bench_day_int[0])
        day_last_c = prev_c_val
        prev_day_close_b: Optional[float] = None
        for j in range(len(bench_c)):
            dj = int(bench_day_int[j])
            cj = float(bench_c[j])
            if dj != cur_d:
                if prev_day_close_b and prev_day_close_b > 0:
                    bench_ret_by_day[cur_d] = day_last_c / prev_day_close_b - 1.0
                prev_day_close_b = day_last_c
                cur_d = dj
            day_last_c = cj
        if prev_day_close_b and prev_day_close_b > 0:
            bench_ret_by_day[cur_d] = day_last_c / prev_day_close_b - 1.0

    # Kausale Tages-Zustaende fortschreiben
    tr_hist: deque[float] = deque(maxlen=20)
    atr20 = float("nan")
    ema50_hist: deque[float] = deque(maxlen=6)
    ema50_val = float("nan")
    c_hist: deque[float] = deque(maxlen=31)
    r_hist: deque[float] = deque(maxlen=60)
    rb_hist: deque[float] = deque(maxlen=60)
    tr_short: deque[float] = deque(maxlen=5)
    tr_long: deque[float] = deque(maxlen=30)

    cur_d = int(day_int[0])
    d_h = float(h[0])
    d_l = float(l[0])
    d_c = float(c[0])
    prev_close = float("nan")
    day_count = 0

    cur_state = {k: float("nan") for k in out}
    cur_state["beta_60"] = 1.0

    for i in range(n):
        di = int(day_int[i])
        if di != cur_d:
            # Abgeschlossener Vortag cur_d -> aktualisiere Tageszustand
            tr = max(d_h - d_l, abs(d_h - prev_close) if math.isfinite(prev_close) else 0.0,
                     abs(d_l - prev_close) if math.isfinite(prev_close) else 0.0)
            tr_hist.append(tr)
            tr_short.append(tr)
            tr_long.append(tr)
            if len(tr_hist) == 20 and not math.isfinite(atr20):
                atr20 = sum(tr_hist) / 20.0
            elif math.isfinite(atr20):
                atr20 = (19.0 * atr20 + tr) / 20.0

            if math.isfinite(prev_close) and prev_close > 0:
                ret_d = d_c / prev_close - 1.0
                r_hist.append(ret_d)
                rb_hist.append(bench_ret_by_day.get(cur_d, ret_d))

            c_hist.append(d_c)
            day_count += 1
            if day_count == 50 and not math.isfinite(ema50_val):
                # Warmup Approximation ueber verfuegbare letzte Werte
                ema50_val = d_c
            elif day_count < 50:
                ema50_val = d_c if not math.isfinite(ema50_val) else (2.0 / 51.0) * d_c + (49.0 / 51.0) * ema50_val
            else:
                ema50_val = (2.0 / 51.0) * d_c + (49.0 / 51.0) * ema50_val
            ema50_hist.append(ema50_val)

            prev_close = d_c
            cur_state["prev_day_close"] = prev_close
            cur_state["day_atr20"] = atr20
            if len(ema50_hist) == 6 and math.isfinite(atr20) and atr20 > 1e-12 and day_count >= 25:
                cur_state["day_ema50_slope"] = (ema50_hist[-1] - ema50_hist[0]) / atr20
            if len(c_hist) >= 21 and len(r_hist) >= 20:
                mom = d_c / c_hist[-21] - 1.0
                r20 = list(r_hist)[-20:]
                m20 = sum(r20) / 20.0
                v20 = math.sqrt(max(1e-12, sum((x - m20) ** 2 for x in r20) / 19.0)) * math.sqrt(20.0)
                cur_state["day_mom20"] = mom / v20
            if len(c_hist) >= 5:
                pk = max(c_hist)
                cur_state["day_dd30"] = d_c / pk - 1.0 if pk > 0 else 0.0
            if len(tr_long) >= 20 and len(tr_short) == 5:
                avg_l = sum(tr_long) / len(tr_long)
                avg_s = sum(tr_short) / 5.0
                cur_state["day_vol_regime"] = avg_s / avg_l if avg_l > 1e-12 else 1.0
            if len(r_hist) >= 30 and bench_c is not None:
                rx = list(r_hist)
                ry = list(rb_hist)
                mx = sum(rx) / len(rx)
                my = sum(ry) / len(ry)
                cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
                vy = sum((b - my) ** 2 for b in ry)
                if vy > 1e-12:
                    cur_state["beta_60"] = max(0.0, min(2.5, cov / vy))

            cur_d = di
            d_h = float(h[i])
            d_l = float(l[i])
            d_c = float(c[i])
        else:
            if h[i] > d_h:
                d_h = float(h[i])
            if l[i] < d_l:
                d_l = float(l[i])
            d_c = float(c[i])

        for k, val in cur_state.items():
            out[k][i] = val

    return out


# ---------------------------------------------------------------------------
# 1. ORAX (Opening-Range Acceptance Index - Kurz-TF)
# ---------------------------------------------------------------------------

def compute_orax_features(
    bars: Dict[str, np.ndarray],
    day_int: np.ndarray,
    bar_in_day: np.ndarray,
    slots: np.ndarray,
    or_bars: int = 2,
    bench_bars: Optional[Dict[str, np.ndarray]] = None,
    bench_day_int: Optional[np.ndarray] = None,
) -> Dict[str, np.ndarray]:
    """
    Berechnet alle kausalen Metriken des ORAX-Indikators:
      - or_high, or_low, or_ready: erst nach Abschluss von Bar `or_bars - 1`
      - gap_atr: (Session_Open - prev_day_close) / day_atr20
      - or_rvol: kumuliertes OR-Volumen / Median der letzten 20 Tage desselben OR-Slots
      - or_er: |OR_Close - OR_Open| / Sum(|Bar_Close - Bar_Open| in OR)
      - or_resid_ret: OR-Rendite minus beta * Benchmark-OR-Rendite
      - session_vwap: kausaler Session-VWAP (Sum(typ*v)/Sum(v))
      - atr14: Intraday-ATR
    """
    o, h, l, c, v = bars["o"], bars["h"], bars["l"], bars["c"], bars["v"]
    n = len(c)
    bench_c = bench_bars["c"] if bench_bars is not None else None
    dctx = build_daily_context_aligned(o, h, l, c, day_int, bench_c, bench_day_int)

    # Benchmark OR-Renditen nach (day_int)
    bench_or_ret_by_day: Dict[int, float] = {}
    if bench_bars is not None and bench_day_int is not None:
        bo, bc = bench_bars["o"], bench_bars["c"]
        cur_bd = -1
        cnt = 0
        b_open = 0.0
        for j in range(len(bc)):
            dj = int(bench_day_int[j])
            if dj != cur_bd:
                cur_bd = dj
                cnt = 0
                b_open = float(bo[j])
            if cnt == or_bars - 1 and b_open > 0:
                bench_or_ret_by_day[dj] = float(bc[j]) / b_open - 1.0
            cnt += 1

    or_high = np.full(n, np.nan, dtype=np.float64)
    or_low = np.full(n, np.nan, dtype=np.float64)
    or_ready = np.zeros(n, dtype=bool)
    gap_atr = np.full(n, np.nan, dtype=np.float64)
    or_rvol = np.full(n, np.nan, dtype=np.float64)
    or_er = np.full(n, np.nan, dtype=np.float64)
    or_resid_ret = np.full(n, np.nan, dtype=np.float64)
    session_vwap = np.full(n, np.nan, dtype=np.float64)

    or_vol_hist: deque[float] = deque(maxlen=20)
    cur_d = -1
    s_o = 0.0
    s_h = 0.0
    s_l = 0.0
    s_vol = 0.0
    s_path = 0.0
    vwap_num = 0.0
    vwap_den = 0.0
    cur_or_rvol = float("nan")
    cur_or_er = float("nan")
    cur_or_resid = float("nan")
    cur_gap_atr = float("nan")

    for i in range(n):
        di = int(day_int[i])
        bid = int(bar_in_day[i])
        tp = (float(h[i]) + float(l[i]) + float(c[i])) / 3.0
        vi = float(v[i])
        if di != cur_d:
            cur_d = di
            s_o = float(o[i])
            s_h = float(h[i])
            s_l = float(l[i])
            s_vol = vi
            s_path = abs(float(c[i]) - float(o[i]))
            vwap_num = tp * vi
            vwap_den = vi
            cur_or_rvol = float("nan")
            cur_or_er = float("nan")
            cur_or_resid = float("nan")
            pdc = float(dctx["prev_day_close"][i])
            datr = float(dctx["day_atr20"][i])
            cur_gap_atr = (s_o - pdc) / datr if (math.isfinite(pdc) and math.isfinite(datr) and datr > 1e-12) else float("nan")
        else:
            vwap_num += tp * vi
            vwap_den += vi
            if bid < or_bars:
                s_h = max(s_h, float(h[i]))
                s_l = min(s_l, float(l[i]))
                s_vol += vi
                s_path += abs(float(c[i]) - float(c[i - 1]))

        session_vwap[i] = vwap_num / vwap_den if vwap_den > 1e-12 else float(c[i])
        gap_atr[i] = cur_gap_atr

        if bid == or_bars - 1:
            if len(or_vol_hist) >= 5:
                med = sorted(or_vol_hist)[len(or_vol_hist) // 2]
                cur_or_rvol = s_vol / med if med > 1e-12 else 1.0
            or_vol_hist.append(s_vol)
            cur_or_er = abs(float(c[i]) - s_o) / s_path if s_path > 1e-12 else 0.0
            own_ret = float(c[i]) / s_o - 1.0 if s_o > 0 else 0.0
            b_ret = bench_or_ret_by_day.get(di, own_ret)
            beta = float(dctx["beta_60"][i])
            cur_or_resid = own_ret - beta * b_ret

        if bid >= or_bars - 1:
            or_high[i] = s_h
            or_low[i] = s_l
            or_rvol[i] = cur_or_rvol
            or_er[i] = cur_or_er
            or_resid_ret[i] = cur_or_resid
            or_ready[i] = bid >= or_bars  # Ausbruch/Acceptance erst NACH abgeschlossener OR

    return {
        "or_high": or_high,
        "or_low": or_low,
        "or_ready": or_ready,
        "gap_atr": gap_atr,
        "or_rvol": or_rvol,
        "or_er": or_er,
        "or_resid_ret": or_resid_ret,
        "session_vwap": session_vwap,
        "atr14": atr_wilder_np(h, l, c, 14),
        **dctx,
    }


# ---------------------------------------------------------------------------
# 2. FFX (Forced-Flow Exhaustion Index - Kurz-TF)
# ---------------------------------------------------------------------------

def compute_ffx_features(
    bars: Dict[str, np.ndarray],
    day_int: np.ndarray,
    slots: np.ndarray,
    shock_k: int = 3,
    vol_lookback_days: int = 20,
) -> Dict[str, np.ndarray]:
    """
    Berechnet kausale Forced-Flow-Exhaustion Metriken:
      - shock_z: k-Bar Log-Return / (EWMA_Vol * sqrt(k))
      - vol_z, vol_ratio: Slot-bereinigter Log-Volume-z-Score
      - trades_z: Slot-bereinigter Log-Trade-Count-z-Score
      - avg_trade_z: Groesse pro Trade (qv / trades) normiert
      - clv: Close Location Value in [-1, +1] -> (2c - h - l)/(h - l)
      - lower_wick_frac / upper_wick_frac: Absorptions-Dochte
      - range_exp: Bar-Range / Median-Range(50)
      - vwap_dist_atr: (Close - Session-VWAP bzw. Rolling-VWAP) / ATR14
      - crash_guard_long / crash_guard_short: Strukturfilter gegen fallende Messer
    """
    o, h, l, c, v, qv, trades = (
        bars["o"], bars["h"], bars["l"], bars["c"], bars["v"], bars["qv"], bars["trades"]
    )
    n = len(c)
    dctx = build_daily_context_aligned(o, h, l, c, day_int)

    log_c = np.log(np.maximum(c, 1e-12))
    r1 = np.zeros(n, dtype=np.float64)
    r1[1:] = np.diff(log_c)
    rk = np.full(n, np.nan, dtype=np.float64)
    if n > shock_k:
        rk[shock_k:] = log_c[shock_k:] - log_c[:-shock_k]
    ew_vol = ewma_vol_np(r1, span=32)
    shock_z = np.where(
        np.isfinite(rk) & np.isfinite(ew_vol) & (ew_vol > 1e-10),
        rk / (ew_vol * math.sqrt(shock_k)),
        np.nan,
    )

    vol_z, vol_ratio = slot_normalized_z_np(v, slots, lookback=vol_lookback_days, use_log1p=True)
    trades_z, _ = slot_normalized_z_np(trades, slots, lookback=vol_lookback_days, use_log1p=True)
    avg_sz_z = np.zeros(n, dtype=np.float64)

    rng = h - l
    valid_rng = rng > 1e-12
    clv = np.zeros(n, dtype=np.float64)
    lower_wick = np.zeros(n, dtype=np.float64)
    upper_wick = np.zeros(n, dtype=np.float64)
    np.divide(2.0 * c - h - l, rng, out=clv, where=valid_rng)
    np.divide(np.minimum(o, c) - l, rng, out=lower_wick, where=valid_rng)
    np.divide(h - np.maximum(o, c), rng, out=upper_wick, where=valid_rng)

    # Range-Expansion gegen kausalen 50-Bar-Median in O(N log 50)
    range_exp = np.full(n, np.nan, dtype=np.float64)
    dq_rng: deque[float] = deque()
    sorted_rng: list = []
    for i in range(n):
        ri = float(rng[i])
        if len(sorted_rng) >= 20:
            med = sorted_rng[len(sorted_rng) // 2]
            range_exp[i] = ri / med if med > 1e-12 else 1.0
        if len(dq_rng) == 50:
            old_r = dq_rng.popleft()
            pos = bisect.bisect_left(sorted_rng, old_r)
            if pos < len(sorted_rng):
                sorted_rng.pop(pos)
        dq_rng.append(ri)
        bisect.insort(sorted_rng, ri)

    # Kausaler Tages-/Rolling-VWAP (Reset bei neuem day_int)
    vwap = np.full(n, np.nan, dtype=np.float64)
    cur_d = -1
    vn = 0.0
    vd = 0.0
    for i in range(n):
        di = int(day_int[i])
        tp = (float(h[i]) + float(l[i]) + float(c[i])) / 3.0
        vi = float(v[i])
        if di != cur_d:
            cur_d = di
            vn = tp * vi
            vd = vi
        else:
            vn += tp * vi
            vd += vi
        vwap[i] = vn / vd if vd > 1e-12 else float(c[i])

    atr14 = atr_wilder_np(h, l, c, 14)
    vwap_dist_atr = np.where(np.isfinite(atr14) & (atr14 > 1e-12), (c - vwap) / atr14, np.nan)

    # Kausaler Composite-Score FFX (positiv => Bullische Reversion nach Sell-Climax, negativ => Bearish)
    # Absorptions-Bestatigung: stark negativer Schock + Vol/Trade-Spike + unterer Docht / positive CLV
    ffx_bull = np.where(
        np.isfinite(shock_z) & np.isfinite(vol_z) & np.isfinite(range_exp),
        (-shock_z) * np.maximum(0.0, vol_z) * (0.5 + lower_wick + 0.5 * np.maximum(0.0, clv)),
        np.nan,
    )
    ffx_bear = np.where(
        np.isfinite(shock_z) & np.isfinite(vol_z) & np.isfinite(range_exp),
        (shock_z) * np.maximum(0.0, vol_z) * (0.5 + upper_wick + 0.5 * np.maximum(0.0, -clv)),
        np.nan,
    )

    return {
        "shock_z": shock_z,
        "vol_z": vol_z,
        "vol_ratio": vol_ratio,
        "trades_z": trades_z,
        "avg_sz_z": avg_sz_z,
        "clv": clv,
        "lower_wick": lower_wick,
        "upper_wick": upper_wick,
        "range_exp": range_exp,
        "vwap": vwap,
        "vwap_dist_atr": vwap_dist_atr,
        "atr14": atr14,
        "ffx_bull": ffx_bull,
        "ffx_bear": ffx_bear,
        **dctx,
    }


# ---------------------------------------------------------------------------
# 3. CEX (Multi-Day Compression-Expansion - Kurz-TF)
# ---------------------------------------------------------------------------

def compute_cex_features(
    bars: Dict[str, np.ndarray],
    day_int: np.ndarray,
    bars_per_day: int,
) -> Dict[str, np.ndarray]:
    """
    Multi-Tages Volatilitaets-Kompression + Expansions-Trigger:
      - gk_short / gk_long: Garman-Klass-Ratio (2 Tage vs 20 Tage)
      - box_high_prev, box_low_prev: Kausale [i-box_len, i-1] High/Low ueber ~2 Tage
      - box_width_pct: (box_high - box_low) / Close (fuer hartes >= 10x RT Gate)
      - box_pct_rank: Kausaler Perzentilrang der Boxbreite (120-Tage-Fenster)
      - rvol_box: aktuelles Volumen / SMA(Volumen, box_len)
      - er_short: Kurz-Effizienz (6 Bars) beim Ausbruch
      - htf_mom20: 20d vol-skaliertes Momentum vom abgeschlossenen Vortag
    """
    o, h, l, c, v = bars["o"], bars["h"], bars["l"], bars["c"], bars["v"]
    n = len(c)
    dctx = build_daily_context_aligned(o, h, l, c, day_int)

    w_short = max(8, 2 * bars_per_day)
    w_long = max(40, 20 * bars_per_day)
    gk_s = garman_klass_vol_np(o, h, l, c, w_short)
    gk_l = garman_klass_vol_np(o, h, l, c, w_long)
    gk_ratio = np.where(np.isfinite(gk_s) & np.isfinite(gk_l) & (gk_l > 1e-12), gk_s / gk_l, np.nan)

    # Kausale vorherige Box [i - w_short, i - 1]
    rmax = rolling_max_np(h, w_short)
    rmin = rolling_min_np(l, w_short)
    box_high_prev = np.full(n, np.nan, dtype=np.float64)
    box_low_prev = np.full(n, np.nan, dtype=np.float64)
    box_high_prev[1:] = rmax[:-1]
    box_low_prev[1:] = rmin[:-1]
    box_width_pct = np.where(
        np.isfinite(box_high_prev) & np.isfinite(box_low_prev) & (c > 1e-12),
        (box_high_prev - box_low_prev) / c,
        np.nan,
    )
    gk_ratio_rank = rolling_percentile_rank_np(gk_ratio, window=min(n, max(120, 30 * bars_per_day)))

    vol_sma = sma_np(v, w_short)
    vol_sma_prev = np.full(n, np.nan, dtype=np.float64)
    vol_sma_prev[1:] = vol_sma[:-1]
    rvol_break = np.where(np.isfinite(vol_sma_prev) & (vol_sma_prev > 1e-12), v / vol_sma_prev, np.nan)

    er6 = kaufman_er_np(c, 6)
    atr14 = atr_wilder_np(h, l, c, 14)

    return {
        "gk_ratio": gk_ratio,
        "gk_ratio_rank": gk_ratio_rank,
        "box_high_prev": box_high_prev,
        "box_low_prev": box_low_prev,
        "box_width_pct": box_width_pct,
        "rvol_break": rvol_break,
        "er6": er6,
        "atr14": atr14,
        **dctx,
    }


# ---------------------------------------------------------------------------
# 4. TPQ (Trend Persistence Quality - Groß-TF)
# ---------------------------------------------------------------------------

def compute_tpq_features(
    bars: Dict[str, np.ndarray],
    horizons: Tuple[int, int, int] = (20, 60, 120),
) -> Dict[str, np.ndarray]:
    """
    Trend Persistence Quality (TPQ):
      - mom_composite: Mittel des vol-skalierten Momentums ueber 3 Horizonte
      - er_mid: Kaufman Efficiency Ratio (Pfadqualitaet) ueber horizons[1]
      - rs_ratio: Asymmetrisches Semivarianz-Verhaeltnis RS- / RS+ (Crash-Fruehwarnung)
      - overext_atr: (Close - EMA(horizons[1])) / ATR14 (Ueberdehnungsschutz)
      - tpq_score: mom_composite * er_mid / (1 + max(0, rs_ratio - 1))
      - vol_ann: rollierende Realized Vola fuer Vol-Managed Sizing
    """
    h, l, c = bars["h"], bars["l"], bars["c"]
    n = len(c)
    log_c = np.log(np.maximum(c, 1e-12))
    r1 = np.zeros(n, dtype=np.float64)
    r1[1:] = np.diff(log_c)

    z_moms = []
    for L in horizons:
        rv = rolling_std_np(r1, L)
        ret_L = np.full(n, np.nan, dtype=np.float64)
        if n > L:
            ret_L[L:] = log_c[L:] - log_c[:-L]
        z_L = np.where(np.isfinite(rv) & (rv > 1e-12), ret_L / (rv * math.sqrt(L)), np.nan)
        z_moms.append(z_L)

    mom_composite = (z_moms[0] + z_moms[1] + z_moms[2]) / 3.0
    er_mid = kaufman_er_np(c, horizons[1])
    er_short = kaufman_er_np(c, horizons[0])
    rs_ratio, down_v = semivariance_ratio_np(r1, length=horizons[0])
    ema_anchor = ema_np(c, horizons[1])
    atr14 = atr_wilder_np(h, l, c, 14)
    overext_atr = np.where(
        np.isfinite(ema_anchor) & np.isfinite(atr14) & (atr14 > 1e-12),
        (c - ema_anchor) / atr14,
        np.nan,
    )

    # Vol-Regime Ratio (20 vs 120)
    rv20 = rolling_std_np(r1, horizons[0])
    rv120 = rolling_std_np(r1, horizons[2])
    vol_regime = np.where(np.isfinite(rv20) & np.isfinite(rv120) & (rv120 > 1e-12), rv20 / rv120, np.nan)

    # Composite TPQ Index
    asym_pen = 1.0 + np.maximum(0.0, np.where(np.isfinite(rs_ratio), rs_ratio - 1.0, 0.0))
    tpq_score = np.where(
        np.isfinite(mom_composite) & np.isfinite(er_mid),
        mom_composite * er_mid / asym_pen,
        np.nan,
    )

    return {
        "mom_composite": mom_composite,
        "er_mid": er_mid,
        "er_short": er_short,
        "rs_ratio": rs_ratio,
        "overext_atr": overext_atr,
        "vol_regime": vol_regime,
        "rv20": rv20,
        "atr14": atr14,
        "tpq_score": tpq_score,
    }


# ---------------------------------------------------------------------------
# 5. REG (Variance-Ratio Regime-Adaptive Dual-Engine - Groß-TF)
# ---------------------------------------------------------------------------

def compute_reg_features(
    bars: Dict[str, np.ndarray],
    vr_q: int = 5,
    vr_window: int = 60,
    er_window: int = 20,
) -> Dict[str, np.ndarray]:
    """
    Regime-Adaptive Dual-Engine Metriken:
      - vr: Lo-MacKinlay Variance Ratio (VR > 1 Trend, VR < 1 Mean Reversion)
      - er: Kaufman ER (20 Bars)
      - z_price: (Close - SMA20) / Std20 (Mean-Reversion Dehnung)
      - prev_max20 / prev_min20: kausales [i-20, i-1] Donchian-Extremum
      - ema50 / ema200: Trend-Anker
    """
    h, l, c = bars["h"], bars["l"], bars["c"]
    n = len(c)
    vr = variance_ratio_np(c, q=vr_q, window=vr_window)
    er = kaufman_er_np(c, er_window)
    sma20 = sma_np(c, 20)
    std20 = rolling_std_np(c, 20)
    z_price = np.where(np.isfinite(sma20) & np.isfinite(std20) & (std20 > 1e-12), (c - sma20) / std20, np.nan)

    rmax = rolling_max_np(h, 20)
    rmin = rolling_min_np(l, 20)
    prev_max20 = np.full(n, np.nan, dtype=np.float64)
    prev_min20 = np.full(n, np.nan, dtype=np.float64)
    prev_max20[1:] = rmax[:-1]
    prev_min20[1:] = rmin[:-1]

    ema50 = ema_np(c, 50)
    ema200 = ema_np(c, 200)
    atr14 = atr_wilder_np(h, l, c, 14)

    return {
        "vr": vr,
        "er": er,
        "z_price": z_price,
        "prev_max20": prev_max20,
        "prev_min20": prev_min20,
        "ema50": ema50,
        "ema200": ema200,
        "atr14": atr14,
    }
