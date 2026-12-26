#!/usr/bin/env python3
"""
exp2_asset_dna_diagnosis.py
===========================
Pre-Registered Experiment 2 (PRE_REGISTRATION_EXP1_TO_4.md §2):
"Asset-DNA Diagnosis Test" across all eligible US stocks in the 145-stock SIP panel.

Question:
  Do stock-specific OHLCV parameters selected in Half 1 (2016-01..2021-05)
  outperform a single pooled standard parameter out-of-sample in Half 2 (2021-07..2026-12),
  and do they outperform randomly permuted foreign-stock parameters?

Primary Endpoint (p_2):
  One-sided Newey-West t-test (21 lags) on the Half-2 daily equal-weight portfolio return spread:
    d_t = (1/N) * sum_i [ r_i(t, theta_own(i)) - r_i(t, theta_pool) ]
    H1: mean(d_t) > 0.
"""

from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np

from .config import RESULTS_DIR
from .exp1_sleeve_b_etf_hedge import _student_t_sf, newey_west_ols_alpha
from .indicators import rolling_max_prev_np, rolling_min_prev_np, rsi_wilder_np, sma_np
from .metrics import annualized_sharpe, max_drawdown_from_returns
from .p2_panel_hedged_weakness import (
    AlignedPanel,
    PANEL_SYMBOL_TO_SECTOR,
    load_aligned_panel,
)

EXP2_RESULTS_PATH = RESULTS_DIR / "exp2_asset_dna_diagnosis.json"

CANDIDATE_NAMES: List[str] = [
    "DONCH_LO_20", "DONCH_LO_40", "DONCH_LO_80",
    "DONCH_LS_20", "DONCH_LS_40", "DONCH_LS_80",
    "TSMOM_LO_20", "TSMOM_LO_60", "TSMOM_LO_120",
    "RSI_PB_30", "RSI_PB_35", "RSI_PB_40",
]

SPOTLIGHT_TICKERS = ["NVDA", "MU", "GOOGL", "AAPL", "MSFT"]


def _newey_west_mean_test(d: np.ndarray, maxlags: int = 21, annual_days: float = 252.0) -> Dict[str, float]:
    """One-sided Newey-West HAC t-test on H1: mean(d) > 0."""
    d = np.asarray(d, dtype=np.float64)
    d = d[np.isfinite(d)]
    n = len(d)
    if n < maxlags + 10:
        return {"n_days": n, "mean_ann": 0.0, "se_ann": float("nan"), "t_nw": 0.0, "p_one_sided": 1.0, "sr": 0.0}
    mu = float(np.mean(d))
    u = d - mu
    gamma0 = float(np.dot(u, u)) / float(n)
    s = gamma0
    for lag in range(1, maxlags + 1):
        w = 1.0 - float(lag) / float(maxlags + 1)
        gl = float(np.dot(u[lag:], u[:-lag])) / float(n)
        s += 2.0 * w * gl
    var_mu = max(s / float(n - 1), 1e-24)
    se_mu = math.sqrt(var_mu)
    t_nw = mu / se_mu
    p_one = _student_t_sf(t_nw, df=n - 1)
    return {
        "n_days": int(n),
        "mean_ann": mu * annual_days,
        "se_ann": se_mu * annual_days,
        "t_nw": t_nw,
        "p_one_sided": p_one,
        "sr": annualized_sharpe(d, annual_days),
    }


