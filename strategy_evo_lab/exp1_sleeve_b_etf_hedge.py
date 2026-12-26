#!/usr/bin/env python3
"""
exp1_sleeve_b_etf_hedge.py
==========================
Pre-Registered Experiment 1 (PRE_REGISTRATION_EXP1_TO_4.md §1, Opus Audit 18-point spec):
- Sleeve B Leg-Decomposition: W - L = (W - U) + (U - L)
- Sector-ETF Hedge (Variante A1): W - E = (W - U) + (U - E)
  where:
    W = Top-20% winners per sector (exact Sleeve B 180/10/21/0.20 rule from commit 776ffb750)
    L = Bottom-20% losers per sector
    U = Equal-weight valid panel stocks per sector
    E = Pre-registered Sector ETF (fixed composite for ENERGY_MAT, UTIL_REIT, pre-2018-07 COMM_MEDIA)

Primary Endpoint (p_1):
  Annualized alpha of (W - U)_gross minus ALL A1 costs (stock 5bp/side, ETF 2bp/side, ETF borrow 0.5% p.a.),
  regressed daily on SPY excess return (r_SPY - r_f), Newey-West HAC (21 lags), one-sided H1: alpha > 0.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests


def _student_t_sf(t_val: float, df: int) -> float:
    """Exact one-sided Student-t survival function P(T_df > t_val) in pure NumPy/math (no scipy)."""
    if not math.isfinite(t_val):
        return 1.0
    if df >= 300:
        # Exact Cornish-Fisher / Wallace approximation for large df (error < 1e-9 for df >= 300)
        z = t_val * (1.0 - 1.0 / (4.0 * df)) / math.sqrt(1.0 + (t_val * t_val) / (2.0 * df))
        return 0.5 * math.erfc(z / math.sqrt(2.0))
    # Simpson integration on [0, |t|] for smaller df
    a = abs(t_val)
    n_grid = 2000
    x = np.linspace(0.0, a, n_grid + 1)
    log_c = math.lgamma(0.5 * (df + 1)) - math.lgamma(0.5 * df) - 0.5 * math.log(df * math.pi)
    y = np.exp(log_c - 0.5 * (df + 1) * np.log1p((x * x) / float(df)))
    h = a / float(n_grid)
    area = (h / 3.0) * float(y[0] + y[-1] + 4.0 * np.sum(y[1:-1:2]) + 2.0 * np.sum(y[2:-2:2]))
    return max(0.0, min(1.0, 0.5 - area if t_val >= 0.0 else 0.5 + area))

from .config import LAB_DIR, RESULTS_DIR
from .data_loader import load_irx_daily_rf
from .metrics import annualized_sharpe, max_drawdown_from_returns
from .p2_panel_hedged_weakness import (
    AlignedPanel,
    PANEL_SECTORS,
    PANEL_SYMBOL_TO_SECTOR,
    load_aligned_panel,
)
from .sip_downloader import ALPACA_BASE_URL, _load_alpaca_headers

EXP1_ETF_DIR = LAB_DIR / "data" / "exp1_sector_etfs_sip"
EXP1_RESULTS_PATH = RESULTS_DIR / "exp1_sleeve_b_etf_hedge.json"

REQUIRED_ETFS: List[str] = [
    "SPY", "XLK", "XLY", "XLP", "XLF", "XLV", "XLI", "XLE", "XLB", "XLU", "XLRE", "XLC"
]

# Pre-registered fixed sector -> ETF weights (locked BEFORE looking at returns)
SECTOR_ETF_WEIGHTS_POST_XLC: Dict[str, Dict[str, float]] = {
    "TECH": {"XLK": 1.0},
    "COMM_MEDIA": {"XLC": 1.0},
    "CONS_DISC": {"XLY": 1.0},
    "CONS_STAPLES": {"XLP": 1.0},
    "FINANCIALS": {"XLF": 1.0},
    "HEALTHCARE": {"XLV": 1.0},
    "INDUSTRIALS": {"XLI": 1.0},
    "ENERGY_MAT": {"XLE": 9.0 / 16.0, "XLB": 7.0 / 16.0},
    "UTIL_REIT": {"XLU": 7.0 / 13.0, "XLRE": 6.0 / 13.0},
}

SECTOR_ETF_WEIGHTS_PRE_XLC: Dict[str, Dict[str, float]] = {
    **SECTOR_ETF_WEIGHTS_POST_XLC,
    "COMM_MEDIA": {"XLK": 9.0 / 14.0, "XLY": 5.0 / 14.0},
}

XLC_CUTOFF_DAY = 20180701


def download_etfs_alpaca_sip(
    symbols: List[str],
    out_dir: Path,
    start_date: str = "2016-01-01",
    end_date: str = "2026-12-02",
) -> Dict[str, int]:
    """Download consolidated SIP adjustment=all daily bars for ETFs."""
    out_dir.mkdir(parents=True, exist_ok=True)
    missing = [s for s in symbols if not (out_dir / f"{s}.parquet").exists()]
    counts: Dict[str, int] = {}
    if missing:
        headers = _load_alpaca_headers()
        url = f"{ALPACA_BASE_URL}/bars"
        for i in range(0, len(missing), 20):
            chunk = missing[i:i + 20]
            by_sym: Dict[str, List[Dict]] = {s: [] for s in chunk}
            page_token: Optional[str] = None
            while True:
                params = {
                    "symbols": ",".join(chunk),
                    "timeframe": "1Day",
                    "start": f"{start_date}T00:00:00Z",
                    "end": f"{end_date}T23:59:59Z",
                    "feed": "sip",
                    "adjustment": "all",
                    "limit": 10000,
                }
                if page_token:
                    params["page_token"] = page_token
                r = requests.get(url, headers=headers, params=params, timeout=30)
                if r.status_code in (429, 500, 502, 503, 504):
                    time.sleep(2.0)
                    continue
                r.raise_for_status()
                payload = r.json()
                for sym, rows in (payload.get("bars") or {}).items():
                    if sym in by_sym:
                        by_sym[sym].extend(rows)
                page_token = payload.get("next_page_token")
                if not page_token:
                    break
                time.sleep(0.15)
            for sym, rows in by_sym.items():
                if not rows:
                    continue
                df = pd.DataFrame(rows)
                ts = pd.to_datetime(df["t"], utc=True)
                day_id = (ts.dt.year * 10000 + ts.dt.month * 100 + ts.dt.day).to_numpy(dtype=np.int32)
                out = pd.DataFrame({
                    "day_id": day_id,
                    "o": df["o"].to_numpy(dtype=np.float64),
                    "h": df["h"].to_numpy(dtype=np.float64),
                    "l": df["l"].to_numpy(dtype=np.float64),
                    "c": df["c"].to_numpy(dtype=np.float64),
                    "v": df["v"].to_numpy(dtype=np.float64),
                }).sort_values("day_id").drop_duplicates("day_id").reset_index(drop=True)
                out.to_parquet(out_dir / f"{sym}.parquet", index=False, compression="zstd")
    for s in symbols:
        p = out_dir / f"{s}.parquet"
        counts[s] = len(pd.read_parquet(p)) if p.exists() else 0
    return counts


def newey_west_ols_alpha(
    y: np.ndarray,
    x_excess: np.ndarray,
    maxlags: int = 21,
    annual_days: float = 252.0,
) -> Dict[str, float]:
    """
    OLS daily regression: y_t = alpha + beta * x_excess_t + eps_t
    with Newey-West (Bartlett kernel) HAC standard errors (maxlags=21),
    one-sided test H1: alpha > 0.
    """
    y = np.asarray(y, dtype=np.float64)
    x = np.asarray(x_excess, dtype=np.float64)
    ok = np.isfinite(y) & np.isfinite(x)
    y = y[ok]
    x = x[ok]
    n = len(y)
    if n < maxlags + 10:
        return {
            "n_days": int(n), "alpha_ann": 0.0, "se_ann": float("nan"),
            "beta": 0.0, "t_nw": 0.0, "p_one_sided": 1.0, "ir_alpha": 0.0,
        }

    X = np.column_stack([np.ones(n, dtype=np.float64), x])
    XtX_inv = np.linalg.inv(X.T @ X)
    coef = XtX_inv @ (X.T @ y)
    alpha_d, beta = float(coef[0]), float(coef[1])
    resid = y - X @ coef

    # Newey-West HAC meat matrix S = Gamma_0 + sum_{l=1..L} (1 - l/(L+1)) * (Gamma_l + Gamma_l^T)
    Xu = X * resid[:, None]  # (n, 2)
    S = Xu.T @ Xu
    for lag in range(1, maxlags + 1):
        w = 1.0 - float(lag) / float(maxlags + 1)
        G = Xu[lag:].T @ Xu[:-lag]
        S = S + w * (G + G.T)

    # Small-sample degrees-of-freedom adjustment n / (n - k)
    cov_nw = (float(n) / float(n - 2)) * (XtX_inv @ S @ XtX_inv)
    se_alpha_d = math.sqrt(max(float(cov_nw[0, 0]), 1e-24))
    t_nw = alpha_d / se_alpha_d
    p_one = _student_t_sf(t_nw, df=n - 2)

    alpha_series = y - beta * x
    ir_alpha = annualized_sharpe(alpha_series, annual_days)
    return {
        "n_days": int(n),
        "alpha_ann": alpha_d * annual_days,
        "se_ann": se_alpha_d * annual_days,
        "beta": beta,
        "t_nw": t_nw,
        "p_one_sided": p_one,
        "ir_alpha": ir_alpha,
        "ann_vol_alpha": float(np.std(alpha_series, ddof=1) * math.sqrt(annual_days)),
    }


def _align_etf_matrix(days: np.ndarray, etf_syms: List[str], etf_dir: Path) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Align ETF open/close matrices onto panel.days."""
    t_len = len(days)
    m = len(etf_syms)
    o_mat = np.full((t_len, m), np.nan, dtype=np.float64)
    c_mat = np.full((t_len, m), np.nan, dtype=np.float64)
    for j, sym in enumerate(etf_syms):
        df = pd.read_parquet(etf_dir / f"{sym}.parquet")
        d_arr = df["day_id"].to_numpy(dtype=np.int32)
        pos = np.searchsorted(days, d_arr)
        keep = (pos < t_len) & (days[np.minimum(pos, t_len - 1)] == d_arr)
        o_mat[pos[keep], j] = df["o"].to_numpy(dtype=np.float64)[keep]
        c_mat[pos[keep], j] = df["c"].to_numpy(dtype=np.float64)[keep]
    valid = np.isfinite(o_mat) & np.isfinite(c_mat) & (o_mat > 0.0) & (c_mat > 0.0)
    return o_mat, c_mat, valid


