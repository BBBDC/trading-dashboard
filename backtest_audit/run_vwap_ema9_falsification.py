#!/usr/bin/env python3
"""
backtest_audit/run_vwap_ema9_falsification.py
=============================================
Pre-registered Falsification Backtest for:
  TradingView: "VWAP & 9 EMA A+ Trend Strategy [4 ATR Lock] - ECFx_FuloMath"
  Pub ID: PUB;d6980d99052c4789b374581e67955375

Reads frozen parameters from knowledge_base/VWAP_EMA9_4ATR_PREREGISTRATION.json.
Holdout (>= 2024-01-01) is strictly locked and untouched unless IS+VAL gates pass.
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import duckdb
import numpy as np
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent.parent
LAKE_DIR = BASE_DIR / "knowledge_base" / "parquet_lake"
PREREG_PATH = BASE_DIR / "knowledge_base" / "VWAP_EMA9_4ATR_PREREGISTRATION.json"
OUT_JSON = BASE_DIR / "knowledge_base" / "audit_cache" / "vwap_ema9_falsification_report.json"
OUT_MD = BASE_DIR / "knowledge_base" / "audit_cache" / "vwap_ema9_falsification_report.md"


def _ts_utc(date_str: str, end_of_day: bool = False) -> int:
    dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    if end_of_day:
        dt = dt.replace(hour=23, minute=59, second=59)
    return int(dt.timestamp())


def load_parquet_numpy(symbol: str, tf: str) -> Tuple[np.ndarray, ...]:
    """Load (t, o, h, l, c, v) as float64/int64 numpy arrays sorted by t ASC."""
    p = LAKE_DIR / tf / symbol / "data.parquet"
    if not p.exists():
        raise FileNotFoundError(f"Missing parquet: {p}")
    con = duckdb.connect(database=":memory:")
    try:
        rows = con.execute(
            f"SELECT t, o, h, l, c, v FROM read_parquet('{p}') ORDER BY t ASC"
        ).fetchnumpy()
    finally:
        con.close()
    return (
        rows["t"].astype(np.int64),
        rows["o"].astype(np.float64),
        rows["h"].astype(np.float64),
        rows["l"].astype(np.float64),
        rows["c"].astype(np.float64),
        rows["v"].astype(np.float64),
    )


def calc_ema(arr: np.ndarray, length: int) -> np.ndarray:
    """Causal EMA initialized with SMA of first `length` elements (Pine ta.ema)."""
    n = len(arr)
    if n < length or length <= 0:
        return np.full(n, np.nan, dtype=np.float64)
    s = pd.Series(arr, dtype=np.float64)
    # Seed at index length-1 with SMA of first `length` values, then ewm(adjust=False)
    seed = float(np.mean(arr[:length]))
    seeded = s.copy()
    seeded.iloc[: length - 1] = np.nan
    seeded.iloc[length - 1] = seed
    return seeded.ewm(span=length, adjust=False).mean().to_numpy(dtype=np.float64)


def calc_rma(arr: np.ndarray, length: int) -> np.ndarray:
    """Causal Wilder RMA initialized with SMA of first `length` non-nan elements."""
    n = len(arr)
    if n < length or length <= 0:
        return np.full(n, np.nan, dtype=np.float64)
    valid = np.flatnonzero(~np.isnan(arr))
    if len(valid) < length:
        return np.full(n, np.nan, dtype=np.float64)
    start = int(valid[0])
    if start + length > n:
        return np.full(n, np.nan, dtype=np.float64)
    seed = float(np.mean(arr[start : start + length]))
    seeded = pd.Series(arr, dtype=np.float64)
    seeded.iloc[: start + length - 1] = np.nan
    seeded.iloc[start + length - 1] = seed
    return seeded.ewm(alpha=1.0 / length, adjust=False).mean().to_numpy(dtype=np.float64)


def calc_vwap_utc(t: np.ndarray, c: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Session VWAP(close) resetting at 00:00 UTC daily (matches Pine ta.vwap(close) on Binance)."""
    days = t // 86400
    df = pd.DataFrame({"day": days, "pv": c * v, "v": v})
    grp = df.groupby("day", sort=False)
    cum_pv = grp["pv"].cumsum().to_numpy(dtype=np.float64)
    cum_v = grp["v"].cumsum().to_numpy(dtype=np.float64)
    return np.where(cum_v > 0.0, cum_pv / cum_v, c)


