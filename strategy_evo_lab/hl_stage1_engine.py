#!/usr/bin/env python3
"""
hl_stage1_engine.py
===================
Pure NumPy/Numba engine for Pre-Registered Hyperliquid Lab v1 (Stage 1: H1, H2, H3).
Strictly implements P0-P3 of PRE_REGISTRATION_HYPERLIQUID_V1.md (Rev. 2):
- Deterministic seed = 20261227, n_perm = 10,000
- Pre-Holm gates strictly enforced (any failed gate sets p = 1.0, remains in m = 3)
- Exact funding events in (Entry, Exit], minute-rounded; missing full day -> 1 bp/8h adverse
- H1: PIT Top-30 pure crypto USDT-M perps, Sunday Close -> Monday Close, contract breaks + 200bp
      adverse delisting penalty, ddof=0 z-score, alphabetical tie-breaks, causal 60d BTC beta
      neutralization, buy-and-hold drift, 4-week block coin-score permutation pi + fixed rank
      fallback, p_H1 = max(p_net, p_gross_of_trade_costs) both incl. funding!
- H2: PIT Top-20 with >=181 metrics days, OI strictly in CONTRACTS (23:00-23:50 UTC), label-
      independent crash lock t+1..t+3, cluster <=3d, strata = terciles of cluster median z,
      OLS slope Y_c ~ D_c + strata_FE, 10,000 within-strata cluster permutations of D_c,
      gates: >=40 flush clusters AND cluster-EW flush mean > 0 at 1x AND 2x!
- H3: Frozen F01_1D on 5 Majors (2023-01-01..2026-12-25), 0.5x throttling on extreme crowding
      (funding & 30d OI contracts), <20 throttled trades gate, 10,000 independent Long/Short
      trade-sequence circular shifts, gate: dSR(2x) > 0!
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

import numpy as np

SEED_DEFAULT = 20261227


def annualized_sharpe(r: np.ndarray, ann_days: float = 365.0) -> float:
    if len(r) < 5:
        return 0.0
    sd = float(np.std(r, ddof=1))
    if not math.isfinite(sd) or sd <= 1e-12:
        return 0.0
    return float(np.mean(r) / sd * math.sqrt(ann_days))


def max_drawdown(r: np.ndarray) -> float:
    if len(r) == 0:
        return 0.0
    eq = np.cumprod(1.0 + np.clip(r, -0.9999, 10.0))
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    dd = 1.0 - (eq / np.maximum(peak, 1e-12))
    return float(np.max(dd))


# ---------------------------------------------------------------------------
# Contract Segment & Point-in-Time Eligibility Helpers (P1)
# ---------------------------------------------------------------------------

def compute_contract_run_lengths(
    valid_bar: np.ndarray,   # (T, N) bool: o,h,l,c finite > 0 AND volume > 0
    valid_fund: np.ndarray,  # (T, N) bool: >= 1 funding event in day (or valid 7d funding)
) -> np.ndarray:
    """
    Per Opus P1: End of contract is the FIRST day with volume == 0 or data gap.
    Afterwards, a reappearing symbol starts a NEW contract (run length resets to 0).
    Returns run_len (T, N) int32 = number of consecutive valid bars up to & including t.
    """
    t_len, n_sym = valid_bar.shape
    run_len = np.zeros((t_len, n_sym), dtype=np.int32)
    cur = np.zeros(n_sym, dtype=np.int32)
    for t in range(t_len):
        ok = valid_bar[t]
        cur = np.where(ok, cur + 1, 0)
        run_len[t] = cur
    return run_len


def compute_rolling_7d_funding_ok(valid_fund_day: np.ndarray) -> np.ndarray:
    """True iff every single day in [t-6 .. t] (7 calendar days) has valid funding coverage."""
    t_len, n_sym = valid_fund_day.shape
    cs = np.zeros((t_len + 1, n_sym), dtype=np.int32)
    cs[1:] = np.cumsum(valid_fund_day.astype(np.int32), axis=0)
    ok7 = np.zeros((t_len, n_sym), dtype=bool)
    if t_len >= 7:
        ok7[6:] = (cs[7:] - cs[:-7]) == 7
    return ok7


def _zscore_ddof0_winsor(vals: np.ndarray, clip: float = 3.0) -> np.ndarray:
    if len(vals) == 0:
        return vals
    mu = float(np.mean(vals))
    sd = float(np.std(vals, ddof=0))
    if not math.isfinite(sd) or sd <= 1e-12:
        return np.zeros_like(vals, dtype=np.float64)
    return np.clip((vals - mu) / sd, -clip, clip)


# ---------------------------------------------------------------------------
# H1: Cross-Sectional Momentum-minus-Funding (P1)
# ---------------------------------------------------------------------------

def _simulate_h1_single_path(
    eval_start: int,
    eval_end: int,             # inclusive index in days
    rebal_sig_indices: np.ndarray,  # indices t_sig (Sundays) where signal computed, traded at t_sig + 1 (Monday)
    symbols: List[str],
    btc_col: int,
    c: np.ndarray,             # (T, N) close
    vol: np.ndarray,           # (T, N) base volume
    qv: np.ndarray,            # (T, N) quote volume (USDT)
    atr_pct: np.ndarray,       # (T, N) causal Daily ATR20 / C
    ret_1d: np.ndarray,        # (T, N) close-to-close 1d return (0 where invalid)
    valid_bar: np.ndarray,     # (T, N) bool (finite >0 and vol>0)
    fund_day: np.ndarray,      # (T, N) float64 sum of actual funding events in UTC day (t-1 Close, t Close]
    fund_missing_day: np.ndarray,  # (T, N) bool: True if held day had 0 funding events -> 1bp/8h (3bp/day) adverse!
    elig_mask: np.ndarray,     # (T, N) bool: run_len >= 61 & valid_7d_funding
    score_override_by_reb: Optional[List[Tuple[np.ndarray, np.ndarray]]] = None,  # list of (idx_top30, scores_top30)
    cost_scale: float = 1.0,
    track_details: bool = False,
) -> Dict:
    """
    Exact reference simulator for H1 with:
    - Sunday Close[t_sig] -> Monday Close[t_sig + 1] rebalance
    - Buy-and-hold daily drift between weekly rebalances
    - Delisting / contract break detection (vol=0 or gap): liquidate at last valid Close minus 200bp adverse
      (for BOTH Long AND Short!), retain proceeds in Cash (0%) until next Monday rebalance!
    - Exact funding on drifted weights; missing full day -> 3bp/day adverse to position!
    - Causal 60d BTC beta neutralization w_L = beta_S / (beta_L + beta_S), clipped [0.20, 0.80].
    """
    n_sym = len(symbols)
    n_eval = eval_end - eval_start + 1
    fee_side = 4.5e-4 * cost_scale
    atr_coeff = 0.01 * cost_scale
    delist_pen = 0.0200  # 200 bp adverse on BOTH Long & Short (P1)
    missing_fund_day_cost = 3.0e-4  # 1 bp/8h * 3 = 3 bp/day adverse when 0 events on held day (P0)

    # Map execution day index (t_sig + 1) -> position in rebal_sig_indices
    reb_map = {int(ts) + 1: ri for ri, ts in enumerate(rebal_sig_indices)}

    w_cur = np.zeros(n_sym, dtype=np.float64)
    cash_w = 1.0
    net_ret = np.zeros(n_eval, dtype=np.float64)
    gross_trade_ret = np.zeros(n_eval, dtype=np.float64)  # includes funding & delisting, excludes trade fee/slip
    daily_long = np.zeros(n_eval, dtype=np.float64)
    daily_short = np.zeros(n_eval, dtype=np.float64)
    daily_turnover = np.zeros(n_eval, dtype=np.float64)
    daily_fund_cost = np.zeros(n_eval, dtype=np.float64)
    n_delist_events = 0
    delisted_syms = set()
    n_rebal = 0
    btc_eth_cols = [i for i, s in enumerate(symbols) if s in ("BTCUSDT", "ETHUSDT")]
    daily_btc_eth_contrib = np.zeros(n_eval, dtype=np.float64)

    for k, t in enumerate(range(eval_start, eval_end + 1)):
        # 1. Check contract breaks / delistings for any HELD position at bar t
        day_delist_cost = 0.0
        day_pnl = 0.0
        day_fund = 0.0
        day_pnl_l = 0.0
        day_pnl_s = 0.0
        day_be = 0.0

        held = np.nonzero(w_cur != 0.0)[0]
        if len(held) > 0:
            for j in held:
                wj = w_cur[j]
                if not valid_bar[t, j]:
                    # Delisting / gap: liquidated at t-1 last valid close minus 200 bp adverse; proceeds to cash
                    pen = abs(wj) * delist_pen
                    day_delist_cost += pen
                    if wj > 0.0:
                        day_pnl_l -= pen
                    else:
                        day_pnl_s -= pen
                    cash_w += abs(wj) - pen
                    w_cur[j] = 0.0
                    n_delist_events += 1
                    delisted_syms.add(symbols[j])
                else:
                    rj = ret_1d[t, j]
                    pnl_j = wj * rj
                    # Funding: positive rate => Long PAYS (cost > 0), Short RECEIVES (cost < 0)
                    if fund_missing_day[t, j]:
                        f_cost_j = abs(wj) * missing_fund_day_cost
                    else:
                        f_cost_j = wj * fund_day[t, j]
                    day_pnl += pnl_j
                    day_fund += f_cost_j
                    if wj > 0.0:
                        day_pnl_l += pnl_j - f_cost_j
                    else:
                        day_pnl_s += pnl_j - f_cost_j
                    if j in btc_eth_cols:
                        day_be += pnl_j - f_cost_j
                    # Realistic buy-and-hold drift
                    w_cur[j] = wj * (1.0 + rj)

        # 2. Check scheduled weekly Monday rebalance (signal computed Sunday t_sig = t - 1)
        day_trade_cost = 0.0
        if t in reb_map:
            ri = reb_map[t]
            t_sig = t - 1
            if score_override_by_reb is not None:
                idx_top, sc_top = score_override_by_reb[ri]
            else:
                # Select PIT Top-30 by trailing 30d USDT quote volume among eligible coins at t_sig
                elig_j = np.nonzero(elig_mask[t_sig] & valid_bar[t])[0]
                if len(elig_j) < 30:
                    idx_top = np.empty(0, dtype=np.int32)
                    sc_top = np.empty(0, dtype=np.float64)
                else:
                    qv30 = np.sum(qv[t_sig - 29:t_sig + 1, elig_j], axis=0)
                    # Alphabetical tie-break: sort by (-qv30, symbol)
                    order_v = sorted(range(len(elig_j)), key=lambda ii: (-float(qv30[ii]), symbols[int(elig_j[ii])]))
                    pick30 = order_v[:30]
                    idx_top = np.array([int(elig_j[ii]) for ii in pick30], dtype=np.int32)
                    ret30 = (c[t_sig, idx_top] / c[t_sig - 30, idx_top]) - 1.0
                    f7 = np.sum(fund_day[t_sig - 6:t_sig + 1, idx_top], axis=0)
                    sc_top = _zscore_ddof0_winsor(ret30) - _zscore_ddof0_winsor(f7)

            if len(idx_top) >= 12:
                # Sort descending by score, alphabetical tie-break
                ord_s = sorted(range(len(idx_top)), key=lambda ii: (-float(sc_top[ii]), symbols[int(idx_top[ii])]))
                k_q = 6  # Top/Bottom quintile of 30
                longs = np.array([int(idx_top[ii]) for ii in ord_s[:k_q]], dtype=np.int32)
                shorts = np.array([int(idx_top[ii]) for ii in ord_s[-k_q:]], dtype=np.int32)

                # Causal 60-day rolling BTC beta of equal-weight Long & Short legs ([t_sig - 59 .. t_sig])
                btc_r60 = ret_1d[t_sig - 59:t_sig + 1, btc_col]
                b_var = float(np.var(btc_r60, ddof=0))
                if b_var > 1e-12:
                    leg_l_r = np.mean(ret_1d[t_sig - 59:t_sig + 1, longs], axis=1)
                    leg_s_r = np.mean(ret_1d[t_sig - 59:t_sig + 1, shorts], axis=1)
                    beta_l = float(np.cov(leg_l_r, btc_r60, ddof=0)[0, 1] / b_var)
                    beta_s = float(np.cov(leg_s_r, btc_r60, ddof=0)[0, 1] / b_var)
                else:
                    beta_l = beta_s = 1.0

                if beta_l > 0.0 and beta_s > 0.0 and math.isfinite(beta_l) and math.isfinite(beta_s):
                    w_l_tot = float(np.clip(beta_s / (beta_l + beta_s), 0.20, 0.80))
                else:
                    w_l_tot = 0.50
                w_s_tot = 1.0 - w_l_tot

                w_new = np.zeros(n_sym, dtype=np.float64)
                w_new[longs] = +w_l_tot / float(len(longs))
                w_new[shorts] = -w_s_tot / float(len(shorts))

                dw = np.abs(w_new - w_cur)
                slip_vec = atr_coeff * np.where(np.isfinite(atr_pct[t_sig]), atr_pct[t_sig], 0.04)
                cost_vec = dw * (fee_side + slip_vec)
                day_trade_cost = float(np.sum(cost_vec))
                daily_turnover[k] = float(np.sum(dw))
                w_cur = w_new
                cash_w = 0.0
                n_rebal += 1

        gross_trade_ret[k] = day_pnl - day_fund - day_delist_cost
        net_ret[k] = gross_trade_ret[k] - day_trade_cost
        daily_long[k] = day_pnl_l
        daily_short[k] = day_pnl_s
        daily_fund_cost[k] = day_fund
        daily_btc_eth_contrib[k] = day_be

    sr_net = annualized_sharpe(net_ret, 365.0)
    sr_gross = annualized_sharpe(gross_trade_ret, 365.0)
    out = {
        "sr_net": sr_net,
        "sr_gross_of_trade_costs": sr_gross,
        "ann_turnover": float(np.mean(daily_turnover) * 365.0),
    }
    if track_details:
        out.update({
            "net_ret": net_ret,
            "gross_trade_ret": gross_trade_ret,
            "daily_long": daily_long,
            "daily_short": daily_short,
            "daily_fund_cost": daily_fund_cost,
            "daily_btc_eth_contrib": daily_btc_eth_contrib,
            "n_rebal": n_rebal,
            "n_delist_events": n_delist_events,
            "delisted_liquidated_syms": sorted(delisted_syms),
            "max_dd": max_drawdown(net_ret),
            "ann_net_ret": float(np.mean(net_ret) * 365.0),
            "ann_vol": float(np.std(net_ret, ddof=1) * math.sqrt(365.0)),
            "ann_fund_cost": float(np.mean(daily_fund_cost) * 365.0),
        })
    return out


def run_h1_cross_sectional(
    days: np.ndarray,
    symbols: List[str],
    c: np.ndarray,
    vol: np.ndarray,
    qv: np.ndarray,
    atr_pct: np.ndarray,
    fund_day: np.ndarray,
    valid_fund_day: np.ndarray,
    start_after_day: int = 20200401,
    n_perm: int = 10000,
    seed: int = SEED_DEFAULT,
    use_numba_if_avail: bool = True,
) -> Dict:
    """
    Full H1 execution + 10,000 4-week block coin-score permutations (P1).
    """
    t_len, n_sym = c.shape
    btc_col = symbols.index("BTCUSDT")
    valid_bar = np.isfinite(c) & (c > 0.0) & np.isfinite(vol) & (vol > 0.0)
    ret_1d = np.zeros((t_len, n_sym), dtype=np.float64)
    ok_r = valid_bar[1:] & valid_bar[:-1]
    ret_1d[1:] = np.where(ok_r, (c[1:] - c[:-1]) / np.maximum(c[:-1], 1e-12), 0.0)

    run_len = compute_contract_run_lengths(valid_bar, valid_fund_day)
    ok_fund7 = compute_rolling_7d_funding_ok(valid_fund_day)
    elig_mask = (run_len >= 61) & ok_fund7
    fund_missing_day = ~valid_fund_day

    # Identify all Sundays (weekday == 6 in UTC YYYYMMDD)
    import pandas as pd
    dt_idx = pd.to_datetime(days.astype(str), format="%Y%m%d", utc=True)
    is_sunday = np.asarray(dt_idx.day_of_week == 6, dtype=bool)
    sundays = np.nonzero(is_sunday & (days >= start_after_day) & (np.arange(t_len) + 1 < t_len))[0]

    # Start = first Sunday >= 2020-04-01 with >= 30 eligible perps (P1)
    start_ri = None
    for ri, ts in enumerate(sundays):
        if int(np.sum(elig_mask[ts] & valid_bar[ts + 1])) >= 30:
            start_ri = ri
            break
    if start_ri is None:
        return {"gate_passed": False, "p_H1": 1.0, "reason": "Never reached >=30 eligible perps"}

    rebal_sigs = sundays[start_ri:]
    eval_start = int(rebal_sigs[0]) + 1
    eval_end = t_len - 1

    # Precompute observed Top-30 indices & scores per rebalance
    obs_reb_data: List[Tuple[np.ndarray, np.ndarray]] = []
    unique_top30_syms = set()
    for ts in rebal_sigs:
        elig_j = np.nonzero(elig_mask[ts] & valid_bar[ts + 1])[0]
        if len(elig_j) < 30:
            obs_reb_data.append((np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float64)))
            continue
        qv30 = np.sum(qv[ts - 29:ts + 1, elig_j], axis=0)
        order_v = sorted(range(len(elig_j)), key=lambda ii: (-float(qv30[ii]), symbols[int(elig_j[ii])]))
        idx_top = np.array([int(elig_j[ii]) for ii in order_v[:30]], dtype=np.int32)
        ret30 = (c[ts, idx_top] / c[ts - 30, idx_top]) - 1.0
        f7 = np.sum(fund_day[ts - 6:ts + 1, idx_top], axis=0)
        sc_top = _zscore_ddof0_winsor(ret30) - _zscore_ddof0_winsor(f7)
        obs_reb_data.append((idx_top, sc_top))
        for jj in idx_top:
            unique_top30_syms.add(symbols[int(jj)])

    obs_1x = _simulate_h1_single_path(
        eval_start, eval_end, rebal_sigs, symbols, btc_col,
        c, vol, qv, atr_pct, ret_1d, valid_bar, fund_day, fund_missing_day, elig_mask,
        score_override_by_reb=obs_reb_data, cost_scale=1.0, track_details=True,
    )
    obs_2x = _simulate_h1_single_path(
        eval_start, eval_end, rebal_sigs, symbols, btc_col,
        c, vol, qv, atr_pct, ret_1d, valid_bar, fund_day, fund_missing_day, elig_mask,
        score_override_by_reb=obs_reb_data, cost_scale=2.0, track_details=False,
    )

    # Calendar year concentration check (<= 70% from any single calendar year)
    eval_days = days[eval_start:eval_end + 1]
    yrs = eval_days // 10000
    yr_rets: Dict[str, float] = {}
    yr_sums: Dict[str, float] = {}
    for yr in sorted(set(int(y) for y in yrs)):
        m = yrs == yr
        yr_rets[str(yr)] = round(float(np.mean(obs_1x["net_ret"][m]) * 365.0), 5)
        yr_sums[str(yr)] = float(np.sum(obs_1x["net_ret"][m]))
    tot_sum = float(np.sum(obs_1x["net_ret"]))
    max_yr_share = (max(yr_sums.values()) / tot_sum) if tot_sum > 1e-9 else 1.0

    # Alpha & Beta vs BTC over eval window
    btc_r = ret_1d[eval_start:eval_end + 1, btc_col]
    bvar = float(np.var(btc_r, ddof=1))
    beta_btc = float(np.cov(obs_1x["net_ret"], btc_r, ddof=1)[0, 1] / bvar) if bvar > 1e-12 else 0.0
    alpha_btc_series = obs_1x["net_ret"] - beta_btc * btc_r
    sr_alpha_btc = annualized_sharpe(alpha_btc_series, 365.0)

    # Exact 10,000 4-week block coin-score permutations (P1)
    # Build (n_reb, 30) score & index arrays for fast block permutation
    n_reb = len(rebal_sigs)
    rng = np.random.default_rng(seed)

    # Precompute block structure (blocks of 4 weekly rebalances)
    block_size = 4
    n_blocks = (n_reb + block_size - 1) // block_size
    block_union_coins: List[np.ndarray] = []
    for b in range(n_blocks):
        r0 = b * block_size
        r1 = min(n_reb, r0 + block_size)
        u = sorted({int(j) for r in range(r0, r1) for j in obs_reb_data[r][0].tolist()})
        block_union_coins.append(np.array(u, dtype=np.int32))

    # Build dense score lookup (n_reb, n_sym) with NaN where not in Top-30 at r
    score_mat = np.full((n_reb, n_sym), np.nan, dtype=np.float64)
    in_top30_mat = np.zeros((n_reb, n_sym), dtype=bool)
    for r in range(n_reb):
        idx_t, sc_t = obs_reb_data[r]
        if len(idx_t) > 0:
            score_mat[r, idx_t] = sc_t
            in_top30_mat[r, idx_t] = True

    # Parity check: passing exact identity score mapping reproduces obs_1x sr_net to < 1e-12!
    def _build_perm_override(p_rng: np.random.Generator) -> List[Tuple[np.ndarray, np.ndarray]]:
        out_list: List[Tuple[np.ndarray, np.ndarray]] = []
        for b in range(n_blocks):
            r0 = b * block_size
            r1 = min(n_reb, r0 + block_size)
            u_coins = block_union_coins[b]
            m_u = len(u_coins)
            perm_u = p_rng.permutation(m_u)
            # One fixed random rank vector per block for fallback matching of leftover scores -> leftover coins!
            rand_rank = p_rng.random(m_u)
            coin_to_u = {int(c_id): ui for ui, c_id in enumerate(u_coins.tolist())}

            for r in range(r0, r1):
                elig_r = obs_reb_data[r][0]
                if len(elig_r) < 30:
                    out_list.append((np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float64)))
                    continue
                # Direct map: coin i receives score of pi(i) if pi(i) is in top-30 at r
                sc_assigned = np.full(len(elig_r), np.nan, dtype=np.float64)
                used_src = set()
                unassigned_dst = []
                elig_set = set(int(x) for x in elig_r.tolist())
                for di, c_dst in enumerate(elig_r.tolist()):
                    ui = coin_to_u[int(c_dst)]
                    c_src = int(u_coins[perm_u[ui]])
                    if c_src in elig_set:
                        sc_assigned[di] = score_mat[r, c_src]
                        used_src.add(c_src)
                    else:
                        unassigned_dst.append(di)
                if unassigned_dst:
                    leftover_src = [int(c_s) for c_s in elig_r.tolist() if int(c_s) not in used_src]
                    # Order leftover destination coins & leftover source coins by the block's fixed random rank!
                    unassigned_dst.sort(key=lambda di: rand_rank[coin_to_u[int(elig_r[di])]])
                    leftover_src.sort(key=lambda cs: rand_rank[coin_to_u[cs]])
                    for di, cs in zip(unassigned_dst, leftover_src):
                        sc_assigned[di] = score_mat[r, cs]
                out_list.append((elig_r, sc_assigned))
        return out_list

    # Fast batch check for n_perm (uses Numba kernel if available on Colab, else Python!)
    null_sr_net, null_sr_gross, null_turnover = _run_h1_null_batch(
        eval_start, eval_end, rebal_sigs, symbols, btc_col,
        c, vol, atr_pct, ret_1d, valid_bar, fund_day, fund_missing_day,
        obs_reb_data, score_mat, block_union_coins, block_size,
        obs_1x["sr_net"], obs_1x["sr_gross_of_trade_costs"],
        n_perm=n_perm, seed=seed, use_numba=use_numba_if_avail,
    )

    p_net = float((1 + int(np.sum(null_sr_net >= obs_1x["sr_net"]))) / (n_perm + 1))
    p_gross = float((1 + int(np.sum(null_sr_gross >= obs_1x["sr_gross_of_trade_costs"]))) / (n_perm + 1))
    p_raw = max(p_net, p_gross)

    gate_2x_ok = bool(obs_2x["sr_net"] > 0.0)
    gate_yr_ok = bool(max_yr_share <= 0.70)
    gate_all_ok = bool(gate_2x_ok and gate_yr_ok)
    p_final = p_raw if gate_all_ok else 1.0

    return {
        "hypothesis": "H1_CROSS_SECTIONAL_MOM_MINUS_FUNDING",
        "start_day": int(days[eval_start]),
        "end_day": int(days[eval_end]),
        "n_days": int(eval_end - eval_start + 1),
        "n_rebalances": obs_1x["n_rebal"],
        "n_unique_top30_symbols": len(unique_top30_syms),
        "n_delist_events": obs_1x["n_delist_events"],
        "delisted_liquidated_syms": obs_1x["delisted_liquidated_syms"],
        "obs_1x": {
            "sr_net": round(obs_1x["sr_net"], 4),
            "sr_gross_of_trade_costs": round(obs_1x["sr_gross_of_trade_costs"], 4),
            "ann_net_ret": round(obs_1x["ann_net_ret"], 5),
            "ann_vol": round(obs_1x["ann_vol"], 5),
            "max_dd": round(obs_1x["max_dd"], 4),
            "ann_turnover": round(obs_1x["ann_turnover"], 3),
            "ann_fund_cost": round(obs_1x["ann_fund_cost"], 5),
            "beta_btc": round(beta_btc, 4),
            "sr_alpha_btc": round(sr_alpha_btc, 4),
            "long_leg_sr": round(annualized_sharpe(obs_1x["daily_long"], 365.0), 4),
            "short_leg_sr": round(annualized_sharpe(obs_1x["daily_short"], 365.0), 4),
            "btc_eth_ann_contrib": round(float(np.mean(obs_1x["daily_btc_eth_contrib"]) * 365.0), 5),
        },
        "obs_2x": {
            "sr_net": round(obs_2x["sr_net"], 4),
            "sr_gross_of_trade_costs": round(obs_2x["sr_gross_of_trade_costs"], 4),
        },
        "calendar_years_net_ret": yr_rets,
        "max_single_year_share": round(max_yr_share, 4),
        "null_summary": {
            "n_perm": n_perm,
            "seed": seed,
            "null_sr_net_mean": round(float(np.mean(null_sr_net)), 4),
            "null_sr_net_p95": round(float(np.quantile(null_sr_net, 0.95)), 4),
            "null_sr_gross_mean": round(float(np.mean(null_sr_gross)), 4),
            "null_sr_gross_p95": round(float(np.quantile(null_sr_gross, 0.95)), 4),
            "null_ann_turnover_mean": round(float(np.mean(null_turnover)), 3),
            "p_net": round(p_net, 6),
            "p_gross_of_trade_costs": round(p_gross, 6),
        },
        "gates": {
            "sr_2x_gt_0": gate_2x_ok,
            "max_year_share_le_70pct": gate_yr_ok,
            "all_pre_holm_gates_passed": gate_all_ok,
        },
        "p_H1_raw": round(p_raw, 6),
        "p_H1": round(p_final, 6),
    }


def _build_h1_null_kernel(use_numba: bool):
    """Returns compiled @njit kernel (if available & enabled) or exact pure-NumPy function."""
    try:
        if not use_numba:
            raise ImportError
        from numba import njit
        dec = njit(fastmath=False)
    except Exception:
        def dec(fn):
            return fn

    @dec
    def _h1_perm_kernel(
        eval_start: int,
        eval_end: int,
        rebal_exec_days: np.ndarray,  # (n_reb,) int32 (= t_sig + 1)
        reb_top_idx: np.ndarray,      # (n_reb, 30) int32 (-1 if <30)
        reb_top_scores: np.ndarray,   # (n_reb, 30) float64
        reb_has_30: np.ndarray,       # (n_reb,) bool
        block_size: int,
        block_union_flat: np.ndarray, # flat int32
        block_union_off: np.ndarray,  # (n_blocks + 1,) int32
        sym_rank_alpha: np.ndarray,   # (n_sym,) int32 alphabetical rank for exact tie-break
        btc_col: int,
        ret_1d: np.ndarray,           # (T, N)
        valid_bar: np.ndarray,        # (T, N) bool
        atr_pct: np.ndarray,          # (T, N)
        fund_day: np.ndarray,         # (T, N)
        fund_missing_day: np.ndarray, # (T, N) bool
        n_perm: int,
        seed: int,
        do_identity_first: bool,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        n_sym = ret_1d.shape[1]
        n_reb = len(rebal_exec_days)
        n_eval = eval_end - eval_start + 1
        n_blocks = len(block_union_off) - 1
        fee_side = 4.5e-4
        atr_coeff = 0.01
        delist_pen = 0.0200
        miss_f_cost = 3.0e-4

        # Dense lookup for fast score access inside kernel
        score_mat = np.zeros((n_reb, n_sym), dtype=np.float64)
        in_top = np.zeros((n_reb, n_sym), dtype=np.int8)
        for r in range(n_reb):
            if reb_has_30[r]:
                for q_i in range(30):
                    jj = reb_top_idx[r, q_i]
                    score_mat[r, jj] = reb_top_scores[r, q_i]
                    in_top[r, jj] = 1

        # Map day t -> rebalance index (-1 if none)
        reb_at_t = np.full(n_eval, -1, dtype=np.int32)
        for r in range(n_reb):
            dk = rebal_exec_days[r] - eval_start
            if 0 <= dk < n_eval:
                reb_at_t[dk] = r

        total = n_perm + (1 if do_identity_first else 0)
        out_sr_net = np.zeros(total, dtype=np.float64)
        out_sr_gross = np.zeros(total, dtype=np.float64)
        out_turn = np.zeros(total, dtype=np.float64)

        np.random.seed(seed)
        sqrt365 = math.sqrt(365.0)
        coin_to_u = np.full(n_sym, -1, dtype=np.int32)
        used_src = np.zeros(n_sym, dtype=np.int8)

        for p_i in range(total):
            is_ident = do_identity_first and (p_i == 0)
            # Precompute permuted scores for all rebalances using 4-week blocks
            perm_scores = np.zeros((n_reb, 30), dtype=np.float64)
            if is_ident:
                for r in range(n_reb):
                    if reb_has_30[r]:
                        for q_i in range(30):
                            perm_scores[r, q_i] = reb_top_scores[r, q_i]
            else:
                for b in range(n_blocks):
                    r0 = b * block_size
                    r1 = r0 + block_size
                    if r1 > n_reb:
                        r1 = n_reb
                    u0 = block_union_off[b]
                    u1 = block_union_off[b + 1]
                    m_u = u1 - u0
                    if m_u <= 0:
                        continue
                    perm_u = np.arange(m_u, dtype=np.int32)
                    for i in range(m_u - 1, 0, -1):
                        j_rand = np.random.randint(0, i + 1)
                        tmp = perm_u[i]
                        perm_u[i] = perm_u[j_rand]
                        perm_u[j_rand] = tmp
                    rand_rk = np.random.random(m_u)
                    for ui in range(m_u):
                        coin_to_u[block_union_flat[u0 + ui]] = ui

                    for r in range(r0, r1):
                        if not reb_has_30[r]:
                            continue
                        n_un = 0
                        un_dst = np.empty(30, dtype=np.int32)
                        for q_i in range(30):
                            c_dst = reb_top_idx[r, q_i]
                            ui = coin_to_u[c_dst]
                            c_src = block_union_flat[u0 + perm_u[ui]]
                            if in_top[r, c_src] == 1:
                                perm_scores[r, q_i] = score_mat[r, c_src]
                                used_src[c_src] = 1
                            else:
                                un_dst[n_un] = q_i
                                n_un += 1
                        if n_un > 0:
                            left_src = np.empty(n_un, dtype=np.int32)
                            dst_keys = np.empty(n_un, dtype=np.float64)
                            src_keys = np.empty(n_un, dtype=np.float64)
                            ls_cnt = 0
                            for q_i in range(30):
                                cs = reb_top_idx[r, q_i]
                                if used_src[cs] == 0:
                                    left_src[ls_cnt] = cs
                                    src_keys[ls_cnt] = rand_rk[coin_to_u[cs]]
                                    ls_cnt += 1
                            for a_i in range(n_un):
                                dst_keys[a_i] = rand_rk[coin_to_u[reb_top_idx[r, un_dst[a_i]]]]
                            od = np.argsort(dst_keys)
                            os_ = np.argsort(src_keys)
                            for a_i in range(n_un):
                                perm_scores[r, un_dst[od[a_i]]] = score_mat[r, left_src[os_[a_i]]]
                        for q_i in range(30):
                            used_src[reb_top_idx[r, q_i]] = 0

            # Simulate daily path with exact drift, funding, delisting & BTC beta neutralization
            w_cur = np.zeros(n_sym, dtype=np.float64)
            active_idx = np.empty(64, dtype=np.int32)
            n_act = 0
            sum_n = 0.0
            sum_n2 = 0.0
            sum_g = 0.0
            sum_g2 = 0.0
            sum_turn = 0.0

            for k in range(n_eval):
                t = eval_start + k
                day_pnl = 0.0
                day_fund = 0.0
                day_del = 0.0

                new_n_act = 0
                for ai in range(n_act):
                    j = active_idx[ai]
                    wj = w_cur[j]
                    if wj == 0.0:
                        continue
                    if not valid_bar[t, j]:
                        day_del += abs(wj) * delist_pen
                        w_cur[j] = 0.0
                    else:
                        rj = ret_1d[t, j]
                        day_pnl += wj * rj
                        if fund_missing_day[t, j]:
                            day_fund += abs(wj) * miss_f_cost
                        else:
                            day_fund += wj * fund_day[t, j]
                        w_cur[j] = wj * (1.0 + rj)
                        active_idx[new_n_act] = j
                        new_n_act += 1
                n_act = new_n_act

                r = reb_at_t[k]
                day_tcost = 0.0
                if r >= 0 and reb_has_30[r]:
                    t_sig = t - 1
                    # Sort descending score, alphabetical tie-break using tiny epsilon
                    keys = np.empty(30, dtype=np.float64)
                    for q_i in range(30):
                        # Sort ascending by (-score, sym_rank_alpha) via stable tuple-like insertion sort (n=30 is tiny!)
                        keys[q_i] = -perm_scores[r, q_i]
                    ord_30 = np.arange(30, dtype=np.int32)
                    for i in range(1, 30):
                        cur_idx = ord_30[i]
                        cur_k = keys[cur_idx]
                        cur_rk = sym_rank_alpha[reb_top_idx[r, cur_idx]]
                        pos = i - 1
                        while pos >= 0:
                            pv = ord_30[pos]
                            pk = keys[pv]
                            prk = sym_rank_alpha[reb_top_idx[r, pv]]
                            if pk > cur_k or (pk == cur_k and prk > cur_rk):
                                ord_30[pos + 1] = pv
                                pos -= 1
                            else:
                                break
                        ord_30[pos + 1] = cur_idx

                    longs = np.empty(6, dtype=np.int32)
                    shorts = np.empty(6, dtype=np.int32)
                    for q_i in range(6):
                        longs[q_i] = reb_top_idx[r, ord_30[q_i]]
                        shorts[q_i] = reb_top_idx[r, ord_30[24 + q_i]]

                    # Causal 60d BTC beta
                    mean_b = 0.0
                    for d_i in range(t_sig - 59, t_sig + 1):
                        mean_b += ret_1d[d_i, btc_col]
                    mean_b /= 60.0
                    var_b = 0.0
                    mean_l = 0.0
                    mean_s = 0.0
                    leg_l = np.empty(60, dtype=np.float64)
                    leg_s = np.empty(60, dtype=np.float64)
                    for idx60 in range(60):
                        d_i = t_sig - 59 + idx60
                        db = ret_1d[d_i, btc_col] - mean_b
                        var_b += db * db
                        sl_v = 0.0
                        ss_v = 0.0
                        for q_i in range(6):
                            sl_v += ret_1d[d_i, longs[q_i]]
                            ss_v += ret_1d[d_i, shorts[q_i]]
                        sl_v /= 6.0
                        ss_v /= 6.0
                        leg_l[idx60] = sl_v
                        leg_s[idx60] = ss_v
                        mean_l += sl_v
                        mean_s += ss_v
                    mean_l /= 60.0
                    mean_s /= 60.0
                    w_l_tot = 0.50
                    if var_b > 1e-10:
                        cov_l = 0.0
                        cov_s = 0.0
                        for idx60 in range(60):
                            db = ret_1d[t_sig - 59 + idx60, btc_col] - mean_b
                            cov_l += (leg_l[idx60] - mean_l) * db
                            cov_s += (leg_s[idx60] - mean_s) * db
                        beta_l = cov_l / var_b
                        beta_s = cov_s / var_b
                        if beta_l > 0.0 and beta_s > 0.0:
                            w_l_tot = beta_s / (beta_l + beta_s)
                            if w_l_tot < 0.20:
                                w_l_tot = 0.20
                            elif w_l_tot > 0.80:
                                w_l_tot = 0.80
                    w_s_tot = 1.0 - w_l_tot
                    wl_e = +w_l_tot / 6.0
                    ws_e = -w_s_tot / 6.0

                    # Compute turnover & cost over old active + new 12 positions only!
                    touched = np.empty(64, dtype=np.int32)
                    w_tgt_buf = np.zeros(64, dtype=np.float64)
                    n_touch = 0
                    for ai in range(n_act):
                        j = active_idx[ai]
                        touched[n_touch] = j
                        w_tgt_buf[n_touch] = 0.0
                        n_touch += 1
                    for q_i in range(6):
                        jl = longs[q_i]
                        found = False
                        for ti in range(n_touch):
                            if touched[ti] == jl:
                                w_tgt_buf[ti] = wl_e
                                found = True
                                break
                        if not found:
                            touched[n_touch] = jl
                            w_tgt_buf[n_touch] = wl_e
                            n_touch += 1
                        js = shorts[q_i]
                        found = False
                        for ti in range(n_touch):
                            if touched[ti] == js:
                                w_tgt_buf[ti] = ws_e
                                found = True
                                break
                        if not found:
                            touched[n_touch] = js
                            w_tgt_buf[n_touch] = ws_e
                            n_touch += 1

                    turn_k = 0.0
                    for ti in range(n_touch):
                        j = touched[ti]
                        dw = abs(w_tgt_buf[ti] - w_cur[j])
                        turn_k += dw
                        ap = atr_pct[t_sig, j]
                        if not np.isfinite(ap):
                            ap = 0.04
                        day_tcost += dw * (fee_side + atr_coeff * ap)
                        w_cur[j] = w_tgt_buf[ti]
                    sum_turn += turn_k

                    n_act = 0
                    for q_i in range(6):
                        active_idx[n_act] = longs[q_i]
                        n_act += 1
                        active_idx[n_act] = shorts[q_i]
                        n_act += 1

                gk = day_pnl - day_fund - day_del
                nk = gk - day_tcost
                sum_g += gk
                sum_g2 += gk * gk
                sum_n += nk
                sum_n2 += nk * nk

            mg = sum_g / n_eval
            vg = (sum_g2 - n_eval * mg * mg) / (n_eval - 1)
            mn = sum_n / n_eval
            vn = (sum_n2 - n_eval * mn * mn) / (n_eval - 1)
            out_sr_gross[p_i] = (mg / math.sqrt(vg) * sqrt365) if vg > 1e-24 else 0.0
            out_sr_net[p_i] = (mn / math.sqrt(vn) * sqrt365) if vn > 1e-24 else 0.0
            out_turn[p_i] = (sum_turn / n_eval) * 365.0

        return out_sr_net, out_sr_gross, out_turn

    return _h1_perm_kernel


def _run_h1_null_batch(
    eval_start: int,
    eval_end: int,
    rebal_sigs: np.ndarray,
    symbols: List[str],
    btc_col: int,
    c: np.ndarray,
    vol: np.ndarray,
    atr_pct: np.ndarray,
    ret_1d: np.ndarray,
    valid_bar: np.ndarray,
    fund_day: np.ndarray,
    fund_missing_day: np.ndarray,
    obs_reb_data: List[Tuple[np.ndarray, np.ndarray]],
    score_mat: np.ndarray,
    block_union_coins: List[np.ndarray],
    block_size: int,
    obs_sr_net: float,
    obs_sr_gross: float,
    n_perm: int,
    seed: int,
    use_numba: bool,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    n_reb = len(rebal_sigs)
    reb_exec_days = (rebal_sigs + 1).astype(np.int32)
    reb_top_idx = np.full((n_reb, 30), -1, dtype=np.int32)
    reb_top_scores = np.zeros((n_reb, 30), dtype=np.float64)
    reb_has_30 = np.zeros(n_reb, dtype=np.bool_)
    for r, (idx_t, sc_t) in enumerate(obs_reb_data):
        if len(idx_t) == 30:
            reb_has_30[r] = True
            reb_top_idx[r] = idx_t
            reb_top_scores[r] = sc_t

    off = [0]
    flat = []
    for arr in block_union_coins:
        flat.extend(arr.tolist())
        off.append(len(flat))
    block_union_flat = np.array(flat, dtype=np.int32)
    block_union_off = np.array(off, dtype=np.int32)

    sorted_syms = sorted(symbols)
    sym_rank_alpha = np.array([sorted_syms.index(s) for s in symbols], dtype=np.int32)

    kernel = _build_h1_null_kernel(use_numba=use_numba)
    out_n, out_g, out_t = kernel(
        int(eval_start), int(eval_end), reb_exec_days, reb_top_idx, reb_top_scores, reb_has_30,
        int(block_size), block_union_flat, block_union_off, sym_rank_alpha, int(btc_col),
        ret_1d, valid_bar, atr_pct, fund_day, fund_missing_day,
        int(n_perm), int(seed), True,
    )
    # Exact < 1e-10 parity check between kernel (slot 0 identity) and pure Python reference!
    err_n = abs(float(out_n[0]) - obs_sr_net)
    err_g = abs(float(out_g[0]) - obs_sr_gross)
    assert err_n < 1e-10 and err_g < 1e-10, f"H1 kernel parity mismatch: err_net={err_n}, err_gross={err_g}"
    return out_n[1:], out_g[1:], out_t[1:]


# ---------------------------------------------------------------------------
# H2: Liquidation-Flush Contrarian Long — OI STRICTLY IN CONTRACTS (P2)
# ---------------------------------------------------------------------------

def run_h2_liq_flush(
    days: np.ndarray,
    symbols: List[str],
    o: np.ndarray,
    c: np.ndarray,
    vol: np.ndarray,
    qv: np.ndarray,
    atr_pct: np.ndarray,
    fund_day: np.ndarray,
    valid_fund_day: np.ndarray,
    oi_contracts: np.ndarray,        # (T, N) sum_open_interest (CONTRACTS, NOT USD!) from 23:00-23:50 UTC
    oi_valid_window: np.ndarray,     # (T, N) bool: snapshot exists strictly inside 23:00-23:50 UTC
    toptrader_ls: Optional[np.ndarray] = None,
    retail_ls: Optional[np.ndarray] = None,
    taker_ratio: Optional[np.ndarray] = None,
    n_perm: int = 10000,
    seed: int = SEED_DEFAULT,
) -> Dict:
    """
    Exact P2 Liquidation-Flush Contrarian Long with:
    - OI strictly in CONTRACTS (`sum_open_interest`) inside `23:00-23:50 UTC` window
    - PIT Top-20 by H1 volume rule + >=181 valid metrics days
    - Label-independent crash lock t+1..t+3
    - Calendar-day clustering (gap <= 3 days merged across coins)
    - Strata = terciles of cluster median z = ret_24h / sigma_30d
    - Test statistic: OLS slope beta_D of Y_c on D_c with strata fixed effects!
    - 10,000 within-strata cluster permutations of D_c!
    """
    t_len, n_sym = c.shape
    valid_bar = np.isfinite(o) & (o > 0.0) & np.isfinite(c) & (c > 0.0) & np.isfinite(vol) & (vol > 0.0)
    ret_1d = np.zeros((t_len, n_sym), dtype=np.float64)
    ok_r = valid_bar[1:] & valid_bar[:-1]
    ret_1d[1:] = np.where(ok_r, (c[1:] - c[:-1]) / np.maximum(c[:-1], 1e-12), 0.0)

    run_bar = compute_contract_run_lengths(valid_bar, valid_fund_day)
    # Count valid metrics days (consecutive or cumulative >= 181 per contract)
    valid_oi = oi_valid_window & np.isfinite(oi_contracts) & (oi_contracts > 0.0)
    oi_chg = np.full((t_len, n_sym), np.nan, dtype=np.float64)
    ok_oi_pair = valid_oi[1:] & valid_oi[:-1]
    oi_chg[1:] = np.where(ok_oi_pair, (oi_contracts[1:] / np.maximum(oi_contracts[:-1], 1e-12)) - 1.0, np.nan)
    cum_oi_days = np.cumsum(valid_oi.astype(np.int32), axis=0)

    ok_fund7 = compute_rolling_7d_funding_ok(valid_fund_day)
    elig_mask = (run_bar >= 61) & ok_fund7 & (cum_oi_days >= 181)

    fee_side_1x = 4.5e-4
    atr_coeff_1x = 0.01
    miss_f_day = 3.0e-4

    # Track label-independent cooldown lock per coin: next eligible signal bar
    locked_until = np.full(n_sym, -1, dtype=np.int32)
    events: List[Dict] = []

    for t in range(181, t_len - 4):
        # PIT Top-20 at signal close t (needs valid bars at t, t+1, t+4 for execution)
        elig_j = np.nonzero(elig_mask[t])[0]
        if len(elig_j) < 20:
            continue
        qv30 = np.sum(qv[t - 29:t + 1, elig_j], axis=0)
        ord_v = sorted(range(len(elig_j)), key=lambda ii: (-float(qv30[ii]), symbols[int(elig_j[ii])]))
        top20 = [int(elig_j[ii]) for ii in ord_v[:20]]

        for j in top20:
            if t <= locked_until[j]:
                continue
            if not (valid_bar[t, j] and valid_bar[t - 1, j] and valid_bar[t + 1, j] and valid_bar[t + 4, j]):
                continue
            if not (valid_oi[t, j] and valid_oi[t - 1, j] and math.isfinite(oi_chg[t, j])):
                continue

            # Strictly causal sigma_30d on [t-30 .. t-1]
            r_hist = ret_1d[t - 30:t, j]
            if not np.all(np.isfinite(r_hist)):
                continue
            sig30 = float(np.std(r_hist, ddof=1))
            if sig30 <= 1e-6:
                continue
            z_t = float(ret_1d[t, j] / sig30)
            if z_t >= -2.0:
                continue

            # Strictly causal trailing 180d 5th percentile of oi_chg on [t-180 .. t-1]
            oi_hist = oi_chg[t - 180:t, j]
            oi_hist = oi_hist[np.isfinite(oi_hist)]
            if len(oi_hist) < 120:
                continue
            p05_oi = float(np.quantile(oi_hist, 0.05))
            is_flush = 1 if float(oi_chg[t, j]) <= p05_oi else 0

            # LABEL-INDEPENDENT lock: every crash event locks coin for t+1 .. t+3! (P2)
            locked_until[j] = t + 3

            # Long entry Open[t+1], exit Open[t+4] (72h hold)
            epx = float(o[t + 1, j])
            xpx = float(o[t + 4, j])
            gross_ret = (xpx / epx) - 1.0
            ap_e = float(atr_pct[t, j]) if math.isfinite(atr_pct[t, j]) else 0.04
            ap_x = float(atr_pct[t + 3, j]) if math.isfinite(atr_pct[t + 3, j]) else ap_e
            cost_1x = 2.0 * fee_side_1x + atr_coeff_1x * (ap_e + ap_x)
            cost_2x = 2.0 * cost_1x

            # Exact funding during (Open[t+1], Open[t+4]]: daily bars t+1, t+2, t+3
            f_cost = 0.0
            for d_f in (t + 1, t + 2, t + 3):
                if valid_fund_day[d_f, j]:
                    f_cost += float(fund_day[d_f, j])
                else:
                    f_cost += miss_f_day

            net_1x = gross_ret - cost_1x - f_cost
            net_2x = gross_ret - cost_2x - f_cost
            events.append({
                "t": int(t),
                "day": int(days[t]),
                "sym": symbols[j],
                "z": z_t,
                "oi_chg_24h": float(oi_chg[t, j]),
                "p05_oi": p05_oi,
                "is_flush": is_flush,
                "gross_ret": gross_ret,
                "cost_1x": cost_1x,
                "fund_cost": f_cost,
                "net_1x": net_1x,
                "net_2x": net_2x,
                "toptrader_ls": float(toptrader_ls[t, j]) if (toptrader_ls is not None and math.isfinite(toptrader_ls[t, j])) else float("nan"),
                "retail_ls": float(retail_ls[t, j]) if (retail_ls is not None and math.isfinite(retail_ls[t, j])) else float("nan"),
                "taker_ratio": float(taker_ratio[t, j]) if (taker_ratio is not None and math.isfinite(taker_ratio[t, j])) else float("nan"),
            })

    if not events:
        return {"hypothesis": "H2_LIQ_FLUSH_CONTRARIAN_LONG", "n_events": 0, "n_flush_clusters": 0, "gate_passed": False, "p_H2": 1.0}

    # Calendar-day clustering across all coins: merge events with gap <= 3 calendar-index days (P2)
    events.sort(key=lambda e: (e["t"], e["sym"]))
    clusters: List[List[Dict]] = []
    cur_c: List[Dict] = [events[0]]
    for ev in events[1:]:
        if ev["t"] - cur_c[-1]["t"] <= 3:
            cur_c.append(ev)
        else:
            clusters.append(cur_c)
            cur_c = [ev]
    clusters.append(cur_c)

    # Compute cluster-level quantities D_c, Y_c (1x & 2x), z_med_c
    n_cl = len(clusters)
    D_c = np.zeros(n_cl, dtype=np.float64)
    Y_1x = np.zeros(n_cl, dtype=np.float64)
    Y_2x = np.zeros(n_cl, dtype=np.float64)
    z_med = np.zeros(n_cl, dtype=np.float64)
    is_flush_cluster = np.zeros(n_cl, dtype=bool)
    for ci, cl in enumerate(clusters):
        fls = [e["is_flush"] for e in cl]
        D_c[ci] = float(np.mean(fls))
        Y_1x[ci] = float(np.mean([e["net_1x"] for e in cl]))
        Y_2x[ci] = float(np.mean([e["net_2x"] for e in cl]))
        z_med[ci] = float(np.median([e["z"] for e in cl]))
        is_flush_cluster[ci] = any(f == 1 for f in fls)

    n_flush_clusters = int(np.sum(is_flush_cluster))
    flush_means_1x = [float(np.mean([e["net_1x"] for e in cl if e["is_flush"] == 1])) for cl in clusters if any(e["is_flush"] == 1 for e in cl)]
    flush_means_2x = [float(np.mean([e["net_2x"] for e in cl if e["is_flush"] == 1])) for cl in clusters if any(e["is_flush"] == 1 for e in cl)]
    cluster_ew_flush_1x = float(np.mean(flush_means_1x)) if flush_means_1x else 0.0
    cluster_ew_flush_2x = float(np.mean(flush_means_2x)) if flush_means_2x else 0.0

    # Pre-Holm gates (P2)
    gate_n_cl = bool(n_flush_clusters >= 40)
    gate_abs_1x = bool(cluster_ew_flush_1x > 0.0)
    gate_abs_2x = bool(cluster_ew_flush_2x > 0.0)

    # Tercile strata of cluster median z
    q33, q67 = float(np.quantile(z_med, 1.0 / 3.0)), float(np.quantile(z_med, 2.0 / 3.0))
    strata = np.where(z_med <= q33, 0, np.where(z_med <= q67, 1, 2)).astype(np.int32)

    # Exact demeaned OLS slope with strata fixed effects:
    # beta_D = sum((D_c - D_bar_s) * (Y_c - Y_bar_s)) / sum((D_c - D_bar_s)^2)
    def _fe_slope(y_arr: np.ndarray, d_arr: np.ndarray, st_arr: np.ndarray) -> float:
        num = 0.0
        den = 0.0
        for s in (0, 1, 2):
            m = st_arr == s
            if int(np.sum(m)) < 2:
                continue
            dc = d_arr[m] - float(np.mean(d_arr[m]))
            yc = y_arr[m] - float(np.mean(y_arr[m]))
            num += float(np.dot(dc, yc))
            den += float(np.dot(dc, dc))
        return (num / den) if den > 1e-12 else 0.0

    beta_obs = _fe_slope(Y_1x, D_c, strata)
    beta_obs_2x = _fe_slope(Y_2x, D_c, strata)

    # 10,000 within-strata cluster permutations of D_c (P2)
    rng = np.random.default_rng(seed)
    strata_indices = [np.nonzero(strata == s)[0] for s in (0, 1, 2)]
    null_betas = np.zeros(n_perm, dtype=np.float64)
    yc_all = np.zeros(n_cl, dtype=np.float64)
    for s in (0, 1, 2):
        idx_s = strata_indices[s]
        if len(idx_s) > 0:
            yc_all[idx_s] = Y_1x[idx_s] - float(np.mean(Y_1x[idx_s]))
    # Denominator is invariant under within-strata permutation of D_c!
    den_inv = 0.0
    for s in (0, 1, 2):
        idx_s = strata_indices[s]
        if len(idx_s) >= 2:
            dc = D_c[idx_s] - float(np.mean(D_c[idx_s]))
            den_inv += float(np.dot(dc, dc))
    dc_centered_list = [D_c[idx_s] - (float(np.mean(D_c[idx_s])) if len(idx_s) > 0 else 0.0) for idx_s in strata_indices]

    if den_inv > 1e-12:
        for p in range(n_perm):
            num_p = 0.0
            for s in (0, 1, 2):
                idx_s = strata_indices[s]
                if len(idx_s) >= 2:
                    d_perm = rng.permutation(dc_centered_list[s])
                    num_p += float(np.dot(d_perm, yc_all[idx_s]))
            null_betas[p] = num_p / den_inv

    p_raw = float((1 + int(np.sum(null_betas >= beta_obs))) / (n_perm + 1))
    all_gates_ok = bool(gate_n_cl and gate_abs_1x and gate_abs_2x)
    p_final = p_raw if all_gates_ok else 1.0

    # z-balance report per stratum (Flush vs Non-Flush) — mandatory P2 diagnostic!
    z_balance = {}
    for s in (0, 1, 2):
        c_idxs = strata_indices[s]
        fl_z = [e["z"] for ci in c_idxs for e in clusters[ci] if e["is_flush"] == 1]
        nf_z = [e["z"] for ci in c_idxs for e in clusters[ci] if e["is_flush"] == 0]
        z_balance[f"stratum_{s}"] = {
            "n_clusters": int(len(c_idxs)),
            "n_flush_events": len(fl_z),
            "n_nonflush_events": len(nf_z),
            "flush_mean_z": round(float(np.mean(fl_z)), 3) if fl_z else None,
            "nonflush_mean_z": round(float(np.mean(nf_z)), 3) if nf_z else None,
        }

    # Secondary diagnostics: BTC+ETH standalone + positioning metrics
    fl_evs = [e for e in events if e["is_flush"] == 1]
    nf_evs = [e for e in events if e["is_flush"] == 0]
    be_fl = [e["net_1x"] for e in fl_evs if e["sym"] in ("BTCUSDT", "ETHUSDT")]
    be_nf = [e["net_1x"] for e in nf_evs if e["sym"] in ("BTCUSDT", "ETHUSDT")]

    def _safe_mean(vals):
        v = [x for x in vals if math.isfinite(x)]
        return round(float(np.mean(v)), 4) if v else None

    return {
        "hypothesis": "H2_LIQ_FLUSH_CONTRARIAN_LONG",
        "n_total_crash_events": len(events),
        "n_flush_events": len(fl_evs),
        "n_nonflush_events": len(nf_evs),
        "n_total_clusters": n_cl,
        "n_flush_clusters": n_flush_clusters,
        "cluster_ew_flush_mean_1x": round(cluster_ew_flush_1x, 5),
        "cluster_ew_flush_mean_2x": round(cluster_ew_flush_2x, 5),
        "event_mean_flush_1x": round(float(np.mean([e["net_1x"] for e in fl_evs])), 5) if fl_evs else 0.0,
        "event_mean_nonflush_1x": round(float(np.mean([e["net_1x"] for e in nf_evs])), 5) if nf_evs else 0.0,
        "fe_ols_slope_beta_D_1x": round(beta_obs, 5),
        "fe_ols_slope_beta_D_2x": round(beta_obs_2x, 5),
        "null_summary": {
            "n_perm": n_perm,
            "seed": seed,
            "null_beta_mean": round(float(np.mean(null_betas)), 5),
            "null_beta_p95": round(float(np.quantile(null_betas, 0.95)), 5),
            "p_perm_raw": round(p_raw, 6),
        },
        "gates": {
            "flush_clusters_ge_40": gate_n_cl,
            "cluster_ew_flush_1x_gt_0": gate_abs_1x,
            "cluster_ew_flush_2x_gt_0": gate_abs_2x,
            "all_pre_holm_gates_passed": all_gates_ok,
        },
        "p_H2_raw": round(p_raw, 6),
        "p_H2": round(p_final, 6),
        "z_balance_by_stratum": z_balance,
        "secondary_diagnostics": {
            "btc_eth_flush_n": len(be_fl),
            "btc_eth_flush_mean_1x": round(float(np.mean(be_fl)), 5) if be_fl else None,
            "btc_eth_nonflush_n": len(be_nf),
            "btc_eth_nonflush_mean_1x": round(float(np.mean(be_nf)), 5) if be_nf else None,
            "flush_mean_toptrader_ls": _safe_mean([e["toptrader_ls"] for e in fl_evs]),
            "nonflush_mean_toptrader_ls": _safe_mean([e["toptrader_ls"] for e in nf_evs]),
            "flush_mean_retail_ls": _safe_mean([e["retail_ls"] for e in fl_evs]),
            "nonflush_mean_retail_ls": _safe_mean([e["retail_ls"] for e in nf_evs]),
            "flush_mean_taker_ratio": _safe_mean([e["taker_ratio"] for e in fl_evs]),
            "nonflush_mean_taker_ratio": _safe_mean([e["taker_ratio"] for e in nf_evs]),
        },
    }


# ---------------------------------------------------------------------------
# H3: Positioning-Filtered F01_1D Risk Overlay (P3)
# ---------------------------------------------------------------------------

def run_h3_trade_sequence_shift(
    trade_daily_pnl_1x: np.ndarray,   # (n_trades, n_days) exact daily PnL of each F01_1D executed trade (1.0x size)
    trade_daily_pnl_2x: np.ndarray,   # (n_trades, n_days) same at 2x costs
    trade_dirs: np.ndarray,           # (n_trades,) int8 (+1 Long, -1 Short), sorted (entry_day, sym)
    trade_throttled: np.ndarray,      # (n_trades,) bool (True = 0.5x size)
    trade_is_btc_eth: np.ndarray,     # (n_trades,) bool
    n_perm: int = 10000,
    seed: int = SEED_DEFAULT,
) -> Dict:
    """
    Exact P3 Trade-Sequence Circular Shift Null:
    - Long trades and Short trades ordered chronologically across all coins (tie-break alphabetical).
    - Binary throttle mask shifted circularly on Long & Short sequences INDEPENDENTLY
      (delta_L in [1, N_L-1], delta_S in [1, N_S-1], 10,000 draws).
    - Preserves exact count of throttled trades per side & clustering up to wraparound!
    - Gates: >= 20 throttled trades AND dSR(2x) > 0.
    """
    n_tr, n_days = trade_daily_pnl_1x.shape
    long_idx = np.nonzero(trade_dirs == 1)[0]
    short_idx = np.nonzero(trade_dirs == -1)[0]
    n_l = len(long_idx)
    n_s = len(short_idx)
    n_th = int(np.sum(trade_throttled))

    mult_obs = np.where(trade_throttled, 0.5, 1.0).astype(np.float64)
    base_d1 = np.sum(trade_daily_pnl_1x, axis=0)
    ov_d1 = mult_obs @ trade_daily_pnl_1x
    base_d2 = np.sum(trade_daily_pnl_2x, axis=0)
    ov_d2 = mult_obs @ trade_daily_pnl_2x

    sr_base_1x = annualized_sharpe(base_d1, 365.0)
    sr_ov_1x = annualized_sharpe(ov_d1, 365.0)
    dsr_obs_1x = sr_ov_1x - sr_base_1x

    sr_base_2x = annualized_sharpe(base_d2, 365.0)
    sr_ov_2x = annualized_sharpe(ov_d2, 365.0)
    dsr_obs_2x = sr_ov_2x - sr_base_2x

    # BTC+ETH secondary diagnostic
    be_m = trade_is_btc_eth
    be_base = np.sum(trade_daily_pnl_1x[be_m], axis=0) if np.any(be_m) else np.zeros(n_days)
    be_ov = (mult_obs[be_m] @ trade_daily_pnl_1x[be_m]) if np.any(be_m) else np.zeros(n_days)

    gate_n_th = bool(n_th >= 20)
    gate_2x = bool(dsr_obs_2x > 0.0)

    # Precompute daily delta = -0.5 * trade_daily_pnl_1x so shifted vector is simply base_d1 + shifted_th @ delta!
    delta_l = -0.5 * trade_daily_pnl_1x[long_idx]   # (n_l, n_days)
    delta_s = -0.5 * trade_daily_pnl_1x[short_idx]  # (n_s, n_days)
    th_l = trade_throttled[long_idx].astype(np.float64)
    th_s = trade_throttled[short_idx].astype(np.float64)

    # Precompute ALL distinct circular shifts for Long & Short (fast exact matmul!)
    rng = np.random.default_rng(seed)
    null_dsr = np.zeros(n_perm, dtype=np.float64)

    if n_l >= 2 and n_s >= 2 and n_th > 0:
        # Matrix of all shifted daily adjustments for Long (n_l - 1, n_days) & Short (n_s - 1, n_days)
        # Note: if n_l <= 500, n_l * n_days is tiny (< 5 MB)!
        shift_l_pnl = np.zeros((n_l - 1, n_days), dtype=np.float64)
        for sh in range(1, n_l):
            shift_l_pnl[sh - 1] = np.roll(th_l, sh) @ delta_l
        shift_s_pnl = np.zeros((n_s - 1, n_days), dtype=np.float64)
        for sh in range(1, n_s):
            shift_s_pnl[sh - 1] = np.roll(th_s, sh) @ delta_s

        off_l = rng.integers(0, n_l - 1, size=n_perm)
        off_s = rng.integers(0, n_s - 1, size=n_perm)

        # Vectorized chunked Sharpe across 10,000 draws
        sqrt365 = math.sqrt(365.0)
        chunk = 1000
        for c0 in range(0, n_perm, chunk):
            c1 = min(n_perm, c0 + chunk)
            mat = base_d1[None, :] + shift_l_pnl[off_l[c0:c1]] + shift_s_pnl[off_s[c0:c1]]
            mu = np.mean(mat, axis=1)
            sd = np.std(mat, axis=1, ddof=1)
            sr_c = np.where(sd > 1e-12, mu / sd * sqrt365, 0.0)
            null_dsr[c0:c1] = sr_c - sr_base_1x

    p_raw = float((1 + int(np.sum(null_dsr >= dsr_obs_1x))) / (n_perm + 1))
    all_gates_ok = bool(gate_n_th and gate_2x)
    p_final = p_raw if all_gates_ok else 1.0

    return {
        "hypothesis": "H3_F01_POSITIONING_CROWDING_OVERLAY",
        "n_trades_total": int(n_tr),
        "n_trades_long": int(n_l),
        "n_trades_short": int(n_s),
        "n_throttled_total": n_th,
        "n_throttled_long": int(np.sum(th_l)),
        "n_throttled_short": int(np.sum(th_s)),
        "obs_1x": {
            "sr_base": round(sr_base_1x, 4),
            "sr_overlay": round(sr_ov_1x, 4),
            "delta_sr": round(dsr_obs_1x, 4),
            "mdd_base": round(max_drawdown(base_d1), 4),
            "mdd_overlay": round(max_drawdown(ov_d1), 4),
            "ann_ret_base": round(float(np.mean(base_d1) * 365.0), 5),
            "ann_ret_overlay": round(float(np.mean(ov_d1) * 365.0), 5),
        },
        "obs_2x": {
            "sr_base": round(sr_base_2x, 4),
            "sr_overlay": round(sr_ov_2x, 4),
            "delta_sr": round(dsr_obs_2x, 4),
        },
        "null_summary": {
            "n_perm": n_perm,
            "seed": seed,
            "null_dsr_mean": round(float(np.mean(null_dsr)), 4),
            "null_dsr_p95": round(float(np.quantile(null_dsr, 0.95)), 4),
            "p_perm_raw": round(p_raw, 6),
        },
        "gates": {
            "throttled_trades_ge_20": gate_n_th,
            "dsr_2x_gt_0": gate_2x,
            "all_pre_holm_gates_passed": all_gates_ok,
        },
        "p_H3_raw": round(p_raw, 6),
        "p_H3": round(p_final, 6),
        "secondary_btc_eth": {
            "n_trades": int(np.sum(be_m)),
            "n_throttled": int(np.sum(trade_throttled[be_m])),
            "sr_base": round(annualized_sharpe(be_base, 365.0), 4),
            "sr_overlay": round(annualized_sharpe(be_ov, 365.0), 4),
            "mdd_base": round(max_drawdown(be_base), 4),
            "mdd_overlay": round(max_drawdown(be_ov), 4),
        },
    }
