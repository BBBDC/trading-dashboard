"""
indicators.py
=============
Strictly causal O(N) float64 technical indicators and HTF close-time alignment.
Every value at index i depends ONLY on bars 0..i (verified by automated poison tests).
"""

from __future__ import annotations

import numpy as np

try:
    from numba import njit
    HAS_NUMBA = True
except ImportError:
    HAS_NUMBA = False
    def njit(*args, **kwargs):
        def decorator(fn):
            return fn
        return decorator


@njit(fastmath=False)
def sma_np(arr: np.ndarray, period: int) -> np.ndarray:
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if period <= 0 or n < period:
        return out
    csum = 0.0
    valid_run = 0
    for i in range(n):
        v = arr[i]
        if np.isnan(v):
            csum = 0.0
            valid_run = 0
            continue
        csum += v
        valid_run += 1
        if valid_run > period:
            csum -= arr[i - period]
            valid_run = period
        if valid_run == period:
            out[i] = csum / period
    return out


def sma_safe(arr: np.ndarray, period: int) -> np.ndarray:
    """NaN-safe exact O(N) SMA."""
    arr = np.asarray(arr, dtype=np.float64)
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if period <= 0 or n < period:
        return out
    valid = ~np.isnan(arr)
    if np.all(valid):
        cs = np.cumsum(np.insert(arr, 0, 0.0))
        out[period - 1:] = (cs[period:] - cs[:-period]) / period
        return out
    # General NaN-safe path
    vals = np.where(valid, arr, 0.0)
    cs_v = np.cumsum(np.insert(vals, 0, 0.0))
    cs_c = np.cumsum(np.insert(valid.astype(np.int64), 0, 0))
    cnt = cs_c[period:] - cs_c[:-period]
    sums = cs_v[period:] - cs_v[:-period]
    mask = cnt == period
    out[period - 1:] = np.where(mask, sums / period, np.nan)
    return out


@njit(fastmath=False)
def ema_np(arr: np.ndarray, period: int) -> np.ndarray:
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if period <= 0 or n < period:
        return out
    alpha = 2.0 / (period + 1.0)
    # Seed with first valid window of length `period`
    start = -1
    run = 0
    acc = 0.0
    for i in range(n):
        v = arr[i]
        if np.isnan(v):
            run = 0
            acc = 0.0
        else:
            acc += v
            run += 1
            if run == period:
                start = i
                out[i] = acc / period
                break
    if start < 0:
        return out
    prev = out[start]
    for i in range(start + 1, n):
        v = arr[i]
        if np.isnan(v):
            out[i] = prev
        else:
            prev = alpha * v + (1.0 - alpha) * prev
            out[i] = prev
    return out


@njit(fastmath=False)
def true_range_np(h: np.ndarray, l: np.ndarray, c: np.ndarray) -> np.ndarray:
    n = len(c)
    tr = np.full(n, np.nan, dtype=np.float64)
    if n == 0:
        return tr
    tr[0] = h[0] - l[0]
    for i in range(1, n):
        hl = h[i] - l[i]
        hc = abs(h[i] - c[i - 1])
        lc = abs(l[i] - c[i - 1])
        m = hl if hl >= hc else hc
        tr[i] = m if m >= lc else lc
    return tr


