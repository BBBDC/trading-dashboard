#!/usr/bin/env python3
"""
hl_colab_runner.py
==================
Google Colab orchestrator for Pre-Registered Hyperliquid Lab v1 (Stage 1: H1, H2, H3).
Runs ENTIRELY against global `data.binance.vision` S3 archives (no `fapi.binance.com` calls!).

Inputs uploaded to `/content/hl_v1/`:
  - `hl_stage1_exclusions.json` (committed pure crypto allowlist: 673 active + delisted USDT-M perps)
  - `hl_stage1_engine.py` (committed P0-P3 exact NumPy/Numba engine)
  - `f01_majors_trades_meta.json` (pure trade-list metadata of frozen `FROZEN_F01_1D` on 5 Majors
     for 2023-01-01..2026-12-25, NO H3 returns or overlays computed beforehand!)

Outputs written to `/content/hl_v1/results/`:
  - `hl_data_coverage.json`
  - `hl_h1_cross_sectional.json`
  - `hl_h2_liq_flush.json`
  - `hl_h3_f01_overlay.json`
  - `hl_stage1_summary.json` (exact Holm-Bonferroni m=3 FWER=5% table)
"""

from __future__ import annotations

import concurrent.futures as cf
import io
import json
import math
import os
import sys
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

WORK_DIR = Path("/content/hl_v1")
RES_DIR = WORK_DIR / "results"
RES_DIR.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(WORK_DIR))

from hl_stage1_engine import (
    SEED_DEFAULT,
    run_h1_cross_sectional,
    run_h2_liq_flush,
    run_h3_trade_sequence_shift,
)

S3_BASE = "https://data.binance.vision/data/futures/um"
START_MONTH = (2019, 11)
END_MONTH = (2026, 11)
DEC_DAYS = [f"2026-12-{d:02d}" for d in range(1, 26)]
METRICS_START = date(2021, 12, 1)
METRICS_END = date(2026, 12, 25)
MAJORS_5 = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]


def _month_list(ym0: Tuple[int, int], ym1: Tuple[int, int]) -> List[Tuple[int, int]]:
    out = []
    y, m = ym0
    while (y, m) <= ym1:
        out.append((y, m))
        m += 1
        if m > 12:
            m = 1
            y += 1
    return out


def _day_list(d0: date, d1: date) -> List[str]:
    out = []
    cur = d0
    while cur <= d1:
        out.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)
    return out


def _http_get_bytes(url: str, session: requests.Session) -> Optional[bytes]:
    for att in range(3):
        try:
            r = session.get(url, timeout=20)
            if r.status_code == 404:
                return None
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(0.5 * (att + 1))
                continue
            r.raise_for_status()
            return r.content
        except Exception:
            if att == 2:
                return None
            time.sleep(0.5 * (att + 1))
    return None


def _parse_kline_zip(content: bytes) -> List[Tuple[int, float, float, float, float, float, float]]:
    rows = []
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        name = zf.namelist()[0]
        raw = zf.read(name).decode("utf-8", errors="ignore")
        for line in raw.splitlines():
            if not line or line[0] == "o" or line[0] == "t":
                continue
            parts = line.split(",")
            if len(parts) < 8:
                continue
            try:
                t_ms = int(float(parts[0]))
                dt = datetime.fromtimestamp(t_ms / 1000.0, tz=timezone.utc)
                day_id = dt.year * 10000 + dt.month * 100 + dt.day
                rows.append((day_id, float(parts[1]), float(parts[2]), float(parts[3]), float(parts[4]), float(parts[5]), float(parts[7])))
            except Exception:
                continue
    return rows


def _download_klines_for_symbol(sym: str, months: List[Tuple[int, int]]) -> Tuple[str, Optional[pd.DataFrame]]:
    sess = requests.Session()
    all_rows = []
    for y, m in months:
        url = f"{S3_BASE}/monthly/klines/{sym}/1d/{sym}-1d-{y:04d}-{m:02d}.zip"
        b = _http_get_bytes(url, sess)
        if b:
            all_rows.extend(_parse_kline_zip(b))
    for ds in DEC_DAYS:
        url = f"{S3_BASE}/daily/klines/{sym}/1d/{sym}-1d-{ds}.zip"
        b = _http_get_bytes(url, sess)
        if b:
            all_rows.extend(_parse_kline_zip(b))
    if not all_rows:
        return sym, None
    df = pd.DataFrame(all_rows, columns=["day_id", "o", "h", "l", "c", "v", "qv"])
    df = df.sort_values("day_id").drop_duplicates("day_id", keep="last").reset_index(drop=True)
    return sym, df


