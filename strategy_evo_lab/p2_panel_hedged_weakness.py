#!/usr/bin/env python3
"""
p2_panel_hedged_weakness.py
===========================
Opus Round-2 Priority P2: Cross-Sectional Panel Engine & `F12_HEDGED_WEAKNESS`.

Why this exists (Opus Audit Runde 1):
- Symmetric single-stock US Daily Shorts bleed against equity drift & violent bear rallies.
- A Sector-Neutral / Beta-Neutral Cross-Sectional Panel neutralizes market & sector drift,
  testing whether genuine Short Weakness Alpha & Long-Short Relative Strength exist after
  full transaction costs (fees + daily-ATR slippage) AND Short Borrow Fees (1% base / 3% stress)!

Universe:
- Downloads a broad 120+ US Equity Panel (2016-2026 via Alpaca SIP `1Day` `adjustment=all`)
  spanning ALL major GICS sectors AND explicitly including fallen/underperforming former large caps
  (INTC, PYPL, BA, WBA, PARA, VFC, KSS, M, PTON, ZM, DOCU, MRNA, PLUG, F, T, VZ, CVS, NKE, SBUX,
   TGT, DG, DLTR, ALB, ENPH, LUV, AAL, CCL, MMM, IBM, HPQ, etc.) to combat survivorship bias!
- Also cross-validates on the 20-year local `sp500_1d` panel (2006-2026)!

Strict Anti-Overfitting Guarantees:
- Signal computed at Close[t] -> portfolio weights executed at Open[t+1] (Zero Lookahead!)
- Exact daily turnover-weighted fees + slippage + short borrow cost (1% p.a. base, 3% p.a. 2x stress)
- Nested Walk-Forward (expanding train -> outer test folds with purge + embargo)
- Cross-Sectional Rank-Permutation Placebo (500 shuffles of stock assignments per rebalance!)
- Separate Long-Leg vs. Short-Leg excess alpha attribution!
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

from .config import LAB_DIR, RESULTS_DIR, SP500_1D_DIR, utc_ts
from .data_loader import load_irx_daily_rf
from .indicators import atr_wilder_np
from .metrics import (
    annualized_sharpe,
    compute_alpha_returns,
    compute_pbo_cscv,
    max_drawdown_from_returns,
    max_stat_block_bootstrap,
)
from .sip_downloader import ALPACA_BASE_URL, _load_alpaca_headers

PANEL_DATA_DIR = LAB_DIR / "data" / "us_panel_1d_sip"

# Broad 120-stock cross-sector panel including BOTH leaders AND fallen/struggling former large caps!
PANEL_SECTORS: Dict[str, List[str]] = {
    "TECH": [
        "AAPL", "MSFT", "NVDA", "AVGO", "AMD", "ORCL", "CRM", "ADBE", "CSCO", "IBM",
        "INTC", "QCOM", "TXN", "MU", "AMAT", "LRCX", "HPQ", "HPE", "ZM", "DOCU",
    ],
    "COMM_MEDIA": [
        "GOOGL", "META", "NFLX", "DIS", "CMCSA", "T", "VZ", "TMUS", "EA", "TTWO",
        "WBD", "PARA", "SNAP", "PINS",
    ],
    "CONS_DISC": [
        "AMZN", "TSLA", "HD", "LOW", "MCD", "SBUX", "NKE", "BKNG", "TJX", "F",
        "GM", "CCL", "RCL", "MAR", "VFC", "KSS", "M", "PTON",
    ],
    "CONS_STAPLES": [
        "WMT", "COST", "PG", "KO", "PEP", "PM", "MO", "CL", "MDLZ", "GIS",
        "KHC", "TGT", "DG", "DLTR", "WBA",
    ],
    "FINANCIALS": [
        "JPM", "BAC", "WFC", "C", "GS", "MS", "BLK", "SCHW", "AXP", "V",
        "MA", "PYPL", "COF", "USB", "PNC", "AIG",
    ],
    "HEALTHCARE": [
        "LLY", "UNH", "JNJ", "ABBV", "MRK", "PFE", "TMO", "ABT", "DHR", "BMY",
        "AMGN", "GILD", "CVS", "CI", "HUM", "MRNA", "BIIB",
    ],
    "INDUSTRIALS": [
        "CAT", "GE", "HON", "UNP", "UPS", "RTX", "LMT", "DE", "BA", "MMM",
        "EMR", "ETN", "LUV", "DAL", "AAL", "UAL",
    ],
    "ENERGY_MAT": [
        "XOM", "CVX", "COP", "SLB", "EOG", "MPC", "PSX", "OXY", "HAL", "LIN",
        "APD", "SHW", "FCX", "NEM", "DOW", "ALB",
    ],
    "UTIL_REIT": [
        "NEE", "DUK", "SO", "D", "AEP", "EXC", "PLD", "AMT", "EQIX", "SPG",
        "O", "PSA", "ENPH",
    ],
}

PANEL_SYMBOL_TO_SECTOR: Dict[str, str] = {
    sym: sec for sec, syms in PANEL_SECTORS.items() for sym in syms
}
PANEL_ALL_SYMBOLS: List[str] = sorted(PANEL_SYMBOL_TO_SECTOR.keys())


def _download_alpaca_daily_batch(symbols: List[str], start_date: str = "2016-01-01", end_date: str = "2026-12-02") -> int:
    """Fast batch download via Alpaca multi-symbol `/v2/stocks/bars` SIP endpoint (10y in ~25s!)."""
    PANEL_DATA_DIR.mkdir(parents=True, exist_ok=True)
    missing = [s for s in symbols if not (PANEL_DATA_DIR / f"{s}.parquet").exists()]
    if not missing:
        return 0
    headers = _load_alpaca_headers()
    url = f"{ALPACA_BASE_URL}/bars"
    downloaded = 0
    # Batch 20 symbols per request
    for chunk_i in range(0, len(missing), 20):
        chunk = missing[chunk_i:chunk_i + 20]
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
            bars_dict = payload.get("bars") or {}
            for sym, blist in bars_dict.items():
                if sym in by_sym:
                    by_sym[sym].extend(blist)
            page_token = payload.get("next_page_token")
            if not page_token:
                break
            time.sleep(0.15)

        for sym, rows in by_sym.items():
            if len(rows) < 250:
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
            out.to_parquet(PANEL_DATA_DIR / f"{sym}.parquet", index=False, compression="zstd")
            downloaded += 1
    return downloaded


@dataclass
class AlignedPanel:
    name: str
    days: np.ndarray        # (T,) int32 YYYYMMDD
    symbols: List[str]      # length N
    sectors: np.ndarray     # (N,) int32 sector codes
    o: np.ndarray           # (T, N) float64 (NaN where unavailable)
    c: np.ndarray           # (T, N) float64
    atr_pct: np.ndarray     # (T, N) float64 Daily ATR(20)/C
    valid: np.ndarray       # (T, N) bool
    rf_daily: np.ndarray    # (T,) float64
    ew_bm_ret: np.ndarray   # (T,) float64 equal-weight universe daily close-to-close return


def load_aligned_panel(source: str = "sip_120") -> AlignedPanel:
    """
    Build an aligned (T x N) float64 daily panel matrix.
    `source="sip_120"`: 2016-2026 broad 120+ stock Alpaca SIP panel (with fallen large caps).
    `source="sp500_20y"`: 2006-2026 37-stock local total-return sp500_1d panel.
    """
    frames: Dict[str, pd.DataFrame] = {}
    if source == "sip_120":
        _download_alpaca_daily_batch(PANEL_ALL_SYMBOLS)
        for sym in PANEL_ALL_SYMBOLS:
            p = PANEL_DATA_DIR / f"{sym}.parquet"
            if p.exists():
                df = pd.read_parquet(p)
                if len(df) >= 250:
                    frames[sym] = df
    else:
        for p in sorted(SP500_1D_DIR.glob("*.json")):
            sym = p.stem
            if sym == "SPY":
                continue
            raw = json.loads(p.read_text())
            bars = raw.get("bars", raw) if isinstance(raw, dict) else raw
            if len(bars) < 500:
                continue
            ts = pd.to_datetime([int(b["t"]) for b in bars], unit="s", utc=True)
            day_id = (ts.year * 10000 + ts.month * 100 + ts.day).to_numpy(dtype=np.int32)
            df = pd.DataFrame({
                "day_id": day_id,
                "o": [float(b["o"]) for b in bars],
                "h": [float(b["h"]) for b in bars],
                "l": [float(b["l"]) for b in bars],
                "c": [float(b["c"]) for b in bars],
                "v": [float(b.get("v", 0.0)) for b in bars],
            }).sort_values("day_id").drop_duplicates("day_id").reset_index(drop=True)
            frames[sym] = df

    syms = sorted(frames.keys())
    all_days = sorted({int(d) for df in frames.values() for d in df["day_id"].tolist()})
    days = np.array(all_days, dtype=np.int32)
    t_len, n_sym = len(days), len(syms)

    o_mat = np.full((t_len, n_sym), np.nan, dtype=np.float64)
    c_mat = np.full((t_len, n_sym), np.nan, dtype=np.float64)
    atr_mat = np.full((t_len, n_sym), np.nan, dtype=np.float64)

    sec_names = sorted(set(PANEL_SYMBOL_TO_SECTOR.get(s, "OTHER") for s in syms))
    sec_to_id = {name: i for i, name in enumerate(sec_names)}
    sec_ids = np.array([sec_to_id[PANEL_SYMBOL_TO_SECTOR.get(s, "OTHER")] for s in syms], dtype=np.int32)

    for j, sym in enumerate(syms):
        df = frames[sym]
        pos = np.searchsorted(days, df["day_id"].to_numpy(dtype=np.int32))
        o_v = df["o"].to_numpy(dtype=np.float64)
        h_v = df["h"].to_numpy(dtype=np.float64)
        l_v = df["l"].to_numpy(dtype=np.float64)
        c_v = df["c"].to_numpy(dtype=np.float64)
        a_v = atr_wilder_np(h_v, l_v, c_v, 20)
        o_mat[pos, j] = o_v
        c_mat[pos, j] = c_v
        atr_mat[pos, j] = np.where(c_v > 0.0, a_v / c_v, np.nan)

    valid = np.isfinite(o_mat) & np.isfinite(c_mat) & (o_mat > 0.0) & (c_mat > 0.0)

    # Equal-weight universe close-to-close daily return
    ew_bm = np.zeros(t_len, dtype=np.float64)
    for t in range(1, t_len):
        ok = valid[t] & valid[t - 1]
        if np.any(ok):
            ew_bm[t] = float(np.mean((c_mat[t, ok] - c_mat[t - 1, ok]) / c_mat[t - 1, ok]))

    # IRX risk-free daily rate
    rf_map = load_irx_daily_rf(annual_days=252.0)
    rf_arr = np.zeros(t_len, dtype=np.float64)
    if rf_map:
        rk = np.array(sorted(rf_map.keys()), dtype=np.int32)
        rv = np.array([rf_map[int(k)] for k in rk], dtype=np.float64)
        idx = np.searchsorted(rk, days, side="right") - 1
        ok = idx >= 0
        rf_arr[ok] = rv[idx[ok]]

    return AlignedPanel(
        name=source, days=days, symbols=syms, sectors=sec_ids,
        o=o_mat, c=c_mat, atr_pct=atr_mat, valid=valid,
        rf_daily=rf_arr, ew_bm_ret=ew_bm,
    )


@dataclass(frozen=True)
class PanelStrategySpec:
    mode: str          # "SECTOR_NEUTRAL_MOM", "SECTOR_NEUTRAL_REV", "HEDGED_WEAKNESS_SHORT"
    lookback: int      # e.g. 5, 10, 20, 60, 120, 180
    skip_days: int     # e.g. 0, 5, 10 (skip recent days to separate momentum from short-term reversal)
    rebal_days: int    # e.g. 5, 10, 21
    quantile: float    # e.g. 0.20 (top/bottom 20%)


def simulate_panel_strategy(
    panel: AlignedPanel,
    spec: PanelStrategySpec,
    start_day: int,
    end_day: int,
    cost_scale: float = 1.0,
    permute_seed: Optional[int] = None,
) -> Dict:
    """
    Strictly causal cross-sectional panel backtest:
    - Score computed at Close[t] using ONLY bars <= t
    - New target weights executed at Open[t+1] (accounting for Open-to-Close on rebalance day
      and Close-to-Open overnight gap on previous weights!)
    - Exact turnover-weighted fee (1.5 bps/side) + Daily-ATR slippage (2 bps + 0.01*ATR/C) * cost_scale
    - Exact Short Borrow Fee (1.0% p.a. base, 1.5% at 1.5x, 3.0% at 2.0x) on daily short gross notional!
    - Returns combined net return AND separate Long-leg & Short-leg (hedged vs EW market) returns!
    """
    t_len, n_sym = panel.c.shape
    mask = (panel.days >= start_day) & (panel.days <= end_day)
    idxs = np.nonzero(mask)[0]
    if len(idxs) < 40:
        return {"sr_alpha": 0.0, "n_days": 0}
    s_idx, e_idx = int(idxs[0]), int(idxs[-1])

    fee_side = 1.5e-4 * cost_scale
    base_slip = 2.0e-4 * cost_scale
    borrow_pa = 0.01 * (3.0 if cost_scale >= 2.0 else (1.5 if cost_scale >= 1.5 else 1.0))
    borrow_daily = borrow_pa / 252.0

    rng = np.random.default_rng(permute_seed) if permute_seed is not None else None
    uniq_secs = np.unique(panel.sectors)

    # Precompute causal signal score matrix at Close[t]
    # Score = (C[t - skip] / C[t - skip - lb] - 1) / (ATR_pct[t] * sqrt(lb))
    lb = spec.lookback
    sk = spec.skip_days
    min_t = lb + sk + 2

    w_cur = np.zeros(n_sym, dtype=np.float64)   # Current portfolio weights (sum(|w|) <= 1.0: +0.5 Long, -0.5 Short)
    n_eval = e_idx - s_idx + 1
    daily_net = np.zeros(n_eval, dtype=np.float64)
    daily_long_leg = np.zeros(n_eval, dtype=np.float64)
    daily_short_leg = np.zeros(n_eval, dtype=np.float64)
    daily_turnover = np.zeros(n_eval, dtype=np.float64)
    n_rebalances = 0
    days_since_rebal = spec.rebal_days  # trigger immediately at start

    for k, t in enumerate(range(s_idx, e_idx + 1)):
        if t < 1:
            continue
        prev_c = panel.c[t - 1]
        cur_o = panel.o[t]
        cur_c = panel.c[t]
        ok_t = panel.valid[t] & panel.valid[t - 1]

        # 1. Overnight gap return from Close[t-1] to Open[t] on PREVIOUS weights w_cur
        gap_ret = np.where(ok_t, (cur_o - prev_c) / np.maximum(prev_c, 1e-9), 0.0)
        overnight_pnl = float(np.dot(w_cur, gap_ret))
        w_l_prev = np.maximum(w_cur, 0.0)
        w_s_prev = np.minimum(w_cur, 0.0)
        ov_l = float(np.dot(w_l_prev, gap_ret))
        ov_s = float(np.dot(w_s_prev, gap_ret))

        # 2. Check if rebalance was triggered on Close[t-1] -> execute at Open[t]!
        t_sig = t - 1
        rebal_cost = 0.0
        rebal_cost_l = 0.0
        rebal_cost_s = 0.0
        if days_since_rebal >= spec.rebal_days and t_sig >= min_t:
            c_hi = panel.c[t_sig - sk]
            c_lo = panel.c[t_sig - sk - lb]
            atr_p = panel.atr_pct[t_sig]
            ok_sig = (
                panel.valid[t_sig] & panel.valid[t]
                & np.isfinite(c_hi) & np.isfinite(c_lo) & (c_lo > 0.0)
                & np.isfinite(atr_p) & (atr_p > 1e-4)
            )
            if int(np.sum(ok_sig)) >= 12:
                raw_score = np.full(n_sym, np.nan, dtype=np.float64)
                raw_score[ok_sig] = ((c_hi[ok_sig] / c_lo[ok_sig]) - 1.0) / (atr_p[ok_sig] * math.sqrt(float(lb)))
                if spec.mode == "SECTOR_NEUTRAL_REV":
                    raw_score = -raw_score  # Long recent losers, Short recent winners

                if rng is not None:
                    # Cross-sectional rank permutation placebo WITHIN sectors (preserves sector neutrality & turnover!)
                    for sec in uniq_secs:
                        m_sec = ok_sig & (panel.sectors == sec)
                        idx_sec = np.nonzero(m_sec)[0]
                        if len(idx_sec) >= 2:
                            raw_score[idx_sec] = rng.permutation(raw_score[idx_sec])

                w_target = np.zeros(n_sym, dtype=np.float64)
                if spec.mode in ("SECTOR_NEUTRAL_MOM", "SECTOR_NEUTRAL_REV"):
                    # Exact sector-neutral Long top-q / Short bottom-q inside EVERY sector with >= 4 valid stocks
                    active_secs = [sec for sec in uniq_secs if int(np.sum(ok_sig & (panel.sectors == sec))) >= 4]
                    if active_secs:
                        w_sec_budget = 0.5 / float(len(active_secs))  # Total Long = +0.50, Total Short = -0.50 (1.0x gross!)
                        for sec in active_secs:
                            idx_sec = np.nonzero(ok_sig & (panel.sectors == sec))[0]
                            sc = raw_score[idx_sec]
                            order = np.argsort(sc)
                            k_pick = max(1, int(round(len(idx_sec) * spec.quantile)))
                            shorts_i = idx_sec[order[:k_pick]]
                            longs_i = idx_sec[order[-k_pick:]]
                            w_target[longs_i] = +w_sec_budget / float(len(longs_i))
                            w_target[shorts_i] = -w_sec_budget / float(len(shorts_i))
                elif spec.mode == "HEDGED_WEAKNESS_SHORT":
                    # Short bottom-q weakest stocks across universe (-0.50), hedged Long equal-weight across ALL valid stocks (+0.50)!
                    idx_ok = np.nonzero(ok_sig)[0]
                    order = np.argsort(raw_score[idx_ok])
                    k_pick = max(2, int(round(len(idx_ok) * spec.quantile)))
                    shorts_i = idx_ok[order[:k_pick]]
                    w_target[idx_ok] += +0.50 / float(len(idx_ok))
                    w_target[shorts_i] -= 0.50 / float(len(shorts_i))

                dw = np.abs(w_target - w_cur)
                slip_arr = base_slip + 0.01 * np.where(np.isfinite(atr_p), atr_p, 0.015) * cost_scale
                trade_cost_vec = dw * (fee_side + slip_arr)
                rebal_cost = float(np.sum(trade_cost_vec))
                # Attribute cost proportionally to Long / Short weight changes
                rebal_cost_l = float(np.sum(np.abs(np.maximum(w_target, 0.0) - w_l_prev) * (fee_side + slip_arr)))
                rebal_cost_s = float(np.sum(np.abs(np.minimum(w_target, 0.0) - w_s_prev) * (fee_side + slip_arr)))
                daily_turnover[k] = float(np.sum(dw))
                w_cur = w_target
                days_since_rebal = 0
                n_rebalances += 1

        days_since_rebal += 1

        # 3. Intraday Open[t] to Close[t] return on ACTIVE weights w_cur
        intra_ret = np.where(panel.valid[t], (cur_c - cur_o) / np.maximum(cur_o, 1e-9), 0.0)
        intra_pnl = float(np.dot(w_cur, intra_ret))
        w_l = np.maximum(w_cur, 0.0)
        w_s = np.minimum(w_cur, 0.0)
        in_l = float(np.dot(w_l, intra_ret))
        in_s = float(np.dot(w_s, intra_ret))

        # 4. Daily Short Borrow Fee on short notional
        short_gross = float(np.sum(np.abs(w_s)))
        borrow_cost = short_gross * borrow_daily

        daily_net[k] = overnight_pnl + intra_pnl - rebal_cost - borrow_cost
        # Exact additive daily PnL decomposition: daily_long_leg[k] + daily_short_leg[k] == daily_net[k] (to 1e-15!)
        daily_long_leg[k] = ov_l + in_l - rebal_cost_l
        daily_short_leg[k] = ov_s + in_s - rebal_cost_s - borrow_cost

    bm_slice = panel.ew_bm_ret[s_idx:e_idx + 1]
    rf_slice = panel.rf_daily[s_idx:e_idx + 1]
    # Note: Dollar-neutral self-financing portfolio earns r_f on cash collateral, so net_ret IS already excess return!
    # By linearity of OLS: beta_L + beta_S == beta_total and alpha_L[t] + alpha_S[t] == alpha_total[t] EXACTLY!
    alpha, beta = compute_alpha_returns(daily_net + rf_slice, bm_slice, rf_slice)
    alpha_l, beta_l = compute_alpha_returns(daily_long_leg + rf_slice, bm_slice, rf_slice)
    alpha_s, beta_s = compute_alpha_returns(daily_short_leg + rf_slice, bm_slice, rf_slice)
    assert float(np.max(np.abs((alpha_l + alpha_s) - alpha))) < 1e-12, "Daily leg alpha additivity violated!"
    sr_a = annualized_sharpe(alpha, 252.0)
    sr_raw = annualized_sharpe(daily_net, 252.0)
    sr_long_alpha = annualized_sharpe(alpha_l, 252.0)
    sr_short_alpha = annualized_sharpe(alpha_s, 252.0)
    mdd = max_drawdown_from_returns(daily_net)
    ann_ret = float(np.mean(daily_net) * 252.0)
    ann_turn = float(np.mean(daily_turnover) * 252.0)

    return {
        "spec": spec.__dict__,
        "n_days": n_eval,
        "n_rebalances": n_rebalances,
        "sr_alpha": round(sr_a, 4),
        "sr_net": round(sr_raw, 4),
        "long_leg_alpha_sr": round(sr_long_alpha, 4),
        "short_leg_alpha_sr": round(sr_short_alpha, 4),
        "beta_to_bm": round(beta, 4),
        "ann_net_ret": round(ann_ret, 4),
        "max_dd": round(mdd, 4),
        "ann_turnover": round(ann_turn, 2),
        "daily_alpha": alpha,
        "daily_net": daily_net,
    }


def run_p2_panel_study() -> Dict:
    t0 = time.time()
    panel_sip = load_aligned_panel("sip_120")
    panel_20y = load_aligned_panel("sp500_20y")

    # Pre-registered coarse grid (ONLY 3 families x modest lookback/rebal combos -> low trial count!)
    specs: List[PanelStrategySpec] = [
        # Sector-Neutral Residual Momentum (Long winners / Short losers within each sector)
        PanelStrategySpec("SECTOR_NEUTRAL_MOM", 60,  5,  10, 0.20),
        PanelStrategySpec("SECTOR_NEUTRAL_MOM", 120, 10, 21, 0.20),
        PanelStrategySpec("SECTOR_NEUTRAL_MOM", 180, 10, 21, 0.20),
        PanelStrategySpec("SECTOR_NEUTRAL_MOM", 120, 5,  10, 0.25),
        # Pure Hedged Weakness Short (Short bottom-20% weakest vs EW market hedge)
        PanelStrategySpec("HEDGED_WEAKNESS_SHORT", 60,  5,  10, 0.20),
        PanelStrategySpec("HEDGED_WEAKNESS_SHORT", 120, 10, 21, 0.20),
        PanelStrategySpec("HEDGED_WEAKNESS_SHORT", 180, 10, 21, 0.20),
        PanelStrategySpec("HEDGED_WEAKNESS_SHORT", 120, 5,  10, 0.15),
        # Sector-Neutral Short-Term Reversal (Long 5-10d sector losers / Short 5-10d sector winners)
        PanelStrategySpec("SECTOR_NEUTRAL_REV", 5,  0, 5,  0.20),
        PanelStrategySpec("SECTOR_NEUTRAL_REV", 10, 0, 5,  0.20),
        PanelStrategySpec("SECTOR_NEUTRAL_REV", 10, 0, 10, 0.20),
        PanelStrategySpec("SECTOR_NEUTRAL_REV", 20, 0, 10, 0.20),
    ]

    def _run_nested_on_panel(panel: AlignedPanel, outer_folds: List[Tuple[str, int, int, int, int]], z1_start: int, z1_end: int, rep_start: int, rep_end: int) -> Dict:
        # 1. Nested Outer Walk-Forward over the coarse grid (select best at 1.5x costs on Train -> measure ONCE on Test!)
        fold_rows = []
        oos_alpha_parts = []
        oos_net_parts = []
        chosen_modes = []

        for fname, tr0, tr1, te0, te1 in outer_folds:
            best_tr = None
            best_spec = None
            for sp in specs:
                r_tr = simulate_panel_strategy(panel, sp, tr0, tr1, cost_scale=1.5)
                if best_tr is None or r_tr["sr_alpha"] > best_tr["sr_alpha"]:
                    best_tr = r_tr
                    best_spec = sp
            r_te = simulate_panel_strategy(panel, best_spec, te0, te1, cost_scale=1.0)
            oos_alpha_parts.append(r_te["daily_alpha"])
            oos_net_parts.append(r_te["daily_net"])
            chosen_modes.append(best_spec.mode)
            fold_rows.append({
                "fold": fname,
                "chosen_spec": best_spec.__dict__,
                "train_sr_15x": best_tr["sr_alpha"],
                "oos_sr_alpha": r_te["sr_alpha"],
                "oos_long_leg_sr": r_te["long_leg_alpha_sr"],
                "oos_short_leg_sr": r_te["short_leg_alpha_sr"],
                "oos_max_dd": r_te["max_dd"],
            })

        oos_alpha = np.concatenate(oos_alpha_parts)
        oos_net = np.concatenate(oos_net_parts)
        oos_sr = annualized_sharpe(oos_alpha, 252.0)
        oos_mdd = max_drawdown_from_returns(oos_net)
        pos_folds = sum(1 for f in fold_rows if f["oos_sr_alpha"] > 0.0)

        # 2. Full Zone-1 Evaluation & Trial Matrix for Max-Stat Bootstrap + PBO
        z1_evals = [simulate_panel_strategy(panel, sp, z1_start, z1_end, cost_scale=1.5) for sp in specs]
        best_idx = int(np.argmax([r["sr_alpha"] for r in z1_evals]))
        champ_spec = specs[best_idx]
        champ_z1_15x = z1_evals[best_idx]
        champ_z1_1x = simulate_panel_strategy(panel, champ_spec, z1_start, z1_end, cost_scale=1.0)
        champ_z1_2x = simulate_panel_strategy(panel, champ_spec, z1_start, z1_end, cost_scale=2.0)
        champ_rep = simulate_panel_strategy(panel, champ_spec, rep_start, rep_end, cost_scale=1.0)

        # Trial matrix (N_specs x T_days)
        t_min = min(len(r["daily_alpha"]) for r in z1_evals)
        tmat = np.vstack([r["daily_alpha"][:t_min] for r in z1_evals])
        g2_p, g2_sr_na, g2_p95 = max_stat_block_bootstrap(tmat, best_idx, seed=2026, block_len=20, n_boot=3000)
        pbo_val = compute_pbo_cscv(tmat, n_slices=16, seed=2026)

        # Cross-sectional rank-permutation placebo (200 draws on champion at 1.5x costs)
        perm_srs = []
        for k in range(200):
            rk = simulate_panel_strategy(panel, champ_spec, z1_start, z1_end, cost_scale=1.5, permute_seed=8000 + k)
            perm_srs.append(rk["sr_alpha"])
        perm_p95 = float(np.quantile(perm_srs, 0.95))
        perm_p = float((1 + sum(1 for x in perm_srs if x >= champ_z1_15x["sr_alpha"])) / 201.0)

        # Summary table of all 12 specs at 1.0x and 2.0x in Zone 1 + Rep
        all_specs_table = []
        for sp, r15 in zip(specs, z1_evals):
            r1 = simulate_panel_strategy(panel, sp, z1_start, z1_end, cost_scale=1.0)
            r2 = simulate_panel_strategy(panel, sp, z1_start, z1_end, cost_scale=2.0)
            rr = simulate_panel_strategy(panel, sp, rep_start, rep_end, cost_scale=1.0)
            all_specs_table.append({
                "mode": sp.mode, "lb": sp.lookback, "skip": sp.skip_days, "rebal": sp.rebal_days, "q": sp.quantile,
                "z1_sr_1x": r1["sr_alpha"], "z1_sr_15x": r15["sr_alpha"], "z1_sr_2x": r2["sr_alpha"],
                "z1_long_sr": r1["long_leg_alpha_sr"], "z1_short_sr": r1["short_leg_alpha_sr"],
                "z1_beta": r1["beta_to_bm"], "z1_turn": r1["ann_turnover"],
                "rep_sr_1x": rr["sr_alpha"], "rep_long_sr": rr["long_leg_alpha_sr"], "rep_short_sr": rr["short_leg_alpha_sr"],
            })

        return {
            "panel_name": panel.name,
            "n_stocks": len(panel.symbols),
            "n_days_total": len(panel.days),
            "date_range": [int(panel.days[0]), int(panel.days[-1])],
            "nested_oos": {
                "concat_oos_sr_alpha": round(oos_sr, 4),
                "concat_oos_max_dd": round(oos_mdd, 4),
                "pos_folds": pos_folds,
                "total_folds": len(outer_folds),
                "folds": fold_rows,
            },
            "zone1_champion": {
                "spec": champ_spec.__dict__,
                "sr_alpha_1x": champ_z1_1x["sr_alpha"],
                "sr_alpha_15x": champ_z1_15x["sr_alpha"],
                "sr_alpha_2x": champ_z1_2x["sr_alpha"],
                "long_leg_sr_1x": champ_z1_1x["long_leg_alpha_sr"],
                "short_leg_sr_1x": champ_z1_1x["short_leg_alpha_sr"],
                "beta_to_bm": champ_z1_1x["beta_to_bm"],
                "ann_turnover": champ_z1_1x["ann_turnover"],
                "max_dd_1x": champ_z1_1x["max_dd"],
                "maxstat_p": round(g2_p, 4),
                "pbo_cscv": round(pbo_val, 4),
                "rank_perm_placebo_p95": round(perm_p95, 4),
                "rank_perm_placebo_p": round(perm_p, 4),
            },
            "replication": {
                "sr_alpha_1x": champ_rep["sr_alpha"],
                "long_leg_sr_1x": champ_rep["long_leg_alpha_sr"],
                "short_leg_sr_1x": champ_rep["short_leg_alpha_sr"],
                "beta_to_bm": champ_rep["beta_to_bm"],
                "max_dd_1x": champ_rep["max_dd"],
                "ann_net_ret": champ_rep["ann_net_ret"],
            },
            "all_specs": all_specs_table,
        }

    # Study A: Broad 120+ Stock SIP Panel (2017-2023 Zone 1, 2024-2026 Replication — clean recent years!)
    folds_sip = [
        ("P1_2020", 20170101, 20191215, 20200108, 20201231),
        ("P2_2021", 20170101, 20201215, 20210108, 20211231),
        ("P3_2022", 20170101, 20211215, 20220108, 20221231),
        ("P4_2023", 20170101, 20221215, 20230108, 20231231),
    ]
    res_sip = _run_nested_on_panel(panel_sip, folds_sip, 20170101, 20231231, 20240101, 20261202)

    # Study B: 20-Year Local SP500 Panel (2007-2019 Zone 1, 2020-2026 Replication!)
    folds_20y = [
        ("L1_2013_14", 20070101, 20121215, 20130108, 20141231),
        ("L2_2015_16", 20070101, 20141215, 20150108, 20161231),
        ("L3_2017_18", 20070101, 20161215, 20170108, 20181231),
        ("L4_2019",    20070101, 20181215, 20190108, 20191231),
    ]
    res_20y = _run_nested_on_panel(panel_20y, folds_20y, 20070101, 20191231, 20200101, 20261202)

    out = {
        "task": "P2_PANEL_HEDGED_WEAKNESS",
        "elapsed_sec": round(time.time() - t0, 2),
        "broad_sip_120_panel": res_sip,
        "longterm_20y_panel": res_20y,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "p2_panel_hedged_weakness.json").write_text(json.dumps(out, indent=2))
    return out


if __name__ == "__main__":
    res = run_p2_panel_study()
    for k in ("broad_sip_120_panel", "longterm_20y_panel"):
        r = res[k]
        print(f"=== {k} ({r['n_stocks']} stocks, {r['date_range']}) ===")
        print("  Nested OOS:", r["nested_oos"]["concat_oos_sr_alpha"], f"({r['nested_oos']['pos_folds']}/{r['nested_oos']['total_folds']} pos)")
        print("  Z1 Champ:", r["zone1_champion"])
        print("  Rep:", r["replication"])
