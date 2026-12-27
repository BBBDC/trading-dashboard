#!/usr/bin/env python3
"""
hl_stage0_reality_check.py
==========================
Stage 0 (H-B): Hyperliquid Native Reality Check (Read-Only Diagnostic — NO Alpha Claim!).
Per OPUS_AUDIT_HYPERLIQUID_ROADMAP.md §4 (Stufe 0):
1. Downloads & caches native Hyperliquid public API (`https://api.hyperliquid.xyz/info`)
   candles (`1d`, `8h`) and COMPLETE paginated `1h` fundingHistory (`2023-05-12..2026-12-26`)
   for BTC, ETH, BNB, XRP, SOL into `strategy_evo_lab/data/hl_native/`.
2. Verifies pre-May-2023 candle volume, API limits, exact funding start dates & coverage %.
3. Replays TWO frozen systems UNCHANGED on native Hyperliquid candles + exact HL 1h funding
   + Hyperliquid fees (4.5 bp Taker + ATR slip + 5 bp stop extra; 2x stress; descriptive 1.5 bp Maker):
   - `F01_DONCHIAN_1D` (exact genome `FROZEN_F01_1D` via `engine.simulate_bundle` read-only)
   - `BL_WMA233_Trend` (`8h`, exact rule from `backtest_audit/shadow_wma233_8h.py`, max 2 same-dir cap)
   comparing against `config.py`'s flat 1 bp/8h Round 1/2 Long funding assumption.
4. Reports **5 Majors** AND **BTC + ETH only** separately, plus Long vs Short leg attribution
   and exact daily return correlation rho(F01_1D, WMA233_8h).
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

from .config import (
    CostModel,
    DEFAULT_MAX_NOTIONAL_FRAC,
    DEFAULT_RISK_PER_TRADE,
    LAB_DIR,
    PARQUET_LAKE_DIR,
    RESULTS_DIR,
    get_cost_model,
    utc_ts,
)
from .data_loader import AssetBars, MarketBundle, _compute_calendar_fields, _hash_assets, load_irx_daily_rf
from .engine import TradeRecord, simulate_bundle
from .indicators import atr_wilder_np
from .metrics import annualized_sharpe, compute_alpha_returns, max_drawdown_from_returns
from .p1_crypto_breadth import FROZEN_F01_1D
from .strategies import FeatureCache, build_filtered_signals

HL_INFO_URL = "https://api.hyperliquid.xyz/info"
HL_NATIVE_DIR = LAB_DIR / "data" / "hl_native"
STAGE0_RESULTS_PATH = RESULTS_DIR / "hl_stage0_reality_check.json"

HL_MAJORS = ["BTC", "ETH", "BNB", "XRP", "SOL"]
COIN_TO_USDT = {c: f"{c}USDT" for c in HL_MAJORS}
EVAL_START_STR = "2023-05-13"
EVAL_END_STR = "2026-12-26"
COMMON_ALL5_START_STR = "2023-06-19"  # XRP native HL funding starts 2023-06-18


def _hl_post(payload: Dict, retries: int = 5) -> object:
    for attempt in range(retries):
        try:
            r = requests.post(HL_INFO_URL, json=payload, timeout=25)
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(1.5 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        except Exception as exc:
            if attempt == retries - 1:
                raise RuntimeError(f"Hyperliquid API failed for {payload.get('type')}: {exc}") from exc
            time.sleep(1.5 * (attempt + 1))
    return []


def fetch_hl_candles(coin: str, interval: str, start_ms: int, end_ms: int) -> pd.DataFrame:
    out_path = HL_NATIVE_DIR / f"{coin}_{interval}_candles.parquet"
    if out_path.exists():
        return pd.read_parquet(out_path)
    HL_NATIVE_DIR.mkdir(parents=True, exist_ok=True)
    raw = _hl_post({
        "type": "candleSnapshot",
        "req": {"coin": coin, "interval": interval, "startTime": start_ms, "endTime": end_ms},
    })
    assert isinstance(raw, list) and len(raw) > 0, f"No candles for {coin} {interval}"
    rows = [
        (int(b["t"]) // 1000, int(b["T"]) // 1000 + 1, float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"]), float(b["v"]))
        for b in raw
    ]
    df = pd.DataFrame(rows, columns=["t_open", "t_close", "o", "h", "l", "c", "v"])
    df = df.sort_values("t_open").drop_duplicates("t_open", keep="last").reset_index(drop=True)
    # Keep strictly closed bars <= end_ms//1000
    now_s = int(datetime.now(timezone.utc).timestamp())
    df = df[df["t_close"] <= min(now_s, end_ms // 1000 + 86400)].reset_index(drop=True)
    df.to_parquet(out_path, index=False, compression="zstd")
    time.sleep(0.15)
    return df


def fetch_hl_funding_full(coin: str, start_ms: int, end_ms: int) -> pd.DataFrame:
    out_path = HL_NATIVE_DIR / f"{coin}_funding_1h.parquet"
    if out_path.exists():
        return pd.read_parquet(out_path)
    HL_NATIVE_DIR.mkdir(parents=True, exist_ok=True)
    rows: List[Tuple[int, float, float]] = []
    cur = start_ms
    pages = 0
    while cur < end_ms:
        batch = _hl_post({"type": "fundingHistory", "coin": coin, "startTime": cur})
        pages += 1
        if not isinstance(batch, list) or not batch:
            break
        for item in batch:
            ft_ms = int(item["time"])
            if ft_ms > end_ms:
                continue
            rows.append((ft_ms // 1000, float(item["fundingRate"]), float(item.get("premium", 0.0))))
        last_ms = int(batch[-1]["time"])
        if last_ms <= cur or last_ms >= end_ms or len(batch) < 500:
            break
        cur = last_ms + 1
        time.sleep(0.12)
    df = pd.DataFrame(rows, columns=["t_sec", "funding_rate", "premium"])
    df = df.sort_values("t_sec").drop_duplicates("t_sec", keep="last").reset_index(drop=True)
    df.to_parquet(out_path, index=False, compression="zstd")
    print(f"  [HL Funding] {coin}: {len(df)} records in {pages} pages")
    return df


def _exact_funding_sum(fund_t: np.ndarray, fund_cum: np.ndarray, t0: int, t1: int) -> float:
    """Sum of hourly HL funding rates in (t0, t1]. Positive rate = Long pays, Short receives."""
    if t1 <= t0 or len(fund_t) == 0:
        return 0.0
    i0 = int(np.searchsorted(fund_t, t0, side="right"))
    i1 = int(np.searchsorted(fund_t, t1, side="right"))
    if i1 <= i0:
        return 0.0
    return float(fund_cum[i1] - fund_cum[i0])


def _hl_asset_bars(coin: str, df_1d: pd.DataFrame) -> AssetBars:
    t_open = df_1d["t_open"].to_numpy(dtype=np.int64)
    t_close = t_open + 86400
    o = df_1d["o"].to_numpy(dtype=np.float64)
    h = df_1d["h"].to_numpy(dtype=np.float64)
    l = df_1d["l"].to_numpy(dtype=np.float64)
    c = df_1d["c"].to_numpy(dtype=np.float64)
    v = df_1d["v"].to_numpy(dtype=np.float64)
    datr = atr_wilder_np(h, l, c, 20)
    day_id, mod = _compute_calendar_fields(t_open, "CRYPTO")
    return AssetBars(
        symbol=COIN_TO_USDT[coin], asset_class="CRYPTO", tf="1d",
        t_open=t_open, t_close=t_close, o=o, h=h, l=l, c=c, v=v,
        n_min=np.full(len(c), 1440, dtype=np.int32),
        is_stub=np.zeros(len(c), dtype=bool),
        daily_atr20=datr, day_id=day_id, minute_of_day=mod,
    )


def _eval_f01_on_hl(
    bundle: MarketBundle,
    fund_arrays: Dict[str, Tuple[np.ndarray, np.ndarray]],
    eval_start_ts: int,
    eval_end_ts: int,
    fee_bps_side: float,
    slip_scale: float,
    use_flat_1bp8h: bool = False,
    subset_syms: Optional[List[str]] = None,
    coin_first_fund_ts: Optional[Dict[str, int]] = None,
) -> Dict:
    """
    Runs FROZEN_F01_1D via engine.simulate_bundle with zero carry inside kernel,
    then applies EXACT native Hyperliquid hourly funding per trade and builds daily return vector!
    """
    if subset_syms is not None:
        sub_assets = {s: bundle.assets[s] for s in subset_syms if s in bundle.assets}
        w = {s: 1.0 / len(sub_assets) for s in sub_assets}
        b_use = MarketBundle(
            bundle_id=f"{bundle.bundle_id}_{len(sub_assets)}",
            asset_class="CRYPTO", tf="1d", assets=sub_assets, weights=w,
            rf_daily=bundle.rf_daily, max_ts_enforced=bundle.max_ts_enforced,
            data_sha256=_hash_assets(sub_assets),
        )
    else:
        b_use = bundle

    fc = {s: FeatureCache(ab) for s, ab in b_use.assets.items()}
    sigs = {}
    for s, cache in fc.items():
        e_sig, x_sig, _ = build_filtered_signals(
            cache, FROZEN_F01_1D.family, FROZEN_F01_1D.p1, FROZEN_F01_1D.p2, FROZEN_F01_1D.filters
        )
        sigs[s] = (e_sig, x_sig)

    cm = CostModel(
        name=f"hl_fee{fee_bps_side}_slip{slip_scale}",
        fee_bps_per_side=fee_bps_side,
        base_slip_bps_per_side=3.0 * slip_scale,
        atr_slip_coeff=0.01 * slip_scale,
        stop_extra_bps=5.0 * slip_scale,
        long_carry_bps_per_8h=1.0 if use_flat_1bp8h else 0.0,
        short_carry_bps_per_8h=0.0,
        short_borrow_pa=0.0,
        cost_scale=1.0,
    )
    sim = simulate_bundle(
        bundle=b_use, signals_by_sym=sigs, cost_model=cm,
        sl_atr_mult=FROZEN_F01_1D.sl_atr_mult,
        exit_mode=FROZEN_F01_1D.exit_mode,
        exit_param=FROZEN_F01_1D.exit_param,
        max_hold=FROZEN_F01_1D.max_hold_bars("1d"),
        eval_start_ts=eval_start_ts, eval_end_ts=eval_end_ts,
        risk_per_trade=DEFAULT_RISK_PER_TRADE,
        max_notional_frac=DEFAULT_MAX_NOTIONAL_FRAC,
    )

    # Apply EXACT Hyperliquid hourly funding on each executed trade (zero-carry kernel)
    # Build daily date index for exact daily funding attribution
    days = sim.days
    n_days = len(days)
    day_to_pos = {int(d): i for i, d in enumerate(days.tolist())}
    n_assets = len(b_use.assets)
    daily_funding_pnl = np.zeros(n_days, dtype=np.float64)
    daily_net_exact = sim.daily_net_ret.copy()

    tot_gross_notional_pnl = 0.0
    tot_fee_drag = 0.0
    tot_fund_drag = 0.0
    long_fund_drag = 0.0
    short_fund_credit = 0.0
    long_net_r = []
    short_net_r = []
    all_net_r = []
    all_net_ret_port = []
    n_trades_used = 0
    n_trades_skipped_prefund = 0

    for tr in sim.trades_executed:
        # Exact portfolio notional weight used by engine.py (NOT divided by n_assets!)
        w_not = tr.notional_weight if tr.notional_weight > 0.0 else min(DEFAULT_MAX_NOTIONAL_FRAC, DEFAULT_RISK_PER_TRADE / max(tr.init_risk_frac, 1e-6))
        if not use_flat_1bp8h:
            f_start = coin_first_fund_ts.get(tr.symbol, 0) if coin_first_fund_ts else 0
            if tr.entry_ts < f_start:
                # Only count trades with full HL funding coverage
                n_trades_skipped_prefund += 1
                continue
            ft, fc_arr = fund_arrays[tr.symbol]
            f_sum = _exact_funding_sum(ft, fc_arr, tr.entry_ts, tr.exit_ts)
            # Positive rate: Long PAYS (cost > 0), Short RECEIVES (cost < 0)
            fund_cost_not = float(tr.direction) * f_sum
            # Subtract funding from daily series on the trade's active days evenly (or exact UTC day!)
            i0 = int(np.searchsorted(ft, tr.entry_ts, side="right"))
            i1 = int(np.searchsorted(ft, tr.exit_ts, side="right"))
            if i1 > i0:
                for k_f in range(i0, i1):
                    dt_f = datetime.fromtimestamp(int(ft[k_f]), tz=timezone.utc)
                    did = dt_f.year * 10000 + dt_f.month * 100 + dt_f.day
                    pos = day_to_pos.get(did)
                    if pos is not None:
                        rate_k = float(fc_arr[k_f + 1] - fc_arr[k_f])
                        daily_funding_pnl[pos] -= w_not * float(tr.direction) * rate_k
            if tr.direction == 1:
                long_fund_drag += w_not * fund_cost_not
            else:
                short_fund_credit += -w_not * fund_cost_not
        else:
            fund_cost_not = tr.carry_cost_frac
            if tr.direction == 1:
                long_fund_drag += w_not * fund_cost_not
            else:
                short_fund_credit += -w_not * fund_cost_not

        net_ret_adj = tr.net_ret - (fund_cost_not - tr.carry_cost_frac)
        net_r_adj = net_ret_adj / max(tr.init_risk_frac, 1e-6)
        tot_gross_notional_pnl += w_not * tr.gross_ret
        tot_fee_drag += w_not * tr.fee_cost_frac
        tot_fund_drag += w_not * fund_cost_not
        all_net_r.append(net_r_adj)
        all_net_ret_port.append(w_not * net_ret_adj)
        if tr.direction == 1:
            long_net_r.append(net_r_adj)
        else:
            short_net_r.append(net_r_adj)
        n_trades_used += 1

    if not use_flat_1bp8h:
        daily_net_exact = sim.daily_net_ret + daily_funding_pnl

    # Hard accounting parity check: sum(daily_net_exact) MUST match sum(w_not * net_ret_adj)!
    sum_daily = float(np.sum(daily_net_exact))
    sum_trades = float(np.sum(all_net_ret_port))
    parity_diff = abs(sum_daily - sum_trades)
    assert parity_diff < 1e-3, f"F01 HL accounting parity mismatch: daily={sum_daily:.6f} vs trades={sum_trades:.6f} (diff={parity_diff:.6f})"

    # Compute alpha vs BTC (if available) and vs bundle EW benchmark
    btc_bm = bundle.assets["BTCUSDT"]
    btc_ret_map = {}
    for i in range(1, len(btc_bm.c)):
        btc_ret_map[int(btc_bm.day_id[i])] = float((btc_bm.c[i] - btc_bm.c[i - 1]) / btc_bm.c[i - 1])
    btc_daily = np.array([btc_ret_map.get(int(d), 0.0) for d in days], dtype=np.float64)

    alpha_btc, beta_btc = compute_alpha_returns(daily_net_exact + sim.daily_rf_ret, btc_daily, sim.daily_rf_ret)
    alpha_ew, beta_ew = compute_alpha_returns(daily_net_exact + sim.daily_rf_ret, sim.daily_bm_ret, sim.daily_rf_ret)

    ann_net = float(np.mean(daily_net_exact) * 365.0)
    ann_vol = float(np.std(daily_net_exact, ddof=1) * math.sqrt(365.0)) if n_days > 2 else 0.0
    yrs = max(n_days / 365.0, 0.1)

    return {
        "n_days": n_days,
        "days": days,
        "daily_net": daily_net_exact,
        "n_trades": n_trades_used,
        "n_trades_skipped_prefund": n_trades_skipped_prefund,
        "ann_net_ret": round(ann_net, 5),
        "ann_vol": round(ann_vol, 5),
        "sr_net": round(annualized_sharpe(daily_net_exact, 365.0), 4),
        "sr_alpha_btc": round(annualized_sharpe(alpha_btc, 365.0), 4),
        "beta_btc": round(beta_btc, 4),
        "sr_alpha_ew": round(annualized_sharpe(alpha_ew, 365.0), 4),
        "beta_ew": round(beta_ew, 4),
        "max_dd": round(max_drawdown_from_returns(daily_net_exact), 4),
        "mean_r": round(float(np.mean(all_net_r)) if all_net_r else 0.0, 4),
        "total_r": round(float(np.sum(all_net_r)), 2),
        "long_trades": len(long_net_r),
        "long_mean_r": round(float(np.mean(long_net_r)) if long_net_r else 0.0, 4),
        "long_total_r": round(float(np.sum(long_net_r)), 2),
        "short_trades": len(short_net_r),
        "short_mean_r": round(float(np.mean(short_net_r)) if short_net_r else 0.0, 4),
        "short_total_r": round(float(np.sum(short_net_r)), 2),
        "ann_decomp_port_pct": {
            "gross_price_pnl_pct": round((tot_gross_notional_pnl / yrs) * 100.0, 3),
            "fee_drag_pct": round((tot_fee_drag / yrs) * 100.0, 3),
            "net_funding_cost_pct": round((tot_fund_drag / yrs) * 100.0, 3),
            "long_funding_paid_pct": round((long_fund_drag / yrs) * 100.0, 3),
            "short_funding_received_pct": round((short_fund_credit / yrs) * 100.0, 3),
            "parity_diff_daily_vs_trades": round(parity_diff, 8),
        },
        "funding_note": "Note: engine.py embeds entry/exit slippage inside gross_ret; fee_drag_pct shows explicit fee only. w_not matches engine.py tr.notional_weight exactly (0.5% risk per trade).",
    }


def _wma_np(arr: np.ndarray, length: int = 233) -> np.ndarray:
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < length:
        return out
    w = np.arange(1, length + 1, dtype=np.float64)
    denom = float(length * (length + 1) / 2.0)
    for i in range(length - 1, n):
        out[i] = float(np.dot(arr[i - length + 1:i + 1], w)) / denom
    return out


def _eval_wma233_8h_on_hl(
    hl_8h_by_coin: Dict[str, pd.DataFrame],
    fund_arrays: Dict[str, Tuple[np.ndarray, np.ndarray]],
    eval_start_ts: int,
    eval_end_ts: int,
    fee_bps_side: float,
    slip_scale: float,
    coins: List[str],
    max_same_dir: int = 2,
    risk_per_trade: float = 0.01,
) -> Dict:
    """
    Exact replication of `backtest_audit/shadow_wma233_8h.py` (BL_WMA233_Trend 8h):
    - Prepends Binance spot 8h bars STRICTLY < 2023-01-01 solely for WMA(233) & ATR(14) warm-up!
    - Signal: Close[t] crosses WMA233[t] -> Entry at Open[t+1] (or conservative slippage-adjusted Open).
    - SL = 2*ATR14, TP1 = +1.5R (50% closed + BE), Trailing = 2*ATR14 after TP1, TP2 = +3.0R.
    - SL checked before TP, gap-aware fills (min(O, SL) / max(O, SL)).
    - Exact native Hyperliquid hourly funding credited/debited bar-by-bar!
    - Portfolio cap: max_same_dir concurrent trades in same direction across `coins`.
    """
    # Build aligned chronological timeline of 8h bars per coin
    prepared: Dict[str, Dict] = {}
    all_bar_ts = set()
    for coin in coins:
        sym = COIN_TO_USDT[coin]
        df_bin = pd.read_parquet(PARQUET_LAKE_DIR / "8h" / sym / "data.parquet")
        df_bin = df_bin[df_bin["t"] < utc_ts("2023-01-01")][["t", "o", "h", "l", "c", "v"]].rename(columns={"t": "t_open"})
        df_bin["t_close"] = df_bin["t_open"] + 28800
        df_hl = hl_8h_by_coin[coin][["t_open", "t_close", "o", "h", "l", "c", "v"]].copy()
        df_all = pd.concat([df_bin, df_hl], ignore_index=True).sort_values("t_open").drop_duplicates("t_open", keep="last").reset_index(drop=True)

        o = df_all["o"].to_numpy(dtype=np.float64)
        h = df_all["h"].to_numpy(dtype=np.float64)
        l = df_all["l"].to_numpy(dtype=np.float64)
        c = df_all["c"].to_numpy(dtype=np.float64)
        t_o = df_all["t_open"].to_numpy(dtype=np.int64)
        t_c = df_all["t_close"].to_numpy(dtype=np.int64)
        wma = _wma_np(c, 233)
        atr14 = atr_wilder_np(h, l, c, 14)

        sig = np.zeros(len(c), dtype=np.int8)
        for i in range(234, len(c)):
            if math.isfinite(wma[i]) and math.isfinite(wma[i - 1]) and math.isfinite(atr14[i]):
                if c[i] > wma[i] and c[i - 1] <= wma[i - 1]:
                    sig[i] = 1
                elif c[i] < wma[i] and c[i - 1] >= wma[i - 1]:
                    sig[i] = -1

        ts_to_idx = {int(ts): i for i, ts in enumerate(t_o.tolist())}
        prepared[coin] = {
            "t_o": t_o, "t_c": t_c, "o": o, "h": h, "l": l, "c": c,
            "atr14": atr14, "sig": sig, "ts_to_idx": ts_to_idx,
        }
        for ts in t_o:
            if eval_start_ts <= int(ts) <= eval_end_ts:
                all_bar_ts.add(int(ts))

    timeline = sorted(all_bar_ts)
    fee_rt = (2.0 * fee_bps_side + 2.0 * 3.0 * slip_scale) * 1e-4  # HL taker + base slip RT

    active: Dict[str, Dict] = {}
    closed_trades: List[Dict] = []
    # Map daily UTC YYYYMMDD -> portfolio net return (1R = risk_per_trade / 1.0, scaled cleanly)
    daily_pnl_map: Dict[int, float] = {}
    # Seed all days in range
    for ts in timeline:
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        did = dt.year * 10000 + dt.month * 100 + dt.day
        daily_pnl_map.setdefault(did, 0.0)

    long_fund_paid_r = 0.0
    short_fund_recv_r = 0.0
    total_fee_r = 0.0

    for ts in timeline:
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        did = dt.year * 10000 + dt.month * 100 + dt.day

        # 1. Update open positions first (exits free same-dir cap!)
        to_close = []
        for coin, tr in active.items():
            p = prepared[coin]
            idx = p["ts_to_idx"].get(ts)
            if idx is None or idx == 0:
                continue
            o_p, h_p, l_p, c_p = p["o"][idx], p["h"][idx], p["l"][idx], p["c"][idx]
            atr_cur = float(p["atr14"][idx]) if math.isfinite(p["atr14"][idx]) else tr["init_risk"] / 2.0
            entry_p = tr["entry_price"]
            init_r = tr["init_risk"]
            dir_v = tr["dir"]
            tp1_done = tr["tp1_done"]
            sl = tr["sl"]
            tp1 = tr["tp1"]
            tp2 = tr["tp2"]

            # Bar funding (exact HL hourly funding during this 8h bar)
            ft, fc_arr = fund_arrays[COIN_TO_USDT[coin]]
            f_bar = _exact_funding_sum(ft, fc_arr, int(p["t_o"][idx]), int(p["t_c"][idx]))
            # Remaining notional fraction (0.5 after TP1)
            rem_frac = 0.5 if tp1_done else 1.0
            not_mult = entry_p / init_r
            f_r = float(dir_v) * f_bar * not_mult * rem_frac
            tr["fund_r"] += f_r
            if dir_v == 1:
                long_fund_paid_r += f_r
            else:
                short_fund_recv_r += -f_r

            # Mark-to-market daily PnL delta (including funding)
            # Track exact unrealized R for smooth daily equity correlation!
            def _calc_open_r(px: float) -> float:
                if tp1_done:
                    return 0.5 * 1.5 + 0.5 * dir_v * ((px - entry_p) / init_r)
                return dir_v * ((px - entry_p) / init_r)

            prev_mtm_r = tr["last_mtm_r"]
            exit_reason = None
            exit_px = c_p

            if dir_v == 1:
                if l_p <= sl:
                    exit_px = min(o_p, sl)
                    exit_reason = "SL"
                elif h_p >= tp2:
                    exit_px = tp2
                    exit_reason = "TP2"
                else:
                    if not tp1_done and h_p >= tp1:
                        tp1_done = True
                        sl = max(sl, entry_p)
                    if tp1_done:
                        sl = max(sl, h_p - 2.0 * atr_cur)
            else:
                if h_p >= sl:
                    exit_px = max(o_p, sl)
                    exit_reason = "SL"
                elif l_p <= tp2:
                    exit_px = tp2
                    exit_reason = "TP2"
                else:
                    if not tp1_done and l_p <= tp1:
                        tp1_done = True
                        sl = min(sl, entry_p)
                    if tp1_done:
                        sl = min(sl, l_p + 2.0 * atr_cur)

            if exit_reason is not None:
                gross_r = (0.5 * 1.5 + 0.5 * dir_v * ((exit_px - entry_p) / init_r)) if tr["tp1_done"] else dir_v * ((exit_px - entry_p) / init_r)
                extra_stop_r = ((5.0 * slip_scale * 1e-4) * not_mult) if exit_reason == "SL" else 0.0
                cost_r = (fee_rt * not_mult) + extra_stop_r
                net_r = gross_r - cost_r - tr["fund_r"]
                total_fee_r += cost_r
                # Incremental PnL on closing bar
                delta_r = (gross_r - prev_mtm_r) - cost_r - f_r
                daily_pnl_map[did] += delta_r * risk_per_trade
                closed_trades.append({
                    "coin": coin, "dir": dir_v, "entry_ts": tr["entry_ts"], "exit_ts": int(p["t_c"][idx]),
                    "net_r": net_r, "gross_r": gross_r, "cost_r": cost_r, "fund_r": tr["fund_r"], "reason": exit_reason,
                })
                to_close.append(coin)
            else:
                new_mtm_r = _calc_open_r(c_p)
                daily_pnl_map[did] += (new_mtm_r - prev_mtm_r - f_r) * risk_per_trade
                tr["last_mtm_r"] = new_mtm_r
                tr["tp1_done"] = tp1_done
                tr["sl"] = sl

        for coin in to_close:
            del active[coin]

        # 2. Check new entries from prior closed bar sig[idx-1] -> fill Open[idx]
        for coin in coins:
            if coin in active:
                continue
            p = prepared[coin]
            idx = p["ts_to_idx"].get(ts)
            if idx is None or idx < 2:
                continue
            s_prev = int(p["sig"][idx - 1])
            if s_prev == 0:
                continue
            same_dir = sum(1 for t_a in active.values() if t_a["dir"] == s_prev)
            if same_dir >= max_same_dir:
                continue
            atr_sig = float(p["atr14"][idx - 1])
            epx = float(p["o"][idx])
            if not (math.isfinite(atr_sig) and atr_sig > 0 and epx > 0):
                continue
            init_r = 2.0 * atr_sig
            if s_prev == 1:
                sl, tp1, tp2 = epx - init_r, epx + 1.5 * init_r, epx + 3.0 * init_r
            else:
                sl, tp1, tp2 = epx + init_r, epx - 1.5 * init_r, epx - 3.0 * init_r
            active[coin] = {
                "dir": s_prev, "entry_ts": ts, "entry_price": epx, "init_risk": init_r,
                "sl": sl, "tp1": tp1, "tp2": tp2, "tp1_done": False, "fund_r": 0.0, "last_mtm_r": 0.0,
            }

    days = np.array(sorted(daily_pnl_map.keys()), dtype=np.int32)
    daily_net = np.array([daily_pnl_map[int(d)] for d in days], dtype=np.float64)
    all_r = [t["net_r"] for t in closed_trades]
    lr = [t["net_r"] for t in closed_trades if t["dir"] == 1]
    sr = [t["net_r"] for t in closed_trades if t["dir"] == -1]
    yrs = max(len(days) / 365.0, 0.1)

    return {
        "n_days": len(days),
        "days": days,
        "daily_net": daily_net,
        "n_trades": len(all_r),
        "mean_r": round(float(np.mean(all_r)) if all_r else 0.0, 4),
        "total_r": round(float(np.sum(all_r)), 2),
        "wr_pct": round(100.0 * sum(1 for x in all_r if x > 0) / max(1, len(all_r)), 1),
        "pf": round(sum(x for x in all_r if x > 0) / max(1e-9, abs(sum(x for x in all_r if x < 0))), 3),
        "long_trades": len(lr),
        "long_total_r": round(float(np.sum(lr)), 2),
        "short_trades": len(sr),
        "short_total_r": round(float(np.sum(sr)), 2),
        "ann_net_ret": round(float(np.mean(daily_net) * 365.0), 5),
        "ann_vol": round(float(np.std(daily_net, ddof=1) * math.sqrt(365.0)), 5),
        "sr_net": round(annualized_sharpe(daily_net, 365.0), 4),
        "max_dd": round(max_drawdown_from_returns(daily_net), 4),
        "decomp_total_r": {
            "total_fee_slip_r": round(total_fee_r, 2),
            "long_funding_paid_r": round(long_fund_paid_r, 2),
            "short_funding_received_r": round(short_fund_recv_r, 2),
            "net_funding_cost_r": round(long_fund_paid_r - short_fund_recv_r, 2),
        },
        "ann_decomp_port_pct": {
            "net_ret_pct": round(float(np.mean(daily_net) * 365.0 * 100.0), 3),
            "fee_drag_pct": round((total_fee_r * risk_per_trade / yrs) * 100.0, 3),
            "net_funding_cost_pct": round(((long_fund_paid_r - short_fund_recv_r) * risk_per_trade / yrs) * 100.0, 3),
        },
    }


def main() -> Dict:
    t0 = time.time()
    start_ms = utc_ts("2023-01-01") * 1000
    fund_start_ms = utc_ts("2023-05-12") * 1000
    end_ms = utc_ts(EVAL_END_STR, True) * 1000

    print("[Stage0] Fetching native Hyperliquid candles (1d, 8h) & paginated 1h fundingHistory...")
    hl_1d: Dict[str, pd.DataFrame] = {}
    hl_8h: Dict[str, pd.DataFrame] = {}
    hl_fund: Dict[str, pd.DataFrame] = {}
    data_audit: Dict[str, Dict] = {}

    for coin in HL_MAJORS:
        df1 = fetch_hl_candles(coin, "1d", start_ms, end_ms)
        df8 = fetch_hl_candles(coin, "8h", start_ms, end_ms)
        dff = fetch_hl_funding_full(coin, fund_start_ms, end_ms)
        hl_1d[coin] = df1
        hl_8h[coin] = df8
        hl_fund[coin] = dff

        t_eval0 = utc_ts(EVAL_START_STR)
        f_eval = dff[dff["t_sec"] >= t_eval0]
        exp_hours = int((min(int(dff["t_sec"].max()), utc_ts(EVAL_END_STR, True)) - max(int(dff["t_sec"].min()), t_eval0)) / 3600) + 1
        avg_ann_f = float(f_eval["funding_rate"].mean() * 24.0 * 365.0) if len(f_eval) else 0.0
        vol_pre = float(df1[df1["t_open"] < utc_ts("2023-05-12")]["v"].sum())

        data_audit[coin] = {
            "n_1d_bars": len(df1),
            "n_8h_bars": len(df8),
            "first_1d": datetime.fromtimestamp(int(df1["t_open"].min()), tz=timezone.utc).strftime("%Y-%m-%d"),
            "last_1d": datetime.fromtimestamp(int(df1["t_open"].max()), tz=timezone.utc).strftime("%Y-%m-%d"),
            "pre_2023_05_12_1d_vol_sum": round(vol_pre, 2),
            "n_funding_1h": len(dff),
            "first_funding_utc": datetime.fromtimestamp(int(dff["t_sec"].min()), tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "last_funding_utc": datetime.fromtimestamp(int(dff["t_sec"].max()), tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "funding_coverage_pct_since_first": round(100.0 * len(f_eval) / max(1, exp_hours), 2),
            "avg_hl_funding_ann_pct": round(avg_ann_f * 100.0, 2),
            "vs_config_flat_1bp8h_ann_pct": 10.95,
            "frac_hours_pos_funding": round(float((f_eval["funding_rate"] > 0).mean()), 4),
            "frac_hours_neg_funding": round(float((f_eval["funding_rate"] < 0).mean()), 4),
        }

    # Build cumulative funding arrays
    fund_arrays: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
    coin_first_fund_ts: Dict[str, int] = {}
    for coin in HL_MAJORS:
        sym = COIN_TO_USDT[coin]
        dff = hl_fund[coin]
        ft = dff["t_sec"].to_numpy(dtype=np.int64)
        fr = dff["funding_rate"].to_numpy(dtype=np.float64)
        fcum = np.concatenate([[0.0], np.cumsum(fr)])
        fund_arrays[sym] = (ft, fcum)
        coin_first_fund_ts[sym] = int(ft[0])

    # Build MarketBundle for F01_1D on native HL 1d candles
    assets_1d = {COIN_TO_USDT[c]: _hl_asset_bars(c, hl_1d[c]) for c in HL_MAJORS}
    bundle_1d = MarketBundle(
        bundle_id="HL_NATIVE_MAJORS_1D",
        asset_class="CRYPTO", tf="1d", assets=assets_1d,
        weights={s: 1.0 / len(assets_1d) for s in assets_1d},
        rf_daily=load_irx_daily_rf(annual_days=365.0),
        max_ts_enforced=utc_ts(EVAL_END_STR, True),
        data_sha256=_hash_assets(assets_1d),
    )

    ev_ts0 = utc_ts(COMMON_ALL5_START_STR)
    ev_ts1 = utc_ts(EVAL_END_STR, True)

    print(f"[Stage0] Running frozen F01_1D & WMA233_8h on native HL ({COMMON_ALL5_START_STR}..{EVAL_END_STR})...")
    f01_maj_taker = _eval_f01_on_hl(bundle_1d, fund_arrays, ev_ts0, ev_ts1, fee_bps_side=4.5, slip_scale=1.0, coin_first_fund_ts=coin_first_fund_ts)
    f01_maj_2x = _eval_f01_on_hl(bundle_1d, fund_arrays, ev_ts0, ev_ts1, fee_bps_side=9.0, slip_scale=2.0, coin_first_fund_ts=coin_first_fund_ts)
    f01_maj_maker = _eval_f01_on_hl(bundle_1d, fund_arrays, ev_ts0, ev_ts1, fee_bps_side=1.5, slip_scale=0.5, coin_first_fund_ts=coin_first_fund_ts)
    f01_maj_flat_r12 = _eval_f01_on_hl(bundle_1d, fund_arrays, ev_ts0, ev_ts1, fee_bps_side=5.0, slip_scale=1.0, use_flat_1bp8h=True)

    f01_be_taker = _eval_f01_on_hl(bundle_1d, fund_arrays, utc_ts(EVAL_START_STR), ev_ts1, fee_bps_side=4.5, slip_scale=1.0, subset_syms=["BTCUSDT", "ETHUSDT"], coin_first_fund_ts=coin_first_fund_ts)
    f01_be_2x = _eval_f01_on_hl(bundle_1d, fund_arrays, utc_ts(EVAL_START_STR), ev_ts1, fee_bps_side=9.0, slip_scale=2.0, subset_syms=["BTCUSDT", "ETHUSDT"], coin_first_fund_ts=coin_first_fund_ts)

    wma_maj_taker = _eval_wma233_8h_on_hl(hl_8h, fund_arrays, ev_ts0, ev_ts1, fee_bps_side=4.5, slip_scale=1.0, coins=HL_MAJORS, max_same_dir=2)
    wma_maj_uncapped = _eval_wma233_8h_on_hl(hl_8h, fund_arrays, ev_ts0, ev_ts1, fee_bps_side=4.5, slip_scale=1.0, coins=HL_MAJORS, max_same_dir=5)
    wma_maj_2x = _eval_wma233_8h_on_hl(hl_8h, fund_arrays, ev_ts0, ev_ts1, fee_bps_side=9.0, slip_scale=2.0, coins=HL_MAJORS, max_same_dir=2)
    wma_maj_maker = _eval_wma233_8h_on_hl(hl_8h, fund_arrays, ev_ts0, ev_ts1, fee_bps_side=1.5, slip_scale=0.5, coins=HL_MAJORS, max_same_dir=2)

    wma_be_taker = _eval_wma233_8h_on_hl(hl_8h, fund_arrays, utc_ts(EVAL_START_STR), ev_ts1, fee_bps_side=4.5, slip_scale=1.0, coins=["BTC", "ETH"], max_same_dir=2)
    wma_be_2x = _eval_wma233_8h_on_hl(hl_8h, fund_arrays, utc_ts(EVAL_START_STR), ev_ts1, fee_bps_side=9.0, slip_scale=2.0, coins=["BTC", "ETH"], max_same_dir=2)

    # Exact daily return correlation rho(F01_1D, WMA233_8h)
    def _corr_pair(r1: Dict, r2: Dict) -> Dict:
        common = np.intersect1d(r1["days"], r2["days"])
        i1 = np.searchsorted(r1["days"], common)
        i2 = np.searchsorted(r2["days"], common)
        a = r1["daily_net"][i1]
        b = r2["daily_net"][i2]
        rho = float(np.corrcoef(a, b)[0, 1]) if (np.std(a) > 0 and np.std(b) > 0) else 0.0
        # Equal-risk 50/50 combination diagnostic
        sa, sb = max(1e-9, float(np.std(a, ddof=1))), max(1e-9, float(np.std(b, ddof=1)))
        wa = (1.0 / sa) / ((1.0 / sa) + (1.0 / sb))
        comb = wa * a + (1.0 - wa) * b
        return {
            "n_common_days": int(len(common)),
            "daily_return_corr": round(rho, 4),
            "opus_gt_0_7_same_budget_flag": bool(rho > 0.7),
            "sr_f01": round(annualized_sharpe(a, 365.0), 4),
            "sr_wma233": round(annualized_sharpe(b, 365.0), 4),
            "sr_equal_risk_combo": round(annualized_sharpe(comb, 365.0), 4),
        }

    corr_maj = _corr_pair(f01_maj_taker, wma_maj_taker)
    corr_be = _corr_pair(f01_be_taker, wma_be_taker)

    def _strip(d: Dict) -> Dict:
        return {k: v for k, v in d.items() if k not in ("days", "daily_net")}

    report = {
        "stage": "STAGE_0_HYPERLIQUID_NATIVE_REALITY_CHECK",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "elapsed_sec": round(time.time() - t0, 2),
        "api_notes": {
            "official_endpoint": HL_INFO_URL,
            "domain_warning": "Official API is api.hyperliquid.xyz; hyperliquid.app is UNVERIFIED — do NOT connect wallets before verification!",
            "candle_limit_per_interval": 5000,
            "common_5major_eval_window": [COMMON_ALL5_START_STR, EVAL_END_STR],
            "btc_eth_eval_window": [EVAL_START_STR, EVAL_END_STR],
            "round1_2_funding_assumption_in_config": "long_carry_bps_per_8h=1.0 (10.95% p.a.), short_carry_bps_per_8h=0.0",
        },
        "data_audit": data_audit,
        "F01_DONCHIAN_1D_frozen": {
            "majors_5_hl_taker_1x": _strip(f01_maj_taker),
            "majors_5_hl_taker_2x": _strip(f01_maj_2x),
            "majors_5_hl_maker_sens": _strip(f01_maj_maker),
            "majors_5_round1_2_flat_1bp8h": _strip(f01_maj_flat_r12),
            "btc_eth_hl_taker_1x": _strip(f01_be_taker),
            "btc_eth_hl_taker_2x": _strip(f01_be_2x),
        },
        "BL_WMA233_8H_frozen": {
            "majors_5_hl_taker_1x_cap2": _strip(wma_maj_taker),
            "majors_5_hl_taker_1x_uncapped5": _strip(wma_maj_uncapped),
            "majors_5_hl_taker_2x_cap2": _strip(wma_maj_2x),
            "majors_5_hl_maker_sens_cap2": _strip(wma_maj_maker),
            "btc_eth_hl_taker_1x": _strip(wma_be_taker),
            "btc_eth_hl_taker_2x": _strip(wma_be_2x),
        },
        "correlation_F01_vs_WMA233": {
            "majors_5": corr_maj,
            "btc_eth": corr_be,
        },
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    STAGE0_RESULTS_PATH.write_text(json.dumps(report, indent=2))
    print(json.dumps({
        "elapsed_sec": report["elapsed_sec"],
        "data_audit_hl_funding_ann_pct": {c: v["avg_hl_funding_ann_pct"] for c, v in data_audit.items()},
        "data_audit_coverage_pct": {c: v["funding_coverage_pct_since_first"] for c, v in data_audit.items()},
        "F01_majors_taker_1x": {k: _strip(f01_maj_taker)[k] for k in ("n_trades", "ann_net_ret", "sr_net", "sr_alpha_btc", "max_dd", "total_r", "long_total_r", "short_total_r", "ann_decomp_port_pct")},
        "F01_majors_flat_1bp8h": {k: _strip(f01_maj_flat_r12)[k] for k in ("ann_net_ret", "sr_net", "max_dd", "total_r")},
        "F01_btc_eth_taker_1x": {k: _strip(f01_be_taker)[k] for k in ("n_trades", "ann_net_ret", "sr_net", "max_dd", "total_r", "long_total_r", "short_total_r", "ann_decomp_port_pct")},
        "WMA233_majors_taker_1x": {k: _strip(wma_maj_taker)[k] for k in ("n_trades", "pf", "mean_r", "total_r", "ann_net_ret", "sr_net", "max_dd", "long_total_r", "short_total_r", "decomp_total_r")},
        "WMA233_btc_eth_taker_1x": {k: _strip(wma_be_taker)[k] for k in ("n_trades", "pf", "mean_r", "total_r", "ann_net_ret", "sr_net", "max_dd", "long_total_r", "short_total_r")},
        "correlation": report["correlation_F01_vs_WMA233"],
    }, indent=2))
    return report


if __name__ == "__main__":
    main()
