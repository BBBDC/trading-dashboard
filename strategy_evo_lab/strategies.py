"""
strategies.py
=============
8 orthogonal Long & Short strategy families + 1 baseline reference + 5 fixed-threshold filters.
All feature computation is strictly O(N) causal float64 and cached per AssetBars so thousands of
genome evaluations run in milliseconds.

Strategy Families (Opus v2.0 §4.2):
  - F01_DONCHIAN_BREAKOUT : N-bar channel breakout (Trend / Breakout reference)
  - F03_VOL_SQUEEZE_BREAK : Volatility compression (BB inside Keltner / low ATR ratio) + breakout
  - F05_MEAN_REV_ZSCORE_RSI : Consolidated Mean-Reversion (Z-score + RSI extreme with reversal trigger)
  - F06_TREND_PULLBACK    : Pullback in Trend (built-in trend gate consumes 1 filter slot!)
  - F07_TSMOM_THRUST      : Volatility-normalized Time-Series Momentum thrust
  - F11_FAILED_BREAKOUT   : Failed Breakout / Liquidity Trap (high-orthogonality Long & Short!)
  - F09_OPENING_RANGE_US  : US RTH Opening-Range Acceptance (US Intraday, EOD-Flat)
  - F13_INTRADAY_SHORT_US : US RTH Intraday Weakness Short (US Intraday, Short-only, EOD-Flat)
  - F02_EMA_CROSS_BASE    : Pure EMA crossover reference baseline (not evolved)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from .data_loader import AssetBars
from .indicators import (
    adx_wilder_np,
    atr_wilder_np,
    ema_np,
    rolling_max_prev_np,
    rolling_median_np,
    rolling_min_prev_np,
    rolling_percentile_rank_np,
    rolling_std_np,
    rsi_wilder_np,
    sma_safe,
)

FAMILIES_ALL = [
    "F01_DONCHIAN_BREAKOUT",
    "F03_VOL_SQUEEZE_BREAK",
    "F05_MEAN_REV_ZSCORE_RSI",
    "F06_TREND_PULLBACK",
    "F07_TSMOM_THRUST",
    "F11_FAILED_BREAKOUT",
    "F09_OPENING_RANGE_US",
    "F13_INTRADAY_SHORT_US",
]

FAMILIES_SWING = [
    "F01_DONCHIAN_BREAKOUT",
    "F03_VOL_SQUEEZE_BREAK",
    "F05_MEAN_REV_ZSCORE_RSI",
    "F06_TREND_PULLBACK",
    "F07_TSMOM_THRUST",
    "F11_FAILED_BREAKOUT",
]

# Fixed-threshold context filter menu (m = 5, Opus §4.3)
FILTER_MENU = [
    "TREND_ALIGN",    # Long above EMA200, Short below EMA200
    "ADX_TREND",      # ADX(14) > 22
    "ADX_RANGE",      # ADX(14) < 25
    "VOL_MID_HIGH",   # Daily ATR20/Close percentile(100) >= 0.25
    "RVOL_CONFIRM",   # Volume >= 1.2 * RollingMedian(Volume, 20)
]


@dataclass
class FeatureCache:
    """Lazy strictly-causal indicator cache for a single AssetBars object."""
    bars: AssetBars
    _cache: Dict[str, np.ndarray] = field(default_factory=dict)

    def ema(self, p: int) -> np.ndarray:
        k = f"ema_{p}"
        if k not in self._cache:
            self._cache[k] = ema_np(self.bars.c, p)
        return self._cache[k]

    def sma(self, p: int) -> np.ndarray:
        k = f"sma_{p}"
        if k not in self._cache:
            self._cache[k] = sma_safe(self.bars.c, p)
        return self._cache[k]

    def std(self, p: int) -> np.ndarray:
        k = f"std_{p}"
        if k not in self._cache:
            self._cache[k] = rolling_std_np(self.bars.c, p)
        return self._cache[k]

    def atr(self, p: int = 14) -> np.ndarray:
        k = f"atr_{p}"
        if k not in self._cache:
            self._cache[k] = atr_wilder_np(self.bars.h, self.bars.l, self.bars.c, p)
        return self._cache[k]

    def adx(self, p: int = 14) -> np.ndarray:
        k = f"adx_{p}"
        if k not in self._cache:
            self._cache[k] = adx_wilder_np(self.bars.h, self.bars.l, self.bars.c, p)
        return self._cache[k]

    def rsi(self, p: int = 14) -> np.ndarray:
        k = f"rsi_{p}"
        if k not in self._cache:
            self._cache[k] = rsi_wilder_np(self.bars.c, p)
        return self._cache[k]

    def prev_high(self, p: int) -> np.ndarray:
        k = f"ph_{p}"
        if k not in self._cache:
            self._cache[k] = rolling_max_prev_np(self.bars.h, p)
        return self._cache[k]

    def prev_low(self, p: int) -> np.ndarray:
        k = f"pl_{p}"
        if k not in self._cache:
            self._cache[k] = rolling_min_prev_np(self.bars.l, p)
        return self._cache[k]

    def rvol(self, p: int = 20) -> np.ndarray:
        k = f"rvol_{p}"
        if k not in self._cache:
            med = rolling_median_np(self.bars.v, p)
            self._cache[k] = np.where((med > 0.0) & np.isfinite(med), self.bars.v / med, np.nan)
        return self._cache[k]

    def daily_atr_pct_rank(self, p: int = 100) -> np.ndarray:
        k = f"datr_pct_{p}"
        if k not in self._cache:
            ratio = np.where(self.bars.c > 0.0, self.bars.daily_atr20 / self.bars.c, np.nan)
            self._cache[k] = rolling_percentile_rank_np(ratio, p)
        return self._cache[k]

    def opening_range(self, or_bars: int = 2) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """
        Strictly causal session opening range (high, low, bar_idx_in_day).
        Values become valid only AFTER the first `or_bars` of the day are completed!
        """
        k = f"or_{or_bars}"
        if k not in self._cache:
            day = self.bars.day_id
            h = self.bars.h
            l = self.bars.l
            n = len(h)
            or_h = np.full(n, np.nan, dtype=np.float64)
            or_l = np.full(n, np.nan, dtype=np.float64)
            bid = np.zeros(n, dtype=np.int32)
            cur_day = -1
            cnt = 0
            rh = -1e18
            rl = 1e18
            for i in range(n):
                if day[i] != cur_day:
                    cur_day = day[i]
                    cnt = 0
                    rh = h[i]
                    rl = l[i]
                else:
                    cnt += 1
                    if cnt < or_bars:
                        if h[i] > rh:
                            rh = h[i]
                        if l[i] < rl:
                            rl = l[i]
                bid[i] = cnt
                if cnt >= or_bars:
                    or_h[i] = rh
                    or_l[i] = rl
            self._cache[k] = (or_h, or_l, bid)
        return self._cache[k]


def compute_raw_family_signals(
    fc: FeatureCache,
    family: str,
    p1: float,
    p2: float,
) -> Tuple[np.ndarray, np.ndarray]:
    """
    Compute strictly causal raw (unfiltered) entry_sig (+1/-1/0) and signal_exit_sig (+1/-1/2/0).
    All signals at index i use ONLY bars 0..i.
    """
    b = fc.bars
    c, h, l, o = b.c, b.h, b.l, b.o
    n = len(c)
    entry = np.zeros(n, dtype=np.int8)
    sig_exit = np.zeros(n, dtype=np.int8)

    if family == "F01_DONCHIAN_BREAKOUT":
        # p1 = breakout lookback (e.g. 15, 20, 30, 50, 80), p2 = buffer in ATR (0.0, 0.25, 0.5)
        n_lb = int(p1)
        buf = float(p2)
        ph = fc.prev_high(n_lb)
        pl = fc.prev_low(n_lb)
        atr = fc.atr(14)
        long_cond = (c > ph + buf * atr) & np.isfinite(ph) & np.isfinite(atr)
        short_cond = (c < pl - buf * atr) & np.isfinite(pl) & np.isfinite(atr)
        entry = np.where(long_cond, 1, np.where(short_cond, -1, 0)).astype(np.int8)
        # Signal exit: faster channel half-period
        ex_lb = max(5, n_lb // 2)
        ex_l = fc.prev_low(ex_lb)
        ex_h = fc.prev_high(ex_lb)
        sig_exit = np.where((c < ex_l) & np.isfinite(ex_l), 1, np.where((c > ex_h) & np.isfinite(ex_h), -1, 0)).astype(np.int8)

    elif family == "F03_VOL_SQUEEZE_BREAK":
        # p1 = channel/BB length (15, 20, 30, 40), p2 = squeeze ratio threshold (0.85, 1.0, 1.15)
        # Squeeze when BB width (2*std) < p2 * Keltner width (1.5*atr) on recent 3 bars, then close breaks SMA +/- 1.5*std
        n_lb = int(p1)
        sq_ratio = float(p2)
        mid = fc.sma(n_lb)
        sd = fc.std(n_lb)
        atr = fc.atr(14)
        bb_w = 2.0 * sd
        kc_w = 1.5 * atr
        in_sq = (bb_w < sq_ratio * kc_w) & np.isfinite(bb_w) & np.isfinite(kc_w) & (kc_w > 0.0)
        # Recent squeeze in previous 1..3 bars (strictly causal!)
        rec_sq = np.zeros(n, dtype=bool)
        for lag in (1, 2, 3):
            if n > lag:
                rec_sq[lag:] |= in_sq[:-lag]
        long_cond = rec_sq & (c > mid + 1.5 * sd) & np.isfinite(mid)
        short_cond = rec_sq & (c < mid - 1.5 * sd) & np.isfinite(mid)
        entry = np.where(long_cond, 1, np.where(short_cond, -1, 0)).astype(np.int8)
        sig_exit = np.where((c < mid) & np.isfinite(mid), 1, np.where((c > mid) & np.isfinite(mid), -1, 0)).astype(np.int8)

    elif family == "F05_MEAN_REV_ZSCORE_RSI":
        # p1 = lookback (10, 15, 20, 30), p2 = z-score threshold (1.5, 2.0, 2.5)
        # Entry when Z-score hits extreme AND RSI confirms stretch, with close reversing toward mean (bar i turning)
        n_lb = int(p1)
        z_th = float(p2)
        mid = fc.sma(n_lb)
        sd = fc.std(n_lb)
        rsi = fc.rsi(max(6, min(14, n_lb // 2)))
        z = np.where((sd > 1e-12) & np.isfinite(sd), (c - mid) / sd, np.nan)
        z_prev = np.empty(n, dtype=np.float64)
        z_prev[0] = np.nan
        z_prev[1:] = z[:-1]
        # Reversal confirmation: previous bar stretched beyond +/- z_th, current bar turning back
        long_cond = (z_prev <= -z_th) & (z > z_prev) & (rsi < 40.0) & np.isfinite(z) & np.isfinite(rsi)
        short_cond = (z_prev >= z_th) & (z < z_prev) & (rsi > 60.0) & np.isfinite(z) & np.isfinite(rsi)
        entry = np.where(long_cond, 1, np.where(short_cond, -1, 0)).astype(np.int8)
        sig_exit = np.where((c >= mid) & np.isfinite(mid), 1, np.where((c <= mid) & np.isfinite(mid), -1, 0)).astype(np.int8)

    elif family == "F06_TREND_PULLBACK":
        # p1 = slow trend EMA (50, 100, 150, 200), p2 = pullback RSI threshold (35, 40, 45)
        # Note: Built-in trend alignment consumes 1 filter slot in Genome complexity budget!
        slow_p = int(p1)
        rsi_th = float(p2)
        ema_slow = fc.ema(slow_p)
        ema_fast = fc.ema(max(8, slow_p // 5))
        rsi = fc.rsi(7)
        rsi_prev = np.empty(n, dtype=np.float64)
        rsi_prev[0] = np.nan
        rsi_prev[1:] = rsi[:-1]
        # Uptrend + pullback into oversold RSI + resumption close > open
        long_cond = (c > ema_slow) & (rsi_prev <= rsi_th) & (rsi > rsi_prev) & (c > o) & np.isfinite(ema_slow) & np.isfinite(rsi_prev)
        short_cond = (c < ema_slow) & (rsi_prev >= (100.0 - rsi_th)) & (rsi < rsi_prev) & (c < o) & np.isfinite(ema_slow) & np.isfinite(rsi_prev)
        entry = np.where(long_cond, 1, np.where(short_cond, -1, 0)).astype(np.int8)
        sig_exit = np.where((c < ema_fast) & np.isfinite(ema_fast), 1, np.where((c > ema_fast) & np.isfinite(ema_fast), -1, 0)).astype(np.int8)

    elif family == "F07_TSMOM_THRUST":
        # p1 = return horizon (10, 20, 40, 60, 100), p2 = vol-normalized thrust z-threshold (1.0, 1.5, 2.0)
        # Thrust = (C[i] - C[i-p1]) / (ATR(14) * sqrt(p1))
        n_lb = int(p1)
        th = float(p2)
        atr = fc.atr(14)
        c_prev = np.full(n, np.nan, dtype=np.float64)
        if n > n_lb:
            c_prev[n_lb:] = c[:-n_lb]
        denom = atr * np.sqrt(float(n_lb))
        thrust = np.where((denom > 1e-12) & np.isfinite(denom) & np.isfinite(c_prev), (c - c_prev) / denom, np.nan)
        thrust_prev = np.full(n, np.nan, dtype=np.float64)
        thrust_prev[1:] = thrust[:-1]
        # Trigger on fresh cross above +th / below -th (prevents continuous spam!)
        long_cond = (thrust > th) & (thrust_prev <= th) & np.isfinite(thrust) & np.isfinite(thrust_prev)
        short_cond = (thrust < -th) & (thrust_prev >= -th) & np.isfinite(thrust) & np.isfinite(thrust_prev)
        entry = np.where(long_cond, 1, np.where(short_cond, -1, 0)).astype(np.int8)
        sig_exit = np.where((thrust < 0.0) & np.isfinite(thrust), 1, np.where((thrust > 0.0) & np.isfinite(thrust), -1, 0)).astype(np.int8)

    elif family == "F11_FAILED_BREAKOUT":
        # Opus §5.2: Price pierces N-bar High/Low (liquidity sweep), then closes BACK inside channel!
        # p1 = channel lookback (10, 15, 20, 30, 50), p2 = min sweep penetration in ATR (0.1, 0.25, 0.5)
        n_lb = int(p1)
        pen = float(p2)
        ph = fc.prev_high(n_lb)
        pl = fc.prev_low(n_lb)
        atr = fc.atr(14)
        mid = 0.5 * (ph + pl)
        # Short trap: H pierced above prev_high + pen*ATR, but Close finished BELOW prev_high
        short_cond = (h > ph + pen * atr) & (c < ph) & np.isfinite(ph) & np.isfinite(atr)
        # Long trap: L pierced below prev_low - pen*ATR, but Close finished ABOVE prev_low
        long_cond = (l < pl - pen * atr) & (c > pl) & np.isfinite(pl) & np.isfinite(atr)
        entry = np.where(long_cond, 1, np.where(short_cond, -1, 0)).astype(np.int8)
        sig_exit = np.where((c >= mid) & np.isfinite(mid), 1, np.where((c <= mid) & np.isfinite(mid), -1, 0)).astype(np.int8)

    elif family == "F09_OPENING_RANGE_US":
        # US RTH Opening-Range Acceptance (strictly intraday, EOD-Flat)
        # p1 = OR bars (1, 2, 3), p2 = breakout buffer in bar-ATR (0.0, 0.25, 0.5)
        or_bars = int(p1)
        buf = float(p2)
        or_h, or_l, bid = fc.opening_range(or_bars)
        atr = fc.atr(14)
        mod = b.minute_of_day
        # Only enter before 14:30 NY (870 min), after OR completes
        in_window = (bid >= or_bars) & (mod <= 870)
        long_cond = in_window & (c > or_h + buf * atr) & np.isfinite(or_h) & np.isfinite(atr)
        short_cond = in_window & (c < or_l - buf * atr) & np.isfinite(or_l) & np.isfinite(atr)
        # Only first signal per day to avoid intra-day spam
        raw_s = np.where(long_cond, 1, np.where(short_cond, -1, 0)).astype(np.int8)
        cur_d = -1
        fired = False
        for i in range(n):
            if b.day_id[i] != cur_d:
                cur_d = b.day_id[i]
                fired = False
            if (not fired) and raw_s[i] != 0:
                entry[i] = raw_s[i]
                fired = True
        mid_or = 0.5 * (or_h + or_l)
        sig_exit = np.where((c < mid_or) & np.isfinite(mid_or), 1, np.where((c > mid_or) & np.isfinite(mid_or), -1, 0)).astype(np.int8)

    elif family == "F13_INTRADAY_SHORT_US":
        # Opus §5.2 + Runde-2 P3: US RTH-only Intraday Short Weakness (flat by EOD -> 0 overnight drift, 0 borrow)
        # Includes causal SEC Rule 201 Short-Sale Restriction (SSR) guard: if intraday low drops >= 10% below
        # prior day's close, new market shorts are blocked for the rest of that day AND the next trading day!
        # p1 = intraday lookback (6, 10, 15, 20), p2 = weak-close / breakdown ATR buffer (0.0, 0.25, 0.5)
        n_lb = int(p1)
        buf = float(p2)
        pl = fc.prev_low(n_lb)
        ema_fast = fc.ema(max(5, n_lb))
        atr = fc.atr(14)
        mod = b.minute_of_day

        # Compute causal SSR mask (no lookahead!)
        ssr_blocked = np.zeros(n, dtype=bool)
        prev_day_close = np.nan
        cur_day = -1
        ssr_days_rem = 0
        triggered_today = False
        for i in range(n):
            if b.day_id[i] != cur_day:
                if i > 0:
                    prev_day_close = c[i - 1]
                cur_day = b.day_id[i]
                if triggered_today:
                    ssr_days_rem = 1  # Next full trading day blocked under SEC Rule 201
                elif ssr_days_rem > 0:
                    ssr_days_rem -= 1
                triggered_today = False
            if (not np.isnan(prev_day_close)) and prev_day_close > 0.0 and l[i] <= 0.90 * prev_day_close:
                triggered_today = True
            if triggered_today or ssr_days_rem > 0:
                ssr_blocked[i] = True

        # Entry between 10:00 NY (600) and 14:30 NY (870) on breakdown below prev_low & weak close, SSR-compliant
        in_window = (mod >= 600) & (mod <= 870) & (~ssr_blocked)
        short_cond = in_window & (c < pl - buf * atr) & (c < o) & np.isfinite(pl) & np.isfinite(atr)
        entry = np.where(short_cond, -1, 0).astype(np.int8)
        sig_exit = np.where((c > ema_fast) & np.isfinite(ema_fast), -1, 0).astype(np.int8)

    elif family == "F02_EMA_CROSS_BASE":
        # Pure baseline reference (never evolved)
        fast_p = int(p1)
        slow_p = int(p2)
        ef = fc.ema(fast_p)
        es = fc.ema(slow_p)
        diff = ef - es
        diff_prev = np.full(n, np.nan, dtype=np.float64)
        diff_prev[1:] = diff[:-1]
        long_cond = (diff > 0.0) & (diff_prev <= 0.0) & np.isfinite(diff) & np.isfinite(diff_prev)
        short_cond = (diff < 0.0) & (diff_prev >= 0.0) & np.isfinite(diff) & np.isfinite(diff_prev)
        entry = np.where(long_cond, 1, np.where(short_cond, -1, 0)).astype(np.int8)
        sig_exit = np.where((diff < 0.0) & np.isfinite(diff), 1, np.where((diff > 0.0) & np.isfinite(diff), -1, 0)).astype(np.int8)

    else:
        raise ValueError(f"Unknown strategy family: {family}")

    return entry, sig_exit


def compute_filter_mask(fc: FeatureCache, filter_name: str, raw_entry: np.ndarray) -> np.ndarray:
    """
    Fixed-threshold context filter (Opus §4.3 — zero extra searched thresholds!).
    Returns boolean mask of bars where `raw_entry` is allowed to pass.
    """
    c = fc.bars.c
    n = len(c)
    if filter_name == "TREND_ALIGN":
        e200 = fc.ema(200)
        ok_long = (raw_entry == 1) & (c > e200) & np.isfinite(e200)
        ok_short = (raw_entry == -1) & (c < e200) & np.isfinite(e200)
        return ok_long | ok_short
    elif filter_name == "ADX_TREND":
        adx = fc.adx(14)
        return (raw_entry != 0) & (adx > 22.0) & np.isfinite(adx)
    elif filter_name == "ADX_RANGE":
        adx = fc.adx(14)
        return (raw_entry != 0) & (adx < 25.0) & np.isfinite(adx)
    elif filter_name == "VOL_MID_HIGH":
        rk = fc.daily_atr_pct_rank(100)
        return (raw_entry != 0) & (rk >= 0.25) & np.isfinite(rk)
    elif filter_name == "RVOL_CONFIRM":
        rv = fc.rvol(20)
        return (raw_entry != 0) & (rv >= 1.20) & np.isfinite(rv)
    else:
        raise ValueError(f"Unknown filter: {filter_name}")


def build_filtered_signals(
    fc: FeatureCache,
    family: str,
    p1: float,
    p2: float,
    filters: Tuple[str, ...],
) -> Tuple[np.ndarray, np.ndarray, float]:
    """
    Returns (filtered_entry_sig, exit_sig, pass_fraction_of_raw_signals).
    """
    raw_e, ex = compute_raw_family_signals(fc, family, p1, p2)
    raw_cnt = int(np.sum(raw_e != 0))
    if not filters or raw_cnt == 0:
        return raw_e, ex, 1.0

    mask = raw_e != 0
    for fname in filters:
        mask &= compute_filter_mask(fc, fname, raw_e)
    filt_e = np.where(mask, raw_e, 0).astype(np.int8)
    pass_frac = float(np.sum(filt_e != 0)) / float(raw_cnt)
    return filt_e, ex, pass_frac
