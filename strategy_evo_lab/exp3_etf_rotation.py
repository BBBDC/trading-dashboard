#!/usr/bin/env python3
"""
exp3_etf_rotation.py
====================
Pre-Registered Experiment 3 (PRE_REGISTRATION_EXP1_TO_4.md §3, Opus Audit §3.5):
Multi-Asset ETF Rotation (Long-Only Top 20%, Inverse-Vol Weighted, Monthly + T-Bills Cash Filter).

- Universe: ~35 liquid unleveraged US ETFs across US sectors, industries, international,
  fixed income, and commodities/metals (1 ETF per exposure).
- Dynamic causal eligibility: >= 252 trading days history AND trailing 252d median
  unadjusted dollar volume >= $20M/day.
- Signal: Un-tuned 180/10 excess momentum divided by 20d volatility (NO tuning).
- Execution: Close[t] -> Close[t+1] with realistic buy-and-hold drift between monthly rebalances.
- Costs: Core/SPDR 2bp/side, Industry/Commodity 5bp/side; Stress 10bp/side.
- Primary Endpoint (p_3):
    One-sided cross-sectional permutation test (>= 1,000 permutations) on annualized net alpha > 0
    against BOTH SPY and Equal-Weight Eligible ETF Basket:
      p_3 = max(p_perm_SPY, p_perm_EW)  (Intersection-Union Test).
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

from .config import LAB_DIR, RESULTS_DIR
from .data_loader import load_irx_daily_rf
from .exp1_sleeve_b_etf_hedge import newey_west_ols_alpha
from .metrics import annualized_sharpe, max_drawdown_from_returns

EXP3_DATA_DIR = LAB_DIR / "data" / "exp3_multi_asset_etfs"
EXP3_RESULTS_PATH = RESULTS_DIR / "exp3_etf_rotation.json"

CORE_2BP_ETFS: List[str] = [
    # US SPDR Sectors (11)
    "XLK", "XLF", "XLV", "XLE", "XLI", "XLY", "XLP", "XLU", "XLB", "XLRE", "XLC",
    # International Equities (5)
    "EFA", "EEM", "EWG", "EWJ", "EWU",
    # Fixed Income / Bonds (6)
    "TLT", "IEF", "SHY", "LQD", "HYG", "TIP",
    # Gold (1)
    "GLD",
]

INDUSTRY_5BP_ETFS: List[str] = [
    # US Industries (9)
    "SMH", "IBB", "KRE", "XOP", "ITA", "IYT", "XHB", "XRT", "GDX",
    # Other Commodities / Metals (3)
    "SLV", "DBC", "USO",
]

ALL_ETF_UNIVERSE: List[str] = sorted(CORE_2BP_ETFS + INDUSTRY_5BP_ETFS)
SECTORS_11_SUBSET: List[str] = ["XLK", "XLF", "XLV", "XLE", "XLI", "XLY", "XLP", "XLU", "XLB", "XLRE", "XLC"]


def download_yahoo_total_return_etfs(symbols: List[str], out_dir: Path) -> Dict[str, Dict]:
    """Download 20y daily total-return adjusted OHLCV via Yahoo Finance chart API (splits + dividends)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    meta: Dict[str, Dict] = {}
    headers = {"User-Agent": "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36"}

    for sym in symbols:
        p = out_dir / f"{sym}.parquet"
        if not p.exists():
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1=1136073600&period2=1800000000&interval=1d"
            ok = False
            for attempt in range(4):
                try:
                    r = requests.get(url, headers=headers, timeout=20)
                    if r.status_code in (429, 500, 502, 503, 504):
                        time.sleep(1.5 * (attempt + 1))
                        continue
                    r.raise_for_status()
                    res = r.json()["chart"]["result"][0]
                    ts = res["timestamp"]
                    q = res["indicators"]["quote"][0]
                    adj = res["indicators"]["adjclose"][0]["adjclose"]
                    rows = []
                    for i, t_sec in enumerate(ts):
                        c_raw = q["close"][i]
                        c_adj = adj[i]
                        vol = q["volume"][i]
                        if c_raw is None or c_adj is None or c_raw <= 0 or c_adj <= 0:
                            continue
                        dt = datetime.fromtimestamp(int(t_sec), tz=timezone.utc)
                        day_id = dt.year * 10000 + dt.month * 100 + dt.day
                        dol_vol = float(c_raw) * float(vol or 0.0)
                        rows.append((day_id, float(c_adj), float(c_raw), float(vol or 0.0), dol_vol))
                    df = pd.DataFrame(rows, columns=["day_id", "adj_c", "raw_c", "v", "dollar_vol"])
                    df = df.sort_values("day_id").drop_duplicates("day_id", keep="last").reset_index(drop=True)
                    df.to_parquet(p, index=False, compression="zstd")
                    ok = True
                    break
                except Exception as exc:
                    if attempt == 3:
                        raise RuntimeError(f"Failed downloading {sym}: {exc}") from exc
                    time.sleep(1.5 * (attempt + 1))
            if ok:
                time.sleep(0.15)
        df = pd.read_parquet(p)
        meta[sym] = {
            "n_bars": len(df),
            "first_day": int(df["day_id"].iloc[0]),
            "last_day": int(df["day_id"].iloc[-1]),
        }
    return meta