def calc_atr(h: np.ndarray, l: np.ndarray, c: np.ndarray, length: int) -> np.ndarray:
    """Wilder ATR (Pine ta.atr)."""
    prev_c = np.empty_like(c)
    prev_c[0] = c[0]
    prev_c[1:] = c[:-1]
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev_c), np.abs(l - prev_c)))
    tr[0] = h[0] - l[0]
    return calc_rma(tr, length)


def calc_adx_wilder(h: np.ndarray, l: np.ndarray, c: np.ndarray, length: int) -> np.ndarray:
    """Standard Wilder ADX (Pine ta.dmi(length, length))."""
    n = len(c)
    prev_c = np.roll(c, 1)
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev_c), np.abs(l - prev_c)))
    up = np.diff(h, prepend=h[0])
    down = -np.diff(l, prepend=l[0])
    plus_dm = np.where((up > down) & (up > 0.0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0.0), down, 0.0)

    tr_s = calc_rma(tr[1:], length)
    p_s = calc_rma(plus_dm[1:], length)
    m_s = calc_rma(minus_dm[1:], length)

    dx = np.full(n, np.nan, dtype=np.float64)
    valid = (~np.isnan(tr_s)) & (tr_s > 0.0)
    plus = np.zeros_like(tr_s)
    minus = np.zeros_like(tr_s)
    plus[valid] = 100.0 * p_s[valid] / tr_s[valid]
    minus[valid] = 100.0 * m_s[valid] / tr_s[valid]
    s = plus + minus
    dx_sub = np.full_like(tr_s, np.nan)
    dx_sub[valid] = 100.0 * np.abs(plus[valid] - minus[valid]) / np.where(s[valid] == 0.0, 1.0, s[valid])
    dx[1:] = dx_sub
    return calc_rma(dx, length)


def calc_adx_buggy(h: np.ndarray, l: np.ndarray, c: np.ndarray, length: int) -> np.ndarray:
    """Exact reproduction of the buggy ADX in Pine Script lines 33-40."""
    n = len(c)
    prev_c = np.roll(c, 1)
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev_c), np.abs(l - prev_c)))
    dh = np.diff(h, prepend=h[0])
    dl = np.diff(l, prepend=l[0])
    cmp_val = np.where(dl < 0.0, 0.0, dl)
    dir_g = np.where((dh > cmp_val) & (dh > 0.0), dh, 0.0)
    dir_l = np.where(dl < 0.0, -dl, 0.0)

    tr_s = calc_rma(tr[1:], length)
    sum_g = calc_rma(dir_g[1:], length)
    sum_l = calc_rma(dir_l[1:], length)

    dx = np.full(n, np.nan, dtype=np.float64)
    valid = (~np.isnan(tr_s)) & (tr_s > 0.0)
    plus = np.zeros_like(tr_s)
    minus = np.zeros_like(tr_s)
    plus[valid] = 100.0 * sum_g[valid] / tr_s[valid]
    minus[valid] = 100.0 * sum_l[valid] / tr_s[valid]
    s = plus + minus
    dx_sub = np.full_like(tr_s, np.nan)
    dx_sub[valid] = 100.0 * np.abs(plus[valid] - minus[valid]) / np.where(s[valid] == 0.0, 1.0, s[valid])
    dx[1:] = dx_sub
    return calc_rma(dx, length)


def calc_session_mask(t: np.ndarray) -> np.ndarray:
    """07:00-16:00 UTC, Mon-Fri (Pine '0700-1600:23456' in UTC)."""
    days = t // 86400
    # 1970-01-01 (day 0) was Thursday (weekday=3). (days + 3) % 7 -> Mon=0..Fri=4, Sat=5, Sun=6
    weekday = (days + 3) % 7
    sec_in_day = t % 86400
    return (weekday < 5) & (sec_in_day >= 7 * 3600) & (sec_in_day < 16 * 3600)