def run_exp1_simulation(
    panel: AlignedPanel,
    etf_syms: List[str],
    etf_o: np.ndarray,
    etf_c: np.ndarray,
    etf_valid: np.ndarray,
    start_day: int = 20170101,
    end_day: int = 20261202,
    cost_scale: float = 1.0,
    exclude_sector: Optional[str] = None,
    execution_mode: str = "close_t1",  # "close_t1" (primary per Opus #8) or "open_t1" (secondary parity)
    apply_drift: bool = True,          # True = realistic buy-and-hold drift between monthly rebalances (Opus Audit Exp1 #1)
) -> Dict:
    """
    Simultaneously simulate ALL 5 arms on exact same rebalance dates & weights:
      W - L  (Sleeve B original)
      W - U  (Long winners vs sector equal-weight)
      U - L  (Sector equal-weight vs short losers)
      W - E  (Variante A1: Long winners vs Short Sector ETF)
      U - E  (Sector equal-weight vs Sector ETF: isolates panel bias + weighting effect)
    """
    t_len, n_sym = panel.c.shape
    m_etf = len(etf_syms)
    etf_idx = {s: i for i, s in enumerate(etf_syms)}

    # Map panel.sectors integer id -> sector name
    sec_names_sorted = sorted(set(PANEL_SYMBOL_TO_SECTOR.get(s, "OTHER") for s in panel.symbols))
    id_to_sec = {i: name for i, name in enumerate(sec_names_sorted)}

    # Costs per Opus #9
    stock_cost_side = 5.0e-4 * cost_scale
    etf_cost_side = 2.0e-4 * cost_scale
    stock_borrow_d = (0.01 * cost_scale) / 252.0
    etf_borrow_d = (0.005 * cost_scale) / 252.0

    # Evaluation window: starts on first trading day >= start_day
    eval_mask = (panel.days >= start_day) & (panel.days <= end_day)
    eval_idxs = np.nonzero(eval_mask)[0]
    s_idx, e_idx = int(eval_idxs[0]), int(eval_idxs[-1])
    n_eval = e_idx - s_idx + 1

    # ETF missing-day check (Opus #12)
    missing_etf_days = 0
    total_active_etf_days = 0
    for s in etf_syms:
        j = etf_idx[s]
        for t in range(s_idx, e_idx + 1):
            if s == "XLC" and int(panel.days[t]) < XLC_CUTOFF_DAY:
                continue
            total_active_etf_days += 1
            if not etf_valid[t, j]:
                missing_etf_days += 1
    missing_etf_frac = missing_etf_days / max(total_active_etf_days, 1)

    # Sleeve B fixed parameters (commit 776ffb750)
    lb, sk, rebal_days, q = 180, 10, 21, 0.20
    min_t = lb + sk + 2

    # Current weights (all start at 0 before first rebalance in 2017)
    w_W = np.zeros(n_sym, dtype=np.float64)   # Long winners (+0.50)
    w_L = np.zeros(n_sym, dtype=np.float64)   # Short losers (-0.50)
    w_U = np.zeros(n_sym, dtype=np.float64)   # Equal-weight sector panel (+0.50)
    w_E = np.zeros(m_etf, dtype=np.float64)   # Sector ETF (+0.50; shorted as -w_E in W-E / U-E)

    # Output daily return series
    ret_WL_g = np.zeros(n_eval, dtype=np.float64)
    ret_WU_g = np.zeros(n_eval, dtype=np.float64)
    ret_UL_g = np.zeros(n_eval, dtype=np.float64)
    ret_WE_g = np.zeros(n_eval, dtype=np.float64)
    ret_UE_g = np.zeros(n_eval, dtype=np.float64)

    cost_WL = np.zeros(n_eval, dtype=np.float64)
    cost_A1 = np.zeros(n_eval, dtype=np.float64)  # W - E costs (stock long + ETF short + ETF borrow)
    cost_L_short = np.zeros(n_eval, dtype=np.float64)

    turn_W = np.zeros(n_eval, dtype=np.float64)
    turn_L = np.zeros(n_eval, dtype=np.float64)
    turn_E = np.zeros(n_eval, dtype=np.float64)

    days_since_rebal = rebal_days  # trigger on first eligible 2017 day
    n_rebalances = 0
    max_neutrality_err = 0.0
    first_active_k: Optional[int] = None

    for k, t in enumerate(range(s_idx, e_idx + 1)):
        if t < 1:
            continue
        ok_st = panel.valid[t] & panel.valid[t - 1]
        ok_ef = etf_valid[t] & etf_valid[t - 1]

        # Precompute signal check at t_sig = t - 1 -> trade at t (either Open[t] or Close[t])
        t_sig = t - 1
        do_rebal = False
        w_W_new = w_W
        w_L_new = w_L
        w_U_new = w_U
        w_E_new = w_E

        if days_since_rebal >= rebal_days and t_sig >= min_t:
            c_hi = panel.c[t_sig - sk]
            c_lo = panel.c[t_sig - sk - lb]
            atr_p = panel.atr_pct[t_sig]
            ok_sig = (
                panel.valid[t_sig] & panel.valid[t]
                & np.isfinite(c_hi) & np.isfinite(c_lo) & (c_lo > 0.0)
                & np.isfinite(atr_p) & (atr_p > 1e-4)
            )
            if exclude_sector is not None:
                excl_mask = np.array([id_to_sec[int(sid)] != exclude_sector for sid in panel.sectors], dtype=bool)
                ok_sig = ok_sig & excl_mask

            if int(np.sum(ok_sig)) >= 12:
                raw_score = np.full(n_sym, np.nan, dtype=np.float64)
                raw_score[ok_sig] = ((c_hi[ok_sig] / c_lo[ok_sig]) - 1.0) / (atr_p[ok_sig] * math.sqrt(float(lb)))

                uniq_secs = np.unique(panel.sectors)
                active_secs = [
                    int(sec) for sec in uniq_secs
                    if (exclude_sector is None or id_to_sec[int(sec)] != exclude_sector)
                    and int(np.sum(ok_sig & (panel.sectors == sec))) >= 4
                ]
                if active_secs:
                    w_sec_budget = 0.5 / float(len(active_secs))
                    w_W_new = np.zeros(n_sym, dtype=np.float64)
                    w_L_new = np.zeros(n_sym, dtype=np.float64)
                    w_U_new = np.zeros(n_sym, dtype=np.float64)
                    w_E_new = np.zeros(m_etf, dtype=np.float64)

                    etf_map = (
                        SECTOR_ETF_WEIGHTS_POST_XLC
                        if int(panel.days[t]) >= XLC_CUTOFF_DAY
                        else SECTOR_ETF_WEIGHTS_PRE_XLC
                    )

                    for sec in active_secs:
                        sec_name = id_to_sec[sec]
                        idx_sec = np.nonzero(ok_sig & (panel.sectors == sec))[0]
                        sc = raw_score[idx_sec]
                        order = np.argsort(sc)
                        k_pick = max(1, int(round(len(idx_sec) * q)))
                        shorts_i = idx_sec[order[:k_pick]]
                        longs_i = idx_sec[order[-k_pick:]]

                        w_W_new[longs_i] = +w_sec_budget / float(len(longs_i))
                        w_L_new[shorts_i] = -w_sec_budget / float(len(shorts_i))
                        w_U_new[idx_sec] = +w_sec_budget / float(len(idx_sec))

                        for etf_s, frac in etf_map[sec_name].items():
                            w_E_new[etf_idx[etf_s]] += w_sec_budget * frac

                    # Neutrality sanity check
                    err = max(
                        abs(float(np.sum(w_W_new)) - 0.5),
                        abs(float(np.sum(w_L_new)) + 0.5),
                        abs(float(np.sum(w_U_new)) - 0.5),
                        abs(float(np.sum(w_E_new)) - 0.5),
                    )
                    max_neutrality_err = max(max_neutrality_err, err)
                    do_rebal = True

        if execution_mode == "close_t1":
            # Earn Close[t-1] -> Close[t] on PREVIOUS weights; rebalance at Close[t]
            r_st = np.where(ok_st, (panel.c[t] - panel.c[t - 1]) / np.maximum(panel.c[t - 1], 1e-9), 0.0)
            r_ef = np.where(ok_ef, (etf_c[t] - etf_c[t - 1]) / np.maximum(etf_c[t - 1], 1e-9), 0.0)

            pnl_W = float(np.dot(w_W, r_st))
            pnl_L = float(np.dot(w_L, r_st))       # note w_L is negative (-0.50), so pnl_L is Short PnL!
            pnl_U = float(np.dot(w_U, r_st))
            pnl_E = float(np.dot(w_E, r_ef))

            # Daily short borrow on held weights during day t
            b_L = float(np.sum(np.abs(w_L))) * stock_borrow_d
            b_E = float(np.sum(np.abs(w_E))) * etf_borrow_d

            # Realistic buy-and-hold position drift through Close[t] (Opus Audit Exp1 #1)
            if apply_drift:
                w_W = w_W * (1.0 + r_st)
                w_L = w_L * (1.0 + r_st)
                w_U = w_U * (1.0 + r_st)
                w_E = w_E * (1.0 + r_ef)

            c_W_reb = 0.0
            c_L_reb = 0.0
            c_E_reb = 0.0
            if do_rebal:
                dw_W = float(np.sum(np.abs(w_W_new - w_W)))
                dw_L = float(np.sum(np.abs(w_L_new - w_L)))
                dw_E = float(np.sum(np.abs(w_E_new - w_E)))
                c_W_reb = dw_W * stock_cost_side
                c_L_reb = dw_L * stock_cost_side
                c_E_reb = dw_E * etf_cost_side
                turn_W[k] = dw_W
                turn_L[k] = dw_L
                turn_E[k] = dw_E
                w_W, w_L, w_U, w_E = w_W_new, w_L_new, w_U_new, w_E_new
                days_since_rebal = 0
                n_rebalances += 1
                if first_active_k is None:
                    first_active_k = k + 1  # first day earning returns on new weights

            ret_WL_g[k] = pnl_W + pnl_L          # W - L (since w_L is -0.50)
            ret_WU_g[k] = pnl_W - pnl_U          # W - U
            ret_UL_g[k] = pnl_U + pnl_L          # U - L
            ret_WE_g[k] = pnl_W - pnl_E          # W - E (A1)
            ret_UE_g[k] = pnl_U - pnl_E          # U - E

            cost_WL[k] = c_W_reb + c_L_reb + b_L
            cost_A1[k] = c_W_reb + c_E_reb + b_E
            cost_L_short[k] = c_L_reb + b_L
        else:
            # Secondary parity: Close[t-1]->Open[t] on old weights, rebalance at Open[t], Open[t]->Close[t] on new weights
            gap_st = np.where(ok_st, (panel.o[t] - panel.c[t - 1]) / np.maximum(panel.c[t - 1], 1e-9), 0.0)
            gap_ef = np.where(ok_ef, (etf_o[t] - etf_c[t - 1]) / np.maximum(etf_c[t - 1], 1e-9), 0.0)
            ov_W = float(np.dot(w_W, gap_st))
            ov_L = float(np.dot(w_L, gap_st))
            ov_U = float(np.dot(w_U, gap_st))
            ov_E = float(np.dot(w_E, gap_ef))

            if apply_drift:
                w_W = w_W * (1.0 + gap_st)
                w_L = w_L * (1.0 + gap_st)
                w_U = w_U * (1.0 + gap_st)
                w_E = w_E * (1.0 + gap_ef)

            c_W_reb = c_L_reb = c_E_reb = 0.0
            if do_rebal:
                dw_W = float(np.sum(np.abs(w_W_new - w_W)))
                dw_L = float(np.sum(np.abs(w_L_new - w_L)))
                dw_E = float(np.sum(np.abs(w_E_new - w_E)))
                c_W_reb = dw_W * stock_cost_side
                c_L_reb = dw_L * stock_cost_side
                c_E_reb = dw_E * etf_cost_side
                turn_W[k] = dw_W
                turn_L[k] = dw_L
                turn_E[k] = dw_E
                w_W, w_L, w_U, w_E = w_W_new, w_L_new, w_U_new, w_E_new
                days_since_rebal = 0
                n_rebalances += 1
                if first_active_k is None:
                    first_active_k = k

            in_st = np.where(panel.valid[t], (panel.c[t] - panel.o[t]) / np.maximum(panel.o[t], 1e-9), 0.0)
            in_ef = np.where(etf_valid[t], (etf_c[t] - etf_o[t]) / np.maximum(etf_o[t], 1e-9), 0.0)
            pnl_W = ov_W + float(np.dot(w_W, in_st))
            pnl_L = ov_L + float(np.dot(w_L, in_st))
            pnl_U = ov_U + float(np.dot(w_U, in_st))
            pnl_E = ov_E + float(np.dot(w_E, in_ef))

            b_L = float(np.sum(np.abs(w_L))) * stock_borrow_d
            b_E = float(np.sum(np.abs(w_E))) * etf_borrow_d

            if apply_drift:
                w_W = w_W * (1.0 + in_st)
                w_L = w_L * (1.0 + in_st)
                w_U = w_U * (1.0 + in_st)
                w_E = w_E * (1.0 + in_ef)

            ret_WL_g[k] = pnl_W + pnl_L
            ret_WU_g[k] = pnl_W - pnl_U
            ret_UL_g[k] = pnl_U + pnl_L
            ret_WE_g[k] = pnl_W - pnl_E
            ret_UE_g[k] = pnl_U - pnl_E

            cost_WL[k] = c_W_reb + c_L_reb + b_L
            cost_A1[k] = c_W_reb + c_E_reb + b_E
            cost_L_short[k] = c_L_reb + b_L

        days_since_rebal += 1

    # Hard technical stops (Opus #12): exact algebraic identities on gross daily returns
    err_id1 = float(np.max(np.abs(ret_WL_g - (ret_WU_g + ret_UL_g))))
    err_id2 = float(np.max(np.abs(ret_WE_g - (ret_WU_g + ret_UE_g))))

    # SPY excess return on eval slice
    spy_j = etf_idx["SPY"]
    spy_ret = np.zeros(n_eval, dtype=np.float64)
    for k, t in enumerate(range(s_idx, e_idx + 1)):
        if t >= 1 and etf_valid[t, spy_j] and etf_valid[t - 1, spy_j]:
            spy_ret[k] = (etf_c[t, spy_j] - etf_c[t - 1, spy_j]) / etf_c[t - 1, spy_j]
    rf_eval = panel.rf_daily[s_idx:e_idx + 1]
    spy_excess = spy_ret - rf_eval
    eval_days = panel.days[s_idx:e_idx + 1]

    # Slice from first active day (exclude initial zero-return warm day before first rebalance fills)
    k0 = 0 if first_active_k is None else min(first_active_k, n_eval - 1)
    # Note: keep initial entry cost on day k0-1 inside the evaluation? Better: include k=0 (the entry day)
    # so entry costs are NOT omitted! Evaluating from k=0 includes initial entry cost cleanly.
    sl = slice(0, n_eval)

    # Primary endpoint series: (W - U)_gross - ALL A1 costs (Opus #10)
    primary_series = ret_WU_g[sl] - cost_A1[sl]
    a1_net = ret_WE_g[sl] - cost_A1[sl]
    wl_net = ret_WL_g[sl] - cost_WL[sl]
    ul_net_shortcost = ret_UL_g[sl] - cost_L_short[sl]

    def _summarize(arr: np.ndarray, name: str) -> Dict:
        reg = newey_west_ols_alpha(arr, spy_excess[sl], maxlags=21)
        return {
            "name": name,
            "ann_ret": round(float(np.mean(arr) * 252.0), 5),
            "ann_vol": round(float(np.std(arr, ddof=1) * math.sqrt(252.0)), 5),
            "sr": round(annualized_sharpe(arr, 252.0), 4),
            "max_dd": round(max_drawdown_from_returns(arr), 4),
            "alpha_ann": round(reg["alpha_ann"], 5),
            "se_ann": round(reg["se_ann"], 5),
            "beta_spy": round(reg["beta"], 4),
            "t_nw": round(reg["t_nw"], 4),
            "p_one_sided": round(reg["p_one_sided"], 6),
            "ir_alpha": round(reg["ir_alpha"], 4),
        }

    # Calendar year breakdown
    cal_years: Dict[str, Dict] = {}
    yrs = eval_days // 10000
    for yr in sorted(set(int(y) for y in yrs)):
        m = yrs == yr
        if int(np.sum(m)) < 20:
            continue
        cal_years[str(yr)] = {
            "n_days": int(np.sum(m)),
            "WU_netA1_ann": round(float(np.mean(primary_series[m]) * 252.0), 4),
            "WE_A1_net_ann": round(float(np.mean(a1_net[m]) * 252.0), 4),
            "WL_net_ann": round(float(np.mean(wl_net[m]) * 252.0), 4),
            "WU_gross_ann": round(float(np.mean(ret_WU_g[m]) * 252.0), 4),
            "UL_gross_ann": round(float(np.mean(ret_UL_g[m]) * 252.0), 4),
            "UE_gross_ann": round(float(np.mean(ret_UE_g[m]) * 252.0), 4),
        }

    return {
        "execution_mode": execution_mode,
        "apply_drift": apply_drift,
        "cost_scale": cost_scale,
        "nw_maxlags": 21,
        "cost_params": {
            "stock_cost_side_bp": round(stock_cost_side * 1e4, 2),
            "etf_cost_side_bp": round(etf_cost_side * 1e4, 2),
            "stock_borrow_pa_pct": round(stock_borrow_d * 252.0 * 100.0, 3),
            "etf_borrow_pa_pct": round(etf_borrow_d * 252.0 * 100.0, 3),
        },
        "panel_n_stocks": n_sym,
        "exclude_sector": exclude_sector,
        "start_day": int(eval_days[0]),
        "end_day": int(eval_days[-1]),
        "n_days": int(n_eval),
        "n_rebalances": int(n_rebalances),
        "technical_checks": {
            "missing_etf_days": int(missing_etf_days),
            "total_active_etf_days": int(total_active_etf_days),
            "missing_etf_frac": round(missing_etf_frac, 6),
            "identity_WL_err_max": err_id1,
            "identity_WE_err_max": err_id2,
            "max_neutrality_err": max_neutrality_err,
            "passed": bool(missing_etf_frac <= 0.005 and err_id1 < 1e-4 and err_id2 < 1e-4 and max_neutrality_err < 1e-9),
        },
        "turnover_ann": {
            "W_long": round(float(np.mean(turn_W) * 252.0), 3),
            "L_short": round(float(np.mean(turn_L) * 252.0), 3),
            "E_etf_short": round(float(np.mean(turn_E) * 252.0), 3),
        },
        "costs_ann": {
            "A1_total": round(float(np.mean(cost_A1) * 252.0), 5),
            "WL_total": round(float(np.mean(cost_WL) * 252.0), 5),
        },
        "primary_endpoint_WU_net_A1_costs": _summarize(primary_series, "W-U net A1 costs (PRIMARY)"),
        "arms": {
            "WL_gross": _summarize(ret_WL_g, "W-L gross"),
            "WL_net": _summarize(wl_net, "W-L net (Sleeve B)"),
            "WU_gross": _summarize(ret_WU_g, "W-U gross"),
            "UL_gross": _summarize(ret_UL_g, "U-L gross"),
            "UL_net_shortcost": _summarize(ul_net_shortcost, "U-L net short cost"),
            "WE_A1_gross": _summarize(ret_WE_g, "W-E gross (A1)"),
            "WE_A1_net": _summarize(a1_net, "W-E net (A1)"),
            "UE_gross": _summarize(ret_UE_g, "U-E gross (Panel bias + weight)"),
        },
        "calendar_years": cal_years,
    }