def load_etf_panel(symbols: List[str], out_dir: Path) -> Dict:
    """Align all ETFs + SPY onto SPY's exact US trading calendar (2006..2026)."""
    spy_df = pd.read_parquet(out_dir / "SPY.parquet")
    days = spy_df["day_id"].to_numpy(dtype=np.int32)
    spy_c = spy_df["adj_c"].to_numpy(dtype=np.float64)
    t_len = len(days)
    n_sym = len(symbols)

    adj_c = np.full((t_len, n_sym), np.nan, dtype=np.float64)
    dol_v = np.full((t_len, n_sym), np.nan, dtype=np.float64)
    for j, sym in enumerate(symbols):
        df = pd.read_parquet(out_dir / f"{sym}.parquet")
        d = df["day_id"].to_numpy(dtype=np.int32)
        pos = np.searchsorted(days, d)
        keep = (pos < t_len) & (days[np.minimum(pos, t_len - 1)] == d)
        adj_c[pos[keep], j] = df["adj_c"].to_numpy(dtype=np.float64)[keep]
        dol_v[pos[keep], j] = df["dollar_vol"].to_numpy(dtype=np.float64)[keep]

    valid = np.isfinite(adj_c) & (adj_c > 0.0)
    ret_mat = np.zeros((t_len, n_sym), dtype=np.float64)
    ok_r = valid[1:] & valid[:-1]
    ret_mat[1:] = np.where(ok_r, (adj_c[1:] - adj_c[:-1]) / np.maximum(adj_c[:-1], 1e-9), 0.0)

    spy_ret = np.zeros(t_len, dtype=np.float64)
    spy_ret[1:] = (spy_c[1:] - spy_c[:-1]) / np.maximum(spy_c[:-1], 1e-9)

    # Risk-free daily T-bill return
    rf_map = load_irx_daily_rf(annual_days=252.0)
    rf_arr = np.zeros(t_len, dtype=np.float64)
    if rf_map:
        rk = np.array(sorted(rf_map.keys()), dtype=np.int32)
        rv = np.array([rf_map[int(k)] for k in rk], dtype=np.float64)
        idx = np.searchsorted(rk, days, side="right") - 1
        ok = idx >= 0
        rf_arr[ok] = rv[idx[ok]]

    # Precompute causal rolling 252-day history count, 252d median dollar volume, and 20d volatility
    hist_cnt = np.cumsum(valid.astype(np.int32), axis=0)
    med_dv252 = np.zeros((t_len, n_sym), dtype=np.float64)
    vol20 = np.full((t_len, n_sym), np.nan, dtype=np.float64)
    for j in range(n_sym):
        s_dv = pd.Series(dol_v[:, j])
        med_dv252[:, j] = s_dv.rolling(252, min_periods=200).median().fillna(0.0).to_numpy(dtype=np.float64)
        s_r = pd.Series(np.where(valid[:, j], ret_mat[:, j], np.nan))
        vol20[:, j] = (s_r.rolling(20, min_periods=15).std(ddof=1) * math.sqrt(252.0)).to_numpy(dtype=np.float64)

    cost_side = np.array([2.0e-4 if s in CORE_2BP_ETFS else 5.0e-4 for s in symbols], dtype=np.float64)

    return {
        "days": days,
        "symbols": symbols,
        "adj_c": adj_c,
        "valid": valid,
        "ret_mat": ret_mat,
        "spy_ret": spy_ret,
        "rf": rf_arr,
        "hist_cnt": hist_cnt,
        "med_dv252": med_dv252,
        "vol20": vol20,
        "cost_side": cost_side,
    }