@njit(fastmath=False)
def atr_wilder_np(h: np.ndarray, l: np.ndarray, c: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(c)
    out = np.full(n, np.nan, dtype=np.float64)
    if period <= 0 or n < period:
        return out
    tr = true_range_np(h, l, c)
    acc = 0.0
    for i in range(period):
        acc += tr[i]
    prev = acc / period
    out[period - 1] = prev
    inv_p = 1.0 / period
    for i in range(period, n):
        prev = prev + inv_p * (tr[i] - prev)
        out[i] = prev
    return out


@njit(fastmath=False)
def rsi_wilder_np(c: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(c)
    out = np.full(n, np.nan, dtype=np.float64)
    if period <= 0 or n <= period:
        return out
    avg_gain = 0.0
    avg_loss = 0.0
    for i in range(1, period + 1):
        diff = c[i] - c[i - 1]
        if diff > 0.0:
            avg_gain += diff
        else:
            avg_loss -= diff
    avg_gain /= period
    avg_loss /= period
    if avg_loss == 0.0:
        out[period] = 100.0 if avg_gain > 0.0 else 50.0
    else:
        rs = avg_gain / avg_loss
        out[period] = 100.0 - 100.0 / (1.0 + rs)
    inv_p = 1.0 / period
    for i in range(period + 1, n):
        diff = c[i] - c[i - 1]
        gain = diff if diff > 0.0 else 0.0
        loss = -diff if diff < 0.0 else 0.0
        avg_gain = avg_gain + inv_p * (gain - avg_gain)
        avg_loss = avg_loss + inv_p * (loss - avg_loss)
        if avg_loss == 0.0:
            out[i] = 100.0 if avg_gain > 0.0 else 50.0
        else:
            rs = avg_gain / avg_loss
            out[i] = 100.0 - 100.0 / (1.0 + rs)
    return out


@njit(fastmath=False)
def adx_wilder_np(h: np.ndarray, l: np.ndarray, c: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(c)
    out = np.full(n, np.nan, dtype=np.float64)
    if period <= 0 or n < 2 * period + 1:
        return out
    tr = true_range_np(h, l, c)
    plus_dm = np.zeros(n, dtype=np.float64)
    minus_dm = np.zeros(n, dtype=np.float64)
    for i in range(1, n):
        up = h[i] - h[i - 1]
        dn = l[i - 1] - l[i]
        if up > dn and up > 0.0:
            plus_dm[i] = up
        if dn > up and dn > 0.0:
            minus_dm[i] = dn

    tr_s = 0.0
    pdm_s = 0.0
    mdm_s = 0.0
    for i in range(1, period + 1):
        tr_s += tr[i]
        pdm_s += plus_dm[i]
        mdm_s += minus_dm[i]

    dx = np.full(n, np.nan, dtype=np.float64)
    for i in range(period, n):
        if i > period:
            tr_s = tr_s - (tr_s / period) + tr[i]
            pdm_s = pdm_s - (pdm_s / period) + plus_dm[i]
            mdm_s = mdm_s - (mdm_s / period) + minus_dm[i]
        if tr_s > 0.0:
            pdi = 100.0 * pdm_s / tr_s
            mdi = 100.0 * mdm_s / tr_s
            denom = pdi + mdi
            dx[i] = 100.0 * abs(pdi - mdi) / denom if denom > 0.0 else 0.0
        else:
            dx[i] = 0.0

    # First ADX is mean of DX[period .. 2*period - 1]
    adx_acc = 0.0
    for i in range(period, 2 * period):
        adx_acc += dx[i]
    prev = adx_acc / period
    out[2 * period - 1] = prev
    inv_p = 1.0 / period
    for i in range(2 * period, n):
        prev = prev + inv_p * (dx[i] - prev)
        out[i] = prev
    return out


@njit(fastmath=False)
def rolling_max_prev_np(arr: np.ndarray, period: int) -> np.ndarray:
    """Strictly causal previous-N-bar max: max(arr[i-period : i]) (excludes current bar i!)."""
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if period <= 0 or n <= period:
        return out
    for i in range(period, n):
        m = arr[i - period]
        for j in range(i - period + 1, i):
            if arr[j] > m:
                m = arr[j]
        out[i] = m
    return out


@njit(fastmath=False)
def rolling_min_prev_np(arr: np.ndarray, period: int) -> np.ndarray:
    """Strictly causal previous-N-bar min: min(arr[i-period : i]) (excludes current bar i!)."""
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if period <= 0 or n <= period:
        return out
    for i in range(period, n):
        m = arr[i - period]
        for j in range(i - period + 1, i):
            if arr[j] < m:
                m = arr[j]
        out[i] = m
    return out


def rolling_std_np(arr: np.ndarray, period: int) -> np.ndarray:
    """Strictly causal rolling std over arr[i-period+1 : i+1]."""
    arr = np.asarray(arr, dtype=np.float64)
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if period <= 1 or n < period:
        return out
    # Use pandas/sliding window view for numerical stability
    win = np.lib.stride_tricks.sliding_window_view(arr, period)
    out[period - 1:] = np.std(win, axis=1, ddof=0)
    return out


def rolling_median_np(arr: np.ndarray, period: int) -> np.ndarray:
    """Strictly causal rolling median over arr[i-period+1 : i+1]."""
    arr = np.asarray(arr, dtype=np.float64)
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if period <= 0 or n < period:
        return out
    win = np.lib.stride_tricks.sliding_window_view(arr, period)
    out[period - 1:] = np.median(win, axis=1)
    return out


def rolling_percentile_rank_np(arr: np.ndarray, period: int) -> np.ndarray:
    """
    Strictly causal percentile rank of arr[i] within arr[i-period+1 : i+1] in [0, 1].
    NaN-safe for leading NaNs.
    """
    arr = np.asarray(arr, dtype=np.float64)
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if period <= 1 or n < period:
        return out
    win = np.lib.stride_tricks.sliding_window_view(arr, period)
    cur = arr[period - 1:, None]
    valid_cnt = np.sum(~np.isnan(win), axis=1)
    less_eq = np.sum(win <= cur, axis=1)
    ok = (valid_cnt >= max(10, period // 2)) & (~np.isnan(arr[period - 1:]))
    out[period - 1:] = np.where(ok, less_eq / np.maximum(valid_cnt, 1), np.nan)
    return out


def align_htf_by_close_time(
    ltf_t_close: np.ndarray,
    htf_t_close: np.ndarray,
    htf_values: np.ndarray,
) -> np.ndarray:
    """
    Strictly causal HTF-to-LTF alignment (Opus §6.1):
    For each LTF bar i, picks the LATEST HTF bar j such that:
        htf_t_close[j] <= ltf_t_close[i]
    Never leaks an unfinished HTF bar!
    """
    ltf_t_close = np.asarray(ltf_t_close, dtype=np.int64)
    htf_t_close = np.asarray(htf_t_close, dtype=np.int64)
    htf_values = np.asarray(htf_values, dtype=np.float64)
    idx = np.searchsorted(htf_t_close, ltf_t_close, side="right") - 1
    out = np.full(len(ltf_t_close), np.nan, dtype=np.float64)
    valid = idx >= 0
    out[valid] = htf_values[idx[valid]]
    return out