def _parse_funding_zip(content: bytes) -> List[Tuple[int, int, float]]:
    """Returns list of (day_id, rounded_min_epoch, funding_rate)."""
    rows = []
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        name = zf.namelist()[0]
        raw = zf.read(name).decode("utf-8", errors="ignore")
        for line in raw.splitlines():
            if not line or line[0].isalpha():
                continue
            parts = line.split(",")
            if len(parts) < 3:
                continue
            try:
                t_ms = int(float(parts[0]))
                # Round timestamp to nearest minute (P0!) and assign (Close[d-1], Close[d]] -> day d
                t_min = int(round(t_ms / 60000.0)) * 60
                dt = datetime.fromtimestamp(t_min - 1, tz=timezone.utc)
                day_id = dt.year * 10000 + dt.month * 100 + dt.day
                rate = float(parts[2])
                rows.append((day_id, t_min, rate))
            except Exception:
                continue
    return rows


def _download_funding_for_symbol(sym: str, months: List[Tuple[int, int]]) -> Tuple[str, List[Tuple[int, int, float]]]:
    sess = requests.Session()
    rows = []
    for y, m in months:
        url = f"{S3_BASE}/monthly/fundingRate/{sym}/{sym}-fundingRate-{y:04d}-{m:02d}.zip"
        b = _http_get_bytes(url, sess)
        if b:
            rows.extend(_parse_funding_zip(b))
    for ds in DEC_DAYS:
        url = f"{S3_BASE}/daily/fundingRate/{sym}/{sym}-fundingRate-{ds}.zip"
        b = _http_get_bytes(url, sess)
        if b:
            rows.extend(_parse_funding_zip(b))
    return sym, rows


def _parse_metrics_zip_2300_2350(content: bytes) -> Optional[Tuple[float, float, float, float]]:
    """
    Extract strictly the LAST 5m snapshot inside [23:00, 23:50] UTC (P2/P3!):
    Returns (sum_open_interest_CONTRACTS, sum_toptrader_ls, count_retail_ls, sum_taker_vol_ratio)
    or None if no snapshot exists inside 23:00-23:50 UTC!
    """
    best_ts = ""
    best_vals = None
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        name = zf.namelist()[0]
        raw = zf.read(name).decode("utf-8", errors="ignore")
        for line in raw.splitlines():
            if not line or line[0] == "c":
                continue
            parts = line.split(",")
            if len(parts) < 8:
                continue
            ts_str = parts[0]  # "YYYY-MM-DD HH:MM:SS"
            if len(ts_str) < 16:
                continue
            hm = ts_str[11:16]
            if "23:00" <= hm <= "23:50" and ts_str >= best_ts:
                try:
                    oi_contracts = float(parts[2])  # sum_open_interest (CONTRACTS, NEVER USD parts[3]!)
                    top_ls = float(parts[5]) if parts[5] else float("nan")
                    ret_ls = float(parts[6]) if parts[6] else float("nan")
                    tak_r = float(parts[7]) if parts[7] else float("nan")
                    if math.isfinite(oi_contracts) and oi_contracts > 0.0:
                        best_ts = ts_str
                        best_vals = (oi_contracts, top_ls, ret_ls, tak_r)
                except Exception:
                    continue
    return best_vals


def _download_metrics_for_symbol(sym: str, day_strs: List[str]) -> Tuple[str, Dict[int, Tuple[float, float, float, float]]]:
    sess = requests.Session()
    out: Dict[int, Tuple[float, float, float, float]] = {}
    for ds in day_strs:
        url = f"{S3_BASE}/daily/metrics/{sym}/{sym}-metrics-{ds}.zip"
        b = _http_get_bytes(url, sess)
        if b:
            vals = _parse_metrics_zip_2300_2350(b)
            if vals is not None:
                did = int(ds.replace("-", ""))
                out[did] = vals
    return sym, out