def simulate_etf_rotation(
    data: Dict,
    start_day: int = 20070101,
    end_day: int = 20261224,
    lookback: int = 180,
    skip_days: int = 10,
    rebal_days: int = 21,
    top_q: float = 0.20,
    mode: str = "LONG_ONLY_CASH",  # "LONG_ONLY_CASH" or "LONG_SHORT"
    stress_10bp: bool = False,
    borrow_pa: float = 0.005,
    subset_indices: Optional[np.ndarray] = None,
    exclude_symbol: Optional[str] = None,
    permute_seed: Optional[int] = None,
) -> Dict:
    """
    Causal ETF rotation with realistic buy-and-hold weight drift between monthly rebalances:
    - Signal at Close[t-1] -> execute at Close[t]
    - Dynamic eligibility: hist_cnt >= 252 AND med_dv252 >= $20M/day
    - Portfolio: Top 20%, inverse-vol weighted; cash/T-Bills when excess momentum <= 0 (Long-Only mode).
    """
    days = data["days"]
    symbols = data["symbols"]
    adj_c = data["adj_c"]
    valid = data["valid"]
    ret_mat = data["ret_mat"]
    rf = data["rf"]
    hist_cnt = data["hist_cnt"]
    med_dv252 = data["med_dv252"]
    vol20 = data["vol20"]
    cost_vec = np.full(len(symbols), 10.0e-4, dtype=np.float64) if stress_10bp else data["cost_side"]

    n_sym = len(symbols)
    allowed = np.ones(n_sym, dtype=bool)
    if subset_indices is not None:
        allowed[:] = False
        allowed[subset_indices] = True
    if exclude_symbol is not None and exclude_symbol in symbols:
        allowed[symbols.index(exclude_symbol)] = False

    mask = (days >= start_day) & (days <= end_day)
    eval_idx = np.nonzero(mask)[0]
    s_idx, e_idx = int(eval_idx[0]), int(eval_idx[-1])
    n_eval = e_idx - s_idx + 1
    min_t = lookback + skip_days + 2

    rng = np.random.default_rng(permute_seed) if permute_seed is not None else None

    w_cur = np.zeros(n_sym, dtype=np.float64)
    cash_w = 1.0 if mode == "LONG_ONLY_CASH" else 0.0
    net_ret = np.zeros(n_eval, dtype=np.float64)
    ew_ret = np.zeros(n_eval, dtype=np.float64)
    turnover = np.zeros(n_eval, dtype=np.float64)
    cash_frac_hist = np.zeros(n_eval, dtype=np.float64)
    elig_counts = np.zeros(n_eval, dtype=np.int32)
    days_since = rebal_days
    n_rebal = 0
    borrow_d = borrow_pa / 252.0

    # Precompute cumulative log(1+rf) for fast exact 180/10 rf return
    log_rf_cum = np.concatenate([[0.0], np.cumsum(np.log1p(rf))])

    for k, t in enumerate(range(s_idx, e_idx + 1)):
        if t < 1:
            continue
        r_t = ret_mat[t]
        rf_t = rf[t]

        # Equal-weight benchmark across currently eligible ETFs at t-1 (strictly causal!)
        t_sig = t - 1
        elig_bm = allowed & valid[t_sig] & valid[t] & (hist_cnt[t_sig] >= 252) & (med_dv252[t_sig] >= 20e6)
        n_el_bm = int(np.sum(elig_bm))
        elig_counts[k] = n_el_bm
        ew_ret[k] = float(np.mean(r_t[elig_bm])) if n_el_bm > 0 else rf_t

        # 1. Earn Close[t-1]->Close[t] on held weights + cash
        eq_pnl = float(np.dot(w_cur, r_t))
        cash_pnl = cash_w * rf_t if mode == "LONG_ONLY_CASH" else rf_t  # L/S self-financing earns r_f on collateral
        borrow_cost = float(np.sum(np.maximum(0.0, -w_cur))) * borrow_d
        gross_day = eq_pnl + cash_pnl

        # Realistic buy-and-hold drift of portfolio equity & weights
        port_val = max(1.0 + gross_day - borrow_cost, 1e-6)
        if mode == "LONG_ONLY_CASH":
            w_cur = (w_cur * (1.0 + r_t)) / port_val
            cash_w = (cash_w * (1.0 + rf_t)) / port_val
        else:
            w_cur = w_cur * (1.0 + r_t)

        cash_frac_hist[k] = cash_w

        # 2. Monthly rebalance at Close[t] using signal from Close[t-1]
        reb_cost = 0.0
        if days_since >= rebal_days and t_sig >= min_t:
            c_hi = adj_c[t_sig - skip_days]
            c_lo = adj_c[t_sig - skip_days - lookback]
            v20 = vol20[t_sig]
            elig = (
                elig_bm
                & np.isfinite(c_hi) & np.isfinite(c_lo) & (c_lo > 0.0)
                & np.isfinite(v20) & (v20 > 1e-4)
            )
            idx_el = np.nonzero(elig)[0]
            if len(idx_el) >= 5:
                rf_win = math.expm1(float(log_rf_cum[t_sig - skip_days + 1] - log_rf_cum[t_sig - skip_days - lookback + 1]))
                mom_raw = (c_hi[idx_el] / c_lo[idx_el]) - 1.0
                exc_mom = mom_raw - rf_win
                score = exc_mom / v20[idx_el]

                if rng is not None:
                    # Cross-sectional rank permutation across eligible ETFs (preserves eligibility & vol distribution)
                    perm = rng.permutation(len(idx_el))
                    score = score[perm]
                    exc_mom = exc_mom[perm]

                order = np.argsort(score)
                k_pick = max(1, int(round(len(idx_el) * top_q)))
                w_new = np.zeros(n_sym, dtype=np.float64)

                if mode == "LONG_ONLY_CASH":
                    picked = idx_el[order[-k_pick:]]
                    inv_v = 1.0 / np.maximum(v20[picked], 0.03)
                    w_slots = inv_v / float(np.sum(inv_v))
                    # Apply absolute momentum cash filter on picked slots
                    for slot_i, asset_j in enumerate(picked):
                        pos_in_el = int(order[-k_pick + slot_i])
                        if exc_mom[pos_in_el] > 0.0:
                            w_new[asset_j] = w_slots[slot_i]
                    new_cash = max(0.0, 1.0 - float(np.sum(w_new)))
                else:
                    # Long top 20% (+0.50 inverse-vol), Short bottom 20% (-0.50 inverse-vol)
                    longs = idx_el[order[-k_pick:]]
                    shorts = idx_el[order[:k_pick]]
                    iv_l = 1.0 / np.maximum(v20[longs], 0.03)
                    iv_s = 1.0 / np.maximum(v20[shorts], 0.03)
                    w_new[longs] = +0.50 * iv_l / float(np.sum(iv_l))
                    w_new[shorts] = -0.50 * iv_s / float(np.sum(iv_s))
                    new_cash = 0.0

                dw = np.abs(w_new - w_cur)
                reb_cost = float(np.dot(dw, cost_vec))
                turnover[k] = float(np.sum(dw))
                w_cur = w_new
                cash_w = new_cash
                days_since = 0
                n_rebal += 1

        days_since += 1
        net_ret[k] = gross_day - borrow_cost - reb_cost

    eval_days = days[s_idx:e_idx + 1]
    rf_eval = rf[s_idx:e_idx + 1]
    spy_eval = data["spy_ret"][s_idx:e_idx + 1]
    exc_port = net_ret - rf_eval
    exc_spy = spy_eval - rf_eval
    exc_ew = ew_ret - rf_eval

    reg_spy = newey_west_ols_alpha(exc_port, exc_spy, maxlags=21)
    reg_ew = newey_west_ols_alpha(exc_port, exc_ew, maxlags=21)

    return {
        "eval_days": eval_days,
        "net_ret": net_ret,
        "exc_port": exc_port,
        "exc_spy": exc_spy,
        "exc_ew": exc_ew,
        "n_days": n_eval,
        "n_rebal": n_rebal,
        "ann_ret": round(float(np.mean(net_ret) * 252.0), 5),
        "ann_excess_ret": round(float(np.mean(exc_port) * 252.0), 5),
        "ann_vol": round(float(np.std(exc_port, ddof=1) * math.sqrt(252.0)), 5),
        "sr_excess": round(annualized_sharpe(exc_port, 252.0), 4),
        "max_dd": round(max_drawdown_from_returns(net_ret), 4),
        "ann_turnover": round(float(np.mean(turnover) * 252.0), 3),
        "avg_cash_frac": round(float(np.mean(cash_frac_hist)), 4),
        "avg_eligible_etfs": round(float(np.mean(elig_counts)), 2),
        "vs_spy": {
            "alpha_ann": round(reg_spy["alpha_ann"], 5),
            "beta": round(reg_spy["beta"], 4),
            "t_nw": round(reg_spy["t_nw"], 4),
            "p_nw": round(reg_spy["p_one_sided"], 6),
            "ir_alpha": round(reg_spy["ir_alpha"], 4),
        },
        "vs_ew": {
            "alpha_ann": round(reg_ew["alpha_ann"], 5),
            "beta": round(reg_ew["beta"], 4),
            "t_nw": round(reg_ew["t_nw"], 4),
            "p_nw": round(reg_ew["p_one_sided"], 6),
            "ir_alpha": round(reg_ew["ir_alpha"], 4),
        },
        "spy_sr_excess": round(annualized_sharpe(exc_spy, 252.0), 4),
        "spy_mdd": round(max_drawdown_from_returns(spy_eval), 4),
        "ew_sr_excess": round(annualized_sharpe(exc_ew, 252.0), 4),
        "ew_mdd": round(max_drawdown_from_returns(ew_ret), 4),
    }