def _compute_signals_for_asset(o: np.ndarray, c: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """
    Compute causal raw positions pos[m, t] in {-1, 0, +1} for all 12 fixed strategies
    using ONLY close/open bars <= t.
    Note: aligned panel stores O and C (no H/L); Donchian uses rolling close channels
    (strictly causal C[t] > max(C[t-L..t-1]) / C[t] < min(C[t-L..t-1])).
    """
    t_len = len(c)
    # Forward-fill NaNs only for indicator computation where valid; zero out positions on invalid bars
    c_clean = c.copy()
    last_v = np.nan
    for t in range(t_len):
        if valid[t]:
            last_v = c_clean[t]
        elif math.isfinite(last_v):
            c_clean[t] = last_v
    if not np.any(np.isfinite(c_clean)):
        return np.zeros((len(CANDIDATE_NAMES), t_len), dtype=np.float64)
    first_ok = int(np.nonzero(np.isfinite(c_clean))[0][0])
    c_clean[:first_ok] = c_clean[first_ok]

    pos = np.zeros((len(CANDIDATE_NAMES), t_len), dtype=np.float64)

    # 1..6: Donchian Breakout (L=20, 40, 80), exit channel L//2
    for idx_l, L in enumerate((20, 40, 80)):
        L_ex = L // 2
        hi_in = rolling_max_prev_np(c_clean, L)
        lo_in = rolling_min_prev_np(c_clean, L)
        hi_ex = rolling_max_prev_np(c_clean, L_ex)
        lo_ex = rolling_min_prev_np(c_clean, L_ex)

        p_lo = 0.0
        p_ls = 0.0
        for t in range(L + 1, t_len):
            if not valid[t]:
                p_lo = 0.0
                p_ls = 0.0
                continue
            ct = c_clean[t]
            # Strictly causal prior-bar channels [t-L..t-1] (rolling_*_prev_np excludes current bar t)
            h_in_prev = hi_in[t]
            l_in_prev = lo_in[t]
            h_ex_prev = hi_ex[t]
            l_ex_prev = lo_ex[t]

            # Long-Only
            if p_lo == 0.0:
                if ct > h_in_prev:
                    p_lo = 1.0
            else:
                if ct < l_ex_prev:
                    p_lo = 0.0
            pos[idx_l, t] = p_lo

            # Long/Short
            if p_ls == 0.0:
                if ct > h_in_prev:
                    p_ls = 1.0
                elif ct < l_in_prev:
                    p_ls = -1.0
            elif p_ls > 0.0:
                if ct < l_in_prev:
                    p_ls = -1.0
                elif ct < l_ex_prev:
                    p_ls = 0.0
            else:
                if ct > h_in_prev:
                    p_ls = 1.0
                elif ct > h_ex_prev:
                    p_ls = 0.0
            pos[3 + idx_l, t] = p_ls

    # 7..9: TSMOM Long-Only (L=20, 60, 120)
    for idx_m, L in enumerate((20, 60, 120)):
        for t in range(L, t_len):
            if valid[t] and c_clean[t - L] > 0.0 and c_clean[t] > c_clean[t - L]:
                pos[6 + idx_m, t] = 1.0

    # 10..12: RSI(14) Pullback in Uptrend (C > SMA100, RSI < thresh -> Long; exit RSI > 60 or C < SMA100)
    sma100 = sma_np(c_clean, 100)
    rsi14 = rsi_wilder_np(c_clean, 14)
    for idx_r, thr in enumerate((30.0, 35.0, 40.0)):
        p_r = 0.0
        for t in range(100, t_len):
            if not valid[t] or not (math.isfinite(sma100[t]) and math.isfinite(rsi14[t])):
                p_r = 0.0
                continue
            ct = c_clean[t]
            if p_r == 0.0:
                if ct > sma100[t] and rsi14[t] < thr:
                    p_r = 1.0
            else:
                if rsi14[t] > 60.0 or ct < sma100[t]:
                    p_r = 0.0
            pos[9 + idx_r, t] = p_r

    return pos


def _simulate_asset_grid(
    o: np.ndarray,
    c: np.ndarray,
    valid: np.ndarray,
    rf_daily: np.ndarray,
    cost_side: float = 5.0e-4,
    short_borrow_pa: float = 0.01,
    vol_target: float = 0.15,
    max_lev: float = 1.5,
) -> np.ndarray:
    """
    Vectorized causal daily excess returns (M=12, T) for one stock:
    - Signal pos[m, t-1] + causal vol20[t-1] -> w_target executed at Open[t]
    - Overnight Close[t-1]->Open[t] earned on previous weight w_cur
    - Intraday Open[t]->Close[t] earned on new weight w_target
    - Exact excess return over r_f: w * (r_asset - r_f) - trade_cost - short_borrow
    """
    t_len = len(c)
    m = len(CANDIDATE_NAMES)
    pos = _compute_signals_for_asset(o, c, valid)

    # Causal 20-day realized close-to-close volatility
    cc_ret = np.zeros(t_len, dtype=np.float64)
    ok_cc = valid[1:] & valid[:-1] & (c[:-1] > 0.0)
    cc_ret[1:] = np.where(ok_cc, (c[1:] - c[:-1]) / np.maximum(c[:-1], 1e-9), 0.0)
    vol20 = np.full(t_len, 0.25, dtype=np.float64)
    for t in range(20, t_len):
        s = float(np.std(cc_ret[t - 19:t + 1], ddof=1)) * math.sqrt(252.0)
        if math.isfinite(s) and s > 1e-4:
            vol20[t] = s
    scale_vec = np.minimum(max_lev, vol_target / np.maximum(vol20, 0.05))
    w_sig = pos * scale_vec[None, :]  # desired weight decided at Close[t]

    # Executed at Open[t] using signal from t-1!
    w_prev = np.zeros((m, t_len), dtype=np.float64)
    w_new = np.zeros((m, t_len), dtype=np.float64)
    w_new[:, 1:] = w_sig[:, :-1]
    # Zero out on invalid days
    w_new[:, ~valid] = 0.0
    w_prev[:, 1:] = w_new[:, :-1]

    gap_ret = np.zeros(t_len, dtype=np.float64)
    intra_ret = np.zeros(t_len, dtype=np.float64)
    gap_ret[1:] = np.where(ok_cc, (o[1:] - c[:-1]) / np.maximum(c[:-1], 1e-9), 0.0)
    intra_ret = np.where(valid & (o > 0.0), (c - o) / np.maximum(o, 1e-9), 0.0)

    dw = np.abs(w_new - w_prev)
    trade_cost = dw * cost_side
    borrow_cost = np.maximum(0.0, -w_new) * (short_borrow_pa / 252.0)

    # Self-financing excess return over r_f:
    # Gross portfolio return = (1 - w_active) * r_f + w_active * r_asset => excess = w_active * r_asset - w_active * r_f
    # Split cleanly between overnight (w_prev) and intraday (w_new): approximate rf_daily on w_new
    ret_excess = w_prev * gap_ret[None, :] + w_new * intra_ret[None, :] - w_new * rf_daily[None, :] - trade_cost - borrow_cost
    return ret_excess


def run_asset_dna_test(
    panel: AlignedPanel,
    h1_start: int,
    h1_end: int,
    h2_start: int,
    h2_end: int,
    label: str,
    n_perm: int = 1000,
) -> Dict:
    t_len, n_all = panel.c.shape
    h1_mask = (panel.days >= h1_start) & (panel.days <= h1_end)
    h2_mask = (panel.days >= h2_start) & (panel.days <= h2_end)
    h1_idx = np.nonzero(h1_mask)[0]
    h2_idx = np.nonzero(h2_mask)[0]
    # Apply 100-day warm-up inside H1
    h1_eval_idx = h1_idx[100:]
    n_h1 = len(h1_eval_idx)
    n_h2 = len(h2_idx)

    # Keep only stocks with >= 90% valid bars in BOTH H1_eval and H2 (complete-history cohort)
    elig_indices: List[int] = []
    for j in range(n_all):
        v1 = float(np.mean(panel.valid[h1_eval_idx, j]))
        v2 = float(np.mean(panel.valid[h2_idx, j]))
        if v1 >= 0.90 and v2 >= 0.90:
            elig_indices.append(j)

    n_elig = len(elig_indices)
    m = len(CANDIDATE_NAMES)
    elig_syms = [panel.symbols[j] for j in elig_indices]
    elig_secs = [PANEL_SYMBOL_TO_SECTOR.get(s, "OTHER") for s in elig_syms]

    sr_h1 = np.zeros((n_elig, m), dtype=np.float64)
    sr_h2 = np.zeros((n_elig, m), dtype=np.float64)
    ret_h2_all = np.zeros((n_elig, m, n_h2), dtype=np.float64)

    for ei, j in enumerate(elig_indices):
        r_mat = _simulate_asset_grid(panel.o[:, j], panel.c[:, j], panel.valid[:, j], panel.rf_daily)
        r1 = r_mat[:, h1_eval_idx]
        r2 = r_mat[:, h2_idx]
        ret_h2_all[ei] = r2
        for k in range(m):
            sr_h1[ei, k] = annualized_sharpe(r1[k], 252.0)
            sr_h2[ei, k] = annualized_sharpe(r2[k], 252.0)

    # Half-1 selection: own best per stock vs single pooled best across all stocks
    theta_own = np.argmax(sr_h1, axis=1)             # (n_elig,)
    pool_mean_h1 = np.mean(sr_h1, axis=0)            # (m,)
    theta_pool = int(np.argmax(pool_mean_h1))

    # Half-2 realized daily returns for own vs pooled portfolios
    r_own_mat = np.zeros((n_elig, n_h2), dtype=np.float64)
    r_pool_mat = np.zeros((n_elig, n_h2), dtype=np.float64)
    sr_h2_own = np.zeros(n_elig, dtype=np.float64)
    sr_h2_pool = np.zeros(n_elig, dtype=np.float64)

    for ei in range(n_elig):
        r_own_mat[ei] = ret_h2_all[ei, theta_own[ei]]
        r_pool_mat[ei] = ret_h2_all[ei, theta_pool]
        sr_h2_own[ei] = sr_h2[ei, theta_own[ei]]
        sr_h2_pool[ei] = sr_h2[ei, theta_pool]

    # Primary Endpoint (p_2): daily equal-weight portfolio return spread d_t = mean_i(r_own - r_pool)
    port_own = np.mean(r_own_mat, axis=0)
    port_pool = np.mean(r_pool_mat, axis=0)
    d_t = port_own - port_pool
    nw_primary = _newey_west_mean_test(d_t, maxlags=21, annual_days=252.0)

    # Cross-sectional Delta SR_i = SR_H2(own) - SR_H2(pool)
    delta_sr = sr_h2_own - sr_h2_pool
    mean_dsr = float(np.mean(delta_sr))
    median_dsr = float(np.median(delta_sr))
    frac_own_beats_pool = float(np.mean(delta_sr > 0.0))

    # Sector-cluster bootstrap for cross-sectional mean(delta_sr)
    rng = np.random.default_rng(20261226)
    uniq_secs = sorted(set(elig_secs))
    sec_to_eis = {s: [i for i, x in enumerate(elig_secs) if x == s] for s in uniq_secs}
    boot_means = np.zeros(2000, dtype=np.float64)
    for b in range(2000):
        chosen = rng.choice(len(uniq_secs), size=len(uniq_secs), replace=True)
        vals = [delta_sr[i] for ci in chosen for i in sec_to_eis[uniq_secs[ci]]]
        boot_means[b] = float(np.mean(vals))
    se_cluster = float(np.std(boot_means, ddof=1))

    # Control 2: Own parameter vs 1,000 random permutations of FOREIGN stocks' Half-1 parameters!
    # Tests whether stock i's OWN parameter beats randomly assigning ANOTHER stock's H1 winner to stock i!
    perm_port_means = np.zeros(n_perm, dtype=np.float64)
    perm_mean_srs = np.zeros(n_perm, dtype=np.float64)
    idx_arange = np.arange(n_elig)
    for p in range(n_perm):
        perm = rng.permutation(n_elig)
        # Ensure derangement-like foreignness (shift any fixed points by 1)
        same = perm == idx_arange
        if np.any(same):
            perm[same] = (perm[same] + 1) % n_elig
        th_for = theta_own[perm]
        # Compute mean H2 SR and mean H2 daily portfolio return
        perm_mean_srs[p] = float(np.mean(sr_h2[idx_arange, th_for]))
        r_for = ret_h2_all[idx_arange, th_for, :]  # (n_elig, n_h2)
        perm_port_means[p] = float(np.mean(r_for) * 252.0)

    own_port_ann = float(np.mean(port_own) * 252.0)
    pool_port_ann = float(np.mean(port_pool) * 252.0)
    own_mean_sr_h2 = float(np.mean(sr_h2_own))
    pool_mean_sr_h2 = float(np.mean(sr_h2_pool))

    p_vs_foreign_ret = float((1 + np.sum(perm_port_means >= own_port_ann)) / (n_perm + 1))
    p_vs_foreign_sr = float((1 + np.sum(perm_mean_srs >= own_mean_sr_h2)) / (n_perm + 1))

    # Parameter persistence: how often does a stock's H1 winner ALSO rank in top-3 in H2?
    h2_ranks_of_h1_winner = np.zeros(n_elig, dtype=np.float64)
    for ei in range(n_elig):
        # rank 1 = best, 12 = worst
        order_desc = np.argsort(-sr_h2[ei])
        rank = int(np.nonzero(order_desc == theta_own[ei])[0][0]) + 1
        h2_ranks_of_h1_winner[ei] = float(rank)

    # Spotlight on user's 5 tickers
    spotlight: Dict[str, Dict] = {}
    for sym in SPOTLIGHT_TICKERS:
        if sym in elig_syms:
            ei = elig_syms.index(sym)
            th_o = int(theta_own[ei])
            best_h2 = int(np.argmax(sr_h2[ei]))
            spotlight[sym] = {
                "h1_best_param": CANDIDATE_NAMES[th_o],
                "h1_best_sr": round(float(sr_h1[ei, th_o]), 3),
                "h2_own_sr": round(float(sr_h2[ei, th_o]), 3),
                "h2_pool_param": CANDIDATE_NAMES[theta_pool],
                "h2_pool_sr": round(float(sr_h2[ei, theta_pool]), 3),
                "h2_actual_best_param": CANDIDATE_NAMES[best_h2],
                "h2_actual_best_sr": round(float(sr_h2[ei, best_h2]), 3),
                "own_minus_pool_sr": round(float(delta_sr[ei]), 3),
                "h1_winner_rank_in_h2_of_12": int(h2_ranks_of_h1_winner[ei]),
            }

    # Distribution of chosen H1 parameters
    chosen_counts = {CANDIDATE_NAMES[k]: int(np.sum(theta_own == k)) for k in range(m)}

    return {
        "label": label,
        "n_eligible_stocks": n_elig,
        "h1_days": n_h1,
        "h2_days": n_h2,
        "h1_range": [int(panel.days[h1_eval_idx[0]]), int(panel.days[h1_eval_idx[-1]])],
        "h2_range": [int(panel.days[h2_idx[0]]), int(panel.days[h2_idx[-1]])],
        "pooled_winner_h1": {
            "param": CANDIDATE_NAMES[theta_pool],
            "mean_sr_h1": round(float(pool_mean_h1[theta_pool]), 4),
            "mean_sr_h2": round(pool_mean_sr_h2, 4),
        },
        "h1_selection_illusion": {
            "mean_sr_h1_own": round(float(np.mean(np.max(sr_h1, axis=1))), 4),
            "mean_sr_h1_pool": round(float(pool_mean_h1[theta_pool]), 4),
            "in_sample_apparent_gain_sr": round(float(np.mean(np.max(sr_h1, axis=1)) - pool_mean_h1[theta_pool]), 4),
        },
        "primary_endpoint_h2_spread_own_minus_pool": {
            "mean_ann_diff": round(nw_primary["mean_ann"], 5),
            "se_ann": round(nw_primary["se_ann"], 5),
            "t_nw": round(nw_primary["t_nw"], 4),
            "p_one_sided": round(nw_primary["p_one_sided"], 6),
            "port_own_ann_ret": round(own_port_ann, 5),
            "port_pool_ann_ret": round(pool_port_ann, 5),
            "port_own_sr": round(annualized_sharpe(port_own, 252.0), 4),
            "port_pool_sr": round(annualized_sharpe(port_pool, 252.0), 4),
            "port_own_mdd": round(max_drawdown_from_returns(port_own), 4),
            "port_pool_mdd": round(max_drawdown_from_returns(port_pool), 4),
        },
        "cross_sectional_sr_comparison": {
            "mean_sr_h2_own": round(own_mean_sr_h2, 4),
            "mean_sr_h2_pool": round(pool_mean_sr_h2, 4),
            "mean_delta_sr": round(mean_dsr, 4),
            "median_delta_sr": round(median_dsr, 4),
            "se_sector_cluster_boot": round(se_cluster, 4),
            "frac_own_beats_pool": round(frac_own_beats_pool, 4),
            "mean_h2_rank_of_h1_winner_expected_6_5": round(float(np.mean(h2_ranks_of_h1_winner)), 3),
        },
        "foreign_parameter_permutation_control": {
            "n_perm": n_perm,
            "own_port_ann_ret": round(own_port_ann, 5),
            "foreign_perm_mean_ann_ret": round(float(np.mean(perm_port_means)), 5),
            "p_own_gt_foreign_ret": round(p_vs_foreign_ret, 5),
            "own_mean_sr_h2": round(own_mean_sr_h2, 4),
            "foreign_perm_mean_sr_h2": round(float(np.mean(perm_mean_srs)), 4),
            "p_own_gt_foreign_sr": round(p_vs_foreign_sr, 5),
        },
        "h1_chosen_param_counts": chosen_counts,
        "all_12_params_h1_vs_h2_mean_sr": {
            CANDIDATE_NAMES[k]: {
                "h1_mean_sr": round(float(np.mean(sr_h1[:, k])), 4),
                "h2_mean_sr": round(float(np.mean(sr_h2[:, k])), 4),
            }
            for k in range(m)
        },
        "spotlight_5_tickers": spotlight,
    }


def main() -> Dict:
    t0 = time.time()
    print("[Exp2] Loading 145-stock SIP panel + 20y 37-stock panel...")
    panel_sip = load_aligned_panel("sip_120")
    panel_20y = load_aligned_panel("sp500_20y")

    res_main = run_asset_dna_test(
        panel_sip,
        h1_start=20160101, h1_end=20210531,
        h2_start=20210701, h2_end=20261202,
        label="PRIMARY_145_STOCKS_2016_2026",
        n_perm=1000,
    )
    res_20y = run_asset_dna_test(
        panel_20y,
        h1_start=20060101, h1_end=20160531,
        h2_start=20160701, h2_end=20261202,
        label="SECONDARY_37_STOCKS_2006_2026",
        n_perm=1000,
    )

    p2 = res_main["primary_endpoint_h2_spread_own_minus_pool"]["p_one_sided"]
    report = {
        "experiment": "EXP2_ASSET_DNA_DIAGNOSIS",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "elapsed_sec": round(time.time() - t0, 2),
        "p_2": p2,
        "holm_preliminary": (
            "PASS_IMMEDIATE_HOLM_1.25PCT" if p2 <= 0.0125
            else ("FAIL_IMMEDIATE_GT_5PCT" if p2 > 0.05 else "PENDING_HOLM_AFTER_EXP4")
        ),
        "primary_145_stocks": res_main,
        "secondary_20y_37_stocks": res_20y,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    EXP2_RESULTS_PATH.write_text(json.dumps(report, indent=2))
    print(json.dumps({
        "elapsed_sec": report["elapsed_sec"],
        "p_2": p2,
        "holm_preliminary": report["holm_preliminary"],
        "primary_summary": {
            k: res_main[k] for k in (
                "n_eligible_stocks", "pooled_winner_h1", "h1_selection_illusion",
                "primary_endpoint_h2_spread_own_minus_pool",
                "cross_sectional_sr_comparison",
                "foreign_parameter_permutation_control",
                "spotlight_5_tickers",
            )
        },
        "secondary_20y_summary": {
            k: res_20y[k] for k in (
                "n_eligible_stocks", "pooled_winner_h1", "h1_selection_illusion",
                "primary_endpoint_h2_spread_own_minus_pool",
                "cross_sectional_sr_comparison",
                "foreign_parameter_permutation_control",
            )
        },
    }, indent=2))
    return report


if __name__ == "__main__":
    main()