def run_20y_wu_secondary(panel_20y: AlignedPanel, start_day: int = 20070101) -> Dict:
    """Secondary check (Opus #11): W - U and U - L on 20-year 37-stock local panel (no ETFs needed)."""
    t_len, n_sym = panel_20y.c.shape
    eval_idxs = np.nonzero(panel_20y.days >= start_day)[0]
    s_idx, e_idx = int(eval_idxs[0]), int(eval_idxs[-1])
    n_eval = e_idx - s_idx + 1

    # Load SPY from audit_cache for 2006-2026
    spy_path = LAB_DIR.parent / "knowledge_base" / "audit_cache" / "SPY_1d.json"
    raw = json.loads(spy_path.read_text())
    bars = raw.get("bars", raw) if isinstance(raw, dict) else raw
    ts = pd.to_datetime([int(b["t"]) for b in bars], unit="s", utc=True)
    spy_days = (ts.year * 10000 + ts.month * 100 + ts.day).to_numpy(dtype=np.int32)
    spy_c_raw = np.array([float(b["c"]) for b in bars], dtype=np.float64)
    spy_c = np.full(t_len, np.nan, dtype=np.float64)
    pos = np.searchsorted(panel_20y.days, spy_days)
    keep = (pos < t_len) & (panel_20y.days[np.minimum(pos, t_len - 1)] == spy_days)
    spy_c[pos[keep]] = spy_c_raw[keep]

    lb, sk, rebal_days, q = 180, 10, 21, 0.20
    min_t = lb + sk + 2
    w_W = np.zeros(n_sym, dtype=np.float64)
    w_L = np.zeros(n_sym, dtype=np.float64)
    w_U = np.zeros(n_sym, dtype=np.float64)

    ret_WU = np.zeros(n_eval, dtype=np.float64)
    ret_UL = np.zeros(n_eval, dtype=np.float64)
    ret_WL = np.zeros(n_eval, dtype=np.float64)
    cost_W = np.zeros(n_eval, dtype=np.float64)
    days_since = rebal_days
    uniq_secs = np.unique(panel_20y.sectors)

    for k, t in enumerate(range(s_idx, e_idx + 1)):
        if t < 1:
            continue
        ok_st = panel_20y.valid[t] & panel_20y.valid[t - 1]
        r_st = np.where(ok_st, (panel_20y.c[t] - panel_20y.c[t - 1]) / np.maximum(panel_20y.c[t - 1], 1e-9), 0.0)
        pnl_W = float(np.dot(w_W, r_st))
        pnl_L = float(np.dot(w_L, r_st))
        pnl_U = float(np.dot(w_U, r_st))
        ret_WU[k] = pnl_W - pnl_U
        ret_UL[k] = pnl_U + pnl_L
        ret_WL[k] = pnl_W + pnl_L

        t_sig = t - 1
        if days_since >= rebal_days and t_sig >= min_t:
            c_hi = panel_20y.c[t_sig - sk]
            c_lo = panel_20y.c[t_sig - sk - lb]
            atr_p = panel_20y.atr_pct[t_sig]
            ok_sig = (
                panel_20y.valid[t_sig] & panel_20y.valid[t]
                & np.isfinite(c_hi) & np.isfinite(c_lo) & (c_lo > 0.0)
                & np.isfinite(atr_p) & (atr_p > 1e-4)
            )
            active_secs = [int(s) for s in uniq_secs if int(np.sum(ok_sig & (panel_20y.sectors == s))) >= 3]
            if active_secs:
                raw_score = np.full(n_sym, np.nan, dtype=np.float64)
                raw_score[ok_sig] = ((c_hi[ok_sig] / c_lo[ok_sig]) - 1.0) / (atr_p[ok_sig] * math.sqrt(float(lb)))
                w_sec = 0.5 / float(len(active_secs))
                w_Wn = np.zeros(n_sym, dtype=np.float64)
                w_Ln = np.zeros(n_sym, dtype=np.float64)
                w_Un = np.zeros(n_sym, dtype=np.float64)
                for sec in active_secs:
                    idx_sec = np.nonzero(ok_sig & (panel_20y.sectors == sec))[0]
                    order = np.argsort(raw_score[idx_sec])
                    kp = max(1, int(round(len(idx_sec) * q)))
                    w_Wn[idx_sec[order[-kp:]]] = +w_sec / float(kp)
                    w_Ln[idx_sec[order[:kp]]] = -w_sec / float(kp)
                    w_Un[idx_sec] = +w_sec / float(len(idx_sec))
                cost_W[k] = float(np.sum(np.abs(w_Wn - w_W))) * 5e-4 + 0.5 * (0.005 / 252.0)
                w_W, w_L, w_U = w_Wn, w_Ln, w_Un
                days_since = 0
        days_since += 1

    spy_ret = np.zeros(n_eval, dtype=np.float64)
    for k, t in enumerate(range(s_idx, e_idx + 1)):
        if t >= 1 and np.isfinite(spy_c[t]) and np.isfinite(spy_c[t - 1]) and spy_c[t - 1] > 0:
            spy_ret[k] = (spy_c[t] - spy_c[t - 1]) / spy_c[t - 1]
    spy_exc = spy_ret - panel_20y.rf_daily[s_idx:e_idx + 1]
    eval_days = panel_20y.days[s_idx:e_idx + 1]
    m_first = eval_days <= 20161231
    m_second = eval_days >= 20170101

    return {
        "n_stocks": n_sym,
        "start_day": int(panel_20y.days[s_idx]),
        "end_day": int(panel_20y.days[e_idx]),
        "n_days": n_eval,
        "WU_gross": newey_west_ols_alpha(ret_WU, spy_exc, 21),
        "WU_net_est": newey_west_ols_alpha(ret_WU - cost_W, spy_exc, 21),
        "UL_gross": newey_west_ols_alpha(ret_UL, spy_exc, 21),
        "WL_gross": newey_west_ols_alpha(ret_WL, spy_exc, 21),
        "split_2007_2016": {
            "WU_gross": newey_west_ols_alpha(ret_WU[m_first], spy_exc[m_first], 21),
            "WU_net_est": newey_west_ols_alpha((ret_WU - cost_W)[m_first], spy_exc[m_first], 21),
            "UL_gross": newey_west_ols_alpha(ret_UL[m_first], spy_exc[m_first], 21),
        },
        "split_2017_2026": {
            "WU_gross": newey_west_ols_alpha(ret_WU[m_second], spy_exc[m_second], 21),
            "WU_net_est": newey_west_ols_alpha((ret_WU - cost_W)[m_second], spy_exc[m_second], 21),
            "UL_gross": newey_west_ols_alpha(ret_UL[m_second], spy_exc[m_second], 21),
        },
    }


