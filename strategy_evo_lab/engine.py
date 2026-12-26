"""
engine.py
=========
Strictly causal float64 execution & multi-asset portfolio simulation engine (v2.0).

Guarantees (verified by tests/test_causality.py & tests/test_costs_short.py):
1. Signal on Close[t] -> Entry/Signal-Exit strictly at Open[t+1] +/- slippage.
2. Stop-Loss is ACTIVE on the entry bar itself!
3. Conservative Intrabar ordering on bar t:
   (a) Pending exit from bar t-1 (signal-exit, time-stop, or prior close beyond trail) -> Open[t]
   (b) Intrabar SL (checked BEFORE TP!) -> min(Open[t], SL) or max(Open[t], SL) +/- slip + stop_surcharge
   (c) Intrabar Limit TP -> strictly pierced (H > TP or L < TP), fill at EXACT TP (no gap bonus!)
   (d) Ambiguous bar (both SL and TP hit on same bar) -> conservatively resolved as SL and counted
   (e) Trailing stop updated after Close[t], active from t+1 (if Close[t] already breached trail -> pending exit Open[t+1])
4. Open positions at end of evaluation window [eval_start_ts, eval_end_ts] are Marked-to-Market
   at the final bar's Close (never silently dropped!).
5. Exact carry/funding/borrow accounting prorated by actual holding seconds.
6. Includes an independent pure-Python reference engine (`reference_simulate_asset`) for parity testing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from .config import (
    CostModel,
    DEFAULT_MAX_CONCURRENT_POS_CRYPTO,
    DEFAULT_MAX_CONCURRENT_POS_US,
    DEFAULT_MAX_GROSS_LEVERAGE,
    DEFAULT_MAX_NOTIONAL_FRAC,
    DEFAULT_MAX_PER_SECTOR_US,
    DEFAULT_MIN_SL_COST_MULT,
    DEFAULT_RISK_PER_TRADE,
    get_symbol_sector,
)
from .data_loader import AssetBars, MarketBundle
from .indicators import HAS_NUMBA, njit

# Exit reason integer codes (Numba-friendly)
EXIT_SL = 1
EXIT_TP = 2
EXIT_TRAIL = 3
EXIT_SIGNAL = 4
EXIT_TIME = 5
EXIT_EOD = 6
EXIT_MTM = 7


@dataclass
class TradeRecord:
    symbol: str
    sector: str
    direction: int           # +1 Long, -1 Short
    entry_idx: int
    exit_idx: int
    entry_ts: int            # t_open of entry bar
    exit_ts: int             # t_close (or t_open for open-fill) of exit bar
    entry_day: int           # YYYYMMDD
    exit_day: int            # YYYYMMDD
    entry_price: float       # Effective price after entry slippage
    exit_price: float        # Effective price after exit slippage
    init_sl: float
    init_risk_frac: float    # |entry_price - init_sl| / entry_price
    gross_ret: float         # Direction-adjusted price return before fee/carry
    fee_cost_frac: float     # Total fee fraction (entry + exit)
    carry_cost_frac: float   # Funding / borrow fraction
    net_ret: float           # Net notional return after slip, fees, carry
    net_r: float             # net_ret / init_risk_frac
    hold_bars: int
    exit_reason: int
    ambiguous_bar: bool
    notional_weight: float = 0.0  # Filled during portfolio simulation


@dataclass
class AssetSimResult:
    symbol: str
    trades: List[TradeRecord]
    ambiguous_bars: int
    cost_gate_rejected: int
    daily_days: np.ndarray        # Sorted unique int32 YYYYMMDD in eval window
    daily_net_ret: np.ndarray     # Float64 daily mark-to-market net return (1R=risk_per_trade, notional capped)
    daily_bm_ret: np.ndarray      # Float64 daily buy-and-hold close-to-close return


@dataclass
class PortfolioSimResult:
    trades_all: List[TradeRecord]        # Before portfolio concurrency caps
    trades_executed: List[TradeRecord]   # After portfolio concurrency & sector caps
    rejected_by_caps: int
    ambiguous_bars: int
    cost_gate_rejected: int
    days: np.ndarray                     # int32 YYYYMMDD
    daily_net_ret: np.ndarray            # Equal-sector-weighted daily net portfolio returns (after caps)
    daily_raw_basket_ret: np.ndarray     # Uncapped equal-sector-weighted daily net returns
    daily_bm_ret: np.ndarray             # Equal-sector-weighted daily benchmark returns
    daily_rf_ret: np.ndarray             # Daily risk-free rate (IRX)
    daily_active_positions: np.ndarray   # Number of concurrent active positions each day
    per_asset_trades: Dict[str, List[TradeRecord]] = field(default_factory=dict)


@njit(fastmath=False)
def _simulate_asset_kernel(
    t_open: np.ndarray,
    t_close: np.ndarray,
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    daily_atr: np.ndarray,
    day_id: np.ndarray,
    mod: np.ndarray,
    entry_sig: np.ndarray,       # int8 array: +1 long, -1 short, 0 none (computed at Close[i])
    exit_sig: np.ndarray,        # int8 array: 1 exit long, -1 exit short, 2 exit any, 0 none (at Close[i])
    eval_start_idx: int,
    eval_end_idx: int,           # inclusive
    sl_atr_mult: float,
    exit_mode: int,              # 0=ATR_TRAIL, 1=FIXED_RR, 2=SIGNAL_EXIT, 3=HYBRID_TRAIL_TIME
    exit_param: float,           # trail_atr_mult (modes 0,3) or rr_mult (mode 1)
    max_hold: int,
    eod_flat_min: int,           # >0 forces EOD flat at minute_of_day >= eod_flat_min (e.g. 945 = 15:45 NY)
    min_sl_cost_mult: float,
    fee_frac: float,
    base_slip_frac: float,
    atr_slip_coeff: float,
    stop_extra_frac: float,
    cost_scale: float,
    is_crypto: bool,
    long_carry_bp8h: float,
    short_carry_bp8h: float,
    short_borrow_pa: float,
    risk_per_trade: float,
    max_notional_frac: float,
):
    """
    Numba-compatible float64 causal bar-by-bar execution loop.
    Returns compact trade columns + per-bar mark-to-market net portfolio return array!
    """
    n = len(c)
    max_trades = max(16, (eval_end_idx - eval_start_idx + 2))
    tr_dir = np.zeros(max_trades, dtype=np.int8)
    tr_eidx = np.zeros(max_trades, dtype=np.int32)
    tr_xidx = np.zeros(max_trades, dtype=np.int32)
    tr_epx = np.zeros(max_trades, dtype=np.float64)
    tr_xpx = np.zeros(max_trades, dtype=np.float64)
    tr_sl = np.zeros(max_trades, dtype=np.float64)
    tr_rf = np.zeros(max_trades, dtype=np.float64)
    tr_gret = np.zeros(max_trades, dtype=np.float64)
    tr_fee = np.zeros(max_trades, dtype=np.float64)
    tr_carry = np.zeros(max_trades, dtype=np.float64)
    tr_nret = np.zeros(max_trades, dtype=np.float64)
    tr_nr = np.zeros(max_trades, dtype=np.float64)
    tr_hold = np.zeros(max_trades, dtype=np.int32)
    tr_reason = np.zeros(max_trades, dtype=np.int8)
    tr_ambig = np.zeros(max_trades, dtype=np.int8)
    n_trades = 0

    bar_pnl = np.zeros(n, dtype=np.float64)
    ambiguous_count = 0
    cost_rejected = 0

    in_pos = False
    pos_dir = 0
    entry_idx = -1
    entry_px = 0.0
    init_sl = 0.0
    curr_sl = 0.0
    tp_px = 0.0
    has_tp = False
    init_risk_frac = 0.0
    pos_weight = 0.0
    entry_fee_f = 0.0
    best_fav_px = 0.0
    pending_exit_reason = 0

    # Determine crypto carry rates under cost_scale
    if is_crypto:
        if cost_scale >= 2.0:
            c_long_bp = max(long_carry_bp8h * 3.0, 3.0) if long_carry_bp8h > 0.0 else 0.0
            c_short_bp = 1.0 if long_carry_bp8h > 0.0 else 0.0
        elif cost_scale >= 1.5:
            c_long_bp = long_carry_bp8h * 1.5
            c_short_bp = 0.5 if long_carry_bp8h > 0.0 else 0.0
        else:
            c_long_bp = long_carry_bp8h
            c_short_bp = short_carry_bp8h
        borrow_eff = 0.0
    else:
        c_long_bp = 0.0
        c_short_bp = 0.0
        if cost_scale >= 2.0:
            borrow_eff = short_borrow_pa * 3.0
        elif cost_scale >= 1.5:
            borrow_eff = short_borrow_pa * 1.5
        else:
            borrow_eff = short_borrow_pa

    for i in range(eval_start_idx, eval_end_idx + 1):
        oi = o[i]
        hi = h[i]
        li = l[i]
        ci = c[i]
        datr = daily_atr[i]
        if ci <= 0.0 or oi <= 0.0:
            if not in_pos:
                continue
            datr_pct = 0.01
        elif np.isnan(datr) or datr <= 0.0:
            datr_pct = 0.01
        else:
            datr_pct = datr / ci

        slip_norm = (base_slip_frac + atr_slip_coeff * datr_pct) * cost_scale
        slip_stop = (base_slip_frac + atr_slip_coeff * datr_pct + stop_extra_frac) * cost_scale
        prev_mark = c[i - 1] if i > 0 else oi

        # ------------------------------------------------------------------
        # STEP 1: Check ENTRY from signal on bar i-1 (only if flat & i > eval_start_idx or signal at i-1 valid)
        # Note: A signal at Close[i-1] executes at Open[i].
        # We only open new entries if i > 0 and not in_pos and not on the final bar (unless allowed, MTM handles it).
        # ------------------------------------------------------------------
        entered_this_bar = False
        if (not in_pos) and (i > 0) and (i < eval_end_idx):
            sig = entry_sig[i - 1]
            if sig != 0:
                # Use causal Daily ATR known at Close[i-1] to size stop!
                datr_prev = daily_atr[i - 1]
                if (not np.isnan(datr_prev)) and datr_prev > 0.0:
                    datr_prev_pct = datr_prev / o[i]
                    sl_dist = sl_atr_mult * datr_prev
                    sl_frac_raw = sl_dist / oi
                    rt_min = 2.0 * (fee_frac + (base_slip_frac + atr_slip_coeff * datr_prev_pct) * cost_scale)
                    if sl_frac_raw < min_sl_cost_mult * rt_min or sl_frac_raw <= 1e-6:
                        cost_rejected += 1
                    else:
                        slip_ent = (base_slip_frac + atr_slip_coeff * datr_prev_pct) * cost_scale
                        if sig == 1:
                            entry_px = oi * (1.0 + slip_ent)
                            init_sl = entry_px - sl_dist
                            if init_sl <= 0.0:
                                cost_rejected += 1
                                continue
                            init_risk_frac = (entry_px - init_sl) / entry_px
                            if exit_mode == 1:
                                tp_px = entry_px + exit_param * (entry_px - init_sl)
                                has_tp = True
                            else:
                                tp_px = 0.0
                                has_tp = False
                        else:
                            entry_px = oi * (1.0 - slip_ent)
                            init_sl = entry_px + sl_dist
                            init_risk_frac = (init_sl - entry_px) / entry_px
                            if exit_mode == 1:
                                tp_px = entry_px - exit_param * (init_sl - entry_px)
                                has_tp = tp_px > 0.0
                            else:
                                tp_px = 0.0
                                has_tp = False

                        if init_risk_frac > 1e-6:
                            in_pos = True
                            entered_this_bar = True
                            pos_dir = sig
                            entry_idx = i
                            curr_sl = init_sl
                            best_fav_px = entry_px
                            pending_exit_reason = 0
                            entry_fee_f = fee_frac
                            raw_w = risk_per_trade / init_risk_frac
                            pos_weight = raw_w if raw_w <= max_notional_frac else max_notional_frac
                            # Deduct entry fee immediately in bar_pnl (mark-to-market basis)
                            bar_pnl[i] -= pos_weight * entry_fee_f
                            prev_mark = entry_px

        if not in_pos:
            continue

        # ------------------------------------------------------------------
        # STEP 2: Manage OPEN position on bar i
        # (a) Pending Exit from bar i-1 (Signal-Exit, Time-Stop, Trail-Close-Breach, EOD) -> Open[i]
        # ------------------------------------------------------------------
        exited = False
        exit_px = 0.0
        exit_reason = 0
        was_ambig = 0

        if (not entered_this_bar) and (pending_exit_reason != 0):
            # Causal Open-exit slippage uses daily_atr[i-1] / oi (zero lookahead! Opus P1)
            dp_ex = daily_atr[i - 1] if i > 0 else datr
            dp_ex_pct = (dp_ex / oi) if ((not np.isnan(dp_ex)) and dp_ex > 0.0 and oi > 0.0) else 0.01
            slip_open_ex = (base_slip_frac + atr_slip_coeff * dp_ex_pct) * cost_scale
            if pos_dir == 1:
                exit_px = oi * (1.0 - slip_open_ex)
            else:
                exit_px = oi * (1.0 + slip_open_ex)
            exit_reason = pending_exit_reason
            exited = True

        # ------------------------------------------------------------------
        # (b) Intrabar Stop-Loss (ACTIVE ON ENTRY BAR TOO! Checked BEFORE TP!)
        # ------------------------------------------------------------------
        if not exited:
            hit_sl = (li <= curr_sl) if pos_dir == 1 else (hi >= curr_sl)
            hit_tp = False
            if has_tp:
                # Strict piercing required for limit TP fill (Opus §4.6)
                hit_tp = (hi > tp_px) if pos_dir == 1 else (li < tp_px)

            if hit_sl and hit_tp:
                ambiguous_count += 1
                was_ambig = 1

            if hit_sl:
                if pos_dir == 1:
                    raw_fill = oi if oi < curr_sl else curr_sl
                    exit_px = raw_fill * (1.0 - slip_stop)
                else:
                    raw_fill = oi if oi > curr_sl else curr_sl
                    exit_px = raw_fill * (1.0 + slip_stop)
                exit_reason = EXIT_TRAIL if (curr_sl != init_sl) else EXIT_SL
                exited = True
            elif hit_tp:
                # Exact TP fill, no gap bonus (Opus §4.6)
                exit_px = tp_px
                exit_reason = EXIT_TP
                exited = True

        # ------------------------------------------------------------------
        # (c) EOD-Flat check for intraday RTH strategies (e.g. F09, F13)
        # ------------------------------------------------------------------
        if (not exited) and (eod_flat_min > 0) and (mod[i] >= eod_flat_min):
            if pos_dir == 1:
                exit_px = ci * (1.0 - slip_norm)
            else:
                exit_px = ci * (1.0 + slip_norm)
            exit_reason = EXIT_EOD
            exited = True

        # ------------------------------------------------------------------
        # (d) Final bar of evaluation window -> Mark-to-Market close (Opus §2.1 #10)
        # ------------------------------------------------------------------
        if (not exited) and (i == eval_end_idx):
            if pos_dir == 1:
                exit_px = ci * (1.0 - slip_norm)
            else:
                exit_px = ci * (1.0 + slip_norm)
            exit_reason = EXIT_MTM
            exited = True

        # ------------------------------------------------------------------
        # STEP 3: Record Exit or Update Mark-to-Market + Trailing Stop for i+1
        # ------------------------------------------------------------------
        if exited:
            hold_sec = float(t_close[i] - t_open[entry_idx])
            if hold_sec < 0.0:
                hold_sec = 0.0
            if is_crypto:
                rate_bp = c_long_bp if pos_dir == 1 else c_short_bp
                carry_f = (rate_bp * 1e-4) * (hold_sec / 28800.0)
            else:
                carry_f = borrow_eff * (hold_sec / (86400.0 * 365.0)) if pos_dir == -1 else 0.0

            gross_r_notional = pos_dir * (exit_px - entry_px) / entry_px
            tot_fee = entry_fee_f + fee_frac
            net_r_notional = gross_r_notional - tot_fee - carry_f
            net_r_mult = net_r_notional / init_risk_frac

            # Bar-level incremental MTM PnL on exit bar
            step_ret = pos_dir * (exit_px - prev_mark) / entry_px
            bar_pnl[i] += pos_weight * (step_ret - fee_frac - carry_f)

            if n_trades < max_trades:
                tr_dir[n_trades] = pos_dir
                tr_eidx[n_trades] = entry_idx
                tr_xidx[n_trades] = i
                tr_epx[n_trades] = entry_px
                tr_xpx[n_trades] = exit_px
                tr_sl[n_trades] = init_sl
                tr_rf[n_trades] = init_risk_frac
                tr_gret[n_trades] = gross_r_notional
                tr_fee[n_trades] = tot_fee
                tr_carry[n_trades] = carry_f
                tr_nret[n_trades] = net_r_notional
                tr_nr[n_trades] = net_r_mult
                tr_hold[n_trades] = i - entry_idx + 1
                tr_reason[n_trades] = exit_reason
                tr_ambig[n_trades] = was_ambig
                n_trades += 1

            in_pos = False
            pos_dir = 0
            pending_exit_reason = 0
        else:
            # Incremental MTM PnL from prev_mark to Close[i]
            step_ret = pos_dir * (ci - prev_mark) / entry_px
            bar_pnl[i] += pos_weight * step_ret

            # Update trailing stop after Close[i], active from i+1
            if exit_mode == 0 or exit_mode == 3:
                if not np.isnan(datr) and datr > 0.0:
                    if pos_dir == 1:
                        if hi > best_fav_px:
                            best_fav_px = hi
                        cand_sl = best_fav_px - exit_param * datr
                        if cand_sl > curr_sl:
                            curr_sl = cand_sl
                        # Opus §4.6: if Close[i] already beyond updated trail -> schedule exit at Open[i+1]
                        if ci <= curr_sl:
                            pending_exit_reason = EXIT_TRAIL
                    else:
                        if li < best_fav_px:
                            best_fav_px = li
                        cand_sl = best_fav_px + exit_param * datr
                        if cand_sl < curr_sl:
                            curr_sl = cand_sl
                        if ci >= curr_sl:
                            pending_exit_reason = EXIT_TRAIL

            # Check signal exit on Close[i] -> pending for Open[i+1]
            if pending_exit_reason == 0 and exit_mode == 2:
                xs = exit_sig[i]
                if xs == 2 or (pos_dir == 1 and xs == 1) or (pos_dir == -1 and xs == -1):
                    pending_exit_reason = EXIT_SIGNAL

            # Check max_hold time stop on Close[i] -> pending for Open[i+1]
            if pending_exit_reason == 0 and (i - entry_idx + 1) >= max_hold:
                pending_exit_reason = EXIT_TIME

    return (
        n_trades, tr_dir[:n_trades], tr_eidx[:n_trades], tr_xidx[:n_trades],
        tr_epx[:n_trades], tr_xpx[:n_trades], tr_sl[:n_trades], tr_rf[:n_trades],
        tr_gret[:n_trades], tr_fee[:n_trades], tr_carry[:n_trades],
        tr_nret[:n_trades], tr_nr[:n_trades], tr_hold[:n_trades],
        tr_reason[:n_trades], tr_ambig[:n_trades],
        bar_pnl, ambiguous_count, cost_rejected,
    )


def simulate_asset(
    bars: AssetBars,
    entry_sig: np.ndarray,
    exit_sig: np.ndarray,
    cost_model: CostModel,
    sl_atr_mult: float,
    exit_mode: int,
    exit_param: float,
    max_hold: int,
    eval_start_ts: int,
    eval_end_ts: int,
    eod_flat_min: int = 0,
    min_sl_cost_mult: float = DEFAULT_MIN_SL_COST_MULT,
    risk_per_trade: float = DEFAULT_RISK_PER_TRADE,
    max_notional_frac: float = DEFAULT_MAX_NOTIONAL_FRAC,
) -> AssetSimResult:
    """Run fast causal simulation on a single AssetBars within [eval_start_ts, eval_end_ts]."""
    idx_mask = (bars.t_open >= eval_start_ts) & (bars.t_close <= eval_end_ts)
    idxs = np.nonzero(idx_mask)[0]
    if len(idxs) < 2:
        return AssetSimResult(
            symbol=bars.symbol, trades=[], ambiguous_bars=0, cost_gate_rejected=0,
            daily_days=np.empty(0, dtype=np.int32),
            daily_net_ret=np.empty(0, dtype=np.float64),
            daily_bm_ret=np.empty(0, dtype=np.float64),
        )
    s_idx = int(idxs[0])
    e_idx = int(idxs[-1])

    is_crypto = bars.asset_class.upper() == "CRYPTO"
    res = _simulate_asset_kernel(
        bars.t_open, bars.t_close, bars.o, bars.h, bars.l, bars.c,
        bars.daily_atr20, bars.day_id, bars.minute_of_day,
        entry_sig.astype(np.int8, copy=False),
        exit_sig.astype(np.int8, copy=False),
        s_idx, e_idx,
        float(sl_atr_mult), int(exit_mode), float(exit_param), int(max_hold),
        int(eod_flat_min), float(min_sl_cost_mult),
        float(cost_model.fee_frac()),
        float(cost_model.base_slip_bps_per_side * 1e-4),
        float(cost_model.atr_slip_coeff),
        float(cost_model.stop_extra_bps * 1e-4),
        float(cost_model.cost_scale),
        bool(is_crypto),
        float(cost_model.long_carry_bps_per_8h),
        float(cost_model.short_carry_bps_per_8h),
        float(cost_model.short_borrow_pa),
        float(risk_per_trade),
        float(max_notional_frac),
    )
    (
        n_tr, tr_dir, tr_eidx, tr_xidx, tr_epx, tr_xpx, tr_sl, tr_rf,
        tr_gret, tr_fee, tr_carry, tr_nret, tr_nr, tr_hold, tr_reason, tr_ambig,
        bar_pnl, ambig_cnt, cost_rej,
    ) = res

    sec = get_symbol_sector(bars.symbol)
    trades: List[TradeRecord] = []
    for k in range(n_tr):
        ei = int(tr_eidx[k])
        xi = int(tr_xidx[k])
        trades.append(TradeRecord(
            symbol=bars.symbol,
            sector=sec,
            direction=int(tr_dir[k]),
            entry_idx=ei,
            exit_idx=xi,
            entry_ts=int(bars.t_open[ei]),
            exit_ts=int(bars.t_close[xi]),
            entry_day=int(bars.day_id[ei]),
            exit_day=int(bars.day_id[xi]),
            entry_price=float(tr_epx[k]),
            exit_price=float(tr_xpx[k]),
            init_sl=float(tr_sl[k]),
            init_risk_frac=float(tr_rf[k]),
            gross_ret=float(tr_gret[k]),
            fee_cost_frac=float(tr_fee[k]),
            carry_cost_frac=float(tr_carry[k]),
            net_ret=float(tr_nret[k]),
            net_r=float(tr_nr[k]),
            hold_bars=int(tr_hold[k]),
            exit_reason=int(tr_reason[k]),
            ambiguous_bar=bool(tr_ambig[k]),
        ))

    # Aggregate bar_pnl & benchmark returns by day_id within [s_idx, e_idx]
    eval_days = bars.day_id[s_idx:e_idx + 1]
    eval_pnl = bar_pnl[s_idx:e_idx + 1]
    eval_c = bars.c[s_idx:e_idx + 1]
    prev_c = bars.c[s_idx - 1] if s_idx > 0 else bars.o[s_idx]

    uniq_days, inv = np.unique(eval_days, return_inverse=True)
    d_pnl = np.bincount(inv, weights=eval_pnl).astype(np.float64)

    # Daily close-to-close benchmark return
    # Pick last close of each day
    last_pos = np.empty(len(uniq_days), dtype=np.int64)
    # Since eval_days is non-decreasing, last index of each day:
    change = np.nonzero(np.diff(inv) != 0)[0]
    last_pos[:-1] = change
    last_pos[-1] = len(eval_days) - 1
    day_closes = eval_c[last_pos]
    d_bm = np.empty(len(uniq_days), dtype=np.float64)
    if len(uniq_days) > 0:
        d_bm[0] = (day_closes[0] - prev_c) / prev_c if prev_c > 0 else 0.0
        if len(uniq_days) > 1:
            d_bm[1:] = (day_closes[1:] - day_closes[:-1]) / day_closes[:-1]

    return AssetSimResult(
        symbol=bars.symbol,
        trades=trades,
        ambiguous_bars=int(ambig_cnt),
        cost_gate_rejected=int(cost_rej),
        daily_days=uniq_days.astype(np.int32),
        daily_net_ret=d_pnl,
        daily_bm_ret=d_bm,
    )


def reference_simulate_asset(
    bars: AssetBars,
    entry_sig: np.ndarray,
    exit_sig: np.ndarray,
    cost_model: CostModel,
    sl_atr_mult: float,
    exit_mode: int,
    exit_param: float,
    max_hold: int,
    eval_start_ts: int,
    eval_end_ts: int,
    eod_flat_min: int = 0,
    min_sl_cost_mult: float = DEFAULT_MIN_SL_COST_MULT,
) -> List[TradeRecord]:
    """
    Dead-simple, independent pure-Python reference engine (Opus §6.9).
    Used EXCLUSIVELY in unit tests to verify exact trade-list parity against the Numba/NumPy kernel!
    """
    indices = [i for i in range(len(bars)) if bars.t_open[i] >= eval_start_ts and bars.t_close[i] <= eval_end_ts]
    if len(indices) < 2:
        return []
    s_idx, e_idx = indices[0], indices[-1]
    trades: List[TradeRecord] = []
    sec = get_symbol_sector(bars.symbol)

    pos = None
    pending_exit = 0

    for i in range(s_idx, e_idx + 1):
        oi, hi, li, ci = float(bars.o[i]), float(bars.h[i]), float(bars.l[i]), float(bars.c[i])
        datr = float(bars.daily_atr20[i])
        datr_pct = (datr / ci) if (np.isfinite(datr) and datr > 0 and ci > 0) else 0.01

        entered_now = False
        if pos is None and i > 0 and i < e_idx:
            sig = int(entry_sig[i - 1])
            if sig != 0:
                dp = float(bars.daily_atr20[i - 1])
                if np.isfinite(dp) and dp > 0.0:
                    dp_pct = dp / oi
                    sl_dist = sl_atr_mult * dp
                    sl_frac = sl_dist / oi
                    rt_min = cost_model.roundtrip_min_frac(dp_pct)
                    if sl_frac >= min_sl_cost_mult * rt_min and sl_frac > 1e-6:
                        slip_e = cost_model.entry_slip_frac(dp_pct)
                        epx = oi * (1.0 + slip_e) if sig == 1 else oi * (1.0 - slip_e)
                        isl = epx - sl_dist if sig == 1 else epx + sl_dist
                        if sig == 1 and isl <= 0.0:
                            continue
                        rf = abs(epx - isl) / epx
                        tp = None
                        if exit_mode == 1:
                            t_val = epx + exit_param * (epx - isl) if sig == 1 else epx - exit_param * (isl - epx)
                            if t_val > 0.0:
                                tp = t_val
                        pos = {
                            "dir": sig, "eidx": i, "epx": epx, "isl": isl, "csl": isl,
                            "rf": rf, "tp": tp, "best": epx,
                        }
                        pending_exit = 0
                        entered_now = True

        if pos is None:
            continue

        exited = False
        xpx = 0.0
        reason = 0
        ambig = False
        d = pos["dir"]

        if (not entered_now) and pending_exit != 0:
            dp_ex = float(bars.daily_atr20[i - 1]) if i > 0 else datr
            dp_ex_pct = (dp_ex / oi) if (np.isfinite(dp_ex) and dp_ex > 0.0 and oi > 0.0) else 0.01
            slp = cost_model.exit_slip_frac(dp_ex_pct, is_stop=False)
            xpx = oi * (1.0 - slp) if d == 1 else oi * (1.0 + slp)
            reason = pending_exit
            exited = True

        if not exited:
            hit_sl = (li <= pos["csl"]) if d == 1 else (hi >= pos["csl"])
            hit_tp = False
            if pos["tp"] is not None:
                hit_tp = (hi > pos["tp"]) if d == 1 else (li < pos["tp"])
            if hit_sl and hit_tp:
                ambig = True
            if hit_sl:
                slp = cost_model.exit_slip_frac(datr_pct, is_stop=True)
                raw = min(oi, pos["csl"]) if d == 1 else max(oi, pos["csl"])
                xpx = raw * (1.0 - slp) if d == 1 else raw * (1.0 + slp)
                reason = EXIT_TRAIL if pos["csl"] != pos["isl"] else EXIT_SL
                exited = True
            elif hit_tp:
                xpx = pos["tp"]
                reason = EXIT_TP
                exited = True

        if (not exited) and eod_flat_min > 0 and int(bars.minute_of_day[i]) >= eod_flat_min:
            slp = cost_model.exit_slip_frac(datr_pct, is_stop=False)
            xpx = ci * (1.0 - slp) if d == 1 else ci * (1.0 + slp)
            reason = EXIT_EOD
            exited = True

        if (not exited) and i == e_idx:
            slp = cost_model.exit_slip_frac(datr_pct, is_stop=False)
            xpx = ci * (1.0 - slp) if d == 1 else ci * (1.0 + slp)
            reason = EXIT_MTM
            exited = True

        if exited:
            hold_sec = max(0.0, float(bars.t_close[i] - bars.t_open[pos["eidx"]]))
            carry = cost_model.carry_cost_frac(d, hold_sec)
            gret = d * (xpx - pos["epx"]) / pos["epx"]
            fee = 2.0 * cost_model.fee_frac()
            nret = gret - fee - carry
            nr = nret / pos["rf"]
            trades.append(TradeRecord(
                symbol=bars.symbol, sector=sec, direction=d,
                entry_idx=pos["eidx"], exit_idx=i,
                entry_ts=int(bars.t_open[pos["eidx"]]), exit_ts=int(bars.t_close[i]),
                entry_day=int(bars.day_id[pos["eidx"]]), exit_day=int(bars.day_id[i]),
                entry_price=pos["epx"], exit_price=xpx,
                init_sl=pos["isl"], init_risk_frac=pos["rf"],
                gross_ret=gret, fee_cost_frac=fee, carry_cost_frac=carry,
                net_ret=nret, net_r=nr, hold_bars=i - pos["eidx"] + 1,
                exit_reason=reason, ambiguous_bar=ambig,
            ))
            pos = None
            pending_exit = 0
        else:
            if exit_mode in (0, 3) and np.isfinite(datr) and datr > 0.0:
                if d == 1:
                    pos["best"] = max(pos["best"], hi)
                    pos["csl"] = max(pos["csl"], pos["best"] - exit_param * datr)
                    if ci <= pos["csl"]:
                        pending_exit = EXIT_TRAIL
                else:
                    pos["best"] = min(pos["best"], li)
                    pos["csl"] = min(pos["csl"], pos["best"] + exit_param * datr)
                    if ci >= pos["csl"]:
                        pending_exit = EXIT_TRAIL
            if pending_exit == 0 and exit_mode == 2:
                xs = int(exit_sig[i])
                if xs == 2 or (d == 1 and xs == 1) or (d == -1 and xs == -1):
                    pending_exit = EXIT_SIGNAL
            if pending_exit == 0 and (i - pos["eidx"] + 1) >= max_hold:
                pending_exit = EXIT_TIME

    return trades


def apply_portfolio_caps(
    trades_all: List[TradeRecord],
    asset_class: str,
    risk_per_trade: float = DEFAULT_RISK_PER_TRADE,
    max_notional_frac: float = DEFAULT_MAX_NOTIONAL_FRAC,
    max_gross_leverage: float = DEFAULT_MAX_GROSS_LEVERAGE,
) -> Tuple[List[TradeRecord], int]:
    """
    Chronologically filter overlapping trades under realistic portfolio constraints:
    - Max concurrent positions (US=12, Crypto=5)
    - Max concurrent positions per sector (US=3, Crypto=5)
    - Max gross notional leverage (<= 2.0x)
    Deterministic tie-breaking by (entry_ts, symbol).
    """
    max_pos = DEFAULT_MAX_CONCURRENT_POS_CRYPTO if asset_class.upper() == "CRYPTO" else DEFAULT_MAX_CONCURRENT_POS_US
    max_sec = max_pos if asset_class.upper() == "CRYPTO" else DEFAULT_MAX_PER_SECTOR_US

    ordered = sorted(trades_all, key=lambda t: (t.entry_ts, t.symbol))
    active: List[TradeRecord] = []
    executed: List[TradeRecord] = []
    rejected = 0

    for tr in ordered:
        # Release positions that closed before or at this trade's entry_ts
        active = [a for a in active if a.exit_ts > tr.entry_ts]
        # Compute notional weight
        w = min(risk_per_trade / max(tr.init_risk_frac, 1e-6), max_notional_frac)
        gross = sum(a.notional_weight for a in active)
        sec_cnt = sum(1 for a in active if a.sector == tr.sector)
        if len(active) >= max_pos or sec_cnt >= max_sec or (gross + w) > max_gross_leverage + 1e-9:
            rejected += 1
            continue
        tr.notional_weight = w
        active.append(tr)
        executed.append(tr)

    return executed, rejected


@njit(fastmath=False)
def _attribute_asset_trades_to_days(
    c: np.ndarray,
    bar_day_pos: np.ndarray,
    eidxs: np.ndarray,
    xidxs: np.ndarray,
    epxs: np.ndarray,
    xpxs: np.ndarray,
    dirs: np.ndarray,
    fees: np.ndarray,
    carries: np.ndarray,
    weffs: np.ndarray,
    out_cap_ret: np.ndarray,
) -> None:
    """Exact float64 daily mark-to-market attribution for portfolio-capped trades (Numba-accelerated)."""
    n_tr = len(eidxs)
    for k in range(n_tr):
        ei = eidxs[k]
        xi = xidxs[k]
        epx = epxs[k]
        xpx = xpxs[k]
        d = dirs[k]
        we = weffs[k]
        hf = fees[k] * 0.5
        p_ent = bar_day_pos[ei]
        if p_ent >= 0:
            out_cap_ret[p_ent] -= we * hf
        prev_px = epx
        for b_i in range(ei, xi + 1):
            cur_px = xpx if b_i == xi else c[b_i]
            step = d * (cur_px - prev_px) / epx
            p_b = bar_day_pos[b_i]
            if p_b >= 0:
                out_cap_ret[p_b] += we * step
            prev_px = cur_px
        p_ex = bar_day_pos[xi]
        if p_ex >= 0:
            out_cap_ret[p_ex] -= we * (hf + carries[k])


def simulate_bundle(
    bundle: MarketBundle,
    signals_by_sym: Dict[str, Tuple[np.ndarray, np.ndarray]],
    cost_model: CostModel,
    sl_atr_mult: float,
    exit_mode: int,
    exit_param: float,
    max_hold: int,
    eval_start_ts: int,
    eval_end_ts: int,
    eod_flat_min: int = 0,
    min_sl_cost_mult: float = DEFAULT_MIN_SL_COST_MULT,
    risk_per_trade: float = DEFAULT_RISK_PER_TRADE,
    max_notional_frac: float = DEFAULT_MAX_NOTIONAL_FRAC,
) -> PortfolioSimResult:
    """
    Simulate all assets in a MarketBundle, build equal-sector-weighted daily returns
    (both raw basket & after portfolio concurrency/sector/leverage caps), and collect trades.
    """
    asset_results: Dict[str, AssetSimResult] = {}
    trades_all: List[TradeRecord] = []
    per_asset_trades: Dict[str, List[TradeRecord]] = {}
    ambig_total = 0
    cost_rej_total = 0

    all_days_set = set()
    for sym, bars in bundle.assets.items():
        if sym not in signals_by_sym:
            continue
        e_sig, x_sig = signals_by_sym[sym]
        res = simulate_asset(
            bars=bars, entry_sig=e_sig, exit_sig=x_sig, cost_model=cost_model,
            sl_atr_mult=sl_atr_mult, exit_mode=exit_mode, exit_param=exit_param,
            max_hold=max_hold, eval_start_ts=eval_start_ts, eval_end_ts=eval_end_ts,
            eod_flat_min=eod_flat_min, min_sl_cost_mult=min_sl_cost_mult,
            risk_per_trade=risk_per_trade, max_notional_frac=max_notional_frac,
        )
        asset_results[sym] = res
        trades_all.extend(res.trades)
        per_asset_trades[sym] = res.trades
        ambig_total += res.ambiguous_bars
        cost_rej_total += res.cost_gate_rejected
        if len(res.daily_days) > 0:
            all_days_set.update(res.daily_days.tolist())

    if not all_days_set:
        empty_d = np.empty(0, dtype=np.int32)
        empty_f = np.empty(0, dtype=np.float64)
        return PortfolioSimResult(
            trades_all=[], trades_executed=[], rejected_by_caps=0,
            ambiguous_bars=ambig_total, cost_gate_rejected=cost_rej_total,
            days=empty_d, daily_net_ret=empty_f, daily_raw_basket_ret=empty_f,
            daily_bm_ret=empty_f, daily_rf_ret=empty_f, daily_active_positions=empty_d,
            per_asset_trades=per_asset_trades,
        )

    days = np.array(sorted(all_days_set), dtype=np.int32)
    n_days = len(days)
    day_to_pos = {int(d): idx for idx, d in enumerate(days.tolist())}

    # 1. Equal-sector-weighted daily benchmark & raw basket returns
    raw_ret = np.zeros(n_days, dtype=np.float64)
    bm_num = np.zeros(n_days, dtype=np.float64)
    bm_den = np.zeros(n_days, dtype=np.float64)

    n_assets = max(1, len(asset_results))
    for sym, res in asset_results.items():
        w = bundle.weights.get(sym, 1.0 / n_assets)
        if len(res.daily_days) == 0:
            continue
        pos = np.searchsorted(days, res.daily_days)
        # Raw basket: scale asset MTM PnL by sector weight relative to uniform 1/N
        # (so equal-sector weighting applies cleanly to both strategy and benchmark!)
        sector_scale = w * n_assets
        raw_ret[pos] += res.daily_net_ret * sector_scale
        bm_num[pos] += res.daily_bm_ret * w
        bm_den[pos] += w

    bm_ret = np.where(bm_den > 0.0, bm_num / np.maximum(bm_den, 1e-12), 0.0)

    # 2. Apply realistic portfolio concurrency / sector / gross-leverage caps
    trades_exec, rej_caps = apply_portfolio_caps(
        trades_all, bundle.asset_class,
        risk_per_trade=risk_per_trade,
        max_notional_frac=max_notional_frac,
    )

    # Build portfolio-capped daily return series (attributing executed trades' MTM daily returns)
    # Fast exact approximation when rejection rate is 0: reuse raw_ret; otherwise rebuild from executed trades!
    active_cnt = np.zeros(n_days, dtype=np.int32)
    for tr in trades_exec:
        p0 = day_to_pos.get(tr.entry_day, -1)
        p1 = day_to_pos.get(tr.exit_day, -1)
        if p0 >= 0 and p1 >= p0:
            active_cnt[p0:p1 + 1] += 1

    if rej_caps == 0:
        cap_ret = raw_ret.copy()
    else:
        # Exact daily mark-to-market attribution over executed trades (Numba-accelerated per asset)
        cap_ret = np.zeros(n_days, dtype=np.float64)
        exec_by_sym: Dict[str, List[TradeRecord]] = {}
        for tr in trades_exec:
            exec_by_sym.setdefault(tr.symbol, []).append(tr)
        for sym, trs in exec_by_sym.items():
            bars = bundle.assets[sym]
            w_sec = bundle.weights.get(sym, 1.0 / n_assets) * n_assets
            # Map each bar's day_id to index in `days` via vectorized searchsorted
            idx_pos = np.searchsorted(days, bars.day_id)
            valid_pos = (idx_pos < n_days) & (days[np.minimum(idx_pos, n_days - 1)] == bars.day_id)
            bar_day_pos = np.where(valid_pos, idx_pos, -1).astype(np.int32)
            _attribute_asset_trades_to_days(
                bars.c,
                bar_day_pos,
                np.array([t.entry_idx for t in trs], dtype=np.int32),
                np.array([t.exit_idx for t in trs], dtype=np.int32),
                np.array([t.entry_price for t in trs], dtype=np.float64),
                np.array([t.exit_price for t in trs], dtype=np.float64),
                np.array([t.direction for t in trs], dtype=np.float64),
                np.array([t.fee_cost_frac for t in trs], dtype=np.float64),
                np.array([t.carry_cost_frac for t in trs], dtype=np.float64),
                np.array([t.notional_weight * w_sec for t in trs], dtype=np.float64),
                cap_ret,
            )

    # Risk-free daily series (forward-filled from IRX)
    rf_ret = np.zeros(n_days, dtype=np.float64)
    if bundle.rf_daily:
        rf_keys = np.array(sorted(bundle.rf_daily.keys()), dtype=np.int32)
        rf_vals = np.array([bundle.rf_daily[int(k)] for k in rf_keys], dtype=np.float64)
        r_idx = np.searchsorted(rf_keys, days, side="right") - 1
        valid = r_idx >= 0
        rf_ret[valid] = rf_vals[r_idx[valid]]

    return PortfolioSimResult(
        trades_all=trades_all,
        trades_executed=trades_exec,
        rejected_by_caps=rej_caps,
        ambiguous_bars=ambig_total,
        cost_gate_rejected=cost_rej_total,
        days=days,
        daily_net_ret=cap_ret,
        daily_raw_basket_ret=raw_ret,
        daily_bm_ret=bm_ret,
        daily_rf_ret=rf_ret,
        daily_active_positions=active_cnt,
        per_asset_trades=per_asset_trades,
    )
