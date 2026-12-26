#!/usr/bin/env python3
"""
exp4_btc_funding_carry.py
=========================
Pre-Registered Experiment 4 (PRE_REGISTRATION_EXP1_TO_4.md §4, Opus Audit §4.6):
BTC Spot / Perpetual Futures Funding-Carry (Market-Neutral Delta-1 Basis & Funding Capture).

- Strategy (un-tuned Always-On Primary Baseline):
    50% equity in BTCUSDT Spot Long + 50% equity as USDT margin for BTCUSDT Perpetual Short
    (= 0.50x effective carry notional on total equity -> ~100% rally buffer before liquidation).
    Fixed margin-rebalance trigger when |spot_notional - margin_equity| / total_equity > 15%
    (or effective perp leverage > 1.5x), no parameter tuning.
- Data:
    Binance BTCUSDT Spot daily bars + Binance BTCUSDT Perpetual Futures daily bars
    + complete 8h funding rate history (fapi/v1/fundingRate) from 2019-09-10 to 2026-12-25,
    plus IRX US T-Bill daily risk-free rate.
- Costs:
    Spot 10 bp/side + Perp 5 bp/side on initial entry and every margin rebalance (2x stress test).
- Primary Endpoint (p_4):
    One-sided Newey-West t-test (21 lags) on daily net excess return over US T-Bills:
      H1: mean(r_carry_net - r_f) > 0.
- Mandatory Stress Tests (Secondary):
    Negative funding regimes (2022 bear market), max basis divergence / minimum liquidation
    headroom, counterparty/exchange default haircuts (1%, 2%, 5% p.a.), 2x costs,
    and un-tuned 7-day funding > 0 timing filter comparison.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np
import pandas as pd
import requests

from .config import LAB_DIR, RESULTS_DIR
from .data_loader import load_irx_daily_rf
from .exp2_asset_dna_diagnosis import _newey_west_mean_test
from .metrics import annualized_sharpe, max_drawdown_from_returns

EXP4_DATA_DIR = LAB_DIR / "data" / "exp4_btc_carry"
EXP4_RESULTS_PATH = RESULTS_DIR / "exp4_btc_funding_carry.json"


def _fetch_binance_klines_1d(base_url: str, symbol: str, start_ms: int, end_ms: int, out_path: Path) -> pd.DataFrame:
    if out_path.exists():
        return pd.read_parquet(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows: List[Tuple] = []
    cur = start_ms
    while cur < end_ms:
        r = requests.get(
            base_url,
            params={"symbol": symbol, "interval": "1d", "startTime": cur, "endTime": end_ms, "limit": 1000},
            timeout=20,
        )
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(2.0)
            continue
        r.raise_for_status()
        batch = r.json()
        if not batch:
            break
        for k in batch:
            t_open = int(k[0])
            dt = datetime.fromtimestamp(t_open / 1000.0, tz=timezone.utc)
            day_id = dt.year * 10000 + dt.month * 100 + dt.day
            rows.append((day_id, t_open, float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])))
        last_t = int(batch[-1][0])
        if last_t <= cur:
            break
        cur = last_t + 86400 * 1000
        time.sleep(0.1)
    df = pd.DataFrame(rows, columns=["day_id", "t_ms", "o", "h", "l", "c", "v"])
    df = df.sort_values("day_id").drop_duplicates("day_id", keep="last").reset_index(drop=True)
    df.to_parquet(out_path, index=False, compression="zstd")
    return df


def _fetch_binance_funding_full(symbol: str, start_ms: int, end_ms: int, out_path: Path) -> pd.DataFrame:
    if out_path.exists():
        return pd.read_parquet(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows: List[Tuple] = []
    cur = start_ms
    while cur < end_ms:
        r = requests.get(
            "https://fapi.binance.com/fapi/v1/fundingRate",
            params={"symbol": symbol, "startTime": cur, "endTime": end_ms, "limit": 1000},
            timeout=20,
        )
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(2.0)
            continue
        r.raise_for_status()
        batch = r.json()
        if not batch:
            break
        for item in batch:
            ft = int(item["fundingTime"])
            fr = float(item["fundingRate"])
            dt = datetime.fromtimestamp(ft / 1000.0, tz=timezone.utc)
            day_id = dt.year * 10000 + dt.month * 100 + dt.day
            rows.append((day_id, ft, fr))
        last_t = int(batch[-1]["fundingTime"])
        if last_t <= cur:
            break
        cur = last_t + 1000
        time.sleep(0.1)
    df = pd.DataFrame(rows, columns=["day_id", "funding_ms", "funding_rate"])
    df = df.sort_values("funding_ms").drop_duplicates("funding_ms", keep="last").reset_index(drop=True)
    df.to_parquet(out_path, index=False, compression="zstd")
    return df


def simulate_btc_carry(
    df: pd.DataFrame,
    rf_daily: np.ndarray,
    cost_scale: float = 1.0,
    rebal_drift_thresh: float = 0.15,
    funding_filter_days: int = 0,  # 0 = Always-On (PRIMARY), 7 = secondary causal 7d funding > 0 filter
    counterparty_haircut_pa: float = 0.0,
) -> Dict:
    """
    Exact daily accounting of BTC Spot Long + Perp Short carry (50/50 Spot/Margin capital split):
    - Total equity E = spot_value + margin_cash (starts at 1.0: 0.50 Spot + 0.50 USDT Margin).
    - Delta-neutral short perp quantity q_perp = q_spot (so notional_spot = q * S, notional_perp = q * F).
    - Daily PnL:
        spot_pnl = q * (S_t - S_{t-1})
        perp_pnl = -q * (F_t - F_{t-1})
        funding_pnl = +q * F_t * sum_funding_rate_t  (Short perp RECEIVES positive funding!)
      Note: net_basis_pnl = q * ((S_t - S_{t-1}) - (F_t - F_{t-1})) = exact real mark-to-market basis risk!
    - Margin safety check every day (including intrabar High of Perp!):
        intraday_worst_margin = margin_cash - q * (F_high_t - F_{t-1})
        maint_margin_req = 0.005 * q * F_high_t (0.5% Binance tier-1 maintenance margin)
        headroom = (intraday_worst_margin - maint_margin_req) / (q * F_high_t)
    - Rebalance when |spot_val - margin_cash| / E > rebal_drift_thresh (or effective margin ratio < 0.35):
        Re-center to 50/50 Spot/Margin (transferring/adjusting spot & perp notional, paying Spot 10bp + Perp 5bp * cost_scale).
    """
    n = len(df)
    s_c = df["spot_c"].to_numpy(dtype=np.float64)
    f_c = df["perp_c"].to_numpy(dtype=np.float64)
    f_h = df["perp_h"].to_numpy(dtype=np.float64)
    fr_day = df["funding_day"].to_numpy(dtype=np.float64)
    days = df["day_id"].to_numpy(dtype=np.int32)

    spot_fee = 10.0e-4 * cost_scale
    perp_fee = 5.0e-4 * cost_scale
    haircut_d = counterparty_haircut_pa / 365.0

    # Causal 7-day rolling funding average (for secondary filter mode)
    fr_roll = pd.Series(fr_day).rolling(max(1, funding_filter_days), min_periods=max(1, funding_filter_days)).mean().to_numpy(dtype=np.float64)

    equity = 1.0
    in_pos = False
    q = 0.0               # BTC quantity held Long Spot & Short Perp
    margin_cash = 1.0     # USDT cash / futures margin
    spot_val = 0.0

    daily_ret = np.zeros(n, dtype=np.float64)
    daily_funding = np.zeros(n, dtype=np.float64)
    daily_basis = np.zeros(n, dtype=np.float64)
    daily_cost = np.zeros(n, dtype=np.float64)
    min_liq_headroom = 1.0
    max_perp_lev = 0.0
    liquidated = False
    n_rebalances = 0
    n_entries = 0
    days_invested = 0

    for t in range(n):
        prev_eq = equity
        cost_t = 0.0
        fund_t = 0.0
        basis_t = 0.0

        # 1. Mark-to-market existing position from t-1 -> t
        if in_pos and t >= 1:
            # Check intrabar liquidation headroom on Perp High
            worst_margin = margin_cash - q * (f_h[t] - f_c[t - 1])
            notional_h = q * f_h[t]
            maint_req = 0.005 * notional_h
            headroom = (worst_margin - maint_req) / max(notional_h, 1e-9)
            if headroom < min_liq_headroom:
                min_liq_headroom = headroom
            if worst_margin <= maint_req:
                liquidated = True

            spot_pnl = q * (s_c[t] - s_c[t - 1])
            perp_pnl = -q * (f_c[t] - f_c[t - 1])
            fund_t = q * f_c[t] * fr_day[t]
            basis_t = spot_pnl + perp_pnl

            spot_val = q * s_c[t]
            margin_cash = margin_cash + perp_pnl + fund_t
            equity = spot_val + margin_cash
            if equity > 0 and margin_cash > 0:
                lev_t = (q * f_c[t]) / margin_cash
                if lev_t > max_perp_lev:
                    max_perp_lev = lev_t
            days_invested += 1
        elif not in_pos:
            # Idle capital earns US T-Bill rate r_f
            margin_cash = margin_cash * (1.0 + rf_daily[t])
            equity = margin_cash

        # 2. Causal decision at Close[t] (using funding history strictly <= t)
        want_pos = True
        if funding_filter_days > 0:
            want_pos = bool(t >= funding_filter_days and math.isfinite(fr_roll[t]) and fr_roll[t] > 0.0)

        if want_pos and not in_pos:
            # Enter 50/50 Spot Long + Perp Short
            target_notional = 0.50 * equity
            q = target_notional / s_c[t]
            cost_t = target_notional * spot_fee + (q * f_c[t]) * perp_fee
            equity -= cost_t
            target_notional = 0.50 * equity
            q = target_notional / s_c[t]
            spot_val = q * s_c[t]
            margin_cash = equity - spot_val
            in_pos = True
            n_entries += 1
        elif (not want_pos) and in_pos:
            # Exit both legs to cash
            cost_t = (q * s_c[t]) * spot_fee + (q * f_c[t]) * perp_fee
            equity -= cost_t
            q = 0.0
            spot_val = 0.0
            margin_cash = equity
            in_pos = False
            n_entries += 1
        elif in_pos:
            # Check margin drift rebalance trigger
            drift = abs(spot_val - margin_cash) / max(equity, 1e-9)
            cur_lev = (q * f_c[t]) / max(margin_cash, 1e-9)
            if drift > rebal_drift_thresh or cur_lev > 1.50:
                target_notional = 0.50 * equity
                new_q = target_notional / s_c[t]
                dq = abs(new_q - q)
                cost_t = (dq * s_c[t]) * spot_fee + (dq * f_c[t]) * perp_fee
                equity -= cost_t
                q = (0.50 * equity) / s_c[t]
                spot_val = q * s_c[t]
                margin_cash = equity - spot_val
                n_rebalances += 1

        # Apply optional counterparty risk haircut (annualized reserve/insurance cost)
        if in_pos and haircut_d > 0.0:
            hc = equity * haircut_d
            equity -= hc
            margin_cash -= hc
            cost_t += hc

        daily_ret[t] = (equity / max(prev_eq, 1e-9)) - 1.0
        daily_funding[t] = fund_t / max(prev_eq, 1e-9)
        daily_basis[t] = basis_t / max(prev_eq, 1e-9)
        daily_cost[t] = cost_t / max(prev_eq, 1e-9)

    exc_ret = daily_ret - rf_daily
    nw = _newey_west_mean_test(exc_ret, maxlags=21, annual_days=365.0)

    # Calendar year breakdown
    yrs = days // 10000
    cal_years: Dict[str, Dict] = {}
    for yr in sorted(set(int(y) for y in yrs)):
        m = yrs == yr
        if int(np.sum(m)) < 20:
            continue
        cal_years[str(yr)] = {
            "n_days": int(np.sum(m)),
            "ann_net_ret": round(float(np.mean(daily_ret[m]) * 365.0), 5),
            "ann_rf": round(float(np.mean(rf_daily[m]) * 365.0), 5),
            "ann_excess_ret": round(float(np.mean(exc_ret[m]) * 365.0), 5),
            "ann_funding_contrib": round(float(np.mean(daily_funding[m]) * 365.0), 5),
            "ann_basis_contrib": round(float(np.mean(daily_basis[m]) * 365.0), 5),
            "ann_cost": round(float(np.mean(daily_cost[m]) * 365.0), 5),
            "max_dd": round(max_drawdown_from_returns(daily_ret[m]), 4),
        }

    # Basis statistics
    basis_pct = (f_c - s_c) / s_c
    return {
        "n_days": n,
        "start_day": int(days[0]),
        "end_day": int(days[-1]),
        "days_invested_frac": round(days_invested / max(n, 1), 4),
        "n_entries_exits": n_entries,
        "n_margin_rebalances": n_rebalances,
        "ann_net_ret": round(float(np.mean(daily_ret) * 365.0), 5),
        "ann_rf": round(float(np.mean(rf_daily) * 365.0), 5),
        "ann_excess_over_tbills": round(nw["mean_ann"], 5),
        "se_excess_ann": round(nw["se_ann"], 5),
        "t_nw": round(nw["t_nw"], 4),
        "p_one_sided": round(nw["p_one_sided"], 8),
        "sr_excess": round(annualized_sharpe(exc_ret, 365.0), 4),
        "ann_vol_excess": round(float(np.std(exc_ret, ddof=1) * math.sqrt(365.0)), 5),
        "max_dd_total": round(max_drawdown_from_returns(daily_ret), 4),
        "max_dd_excess": round(max_drawdown_from_returns(exc_ret), 4),
        "ann_funding_gross": round(float(np.mean(daily_funding) * 365.0), 5),
        "ann_basis_mtm": round(float(np.mean(daily_basis) * 365.0), 5),
        "ann_costs": round(float(np.mean(daily_cost) * 365.0), 5),
        "risk_metrics": {
            "liquidated": liquidated,
            "min_intraday_liq_headroom": round(min_liq_headroom, 4),
            "max_perp_effective_lev": round(max_perp_lev, 3),
            "max_positive_basis_pct": round(float(np.max(basis_pct)), 5),
            "min_negative_basis_pct": round(float(np.min(basis_pct)), 5),
            "frac_days_negative_funding": round(float(np.mean(fr_day < 0.0)), 4),
            "worst_30d_funding_ann": round(float(pd.Series(fr_day).rolling(30).mean().min() * 365.0), 5),
        },
        "calendar_years": cal_years,
    }


def main() -> Dict:
    t0 = time.time()
    start_ms = int(datetime(2019, 9, 10, tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = int(datetime(2026, 12, 26, tzinfo=timezone.utc).timestamp() * 1000)

    print("[Exp4] Fetching Binance BTCUSDT Spot 1d, Perp 1d, and full 8h Funding history...")
    df_spot = _fetch_binance_klines_1d("https://api.binance.com/api/v3/klines", "BTCUSDT", start_ms, end_ms, EXP4_DATA_DIR / "btc_spot_1d.parquet")
    df_perp = _fetch_binance_klines_1d("https://fapi.binance.com/fapi/v1/klines", "BTCUSDT", start_ms, end_ms, EXP4_DATA_DIR / "btc_perp_1d.parquet")
    df_fund = _fetch_binance_funding_full("BTCUSDT", start_ms, end_ms, EXP4_DATA_DIR / "btc_funding_8h.parquet")

    # Aggregate 8h funding rates by UTC day_id
    fund_daily = df_fund.groupby("day_id", as_index=False)["funding_rate"].sum().rename(columns={"funding_rate": "funding_day"})

    merged = (
        df_spot[["day_id", "o", "h", "l", "c"]].rename(columns={"o": "spot_o", "h": "spot_h", "l": "spot_l", "c": "spot_c"})
        .merge(
            df_perp[["day_id", "o", "h", "l", "c"]].rename(columns={"o": "perp_o", "h": "perp_h", "l": "perp_l", "c": "perp_c"}),
            on="day_id", how="inner",
        )
        .merge(fund_daily, on="day_id", how="left")
        .sort_values("day_id")
        .reset_index(drop=True)
    )
    merged["funding_day"] = merged["funding_day"].fillna(0.0)
    # Exclude partial today bar if present (keep <= 20261225)
    merged = merged[merged["day_id"] <= 20261225].reset_index(drop=True)

    # Align IRX US T-Bill rate (daily on 365-day basis)
    rf_map = load_irx_daily_rf(annual_days=365.0)
    days = merged["day_id"].to_numpy(dtype=np.int32)
    rf_arr = np.zeros(len(days), dtype=np.float64)
    if rf_map:
        rk = np.array(sorted(rf_map.keys()), dtype=np.int32)
        rv = np.array([rf_map[int(k)] for k in rk], dtype=np.float64)
        idx = np.searchsorted(rk, days, side="right") - 1
        ok = idx >= 0
        rf_arr[ok] = rv[idx[ok]]

    # Primary: Always-On 50/50 Carry (1x costs)
    res_prim = simulate_btc_carry(merged, rf_arr, cost_scale=1.0, funding_filter_days=0)
    res_2x = simulate_btc_carry(merged, rf_arr, cost_scale=2.0, funding_filter_days=0)
    res_hc1 = simulate_btc_carry(merged, rf_arr, cost_scale=1.0, counterparty_haircut_pa=0.01)
    res_hc2 = simulate_btc_carry(merged, rf_arr, cost_scale=1.0, counterparty_haircut_pa=0.02)
    res_hc5 = simulate_btc_carry(merged, rf_arr, cost_scale=1.0, counterparty_haircut_pa=0.05)
    res_filt7 = simulate_btc_carry(merged, rf_arr, cost_scale=1.0, funding_filter_days=7)

    p4 = res_prim["p_one_sided"]
    report = {
        "experiment": "EXP4_BTC_FUNDING_CARRY",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "provenance": {
            "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16],
            "spot_bars": len(df_spot),
            "perp_bars": len(df_perp),
            "funding_events_8h": len(df_fund),
            "merged_days": len(merged),
            "nw_maxlags": 21,
        },
        "elapsed_sec": round(time.time() - t0, 2),
        "p_4": p4,
        "holm_preliminary": (
            "PASS_IMMEDIATE_HOLM_1.25PCT" if p4 <= 0.0125
            else ("FAIL_IMMEDIATE_GT_5PCT" if p4 > 0.05 else "PENDING_HOLM_AFTER_EXP4")
        ),
        "primary_always_on_1x": res_prim,
        "stress_2x_costs": res_2x,
        "stress_counterparty_haircuts": {
            "haircut_1pct_pa": {k: res_hc1[k] for k in ("ann_net_ret", "ann_excess_over_tbills", "t_nw", "p_one_sided", "sr_excess", "max_dd_total")},
            "haircut_2pct_pa": {k: res_hc2[k] for k in ("ann_net_ret", "ann_excess_over_tbills", "t_nw", "p_one_sided", "sr_excess", "max_dd_total")},
            "haircut_5pct_pa": {k: res_hc5[k] for k in ("ann_net_ret", "ann_excess_over_tbills", "t_nw", "p_one_sided", "sr_excess", "max_dd_total")},
        },
        "secondary_7d_funding_filter": res_filt7,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    EXP4_RESULTS_PATH.write_text(json.dumps(report, indent=2))
    print(json.dumps({
        "elapsed_sec": report["elapsed_sec"],
        "p_4": p4,
        "holm_preliminary": report["holm_preliminary"],
        "primary_1x": {k: res_prim[k] for k in ("start_day", "end_day", "n_days", "ann_net_ret", "ann_rf", "ann_excess_over_tbills", "t_nw", "p_one_sided", "sr_excess", "max_dd_total", "ann_funding_gross", "ann_basis_mtm", "ann_costs", "n_margin_rebalances", "risk_metrics", "calendar_years")},
        "stress_2x": {k: res_2x[k] for k in ("ann_excess_over_tbills", "t_nw", "p_one_sided", "sr_excess", "ann_costs")},
        "haircuts": report["stress_counterparty_haircuts"],
        "secondary_7d_filter": {k: res_filt7[k] for k in ("days_invested_frac", "n_entries_exits", "ann_net_ret", "ann_excess_over_tbills", "t_nw", "p_one_sided", "sr_excess", "max_dd_total")},
    }, indent=2))
    return report


if __name__ == "__main__":
    main()