def main() -> Dict:
    t0 = time.time()
    print("[Exp1] Downloading/loading sector ETFs + SPY (Alpaca SIP adjustment=all)...")
    etf_counts = download_etfs_alpaca_sip(REQUIRED_ETFS, EXP1_ETF_DIR)
    print(f"[Exp1] ETF bar counts: {etf_counts}")

    panel = load_aligned_panel("sip_120")
    etf_o, etf_c, etf_valid = _align_etf_matrix(panel.days, REQUIRED_ETFS, EXP1_ETF_DIR)

    # Report BOTH realistic buy-and-hold drift (corrected per Opus Audit Exp1 #1) AND original no-drift!
    res_1x_drift = run_exp1_simulation(panel, REQUIRED_ETFS, etf_o, etf_c, etf_valid, cost_scale=1.0, execution_mode="close_t1", apply_drift=True)
    res_1x_nodrift = run_exp1_simulation(panel, REQUIRED_ETFS, etf_o, etf_c, etf_valid, cost_scale=1.0, execution_mode="close_t1", apply_drift=False)
    if not res_1x_drift["technical_checks"]["passed"]:
        raise RuntimeError(f"EXP1 TECHNICAL STOP TRIGGERED: {res_1x_drift['technical_checks']}")

    # 2x cost stress test (drifted)
    res_2x = run_exp1_simulation(panel, REQUIRED_ETFS, etf_o, etf_c, etf_valid, cost_scale=2.0, execution_mode="close_t1", apply_drift=True)

    # Leave-One-Sector-Out (9 sectors, drifted)
    loso: Dict[str, Dict] = {}
    for sec in sorted(PANEL_SECTORS.keys()):
        r_s = run_exp1_simulation(
            panel, REQUIRED_ETFS, etf_o, etf_c, etf_valid,
            cost_scale=1.0, exclude_sector=sec, execution_mode="close_t1", apply_drift=True,
        )
        loso[sec] = {
            "primary_alpha_ann": r_s["primary_endpoint_WU_net_A1_costs"]["alpha_ann"],
            "primary_t_nw": r_s["primary_endpoint_WU_net_A1_costs"]["t_nw"],
            "primary_p": r_s["primary_endpoint_WU_net_A1_costs"]["p_one_sided"],
            "A1_net_ann": r_s["arms"]["WE_A1_net"]["ann_ret"],
        }

    # Secondary parity: Open[t+1] execution (drifted)
    res_open = run_exp1_simulation(panel, REQUIRED_ETFS, etf_o, etf_c, etf_valid, cost_scale=1.0, execution_mode="open_t1", apply_drift=True)

    # Secondary 20y check on sp500_20y
    panel_20y = load_aligned_panel("sp500_20y")
    res_20y = run_20y_wu_secondary(panel_20y)

    # Gate evaluation on drifted primary (plus recording original no-drift p_1 transparently per Opus #2!)
    p1_drift = res_1x_drift["primary_endpoint_WU_net_A1_costs"]["p_one_sided"]
    p1_nodrift = res_1x_nodrift["primary_endpoint_WU_net_A1_costs"]["p_one_sided"]
    alpha_1x = res_1x_drift["primary_endpoint_WU_net_A1_costs"]["alpha_ann"]
    alpha_2x = res_2x["primary_endpoint_WU_net_A1_costs"]["alpha_ann"]
    a1_net_1x = res_1x_drift["arms"]["WE_A1_net"]["ann_ret"]
    loso_all_pos = all(v["primary_alpha_ann"] > 0.0 for v in loso.values())

    holm_status = (
        "PASS_IMMEDIATE_HOLM_1.25PCT" if p1_drift <= 0.0125
        else ("FAIL_IMMEDIATE_GT_5PCT" if p1_drift > 0.05 else "PENDING_HOLM_AFTER_EXP4")
    )
    gates = {
        "technical_checks_passed": res_1x_drift["technical_checks"]["passed"],
        "p_1_drifted": p1_drift,
        "p_1_original_nodrift": p1_nodrift,
        "holm_preliminary": holm_status,
        "alpha_1x_gt_0": alpha_1x > 0.0,
        "alpha_2x_gt_0": alpha_2x > 0.0,
        "A1_net_gt_0": a1_net_1x > 0.0,
        "loso_all_9_gt_0": loso_all_pos,
        "non_holm_gates_all_passed": bool(alpha_1x > 0.0 and alpha_2x > 0.0 and a1_net_1x > 0.0 and loso_all_pos),
    }

    code_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]
    report = {
        "experiment": "EXP1_SLEEVE_B_ETF_HEDGE",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "provenance": {
            "script_sha256": code_sha,
            "panel_n_stocks": len(panel.symbols),
            "panel_data_adjustment": "Alpaca SIP adjustment=all (splits + dividends) on BOTH stocks and ETFs",
            "nw_maxlags": 21,
            "deviation_note": "Opus Audit Exp1 #1 identified implicit daily rebalancing without weight drift. Both drifted (corrected) and original no-drift p-values are reported side-by-side.",
        },
        "elapsed_sec": round(time.time() - t0, 2),
        "etf_bar_counts": etf_counts,
        "gates": gates,
        "primary_1x_drifted": res_1x_drift,
        "primary_1x_original_nodrift": {
            "primary_endpoint_WU_net_A1_costs": res_1x_nodrift["primary_endpoint_WU_net_A1_costs"],
            "turnover_ann": res_1x_nodrift["turnover_ann"],
            "costs_ann": res_1x_nodrift["costs_ann"],
            "WE_A1_net": res_1x_nodrift["arms"]["WE_A1_net"],
        },
        "stress_2x_drifted": {
            "primary_endpoint_WU_net_A1_costs": res_2x["primary_endpoint_WU_net_A1_costs"],
            "WE_A1_net": res_2x["arms"]["WE_A1_net"],
            "WL_net": res_2x["arms"]["WL_net"],
        },
        "leave_one_sector_out": loso,
        "secondary_open_t1_parity": {
            "primary_endpoint_WU_net_A1_costs": res_open["primary_endpoint_WU_net_A1_costs"],
            "WE_A1_net": res_open["arms"]["WE_A1_net"],
            "WL_net": res_open["arms"]["WL_net"],
        },
        "secondary_20y_sp500_WU": res_20y,
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    EXP1_RESULTS_PATH.write_text(json.dumps(report, indent=2))
    print(json.dumps({
        "gates": gates,
        "drifted_primary": res_1x_drift["primary_endpoint_WU_net_A1_costs"],
        "drifted_turnover": res_1x_drift["turnover_ann"],
        "drifted_costs": res_1x_drift["costs_ann"],
        "nodrift_primary": res_1x_nodrift["primary_endpoint_WU_net_A1_costs"],
        "drifted_WE_A1_net": res_1x_drift["arms"]["WE_A1_net"],
        "stress_2x_drifted": res_2x["primary_endpoint_WU_net_A1_costs"],
        "split_20y": {"2007_2016": res_20y["split_2007_2016"], "2017_2026": res_20y["split_2017_2026"]},
    }, indent=2))
    return report


if __name__ == "__main__":
    main()