def simulate_variant(
    t: np.ndarray,
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    ema9: np.ndarray,
    ema200: np.ndarray,
    vwap: np.ndarray,
    atr: np.ndarray,
    adx: np.ndarray,
    in_session: np.ndarray,
    variant: str,
    cost_rt_bps: float,
    split_start_ts: int,
    split_end_ts: int,
    params: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Simulate V0_ORIGINAL, V1_CLEANED, or V2_ABLATION on [split_start_ts, split_end_ts].
    Returns trade list and summary metrics.
    """
    n = len(t)
    adx_thresh = float(params["adx_threshold"])
    sl_mult = float(params["sl_mult"])
    tp_mult = float(params["tp_mult"])
    lock_trig = float(params["lock_trigger"])
    lock_trail = float(params["lock_trail"])
    cost_frac = cost_rt_bps / 10000.0

    use_filters = variant in ("V0_ORIGINAL", "V1_CLEANED")
    is_v0 = variant == "V0_ORIGINAL"

    # Compute causal signals on bar i (executed at open of i+1) - vectorized
    valid_base = (
        ~np.isnan(ema9)
        & ~np.isnan(np.roll(ema9, 1))
        & ~np.isnan(vwap)
        & ~np.isnan(np.roll(vwap, 1))
        & ~np.isnan(atr)
        & (atr > 0.0)
        & in_session
    )
    valid_base[0] = False
    valid_base[-1] = False

    if use_filters:
        valid_filt = valid_base & (~np.isnan(ema200)) & (~np.isnan(adx)) & (adx > adx_thresh)
        macro_long = c > ema200
        macro_short = c < ema200
    else:
        valid_filt = valid_base
        macro_long = np.ones(n, dtype=bool)
        macro_short = np.ones(n, dtype=bool)

    ema9_prev = np.roll(ema9, 1)
    vwap_prev = np.roll(vwap, 1)
    cross_up = (ema9_prev <= vwap_prev) & (ema9 > vwap)
    cross_dn = (ema9_prev >= vwap_prev) & (ema9 < vwap)

    long_sig = valid_filt & cross_up & macro_long
    short_sig = valid_filt & cross_dn & macro_short

    # Sequential execution
    pos = 0  # 0 flat, 1 long, -1 short
    entry_price = 0.0
    entry_atr = 0.0
    entry_ts = 0
    active_sl = 0.0
    active_tp = 0.0
    bars_held = 0

    trades_r: List[float] = []
    trades_pct: List[float] = []
    trades_ts: List[int] = []

    def _record_trade(direction: int, ent_p: float, ext_p: float, ent_atr: float, ent_ts: int) -> None:
        if ent_ts < split_start_ts or ent_ts > split_end_ts:
            return
        raw_ret = direction * (ext_p - ent_p) / ent_p
        net_ret = raw_ret - cost_frac
        risk_pct = (sl_mult * ent_atr) / ent_p
        r_mult = net_ret / risk_pct if risk_pct > 0.0 else 0.0
        trades_pct.append(net_ret)
        trades_r.append(r_mult)
        trades_ts.append(ent_ts)

    for i in range(1, n):
        # Check if signal on i-1 wants to open/reverse at open of i
        sig = 0
        if long_sig[i - 1]:
            sig = 1
        elif short_sig[i - 1]:
            sig = -1

        if pos == 0 and sig != 0:
            pos = sig
            entry_price = o[i]
            entry_atr = atr[i - 1]  # signal-bar ATR
            entry_ts = int(t[i])
            bars_held = 0
            if not is_v0:
                # V1/V2: SL/TP active immediately on fill bar i using frozen entry_atr
                active_sl = entry_price - pos * sl_mult * entry_atr
                active_tp = entry_price + pos * tp_mult * entry_atr
        elif pos != 0 and sig == -pos:
            # Stop-and-reverse at open of i
            _record_trade(pos, entry_price, o[i], entry_atr, entry_ts)
            pos = sig
            entry_price = o[i]
            entry_atr = atr[i - 1]
            entry_ts = int(t[i])
            bars_held = 0
            if not is_v0:
                active_sl = entry_price - pos * sl_mult * entry_atr
                active_tp = entry_price + pos * tp_mult * entry_atr

        if pos == 0:
            continue

        # Check intrabar SL/TP on bar i
        exited = False
        if is_v0:
            # In V0, SL/TP was only placed at close of fill bar (bars_held == 0 is unprotected!)
            if bars_held >= 1:
                hit_sl = (l[i] <= active_sl) if pos == 1 else (h[i] >= active_sl)
                hit_tp = (h[i] >= active_tp) if pos == 1 else (l[i] <= active_tp)
                if hit_sl and hit_tp:
                    # Conservative SL-first
                    _record_trade(pos, entry_price, active_sl, entry_atr, entry_ts)
                    pos = 0
                    exited = True
                elif hit_sl:
                    _record_trade(pos, entry_price, active_sl, entry_atr, entry_ts)
                    pos = 0
                    exited = True
                elif hit_tp:
                    _record_trade(pos, entry_price, active_tp, entry_atr, entry_ts)
                    pos = 0
                    exited = True
        else:
            # V1/V2: SL/TP active from fill bar i onwards, SL-first on conflict
            hit_sl = (l[i] <= active_sl) if pos == 1 else (h[i] >= active_sl)
            hit_tp = (h[i] >= active_tp) if pos == 1 else (l[i] <= active_tp)
            if hit_sl:
                _record_trade(pos, entry_price, active_sl, entry_atr, entry_ts)
                pos = 0
                exited = True
            elif hit_tp:
                _record_trade(pos, entry_price, active_tp, entry_atr, entry_ts)
                pos = 0
                exited = True

        if not exited and pos != 0:
            # End-of-bar SL/TP initialization (V0) & 4 ATR Lock update
            cur_atr = atr[i] if is_v0 else entry_atr
            if is_v0 and bars_held == 0:
                active_sl = entry_price - pos * sl_mult * cur_atr
                active_tp = entry_price + pos * tp_mult * cur_atr

            if pos == 1 and h[i] >= (entry_price + cur_atr * lock_trig):
                locked_sl = c[i] - cur_atr * lock_trail
                if locked_sl > active_sl:
                    active_sl = locked_sl
            elif pos == -1 and l[i] <= (entry_price - cur_atr * lock_trig):
                locked_sl = c[i] + cur_atr * lock_trail
                if locked_sl < active_sl:
                    active_sl = locked_sl

            bars_held += 1

    return summarize_trades(trades_r, trades_pct, trades_ts, risk_per_trade=0.005 if not is_v0 else None)


def summarize_trades(
    trades_r: List[float],
    trades_pct: List[float],
    trades_ts: List[int],
    risk_per_trade: Optional[float] = 0.005,
) -> Dict[str, Any]:
    n = len(trades_r)
    if n == 0:
        return {
            "n_trades": 0,
            "win_rate": 0.0,
            "profit_factor": 0.0,
            "net_exp_r": 0.0,
            "net_exp_pct": 0.0,
            "sharpe_trade": 0.0,
            "max_dd_pct": 0.0,
            "total_return_pct": 0.0,
        }
    arr_r = np.array(trades_r, dtype=np.float64)
    arr_p = np.array(trades_pct, dtype=np.float64)

    # For V0: 10% of equity nominal sizing; for V1/V2: 0.5% risk per trade (1R = 0.5% equity)
    if risk_per_trade is not None:
        eq_rets = arr_r * risk_per_trade
    else:
        eq_rets = arr_p * 0.10

    wins = eq_rets[eq_rets > 0]
    losses = eq_rets[eq_rets < 0]
    gross_win = float(np.sum(wins)) if len(wins) > 0 else 0.0
    gross_loss = float(abs(np.sum(losses))) if len(losses) > 0 else 0.0
    pf = (gross_win / gross_loss) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)

    std = float(np.std(eq_rets, ddof=1)) if n > 1 else 0.0
    sharpe = (float(np.mean(eq_rets)) / std * math.sqrt(n)) if std > 0 else 0.0

    # Equity curve & max DD
    eq = np.cumprod(1.0 + eq_rets)
    peak = np.maximum.accumulate(np.insert(eq, 0, 1.0))[1:]
    dd = (peak - eq) / peak
    max_dd = float(np.max(dd)) * 100.0 if len(dd) > 0 else 0.0
    tot_ret = (float(eq[-1]) - 1.0) * 100.0

    return {
        "n_trades": n,
        "win_rate": round(float(np.mean(arr_r > 0)) * 100.0, 2),
        "profit_factor": round(pf, 3),
        "net_exp_r": round(float(np.mean(arr_r)), 4),
        "net_exp_pct": round(float(np.mean(arr_p)) * 100.0, 4),
        "sharpe_trade": round(sharpe, 3),
        "max_dd_pct": round(max_dd, 2),
        "total_return_pct": round(tot_ret, 2),
    }


def run_null_benchmark(
    t: np.ndarray,
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    atr: np.ndarray,
    in_session: np.ndarray,
    cost_rt_bps: float,
    split_start_ts: int,
    split_end_ts: int,
    target_n_trades: int,
    v1_exp_r: float,
    params: Dict[str, Any],
    n_seeds: int = 500,
    rng_seed: int = 42,
) -> Dict[str, Any]:
    """
    V3_NULL_RANDOM: Precompute exact V1-exit outcomes for every valid session bar,
    then run `n_seeds` non-overlapping random-entry simulations matching target_n_trades.
    """
    if target_n_trades < 10:
        return {"p_value": 1.0, "null_mean_exp_r": 0.0, "null_std_exp_r": 0.0}

    n = len(t)
    sl_mult = float(params["sl_mult"])
    tp_mult = float(params["tp_mult"])
    lock_trig = float(params["lock_trigger"])
    lock_trail = float(params["lock_trail"])
    cost_frac = cost_rt_bps / 10000.0

    # Candidate signal bars i (where i+1 is inside split and atr[i] > 0) - vectorized
    t_next = np.roll(t, -1)
    cand_mask = in_session & (~np.isnan(atr)) & (atr > 0.0) & (t_next >= split_start_ts) & (t_next <= split_end_ts)
    cand_mask[0] = False
    cand_mask[-1] = False
    cand_arr = np.flatnonzero(cand_mask)

    if len(cand_arr) < target_n_trades:
        return {"p_value": 1.0, "null_mean_exp_r": 0.0, "null_std_exp_r": 0.0}

    rng = np.random.default_rng(rng_seed)
    max_pool = max(15000, min(len(cand_arr), target_n_trades * 5))
    if len(cand_arr) > max_pool:
        pool_idx = np.sort(rng.choice(len(cand_arr), size=max_pool, replace=False))
        cand_arr = cand_arr[pool_idx]

    m = len(cand_arr)
    long_r = np.zeros(m, dtype=np.float64)
    long_exit = np.zeros(m, dtype=np.int64)
    short_r = np.zeros(m, dtype=np.float64)
    short_exit = np.zeros(m, dtype=np.int64)

    max_hold = 500  # safety cap for pathological flat bars
    for idx_pos, sig_i in enumerate(cand_arr):
        fill_i = sig_i + 1
        ent_p = o[fill_i]
        ent_atr = atr[sig_i]
        risk_pct = (sl_mult * ent_atr) / ent_p

        for direction, out_r, out_ex in ((1, long_r, long_exit), (-1, short_r, short_exit)):
            sl = ent_p - direction * sl_mult * ent_atr
            tp = ent_p + direction * tp_mult * ent_atr
            ex_bar = min(n - 1, fill_i + max_hold)
            ex_p = c[ex_bar]
            for j in range(fill_i, min(n, fill_i + max_hold + 1)):
                if direction == 1:
                    if l[j] <= sl:
                        ex_bar, ex_p = j, sl
                        break
                    if h[j] >= tp:
                        ex_bar, ex_p = j, tp
                        break
                    if h[j] >= ent_p + ent_atr * lock_trig:
                        sl = max(sl, c[j] - ent_atr * lock_trail)
                else:
                    if h[j] >= sl:
                        ex_bar, ex_p = j, sl
                        break
                    if l[j] <= tp:
                        ex_bar, ex_p = j, tp
                        break
                    if l[j] <= ent_p - ent_atr * lock_trig:
                        sl = min(sl, c[j] + ent_atr * lock_trail)
            raw_ret = direction * (ex_p - ent_p) / ent_p
            net_ret = raw_ret - cost_frac
            out_r[idx_pos] = net_ret / risk_pct if risk_pct > 0 else 0.0
            out_ex[idx_pos] = ex_bar

    null_means = np.empty(n_seeds, dtype=np.float64)
    for s in range(n_seeds):
        # Sample candidate positions uniformly, enforce non-overlap, take up to target_n_trades
        perm = rng.choice(m, size=min(m, target_n_trades * 3), replace=False)
        perm.sort()
        last_ex = -1
        acc = 0.0
        cnt = 0
        for p_idx in perm:
            fill_i = int(cand_arr[p_idx]) + 1
            if fill_i <= last_ex:
                continue
            if rng.random() < 0.5:
                acc += long_r[p_idx]
                last_ex = int(long_exit[p_idx])
            else:
                acc += short_r[p_idx]
                last_ex = int(short_exit[p_idx])
            cnt += 1
            if cnt >= target_n_trades:
                break
        null_means[s] = acc / cnt if cnt > 0 else 0.0

    p_val = float(np.mean(null_means >= v1_exp_r))
    return {
        "p_value": round(p_val, 4),
        "null_mean_exp_r": round(float(np.mean(null_means)), 4),
        "null_std_exp_r": round(float(np.std(null_means, ddof=1)), 4),
        "n_seeds": n_seeds,
    }


def main() -> None:
    prereg = json.loads(PREREG_PATH.read_text(encoding="utf-8"))
    params = prereg["author_defaults"]
    splits = prereg["splits"]
    is_start = _ts_utc(splits["is_start"])
    is_end = _ts_utc(splits["is_end"], end_of_day=True)
    val_start = _ts_utc(splits["val_start"])
    val_end = _ts_utc(splits["val_end"], end_of_day=True)

    base_cost = float(prereg["costs"]["base_cost_rt_bps"])
    stress_cost = float(prereg["costs"]["stress_cost_rt_bps"])

    results: List[Dict[str, Any]] = []

    for tf in prereg["timeframes"]:
        for sym in prereg["universe"]:
            print(f"[RUN] {sym} {tf} ...", flush=True)
            t, o, h, l, c, v = load_parquet_numpy(sym, tf)
            # Restrict array to <= val_end so Holdout is never even touched
            mask_no_holdout = t <= val_end
            t, o, h, l, c, v = (
                t[mask_no_holdout],
                o[mask_no_holdout],
                h[mask_no_holdout],
                l[mask_no_holdout],
                c[mask_no_holdout],
                v[mask_no_holdout],
            )

            ema9 = calc_ema(c, int(params["ema_len"]))
            ema200 = calc_ema(c, int(params["macro_len"]))
            vwap = calc_vwap_utc(t, c, v)
            atr = calc_atr(h, l, c, int(params["atr_len"]))
            adx_wilder = calc_adx_wilder(h, l, c, int(params["adx_len"]))
            adx_buggy = calc_adx_buggy(h, l, c, int(params["adx_len"]))
            in_sess = calc_session_mask(t)

            # V0, V1, V2 on IS and VAL and IS+VAL
            row: Dict[str, Any] = {"symbol": sym, "tf": tf}
            for var_name, adx_arr in (
                ("V0_ORIGINAL", adx_buggy),
                ("V1_CLEANED", adx_wilder),
                ("V2_ABLATION", adx_wilder),
            ):
                m_is = simulate_variant(
                    t, o, h, l, c, ema9, ema200, vwap, atr, adx_arr, in_sess,
                    var_name, base_cost, is_start, is_end, params,
                )
                m_val = simulate_variant(
                    t, o, h, l, c, ema9, ema200, vwap, atr, adx_arr, in_sess,
                    var_name, base_cost, val_start, val_end, params,
                )
                m_all = simulate_variant(
                    t, o, h, l, c, ema9, ema200, vwap, atr, adx_arr, in_sess,
                    var_name, base_cost, is_start, val_end, params,
                )
                row[var_name] = {"IS": m_is, "VAL": m_val, "IS_VAL": m_all}

            # V1 1.5x Stress Cost on IS+VAL
            v1_stress = simulate_variant(
                t, o, h, l, c, ema9, ema200, vwap, atr, adx_wilder, in_sess,
                "V1_CLEANED", stress_cost, is_start, val_end, params,
            )
            row["V1_STRESS_1_5X"] = v1_stress

            # V3 Null Benchmark on IS+VAL
            v1_all = row["V1_CLEANED"]["IS_VAL"]
            null_res = run_null_benchmark(
                t, o, h, l, c, atr, in_sess, base_cost, is_start, val_end,
                v1_all["n_trades"], v1_all["net_exp_r"], params,
                n_seeds=int(prereg["null_benchmark"]["n_seeds"]),
                rng_seed=int(prereg["null_benchmark"]["rng_seed"]),
            )
            row["V3_NULL_RANDOM"] = null_res
            results.append(row)

    # Evaluate Kill Gates per timeframe
    gates = prereg["kill_gates"]
    tf_gate_summary: Dict[str, Any] = {}
    overall_pass = False

    for tf in prereg["timeframes"]:
        tf_rows = [r for r in results if r["tf"] == tf]
        eligible = [r for r in tf_rows if r["V1_CLEANED"]["IS"]["n_trades"] >= gates["min_trades_is"]]
        pf_pass = [r for r in eligible if r["V1_CLEANED"]["IS_VAL"]["profit_factor"] >= gates["min_net_pf_v1"]]
        null_pass = [r for r in eligible if r["V3_NULL_RANDOM"]["p_value"] < gates["max_null_p_value"]]
        stress_pass = [r for r in eligible if r["V1_STRESS_1_5X"]["profit_factor"] >= gates["min_stress_pf_1_5x"]]
        oos_pass = [
            r for r in eligible
            if r["V1_CLEANED"]["IS"]["sharpe_trade"] > 0
            and r["V1_CLEANED"]["VAL"]["sharpe_trade"] > 0
            and r["V1_CLEANED"]["VAL"]["sharpe_trade"] >= gates["min_val_to_is_sharpe_ratio"] * r["V1_CLEANED"]["IS"]["sharpe_trade"]
        ]
        passed_tf = (
            len(pf_pass) >= gates["min_assets_passing_pf"]
            and len(null_pass) >= gates["min_assets_passing_pf"]
            and len(oos_pass) >= gates["min_assets_passing_pf"]
            and len(stress_pass) >= gates["min_assets_passing_pf"]
        )
        if passed_tf:
            overall_pass = True
        tf_gate_summary[tf] = {
            "eligible_assets": len(eligible),
            "pf_pass_count": len(pf_pass),
            "null_pass_count": len(null_pass),
            "oos_pass_count": len(oos_pass),
            "stress_1_5x_pass_count": len(stress_pass),
            "tf_passed": passed_tf,
        }

    report = {
        "study": prereg["study"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "overall_verdict": "PASS_TO_HOLDOUT" if overall_pass else "KILLED_AT_IS_VAL",
        "tf_gate_summary": tf_gate_summary,
        "results": results,
    }

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, indent=2), encoding="utf-8")

    # Write concise markdown summary
    lines = [
        f"# Falsification Report: {prereg['study']}",
        f"- **Verdict:** `{report['overall_verdict']}`",
        f"- **Generated (UTC):** {report['generated_at']}",
        "",
        "## Gate Summary by Timeframe (IS + VAL, 20 bps RT base cost)",
        "| TF | Eligible (>=200 IS) | V1 PF >= 1.10 | Beats Null (p<0.05) | OOS Sharpe >= 0.5x IS | Stress 1.5x PF >= 1.0 | TF Verdict |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for tf, g in tf_gate_summary.items():
        lines.append(
            f"| {tf} | {g['eligible_assets']}/5 | {g['pf_pass_count']}/5 | {g['null_pass_count']}/5 | {g['oos_pass_count']}/5 | {g['stress_1_5x_pass_count']}/5 | {'PASS' if g['tf_passed'] else 'KILL'} |"
        )
    lines.extend(["", "## Detailed Results (IS+VAL, 20 bps RT)", "| Asset | TF | V0 PF (Trades) | V1 PF (Trades) | V1 Exp(R) | V1 Sharpe (IS / VAL) | V2 Ablation PF | V3 Null p-val | Stress 1.5x PF |", "|---|---|---:|---:|---:|---|---:|---:|---:|"])
    for r in results:
        v0 = r["V0_ORIGINAL"]["IS_VAL"]
        v1 = r["V1_CLEANED"]["IS_VAL"]
        v1_is = r["V1_CLEANED"]["IS"]
        v1_val = r["V1_CLEANED"]["VAL"]
        v2 = r["V2_ABLATION"]["IS_VAL"]
        v3 = r["V3_NULL_RANDOM"]
        st = r["V1_STRESS_1_5X"]
        lines.append(
            f"| {r['symbol']} | {r['tf']} | {v0['profit_factor']:.2f} ({v0['n_trades']}) | {v1['profit_factor']:.2f} ({v1['n_trades']}) | {v1['net_exp_r']:+.3f}R | {v1_is['sharpe_trade']:+.2f} / {v1_val['sharpe_trade']:+.2f} | {v2['profit_factor']:.2f} ({v2['n_trades']}) | {v3['p_value']:.3f} | {st['profit_factor']:.2f} |"
        )
    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n[DONE] Verdict: {report['overall_verdict']}")
    print(f"Report written to {OUT_JSON} and {OUT_MD}")


if __name__ == "__main__":
    main()