def _atr20_pct_causal(h: np.ndarray, l: np.ndarray, c: np.ndarray) -> np.ndarray:
    n = len(c)
    out = np.full(n, np.nan, dtype=np.float64)
    tr = np.full(n, np.nan, dtype=np.float64)
    for i in range(n):
        if not (math.isfinite(h[i]) and math.isfinite(l[i]) and math.isfinite(c[i]) and c[i] > 0):
            continue
        if i == 0 or not (math.isfinite(c[i - 1]) and c[i - 1] > 0):
            tr[i] = h[i] - l[i]
        else:
            tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    # Wilder ATR(20) reset on gaps
    atr = np.nan
    cnt = 0
    s_tr = 0.0
    for i in range(n):
        if not math.isfinite(tr[i]):
            atr = np.nan
            cnt = 0
            s_tr = 0.0
            continue
        if cnt < 20:
            s_tr += tr[i]
            cnt += 1
            if cnt == 20:
                atr = s_tr / 20.0
                out[i] = atr / c[i]
        else:
            atr = (atr * 19.0 + tr[i]) / 20.0
            out[i] = atr / c[i]
    return out


def _holm_bonferroni_m3(p_map: Dict[str, float]) -> Dict[str, Dict]:
    """Exact Holm-Bonferroni FWER = 5% for m = 3."""
    ordered = sorted(p_map.items(), key=lambda kv: kv[1])
    thresholds = [0.05 / 3.0, 0.05 / 2.0, 0.05 / 1.0]
    out: Dict[str, Dict] = {}
    stopped = False
    prev_adj = 0.0
    for rank, (name, pval) in enumerate(ordered):
        thr = thresholds[rank]
        adj = max(prev_adj, min(1.0, pval * (3 - rank)))
        prev_adj = adj
        if (not stopped) and (pval <= thr):
            passed = True
        else:
            passed = False
            stopped = True
        out[name] = {
            "rank": rank + 1,
            "p_value": round(float(pval), 6),
            "holm_adj_p": round(float(adj), 6),
            "holm_threshold": round(float(thr), 6),
            "holm_passed": passed,
        }
    return out