def _fast_perm_alphas_vec(
    s_idx: int,
    e_idx: int,
    lookback: int,
    skip_days: int,
    rebal_days: int,
    top_q: float,
    allowed: np.ndarray,
    valid: np.ndarray,
    adj_c: np.ndarray,
    ret_mat: np.ndarray,
    rf: np.ndarray,
    hist_cnt: np.ndarray,
    med_dv252: np.ndarray,
    vol20: np.ndarray,
    cost_vec: np.ndarray,
    exc_spy: np.ndarray,
    exc_ew: np.ndarray,
    n_perm: int,
    base_seed: int,
    ref_exc_port: Optional[np.ndarray] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """
    Exact vectorized NumPy implementation across all n_perm permutations simultaneously
    (plus slot 0 = identity parity check against ref_exc_port to < 1e-12!).
    """
    n_eval = e_idx - s_idx + 1
    n_sym = adj_c.shape[1]
    min_t = lookback + skip_days + 2
    log_rf_cum = np.concatenate([[0.0], np.cumsum(np.log1p(rf))])

    total_runs = n_perm + (1 if ref_exc_port is not None else 0)
    has_ref = ref_exc_port is not None
    rng = np.random.default_rng(base_seed)

    W = np.zeros((total_runs, n_sym), dtype=np.float64)
    cash_w = np.ones(total_runs, dtype=np.float64)
    exc_port_all = np.zeros((total_runs, n_eval), dtype=np.float64)
    days_since = rebal_days
    rows_idx = np.arange(total_runs)[:, None]

    for k in range(n_eval):
        t = s_idx + k
        if t < 1:
            continue
        r_t = ret_mat[t]
        rf_t = rf[t]

        eq_pnl = W @ r_t
        gross_day = eq_pnl + cash_w * rf_t
        port_val = np.maximum(1.0 + gross_day, 1e-6)
        W = (W * (1.0 + r_t)[None, :]) / port_val[:, None]
        cash_w = (cash_w * (1.0 + rf_t)) / port_val

        reb_cost = np.zeros(total_runs, dtype=np.float64)
        t_sig = t - 1
        if days_since >= rebal_days and t_sig >= min_t:
            c_hi = adj_c[t_sig - skip_days]
            c_lo = adj_c[t_sig - skip_days - lookback]
            v20 = vol20[t_sig]
            elig = (
                allowed & valid[t_sig] & valid[t]
                & (hist_cnt[t_sig] >= 252) & (med_dv252[t_sig] >= 20e6)
                & np.isfinite(c_hi) & np.isfinite(c_lo) & (c_lo > 0.0)
                & np.isfinite(v20) & (v20 > 1e-4)
            )
            idx_el = np.nonzero(elig)[0]
            n_el = len(idx_el)
            if n_el >= 5:
                rf_win = math.expm1(float(log_rf_cum[t_sig - skip_days + 1] - log_rf_cum[t_sig - skip_days - lookback + 1]))
                emoms = ((c_hi[idx_el] / c_lo[idx_el]) - 1.0) - rf_win
                scores = emoms / v20[idx_el]

                # Random permutation across eligible ETFs for each run (run 0 = identity for exact parity test)
                perm = np.argsort(rng.random((total_runs, n_el)), axis=1)
                if has_ref:
                    perm[0] = np.arange(n_el)

                p_scores = scores[perm]
                p_emoms = emoms[perm]
                k_pick = max(1, int(round(n_el * top_q)))
                top_pos = np.argsort(p_scores, axis=1)[:, -k_pick:]  # (total_runs, k_pick)

                picked_assets = idx_el[top_pos]
                picked_emoms = p_emoms[rows_idx, top_pos]
                inv_v = 1.0 / np.maximum(v20[picked_assets], 0.03)
                w_slots = inv_v / np.sum(inv_v, axis=1, keepdims=True)
                w_slots = np.where(picked_emoms > 0.0, w_slots, 0.0)

                W_new = np.zeros((total_runs, n_sym), dtype=np.float64)
                np.put_along_axis(W_new, picked_assets, w_slots, axis=1)
                new_cash = np.maximum(0.0, 1.0 - np.sum(W_new, axis=1))

                reb_cost = np.abs(W_new - W) @ cost_vec
                W = W_new
                cash_w = new_cash
                days_since = 0

        days_since += 1
        exc_port_all[:, k] = (gross_day - reb_cost) - rf_t

    if has_ref:
        parity_err = float(np.max(np.abs(exc_port_all[0] - ref_exc_port)))
        assert parity_err < 1e-12, f"Vectorized permutation parity mismatch: {parity_err}"
        exc_port_perm = exc_port_all[1:]
    else:
        exc_port_perm = exc_port_all

    # Exact vectorized OLS annualized alphas against SPY and EW
    mean_y = np.mean(exc_port_perm, axis=1)
    y_c = exc_port_perm - mean_y[:, None]

    mean_spy = float(np.mean(exc_spy))
    spy_c = exc_spy - mean_spy
    beta_spy = (y_c @ spy_c) / float(np.dot(spy_c, spy_c))
    out_spy = (mean_y - beta_spy * mean_spy) * 252.0

    mean_ew = float(np.mean(exc_ew))
    ew_c = exc_ew - mean_ew
    beta_ew = (y_c @ ew_c) / float(np.dot(ew_c, ew_c))
    out_ew = (mean_y - beta_ew * mean_ew) * 252.0

    return out_spy, out_ew


def _strip_arrays(d: Dict) -> Dict:
    return {k: v for k, v in d.items() if k not in ("eval_days", "net_ret", "exc_port", "exc_spy", "exc_ew")}


def main() -> Dict:
    t0 = time.time()
    print(f"[Exp3] Downloading/loading {len(ALL_ETF_UNIVERSE) + 1} ETFs (Yahoo Total Return 2006-2026)...")
    dl_meta = download_yahoo_total_return_etfs(["SPY"] + ALL_ETF_UNIVERSE, EXP3_DATA_DIR)
    data = load_etf_panel(ALL_ETF_UNIVERSE, EXP3_DATA_DIR)

    # Primary run: 2007-2026 Long-Only + T-Bills (un-tuned 180/10)
    res_prim = simulate_etf_rotation(data, start_day=20070101, end_day=20261224, mode="LONG_ONLY_CASH")
    res_stress = simulate_etf_rotation(data, start_day=20070101, end_day=20261224, mode="LONG_ONLY_CASH", stress_10bp=True)

    # 1,000 Cross-Sectional Rank Permutations via exact vectorized NumPy kernel (with <1e-12 parity check!)
    n_perm = 1000
    print(f"[Exp3] Running {n_perm} cross-sectional rank permutations (vectorized NumPy + parity check)...")
    obs_alpha_spy = res_prim["vs_spy"]["alpha_ann"]
    obs_alpha_ew = res_prim["vs_ew"]["alpha_ann"]
    mask_eval = (data["days"] >= 20070101) & (data["days"] <= 20261224)
    eval_idx = np.nonzero(mask_eval)[0]
    s_idx, e_idx = int(eval_idx[0]), int(eval_idx[-1])
    allowed_all = np.ones(len(ALL_ETF_UNIVERSE), dtype=np.bool_)
    perm_spy, perm_ew = _fast_perm_alphas_vec(
        s_idx, e_idx, 180, 10, 21, 0.20,
        allowed_all, data["valid"], data["adj_c"], data["ret_mat"], data["rf"],
        data["hist_cnt"], data["med_dv252"], data["vol20"], data["cost_side"],
        res_prim["exc_spy"], res_prim["exc_ew"], n_perm, 10000,
        ref_exc_port=res_prim["exc_port"],
    )

    p_perm_spy = float((1 + np.sum(perm_spy >= obs_alpha_spy)) / (n_perm + 1))
    p_perm_ew = float((1 + np.sum(perm_ew >= obs_alpha_ew)) / (n_perm + 1))
    p_3 = max(p_perm_spy, p_perm_ew)

    # Mandatory robustness checks (Opus §3.5):
    # 1. Both halves (2007-2016 vs 2017-2026)
    eval_days = res_prim["eval_days"]
    m_h1 = eval_days <= 20161231
    m_h2 = eval_days >= 20170101
    h1_spy = newey_west_ols_alpha(res_prim["exc_port"][m_h1], res_prim["exc_spy"][m_h1], 21)
    h1_ew = newey_west_ols_alpha(res_prim["exc_port"][m_h1], res_prim["exc_ew"][m_h1], 21)
    h2_spy = newey_west_ols_alpha(res_prim["exc_port"][m_h2], res_prim["exc_spy"][m_h2], 21)
    h2_ew = newey_west_ols_alpha(res_prim["exc_port"][m_h2], res_prim["exc_ew"][m_h2], 21)

    # 2. Without best calendar year
    yrs = eval_days // 10000
    yr_rets = {int(y): float(np.mean(res_prim["exc_port"][yrs == y]) * 252.0) for y in sorted(set(int(y) for y in yrs)) if np.sum(yrs == y) >= 20}
    best_yr = max(yr_rets, key=lambda y: yr_rets[y])
    m_no_best_yr = yrs != best_yr
    no_best_yr_spy = newey_west_ols_alpha(res_prim["exc_port"][m_no_best_yr], res_prim["exc_spy"][m_no_best_yr], 21)
    no_best_yr_ew = newey_west_ols_alpha(res_prim["exc_port"][m_no_best_yr], res_prim["exc_ew"][m_no_best_yr], 21)

    # 3. Without best individual ETF (find ETF with highest full-period standalone return, plus test dropping top-3)
    etf_full_sr = {}
    for j, s in enumerate(ALL_ETF_UNIVERSE):
        m_v = data["valid"][:, j] & (data["days"] >= 20070101)
        if np.sum(m_v) > 252:
            etf_full_sr[s] = annualized_sharpe(data["ret_mat"][m_v, j] - data["rf"][m_v], 252.0)
    best_etf = max(etf_full_sr, key=lambda s: etf_full_sr[s])
    res_no_best_etf = simulate_etf_rotation(data, start_day=20070101, end_day=20261224, mode="LONG_ONLY_CASH", exclude_symbol=best_etf)

    # 4. Incremental portfolio value check vs SPY: SR_ETF > rho * SR_SPY
    rho_spy = float(np.corrcoef(res_prim["exc_port"], res_prim["exc_spy"])[0, 1])
    incr_vs_spy_ok = bool(res_prim["sr_excess"] > rho_spy * res_prim["spy_sr_excess"])

    # Secondary runs (NO selection right, per Opus §3.5)
    sec_ls_base = simulate_etf_rotation(data, start_day=20070101, end_day=20261224, mode="LONG_SHORT", borrow_pa=0.005)
    sec_ls_stress = simulate_etf_rotation(data, start_day=20070101, end_day=20261224, mode="LONG_SHORT", borrow_pa=0.03, stress_10bp=True)
    sec11_idx = np.array([ALL_ETF_UNIVERSE.index(s) for s in SECTORS_11_SUBSET], dtype=np.int32)
    sec_11_lo = simulate_etf_rotation(data, start_day=20070101, end_day=20261224, mode="LONG_ONLY_CASH", subset_indices=sec11_idx)
    sec_252_21 = simulate_etf_rotation(data, start_day=20070101, end_day=20261224, lookback=252, skip_days=21, mode="LONG_ONLY_CASH")

    gates = {
        "p_perm_spy": round(p_perm_spy, 5),
        "p_perm_ew": round(p_perm_ew, 5),
        "p_3": round(p_3, 5),
        "holm_preliminary": (
            "PASS_IMMEDIATE_HOLM_1.25PCT" if p_3 <= 0.0125
            else ("FAIL_IMMEDIATE_GT_5PCT" if p_3 > 0.05 else "PENDING_HOLM_AFTER_EXP4")
        ),
        "both_halves_alpha_gt_0": bool(h1_spy["alpha_ann"] > 0 and h1_ew["alpha_ann"] > 0 and h2_spy["alpha_ann"] > 0 and h2_ew["alpha_ann"] > 0),
        "no_best_year_alpha_gt_0": bool(no_best_yr_spy["alpha_ann"] > 0 and no_best_yr_ew["alpha_ann"] > 0),
        "no_best_etf_alpha_gt_0": bool(res_no_best_etf["vs_spy"]["alpha_ann"] > 0 and res_no_best_etf["vs_ew"]["alpha_ann"] > 0),
        "incremental_sr_gt_rho_spy": incr_vs_spy_ok,
    }

    report = {
        "experiment": "EXP3_MULTI_ASSET_ETF_ROTATION",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "provenance": {
            "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16],
            "data_source": "Yahoo Finance adjclose Total Return (splits + dividends), 2006-2026",
            "survivorship_caveat": "Fixed list of 35 major surviving ETFs (closed thematic ETFs not available in free Yahoo API); explicitly disclosed as caveat per Opus §3.5.",
            "n_etfs_universe": len(ALL_ETF_UNIVERSE),
            "n_perm": n_perm,
        },
        "elapsed_sec": round(time.time() - t0, 2),
        "gates": gates,
        "primary_long_only_cash": _strip_arrays(res_prim),
        "stress_10bp": _strip_arrays(res_stress),
        "permutation_summary": {
            "obs_alpha_spy": obs_alpha_spy,
            "perm_spy_mean": round(float(np.mean(perm_spy)), 5),
            "perm_spy_p95": round(float(np.quantile(perm_spy, 0.95)), 5),
            "p_perm_spy": round(p_perm_spy, 5),
            "obs_alpha_ew": obs_alpha_ew,
            "perm_ew_mean": round(float(np.mean(perm_ew)), 5),
            "perm_ew_p95": round(float(np.quantile(perm_ew, 0.95)), 5),
            "p_perm_ew": round(p_perm_ew, 5),
        },
        "robustness_checks": {
            "half1_2007_2016": {"vs_spy": h1_spy, "vs_ew": h1_ew},
            "half2_2017_2026": {"vs_spy": h2_spy, "vs_ew": h2_ew},
            "best_calendar_year": {"year": best_yr, "ann_excess_ret": round(yr_rets[best_yr], 4), "ex_best_yr_vs_spy": no_best_yr_spy, "ex_best_yr_vs_ew": no_best_yr_ew},
            "best_etf_excluded": {"best_etf": best_etf, "result": _strip_arrays(res_no_best_etf)},
            "correlation_to_spy": round(rho_spy, 4),
            "incremental_threshold_rho_x_sr_spy": round(rho_spy * res_prim["spy_sr_excess"], 4),
        },
        "calendar_years_excess_ret": {str(k): round(v, 4) for k, v in yr_rets.items()},
        "secondary_no_selection_right": {
            "long_short_0.5pct_borrow": _strip_arrays(sec_ls_base),
            "long_short_3pct_borrow_10bp": _strip_arrays(sec_ls_stress),
            "sectors_11_only_long_cash": _strip_arrays(sec_11_lo),
            "signal_252_21_long_cash": _strip_arrays(sec_252_21),
        },
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    EXP3_RESULTS_PATH.write_text(json.dumps(report, indent=2))
    print(json.dumps({
        "elapsed_sec": report["elapsed_sec"],
        "gates": gates,
        "primary": _strip_arrays(res_prim),
        "stress_10bp": {k: res_stress[k] for k in ("ann_ret", "sr_excess", "vs_spy", "vs_ew")},
        "permutation": report["permutation_summary"],
        "halves": {
            "h1_spy_a": round(h1_spy["alpha_ann"], 4), "h1_ew_a": round(h1_ew["alpha_ann"], 4),
            "h2_spy_a": round(h2_spy["alpha_ann"], 4), "h2_ew_a": round(h2_ew["alpha_ann"], 4),
        },
        "secondary": {
            k: {m: v[m] for m in ("ann_ret", "sr_excess", "max_dd", "vs_spy", "vs_ew")}
            for k, v in report["secondary_no_selection_right"].items()
        },
    }, indent=2))
    return report


if __name__ == "__main__":
    main()