def main() -> None:
    t0 = time.time()
    print("=== HYPERLIQUID LAB V1 COLAB PIPELINE START ===")

    # 1. Probe global Binance Vision reachability on Colab
    r_test = requests.head(f"{S3_BASE}/monthly/klines/BTCUSDT/1d/BTCUSDT-1d-2024-01.zip", timeout=10)
    assert r_test.status_code == 200, f"data.binance.vision unreachable from Colab: {r_test.status_code}"

    # 2. Load committed pure-crypto symbol allowlist
    ex_cfg = json.loads((WORK_DIR / "hl_stage1_exclusions.json").read_text())
    s3_syms_all = json.loads((WORK_DIR / "hl_stage1_symbols.json").read_text())["klines_usdt_perps"]
    excl_set = set(ex_cfg["excluded_symbols"])
    pure_syms = sorted(s for s in s3_syms_all if s not in excl_set and s.isascii())
    print(f"[Step A] Downloading monthly+Dec 1d klines for {len(pure_syms)} pure crypto USDT-M perps...")

    months_kl = _month_list(START_MONTH, END_MONTH)
    klines_map: Dict[str, pd.DataFrame] = {}
    with cf.ThreadPoolExecutor(max_workers=24) as ex:
        for sym, df in ex.map(lambda s: _download_klines_for_symbol(s, months_kl), pure_syms):
            if df is not None and len(df) >= 61:
                klines_map[sym] = df
    print(f"[Step A Done] Loaded {len(klines_map)} symbols with >= 61 daily bars in {time.time()-t0:.1f}s")

    # Build aligned master daily calendar (2019-11-01 .. 2026-12-25)
    btc_df = klines_map["BTCUSDT"]
    days = btc_df[(btc_df["day_id"] >= 20191101) & (btc_df["day_id"] <= 20261225)]["day_id"].to_numpy(dtype=np.int32)
    t_len = len(days)
    syms = sorted(klines_map.keys())
    n_sym = len(syms)
    print(f"[Panel] Master calendar: {t_len} days ({days[0]}..{days[-1]}), N={n_sym} coins")

    o_mat = np.full((t_len, n_sym), np.nan, dtype=np.float64)
    h_mat = np.full((t_len, n_sym), np.nan, dtype=np.float64)
    l_mat = np.full((t_len, n_sym), np.nan, dtype=np.float64)
    c_mat = np.full((t_len, n_sym), np.nan, dtype=np.float64)
    v_mat = np.full((t_len, n_sym), np.nan, dtype=np.float64)
    qv_mat = np.full((t_len, n_sym), np.nan, dtype=np.float64)
    atr_mat = np.full((t_len, n_sym), np.nan, dtype=np.float64)

    for j, sym in enumerate(syms):
        df = klines_map[sym]
        d = df["day_id"].to_numpy(dtype=np.int32)
        pos = np.searchsorted(days, d)
        keep = (pos < t_len) & (days[np.minimum(pos, t_len - 1)] == d)
        p_k = pos[keep]
        o_mat[p_k, j] = df["o"].to_numpy(dtype=np.float64)[keep]
        h_mat[p_k, j] = df["h"].to_numpy(dtype=np.float64)[keep]
        l_mat[p_k, j] = df["l"].to_numpy(dtype=np.float64)[keep]
        c_mat[p_k, j] = df["c"].to_numpy(dtype=np.float64)[keep]
        v_mat[p_k, j] = df["v"].to_numpy(dtype=np.float64)[keep]
        qv_mat[p_k, j] = df["qv"].to_numpy(dtype=np.float64)[keep]
        atr_mat[:, j] = _atr20_pct_causal(h_mat[:, j], l_mat[:, j], c_mat[:, j])

    # Pre-identify union of ALL coins that EVER enter PIT Top-35 (safe superset for Top-30 with funding filter!)
    # and PIT Top-25 during 2021-12..2026-12 (safe superset for Top-20 with metrics filter!)
    valid_bar = np.isfinite(c_mat) & (c_mat > 0.0) & np.isfinite(v_mat) & (v_mat > 0.0)
    run_bar = np.zeros((t_len, n_sym), dtype=np.int32)
    cur = np.zeros(n_sym, dtype=np.int32)
    for t in range(t_len):
        cur = np.where(valid_bar[t], cur + 1, 0)
        run_bar[t] = cur

    dt_idx = pd.to_datetime(days.astype(str), format="%Y%m%d", utc=True)
    is_sun = np.asarray(dt_idx.day_of_week == 6, dtype=bool)

    top30_superset = set(MAJORS_5)
    top20_metrics_superset = set(MAJORS_5)
    for t in range(60, t_len):
        if days[t] < 20200320:
            continue
        elig_j = np.nonzero(run_bar[t] >= 61)[0]
        if len(elig_j) < 10:
            continue
        if is_sun[t]:
            qv30 = np.sum(np.nan_to_num(qv_mat[t - 29:t + 1, elig_j], nan=0.0), axis=0)
            ord_v = np.argsort(-qv30)
            for idx in ord_v[:40]:  # safe buffer of 40 so Top-30 after 7d funding filter is 100% EXACT!
                top30_superset.add(syms[int(elig_j[idx])])
        if days[t] >= 20211201:
            qv30 = np.sum(np.nan_to_num(qv_mat[t - 29:t + 1, elig_j], nan=0.0), axis=0)
            ord_v = np.argsort(-qv30)
            for idx in ord_v[:28]:  # safe buffer of 28 so Top-20 after metrics filter is 100% EXACT!
                top20_metrics_superset.add(syms[int(elig_j[idx])])

    top30_list = sorted(top30_superset)
    top20_m_list = sorted(top20_metrics_superset)
    print(f"[Step B] PIT Top-40 buffer union: {len(top30_list)} coins | Top-28 metrics buffer union: {len(top20_m_list)} coins")

    # Step C: Download monthly+Dec fundingRate for all coins in top30_list (+ majors)
    months_fr = _month_list((2019, 12), END_MONTH)
    print(f"[Step C] Downloading fundingRate for {len(top30_list)} coins...")
    t_c = time.time()
    fund_events_by_sym: Dict[str, List[Tuple[int, int, float]]] = {}
    with cf.ThreadPoolExecutor(max_workers=24) as ex:
        for sym, rows in ex.map(lambda s: _download_funding_for_symbol(s, months_fr), top30_list):
            fund_events_by_sym[sym] = rows
    print(f"[Step C Done] Downloaded funding for {sum(1 for v in fund_events_by_sym.values() if v)}/{len(top30_list)} coins in {time.time()-t_c:.1f}s")

    # Build aligned (T, N_sub) matrices for the top30_list universe (fast & exact!)
    sub_syms = top30_list
    n_sub = len(sub_syms)
    sym_to_orig = {s: i for i, s in enumerate(syms)}
    orig_idx = [sym_to_orig[s] for s in sub_syms]
    so_mat = o_mat[:, orig_idx]
    sc_mat = c_mat[:, orig_idx]
    sv_mat = v_mat[:, orig_idx]
    sqv_mat = qv_mat[:, orig_idx]
    satr_mat = atr_mat[:, orig_idx]
    fund_day = np.zeros((t_len, n_sub), dtype=np.float64)
    valid_fund_day = np.zeros((t_len, n_sub), dtype=bool)
    day_to_t = {int(d): i for i, d in enumerate(days.tolist())}
    funding_raw_sorted: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}

    for j, sym in enumerate(sub_syms):
        rows = fund_events_by_sym.get(sym, [])
        if not rows:
            continue
        # Deduplicate rounded-minute funding events
        dedup = {}
        for did, t_min, rate in rows:
            dedup[t_min] = (did, rate)
        sorted_t = sorted(dedup.keys())
        t_arr = np.array(sorted_t, dtype=np.int64)
        r_arr = np.array([dedup[tk][1] for tk in sorted_t], dtype=np.float64)
        funding_raw_sorted[sym] = (t_arr, np.concatenate([[0.0], np.cumsum(r_arr)]))
        for tk in sorted_t:
            did, rate = dedup[tk]
            ti = day_to_t.get(did)
            if ti is not None:
                fund_day[ti, j] += rate
                valid_fund_day[ti, j] = True

    # Step D: Download daily metrics ONLY for top20_m_list (2021-12-01..2026-12-25)
    # Optimization: only request days where the coin actually had valid kline bar!
    print(f"[Step D] Downloading daily metrics (23:00-23:50 UTC OI in CONTRACTS) for {len(top20_m_list)} coins...")
    t_d = time.time()
    all_m_days = _day_list(METRICS_START, METRICS_END)
    m_tasks = []
    for sym in top20_m_list:
        oi_j = sym_to_orig[sym]
        active_d = []
        for ds in all_m_days:
            did = int(ds.replace("-", ""))
            ti = day_to_t.get(did)
            if ti is not None and valid_bar[ti, oi_j]:
                active_d.append(ds)
        m_tasks.append((sym, active_d))

    total_zip_req = sum(len(ad) for _, ad in m_tasks)
    print(f"  Total metrics daily zip requests: {total_zip_req}")
    metrics_by_sym: Dict[str, Dict[int, Tuple[float, float, float, float]]] = {}
    with cf.ThreadPoolExecutor(max_workers=20) as ex:
        # Parallelize across (sym, month-chunks) for maximum gigabit throughput!
        chunk_jobs = []
        for sym, ad in m_tasks:
            for c0 in range(0, len(ad), 120):
                chunk_jobs.append((sym, ad[c0:c0 + 120]))
        futs = [ex.submit(_download_metrics_for_symbol, s, ch) for s, ch in chunk_jobs]
        for fut in cf.as_completed(futs):
            sym, dmap = fut.result()
            metrics_by_sym.setdefault(sym, {}).update(dmap)
    print(f"[Step D Done] Downloaded metrics in {time.time()-t_d:.1f}s")

    # Populate aligned metrics matrices for sub_syms
    oi_contracts = np.full((t_len, n_sub), np.nan, dtype=np.float64)
    oi_valid_win = np.zeros((t_len, n_sub), dtype=bool)
    top_ls_mat = np.full((t_len, n_sub), np.nan, dtype=np.float64)
    ret_ls_mat = np.full((t_len, n_sub), np.nan, dtype=np.float64)
    tak_r_mat = np.full((t_len, n_sub), np.nan, dtype=np.float64)
    metrics_coverage = {}
    for sym in top20_m_list:
        j = sub_syms.index(sym)
        dmap = metrics_by_sym.get(sym, {})
        for did, (oic, tls, rls, tr) in dmap.items():
            ti = day_to_t.get(did)
            if ti is not None:
                oi_contracts[ti, j] = oic
                oi_valid_win[ti, j] = True
                top_ls_mat[ti, j] = tls
                ret_ls_mat[ti, j] = rls
                tak_r_mat[ti, j] = tr
        expected = sum(1 for ds in all_m_days if (day_to_t.get(int(ds.replace("-", ""))) is not None and valid_bar[day_to_t[int(ds.replace("-", ""))], sym_to_orig[sym]]))
        metrics_coverage[sym] = {"present": len(dmap), "expected_active_days": expected, "pct": round(100.0 * len(dmap) / max(1, expected), 2)}

    # Check delisted coins retained in PIT Top-30 buffer
    api_delisted = set(ex_cfg.get("delisted_crypto_retained_not_in_api", []))
    delisted_in_top30 = sorted(s for s in sub_syms if s in api_delisted)
    cov_report = {
        "n_pure_crypto_downloaded": len(klines_map),
        "master_days": [int(days[0]), int(days[-1]), int(t_len)],
        "n_top30_buffer_syms": len(sub_syms),
        "delisted_retained_in_top30_buffer": delisted_in_top30,
        "n_top20_metrics_buffer_syms": len(top20_m_list),
        "metrics_coverage_majors5": {s: metrics_coverage.get(s) for s in MAJORS_5},
        "metrics_coverage_median_pct": round(float(np.median([v["pct"] for v in metrics_coverage.values() if v["expected_active_days"] > 0])), 2),
        "download_elapsed_sec": round(time.time() - t0, 1),
    }
    (RES_DIR / "hl_data_coverage.json").write_text(json.dumps(cov_report, indent=2))
    print(f"[Coverage] Median metrics coverage: {cov_report['metrics_coverage_median_pct']}% | Delisted in Top-30 buffer: {delisted_in_top30}")

    # =========================================================================
    # STEP E: EXECUTE H1, H2, H3 WITH 10,000 NULL DRAWS (Seed 20261227)
    # =========================================================================
    print("[Step E1] Running H1 (Cross-Sectional Mom - Funding, 10,000 @njit 4w-block perms)...")
    t_h1 = time.time()
    h1_res = run_h1_cross_sectional(
        days, sub_syms, sc_mat, sv_mat, sqv_mat, satr_mat, fund_day, valid_fund_day,
        start_after_day=20200401, n_perm=10000, seed=SEED_DEFAULT, use_numba_if_avail=True,
    )
    h1_res["elapsed_sec"] = round(time.time() - t_h1, 2)
    (RES_DIR / "hl_h1_cross_sectional.json").write_text(json.dumps(h1_res, indent=2))
    print(f"  H1 done in {h1_res['elapsed_sec']}s: SR_net={h1_res['obs_1x']['sr_net']} p_H1={h1_res['p_H1']}")

    print("[Step E2] Running H2 (Liquidation-Flush OI Contracts, 10,000 within-strata cluster perms)...")
    t_h2 = time.time()
    h2_res = run_h2_liq_flush(
        days, sub_syms, so_mat, sc_mat, sv_mat, sqv_mat, satr_mat, fund_day, valid_fund_day,
        oi_contracts, oi_valid_win, top_ls_mat, ret_ls_mat, tak_r_mat,
        n_perm=10000, seed=SEED_DEFAULT,
    )
    h2_res["elapsed_sec"] = round(time.time() - t_h2, 2)
    (RES_DIR / "hl_h2_liq_flush.json").write_text(json.dumps(h2_res, indent=2))
    print(f"  H2 done in {h2_res['elapsed_sec']}s: flush_cl={h2_res.get('n_flush_clusters')} beta_D={h2_res.get('fe_ols_slope_beta_D_1x')} p_H2={h2_res['p_H2']}")

    print("[Step E3] Running H3 (F01_1D Crowding Overlay, 10,000 L/S trade-seq circular shifts)...")
    t_h3 = time.time()
    trades_meta = json.loads((WORK_DIR / "f01_majors_trades_meta.json").read_text())
    # Eval window strictly 2023-01-01 .. 2026-12-25 (P3!)
    ev_mask = (days >= 20230101) & (days <= 20261225)
    ev_days = days[ev_mask]
    ev_day_to_k = {int(d): k for k, d in enumerate(ev_days.tolist())}
    n_ev_days = len(ev_days)

    # Precompute causal daily funding 7d mean, 30d OI contract change, and causal [t-365..t-1] p90/p10 per Major
    fund_7d_mean = np.full((t_len, n_sub), np.nan, dtype=np.float64)
    oi_chg_30d = np.full((t_len, n_sub), np.nan, dtype=np.float64)
    for sym in MAJORS_5:
        j = sub_syms.index(sym)
        if sym in funding_raw_sorted:
            ft_s, fc_s = funding_raw_sorted[sym]
            for ti in range(t_len):
                dt_end = datetime.strptime(str(int(days[ti])), "%Y%m%d").replace(tzinfo=timezone.utc)
                t_hi = int(dt_end.timestamp()) + 86400
                t_lo = t_hi - 7 * 86400
                i0 = int(np.searchsorted(ft_s, t_lo, side="right"))
                i1 = int(np.searchsorted(ft_s, t_hi, side="right"))
                if i1 > i0:
                    fund_7d_mean[ti, j] = float((fc_s[i1] - fc_s[i0]) / (i1 - i0))
        for ti in range(30, t_len):
            if oi_valid_win[ti, j] and oi_valid_win[ti - 30, j] and oi_contracts[ti - 30, j] > 0:
                oi_chg_30d[ti, j] = (oi_contracts[ti, j] / oi_contracts[ti - 30, j]) - 1.0

    # Filter trades chronologically (tie-break alphabetical by symbol) inside 2023-01-01..2026-12-25
    tr_list = [tr for tr in trades_meta if 20230101 <= int(tr["entry_day"]) <= 20261225]
    tr_list.sort(key=lambda tr: (int(tr["entry_day"]), str(tr["symbol"])))
    n_tr = len(tr_list)
    pnl_1x = np.zeros((n_tr, n_ev_days), dtype=np.float64)
    pnl_2x = np.zeros((n_tr, n_ev_days), dtype=np.float64)
    tr_dirs = np.zeros(n_tr, dtype=np.int8)
    tr_th = np.zeros(n_tr, dtype=bool)
    tr_be = np.zeros(n_tr, dtype=bool)
    n_missing_oi_entry = 0

    for idx_tr, tr in enumerate(tr_list):
        sym = tr["symbol"]
        j = sub_syms.index(sym)
        d_dir = int(tr["direction"])
        tr_dirs[idx_tr] = d_dir
        tr_be[idx_tr] = sym in ("BTCUSDT", "ETHUSDT")
        sig_day = int(tr["sig_day"])  # Close[t_sig] before Entry Open[t_sig + 1]
        ti_sig = day_to_t.get(sig_day)
        # Overlay decision strictly causal over [t-365 .. t-1] (P3: missing OI -> 1.0x!)
        if ti_sig is not None and ti_sig >= 365 and math.isfinite(oi_chg_30d[ti_sig, j]) and math.isfinite(fund_7d_mean[ti_sig, j]):
            fh = fund_7d_mean[ti_sig - 365:ti_sig, j]
            oh = oi_chg_30d[ti_sig - 365:ti_sig, j]
            fh = fh[np.isfinite(fh)]
            oh = oh[np.isfinite(oh)]
            if len(fh) >= 250 and len(oh) >= 250:
                p90_f = float(np.quantile(fh, 0.90))
                p10_f = float(np.quantile(fh, 0.10))
                p90_oi = float(np.quantile(oh, 0.90))
                if d_dir == 1 and fund_7d_mean[ti_sig, j] > p90_f and oi_chg_30d[ti_sig, j] > p90_oi:
                    tr_th[idx_tr] = True
                elif d_dir == -1 and fund_7d_mean[ti_sig, j] < p10_f and oi_chg_30d[ti_sig, j] > p90_oi:
                    tr_th[idx_tr] = True
            else:
                n_missing_oi_entry += 1
        else:
            n_missing_oi_entry += 1

        # Build exact daily MTM PnL of this single trade at 1x & 2x with exact funding in (entry_ts, exit_ts]
        e_ts = int(tr["entry_ts"])
        x_ts = int(tr["exit_ts"])
        w_not = float(tr["notional_weight"])
        e_px_1x = float(tr["entry_price_1x"])
        x_px_1x = float(tr["exit_price_1x"])
        fee_1x = float(tr["fee_cost_frac_1x"])
        e_px_2x = float(tr["entry_price_2x"])
        x_px_2x = float(tr["exit_price_2x"])
        fee_2x = float(tr["fee_cost_frac_2x"])
        e_day = int(tr["entry_day"])
        x_day = int(tr["exit_day"])
        t_e = day_to_t.get(e_day)
        t_x = day_to_t.get(x_day)
        if t_e is None or t_x is None or t_x < t_e:
            continue

        # Daily MTM price returns
        for td in range(t_e, t_x + 1):
            kd = ev_day_to_k.get(int(days[td]))
            if kd is None:
                continue
            if td == t_e and td == t_x:
                r1 = d_dir * (x_px_1x - e_px_1x) / e_px_1x
                r2 = d_dir * (x_px_2x - e_px_2x) / e_px_2x
            elif td == t_e:
                r1 = d_dir * (sc_mat[td, j] - e_px_1x) / e_px_1x
                r2 = d_dir * (sc_mat[td, j] - e_px_2x) / e_px_2x
            elif td == t_x:
                r1 = d_dir * (x_px_1x - sc_mat[td - 1, j]) / e_px_1x
                r2 = d_dir * (x_px_2x - sc_mat[td - 1, j]) / e_px_2x
            else:
                r1 = d_dir * (sc_mat[td, j] - sc_mat[td - 1, j]) / e_px_1x
                r2 = d_dir * (sc_mat[td, j] - sc_mat[td - 1, j]) / e_px_2x
            pnl_1x[idx_tr, kd] += w_not * r1
            pnl_2x[idx_tr, kd] += w_not * r2

        # Fee booked on exit day (consistent with engine.py)
        kx = ev_day_to_k.get(x_day)
        if kx is not None:
            pnl_1x[idx_tr, kx] -= w_not * fee_1x
            pnl_2x[idx_tr, kx] -= w_not * fee_2x

        # Exact funding events in (entry_ts, exit_ts] (P0!)
        if sym in funding_raw_sorted:
            ft_s, fc_s = funding_raw_sorted[sym]
            i0 = int(np.searchsorted(ft_s, e_ts, side="right"))
            i1 = int(np.searchsorted(ft_s, x_ts, side="right"))
            for kf in range(i0, i1):
                dt_f = datetime.fromtimestamp(int(ft_s[kf]) - 1, tz=timezone.utc)
                kd = ev_day_to_k.get(dt_f.year * 10000 + dt_f.month * 100 + dt_f.day)
                if kd is not None:
                    rate_k = float(fc_s[kf + 1] - fc_s[kf])
                    fcost = w_not * float(d_dir) * rate_k
                    pnl_1x[idx_tr, kd] -= fcost
                    pnl_2x[idx_tr, kd] -= fcost

    h3_res = run_h3_trade_sequence_shift(pnl_1x, pnl_2x, tr_dirs, tr_th, tr_be, n_perm=10000, seed=SEED_DEFAULT)
    h3_res["n_missing_oi_defaulted_1x"] = n_missing_oi_entry
    h3_res["elapsed_sec"] = round(time.time() - t_h3, 2)
    (RES_DIR / "hl_h3_f01_overlay.json").write_text(json.dumps(h3_res, indent=2))
    print(f"  H3 done in {h3_res['elapsed_sec']}s: throttled={h3_res['n_throttled_total']} dSR={h3_res['obs_1x']['delta_sr']} p_H3={h3_res['p_H3']}")

    # Holm-Bonferroni m=3 FWER=5%
    holm = _holm_bonferroni_m3({
        "H1_CROSS_SECTIONAL_MOM_MINUS_FUNDING": float(h1_res["p_H1"]),
        "H2_LIQ_FLUSH_CONTRARIAN_LONG": float(h2_res["p_H2"]),
        "H3_F01_POSITIONING_CROWDING_OVERLAY": float(h3_res["p_H3"]),
    })
    summary = {
        "study": "HYPERLIQUID_LAB_V1_STAGE1",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "seed": SEED_DEFAULT,
        "n_perm_each": 10000,
        "fwer": 0.05,
        "m": 3,
        "holm_bonferroni": holm,
        "n_holm_passed": sum(1 for v in holm.values() if v["holm_passed"]),
        "total_elapsed_sec": round(time.time() - t0, 1),
    }
    (RES_DIR / "hl_stage1_summary.json").write_text(json.dumps(summary, indent=2))
    print("=== HYPERLIQUID LAB V1 SUMMARY ===")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
