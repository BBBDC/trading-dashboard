#!/usr/bin/env python3
"""
hl_h1_forensic_audit.py
=======================
Google Colab forensic script implementing Opus's Mandatory Conditions 0, 1, 2, 3
from OPUS_AUDIT_HL_V1_FINAL.md §4 (plus exporting daily holdings for Condition 4
Hyperliquid overlap check executed on the Pi to avoid US Colab geo-blocks).

DOES NOT MODIFY hl_stage1_engine.py or ANY frozen CORE_SOURCE_FILES!

Outputs in `/content/hl_v1/results/`:
  - `hl_h1_forensic_colab.json` (Audit 0 repro, Audit 1 raw Top-20 funding,
    Audit 2 concentration & price-only 10k perms, Audit 3 all 13 gap/delist events
    + single repaired H1 run with seed=20261227)
  - `hl_h1_daily_holdings_hl_era.json` (compact holdings + raw Binance funding
    event sums for Condition 4 HL overlap & parity check on the Pi)
"""

from __future__ import annotations

import asyncio
import concurrent.futures as cf
import io
import json
import math
import re
import subprocess
import sys
import time
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import numpy as np
import pandas as pd
import requests

try:
    import aiohttp
except ImportError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "aiohttp"])
    import aiohttp

WORK_DIR = Path("/content/hl_v1")
RES_DIR = WORK_DIR / "results"
RES_DIR.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(WORK_DIR))

from hl_stage1_engine import (
    SEED_DEFAULT,
    _simulate_h1_single_path,
    _zscore_ddof0_winsor,
    annualized_sharpe,
    compute_contract_run_lengths,
    compute_rolling_7d_funding_ok,
    max_drawdown,
    run_h1_cross_sectional,
)

S3_XML_BASE = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
S3_DL_BASE = "https://data.binance.vision"
S3_UM_PREFIX = "data/futures/um"

MIN_YM = "2019-11"
MAX_YM = "2026-11"
MIN_FR_YM = "2019-12"
DEC_START_STR = "2026-12-01"
DEC_END_STR = "2026-12-25"
MAJORS_5 = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT"]

KEY_RE = re.compile(r"<Key>([^<]+)</Key>")
NEXT_MARKER_RE = re.compile(r"<NextMarker>([^<]+)</NextMarker>")
AIO_LIMIT = 150
AIO_TIMEOUT = aiohttp.ClientTimeout(total=30)


def _run_async(coro):
    try:
        asyncio.get_running_loop()
        with cf.ThreadPoolExecutor(max_workers=1) as ex:
            return ex.submit(asyncio.run, coro).result()
    except RuntimeError:
        return asyncio.run(coro)


async def _fetch_text_with_retry(session, url, params=None, retries=5):
    for att in range(retries):
        try:
            async with session.get(url, params=params) as r:
                if r.status == 404:
                    return None
                if r.status in (429, 500, 502, 503, 504):
                    await asyncio.sleep(0.5 * (2 ** att))
                    continue
                if r.status >= 400:
                    return None
                return await r.text()
        except Exception:
            if att == retries - 1:
                return None
            await asyncio.sleep(0.5 * (2 ** att))
    return None


async def _fetch_bytes_with_retry(session, url, sem, retries=5):
    async with sem:
        for att in range(retries):
            try:
                async with session.get(url) as r:
                    if r.status == 404:
                        return None
                    if r.status in (429, 500, 502, 503, 504):
                        await asyncio.sleep(0.4 * (2 ** att))
                        continue
                    if r.status >= 400:
                        return None
                    return await r.read()
            except Exception:
                if att == retries - 1:
                    return None
                await asyncio.sleep(0.4 * (2 ** att))
        return None


async def _list_s3_keys(session, prefix, sem):
    keys = []
    marker = ""
    async with sem:
        while True:
            params = {"prefix": prefix}
            if marker:
                params["marker"] = marker
            txt = await _fetch_text_with_retry(session, S3_XML_BASE, params=params)
            if not txt:
                break
            keys.extend(k for k in KEY_RE.findall(txt) if k.endswith(".zip"))
            if "<IsTruncated>true</IsTruncated>" not in txt:
                break
            m = NEXT_MARKER_RE.findall(txt)
            marker = m[0] if m else (KEY_RE.findall(txt)[-1] if KEY_RE.findall(txt) else "")
            if not marker:
                break
    return keys


async def _list_many(prefixes, limit=100):
    conn = aiohttp.TCPConnector(limit=limit, ssl=False)
    sem = asyncio.Semaphore(limit)
    out = {}
    async with aiohttp.ClientSession(connector=conn, timeout=AIO_TIMEOUT) as sess:
        async def _one(p):
            return p, await _list_s3_keys(sess, p, sem)
        tasks = [asyncio.create_task(_one(p)) for p in prefixes]
        done = 0
        for fut in asyncio.as_completed(tasks):
            p, ks = await fut
            out[p] = ks
            done += 1
            if done % 200 == 0 or done == len(prefixes):
                print(f"    listed {done}/{len(prefixes)}", flush=True)
    return out


async def _download_many(jobs, parser_fn, label, progress_every=4000):
    conn = aiohttp.TCPConnector(limit=AIO_LIMIT, ssl=False)
    sem = asyncio.Semaphore(AIO_LIMIT)
    out = {}
    n_ok = 0
    n_fail = 0
    total = len(jobs)
    t0 = time.time()
    async with aiohttp.ClientSession(connector=conn, timeout=AIO_TIMEOUT) as sess:
        async def _one(sym, key):
            data = await _fetch_bytes_with_retry(sess, f"{S3_DL_BASE}/{key}", sem)
            if data is None:
                return sym, None
            try:
                return sym, parser_fn(key, data)
            except Exception:
                return sym, None
        for c0 in range(0, total, 2000):
            batch = jobs[c0:c0 + 2000]
            tasks = [asyncio.create_task(_one(s, k)) for s, k in batch]
            for fut in asyncio.as_completed(tasks):
                sym, parsed = await fut
                if parsed is not None:
                    out.setdefault(sym, []).append(parsed)
                    n_ok += 1
                else:
                    n_fail += 1
                done = n_ok + n_fail
                if done % progress_every == 0 or done == total:
                    el = max(0.1, time.time() - t0)
                    print(f"    [{label}] {done}/{total} (ok={n_ok}, fail={n_fail}, {done/el:.0f}/s)", flush=True)
    return out, n_ok, n_fail


def _parse_kline_zip(_key, content):
    rows = []
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        raw = zf.read(zf.namelist()[0]).decode("utf-8", errors="ignore")
        for line in raw.splitlines():
            if not line or line[0] in ("o", "t"):
                continue
            p = line.split(",")
            if len(p) < 8:
                continue
            try:
                t_ms = int(float(p[0]))
                dt = datetime.fromtimestamp(t_ms / 1000.0, tz=timezone.utc)
                day_id = dt.year * 10000 + dt.month * 100 + dt.day
                rows.append((day_id, float(p[1]), float(p[2]), float(p[3]), float(p[4]), float(p[5]), float(p[7])))
            except Exception:
                continue
    return rows


def _parse_funding_zip_raw(_key, content):
    """Preserves RAW t_ms (for duplicate & 00:00 UTC boundary audit!) plus day_id & rounded t_min."""
    rows = []
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        raw = zf.read(zf.namelist()[0]).decode("utf-8", errors="ignore")
        for line in raw.splitlines():
            if not line or line[0].isalpha():
                continue
            p = line.split(",")
            if len(p) < 3:
                continue
            try:
                t_ms = int(float(p[0]))
                t_min = int(round(t_ms / 60000.0)) * 60
                dt = datetime.fromtimestamp(t_min - 1, tz=timezone.utc)
                day_id = dt.year * 10000 + dt.month * 100 + dt.day
                rows.append((day_id, t_min, t_ms, float(p[2])))
            except Exception:
                continue
    return rows


def _atr20_pct_causal(h, l, c):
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


def _instrumented_h1_trace(
    eval_start: int,
    eval_end: int,
    rebal_sigs: np.ndarray,
    days: np.ndarray,
    symbols: List[str],
    btc_col: int,
    c: np.ndarray,
    vol: np.ndarray,
    qv: np.ndarray,
    atr_pct: np.ndarray,
    ret_1d: np.ndarray,
    valid_bar: np.ndarray,
    fund_day: np.ndarray,
    fund_missing_day: np.ndarray,
    elig_mask: np.ndarray,
    raw_fund_by_sym_day: Dict[Tuple[str, int], List[Tuple[int, int, float]]],
    raw_dup_count_by_sym: Dict[str, int],
) -> Dict:
    """Exact instrumented trace of H1 recording every single coin-day & coin-week contribution!"""
    n_sym = len(symbols)
    n_eval = eval_end - eval_start + 1
    fee_side = 4.5e-4
    atr_coeff = 0.01
    delist_pen = 0.0200
    miss_f_cost = 3.0e-4
    reb_map = {int(ts) + 1: ri for ri, ts in enumerate(rebal_sigs)}

    w_cur = np.zeros(n_sym, dtype=np.float64)
    entry_day_of_pos = np.full(n_sym, -1, dtype=np.int32)
    cur_reb_id = -1

    coin_day_records = []
    week_accum = {}  # (reb_id, sym) -> dict
    delist_events = []

    by_year = defaultdict(lambda: {"n_days": 0, "price_gross": 0.0, "trade_cost": 0.0, "funding_pnl": 0.0, "delist_pen": 0.0, "net_total": 0.0})
    by_leg = {
        "LONG": {"price_gross": 0.0, "trade_cost": 0.0, "funding_pnl": 0.0, "delist_pen": 0.0, "net_total": 0.0},
        "SHORT": {"price_gross": 0.0, "trade_cost": 0.0, "funding_pnl": 0.0, "delist_pen": 0.0, "net_total": 0.0},
    }
    by_coin = defaultdict(lambda: {"price_gross": 0.0, "trade_cost": 0.0, "funding_pnl": 0.0, "delist_pen": 0.0, "net_total": 0.0, "weight_days": 0.0, "n_days_held": 0})
    by_coin_daily_price = np.zeros(n_eval, dtype=np.float64)
    by_coin_daily_fund = np.zeros(n_eval, dtype=np.float64)
    by_coin_daily_net = np.zeros(n_eval, dtype=np.float64)
    hl_era_holdings = []

    for k, t in enumerate(range(eval_start, eval_end + 1)):
        did = int(days[t])
        yr = str(did // 10000)
        by_year[yr]["n_days"] += 1

        held = np.nonzero(w_cur != 0.0)[0]
        for j in held:
            wj = float(w_cur[j])
            sym = symbols[j]
            leg = "LONG" if wj > 0 else "SHORT"
            if not valid_bar[t, j]:
                pen = abs(wj) * delist_pen
                by_year[yr]["delist_pen"] += pen
                by_year[yr]["net_total"] -= pen
                by_leg[leg]["delist_pen"] += pen
                by_leg[leg]["net_total"] -= pen
                by_coin[sym]["delist_pen"] += pen
                by_coin[sym]["net_total"] -= pen
                by_coin_daily_net[k] -= pen

                # Inspect future bars to classify GENUINE_DELISTING vs FALSE_DELISTING_DATA_GAP
                future_valid = np.nonzero(valid_bar[t + 1:, j])[0]
                resumed = len(future_valid) > 0
                first_res_t = int(t + 1 + future_valid[0]) if resumed else -1
                gap_days = (first_res_t - t) if resumed else int(eval_end - t + 1)
                c_before = float(c[t - 1, j])
                c_after = float(c[first_res_t, j]) if resumed else None
                true_gap_ret = ((c_after / c_before) - 1.0) if (resumed and c_before > 0) else None
                erased_pnl = (wj * true_gap_ret + pen) if true_gap_ret is not None else None
                # Also check return after 7 days post-resume if resumed
                after_7_ret = None
                if resumed and first_res_t + 7 < len(c) and valid_bar[first_res_t + 7, j]:
                    after_7_ret = float((c[first_res_t + 7, j] / c_before) - 1.0)

                delist_events.append({
                    "symbol": sym,
                    "gap_start_day": did,
                    "gap_start_idx": int(t),
                    "direction": leg,
                    "weight_held": round(wj, 6),
                    "pen_pct": round(-pen * 100.0, 4),
                    "resumed_trading": bool(resumed),
                    "first_resume_day": int(days[first_res_t]) if resumed else None,
                    "gap_duration_days": int(gap_days),
                    "last_valid_close_before": round(c_before, 8),
                    "first_valid_close_after": round(c_after, 8) if c_after is not None else None,
                    "true_gap_ret_pct": round(true_gap_ret * 100.0, 4) if true_gap_ret is not None else None,
                    "true_7d_after_ret_pct": round(after_7_ret * 100.0, 4) if after_7_ret is not None else None,
                    "erased_port_pnl_pct": round(erased_pnl * 100.0, 4) if erased_pnl is not None else None,
                    "classification": "FALSE_DELISTING_DATA_GAP" if resumed else "GENUINE_DELISTING",
                })
                w_cur[j] = 0.0
                entry_day_of_pos[j] = -1
            else:
                rj = float(ret_1d[t, j])
                price_pnl = wj * rj
                if fund_missing_day[t, j]:
                    f_cost = abs(wj) * miss_f_cost
                else:
                    f_cost = wj * float(fund_day[t, j])
                fund_pnl = -f_cost
                net_j = price_pnl + fund_pnl

                by_year[yr]["price_gross"] += price_pnl
                by_year[yr]["funding_pnl"] += fund_pnl
                by_year[yr]["net_total"] += net_j
                by_leg[leg]["price_gross"] += price_pnl
                by_leg[leg]["funding_pnl"] += fund_pnl
                by_leg[leg]["net_total"] += net_j
                by_coin[sym]["price_gross"] += price_pnl
                by_coin[sym]["funding_pnl"] += fund_pnl
                by_coin[sym]["net_total"] += net_j
                by_coin[sym]["weight_days"] += abs(wj)
                by_coin[sym]["n_days_held"] += 1
                by_coin_daily_price[k] += price_pnl
                by_coin_daily_fund[k] += fund_pnl
                by_coin_daily_net[k] += net_j

                # Record raw funding event details for Top-20 audit
                raw_evs = raw_fund_by_sym_day.get((sym, did), [])
                coin_day_records.append({
                    "day_id": did,
                    "symbol": sym,
                    "direction": leg,
                    "weight": wj,
                    "entry_day": int(entry_day_of_pos[j]),
                    "fund_pnl": fund_pnl,
                    "price_pnl": price_pnl,
                    "fund_rate_sum": float(fund_day[t, j]),
                    "missing_fund": bool(fund_missing_day[t, j]),
                    "raw_evs": raw_evs,
                    "dup_count_sym_all": raw_dup_count_by_sym.get(sym, 0),
                })

                wk = (cur_reb_id, sym)
                wa = week_accum.setdefault(wk, {
                    "reb_id": cur_reb_id, "symbol": sym, "direction": leg,
                    "start_day": did, "end_day": did, "avg_weight": 0.0, "n_days": 0,
                    "fund_pnl": 0.0, "price_pnl": 0.0, "fund_rate_sum": 0.0, "n_raw_evs": 0,
                })
                wa["end_day"] = did
                wa["avg_weight"] += wj
                wa["n_days"] += 1
                wa["fund_pnl"] += fund_pnl
                wa["price_pnl"] += price_pnl
                wa["fund_rate_sum"] += float(fund_day[t, j])
                wa["n_raw_evs"] += len(raw_evs)

                if did >= 20230513:
                    hl_era_holdings.append([did, sym, round(wj, 6), round(price_pnl, 8), round(fund_pnl, 8), round(float(fund_day[t, j]), 8)])

                w_cur[j] = wj * (1.0 + rj)

        if t in reb_map:
            t_sig = t - 1
            elig_j = np.nonzero(elig_mask[t_sig] & valid_bar[t])[0]
            if len(elig_j) >= 30:
                qv30 = np.sum(qv[t_sig - 29:t_sig + 1, elig_j], axis=0)
                order_v = sorted(range(len(elig_j)), key=lambda ii: (-float(qv30[ii]), symbols[int(elig_j[ii])]))
                idx_top = np.array([int(elig_j[ii]) for ii in order_v[:30]], dtype=np.int32)
                ret30 = (c[t_sig, idx_top] / c[t_sig - 30, idx_top]) - 1.0
                f7 = np.sum(fund_day[t_sig - 6:t_sig + 1, idx_top], axis=0)
                sc_top = _zscore_ddof0_winsor(ret30) - _zscore_ddof0_winsor(f7)

                ord_s = sorted(range(30), key=lambda ii: (-float(sc_top[ii]), symbols[int(idx_top[ii])]))
                longs = np.array([int(idx_top[ii]) for ii in ord_s[:6]], dtype=np.int32)
                shorts = np.array([int(idx_top[ii]) for ii in ord_s[-6:]], dtype=np.int32)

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
                w_new[longs] = +w_l_tot / 6.0
                w_new[shorts] = -w_s_tot / 6.0

                dw = np.abs(w_new - w_cur)
                slip_vec = atr_coeff * np.where(np.isfinite(atr_pct[t_sig]), atr_pct[t_sig], 0.04)
                cost_vec = dw * (fee_side + slip_vec)
                tc_tot = float(np.sum(cost_vec))
                by_year[yr]["trade_cost"] += tc_tot
                by_year[yr]["net_total"] -= tc_tot
                by_coin_daily_net[k] -= tc_tot
                for jj in np.nonzero(cost_vec > 0.0)[0]:
                    sym_j = symbols[jj]
                    cc = float(cost_vec[jj])
                    by_coin[sym_j]["trade_cost"] += cc
                    by_coin[sym_j]["net_total"] -= cc
                    if w_new[jj] > 0 or (w_new[jj] == 0 and w_cur[jj] > 0):
                        by_leg["LONG"]["trade_cost"] += cc
                        by_leg["LONG"]["net_total"] -= cc
                    else:
                        by_leg["SHORT"]["trade_cost"] += cc
                        by_leg["SHORT"]["net_total"] -= cc

                cur_reb_id = reb_map[t]
                entry_day_of_pos[:] = -1
                for jj in longs:
                    entry_day_of_pos[jj] = did
                for jj in shorts:
                    entry_day_of_pos[jj] = did
                w_cur = w_new

    # Format Top-20 single-coin-day funding contributions (by |fund_pnl|, plus top-20 positive)
    def _fmt_day_ev(rec):
        evs = sorted(rec["raw_evs"], key=lambda x: x[1])  # sort by t_ms
        intervals_h = []
        if len(evs) >= 2:
            for a, b in zip(evs[:-1], evs[1:]):
                intervals_h.append(round((b[1] - a[1]) / 3600000.0, 2))
        rates = [x[2] for x in evs]
        first_ts = datetime.fromtimestamp(evs[0][1] / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if evs else None
        last_ts = datetime.fromtimestamp(evs[-1][1] / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if evs else None
        # Check whether entry Monday Close (= Tuesday 00:00:00 UTC) collected any exact entry-timestamp event!
        entry_boundary_dt = None
        collected_entry_0000 = False
        if rec["entry_day"] > 0:
            ed = datetime.strptime(str(rec["entry_day"]), "%Y%m%d").replace(tzinfo=timezone.utc)
            # Rebalance traded at Close of entry_day = next day 00:00:00 UTC
            entry_close_ms = int(ed.timestamp() + 86400) * 1000
            entry_boundary_dt = datetime.fromtimestamp(entry_close_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            if rec["day_id"] == rec["entry_day"] + 1 or (evs and any(abs(x[1] - entry_close_ms) <= 60000 for x in evs)):
                collected_entry_0000 = any(abs(x[1] - entry_close_ms) <= 60000 for x in evs)
        return {
            "event_day": rec["day_id"],
            "symbol": rec["symbol"],
            "direction": rec["direction"],
            "weight": round(rec["weight"], 5),
            "rebalance_entry_day": rec["entry_day"],
            "rebalance_entry_close_utc": entry_boundary_dt,
            "collected_exact_entry_0000_event": collected_entry_0000,
            "n_raw_events": len(evs),
            "settlement_intervals_h": sorted(set(intervals_h)),
            "min_rate": round(min(rates), 6) if rates else None,
            "max_rate": round(max(rates), 6) if rates else None,
            "sum_rate_pct": round(sum(rates) * 100.0, 4) if rates else 0.0,
            "first_raw_utc": first_ts,
            "last_raw_utc": last_ts,
            "duplicate_raw_ts_for_symbol_all_time": rec["dup_count_sym_all"],
            "port_fund_pnl_pct": round(rec["fund_pnl"] * 100.0, 4),
            "port_price_pnl_pct": round(rec["price_pnl"] * 100.0, 4),
        }

    top20_days_pos = [_fmt_day_ev(r) for r in sorted(coin_day_records, key=lambda r: -r["fund_pnl"])[:20]]
    top20_days_neg = [_fmt_day_ev(r) for r in sorted(coin_day_records, key=lambda r: r["fund_pnl"])[:10]]
    # Check across ALL coin-days whether ANY day collected an exact entry-close 00:00:00 UTC event!
    n_entry_0000_hits = 0
    for r in coin_day_records:
        if r["entry_day"] > 0 and r["raw_evs"]:
            ed = datetime.strptime(str(r["entry_day"]), "%Y%m%d").replace(tzinfo=timezone.utc)
            ec_ms = int(ed.timestamp() + 86400) * 1000
            if any(abs(x[1] - ec_ms) <= 60000 for x in r["raw_evs"]):
                n_entry_0000_hits += 1

    # Format Top-20 coin-weeks
    wk_list = []
    for wa in week_accum.values():
        wk_list.append({
            "symbol": wa["symbol"],
            "direction": wa["direction"],
            "start_day": wa["start_day"],
            "end_day": wa["end_day"],
            "n_days": wa["n_days"],
            "avg_weight": round(wa["avg_weight"] / max(1, wa["n_days"]), 5),
            "n_raw_events": wa["n_raw_evs"],
            "sum_rate_pct": round(wa["fund_rate_sum"] * 100.0, 4),
            "port_fund_pnl_pct": round(wa["fund_pnl"] * 100.0, 4),
            "port_price_pnl_pct": round(wa["price_pnl"] * 100.0, 4),
        })
    top20_weeks = sorted(wk_list, key=lambda x: -x["port_fund_pnl_pct"])[:20]

    # Concentration stats
    tot_net_sum = sum(v["net_total"] for v in by_coin.values())
    tot_fund_sum = sum(v["funding_pnl"] for v in by_coin.values())
    top10_net = sorted(by_coin.items(), key=lambda kv: -kv[1]["net_total"])[:10]
    top10_fund = sorted(by_coin.items(), key=lambda kv: -kv[1]["funding_pnl"])[:10]

    yr_formatted = {}
    for yr in sorted(by_year.keys()):
        v = by_year[yr]
        nd = max(1, v["n_days"])
        yr_formatted[yr] = {
            "n_days": v["n_days"],
            "period_price_gross_pct": round(v["price_gross"] * 100.0, 2),
            "period_trade_cost_pct": round(v["trade_cost"] * 100.0, 2),
            "period_funding_pnl_pct": round(v["funding_pnl"] * 100.0, 2),
            "period_delist_pen_pct": round(v["delist_pen"] * 100.0, 2),
            "period_net_total_pct": round(v["net_total"] * 100.0, 2),
            "ann_net_total_pct": round((v["net_total"] / nd) * 365.0 * 100.0, 2),
            "ann_funding_pnl_pct": round((v["funding_pnl"] / nd) * 365.0 * 100.0, 2),
            "ann_price_net_pct": round(((v["price_gross"] - v["trade_cost"] - v["delist_pen"]) / nd) * 365.0 * 100.0, 2),
        }

    leg_formatted = {
        leg: {k: round(val * 100.0, 2) for k, val in vals.items()}
        for leg, vals in by_leg.items()
    }

    return {
        "n_coin_day_records": len(coin_day_records),
        "n_entry_boundary_0000_utc_hits_all_time": n_entry_0000_hits,
        "total_cum_sum_net_pct": round(tot_net_sum * 100.0, 2),
        "total_cum_sum_funding_pct": round(tot_fund_sum * 100.0, 2),
        "total_cum_sum_price_gross_pct": round(sum(v["price_gross"] for v in by_coin.values()) * 100.0, 2),
        "total_cum_sum_trade_cost_pct": round(sum(v["trade_cost"] for v in by_coin.values()) * 100.0, 2),
        "total_cum_sum_delist_pen_pct": round(sum(v["delist_pen"] for v in by_coin.values()) * 100.0, 2),
        "top20_single_coin_days_pos_funding": top20_days_pos,
        "top10_single_coin_days_neg_funding": top20_days_neg,
        "top20_coin_weeks_pos_funding": top20_weeks,
        "by_calendar_year": yr_formatted,
        "by_leg_cumulative_pct": leg_formatted,
        "top10_coins_by_net_pnl": [
            {
                "symbol": s, "n_days_held": v["n_days_held"],
                "net_pct": round(v["net_total"] * 100.0, 2),
                "price_gross_pct": round(v["price_gross"] * 100.0, 2),
                "funding_pct": round(v["funding_pnl"] * 100.0, 2),
                "trade_cost_pct": round(v["trade_cost"] * 100.0, 2),
                "share_of_total_net_pct": round(100.0 * v["net_total"] / max(tot_net_sum, 1e-9), 2),
            }
            for s, v in top10_net
        ],
        "top10_coins_by_funding_pnl": [
            {
                "symbol": s, "n_days_held": v["n_days_held"],
                "funding_pct": round(v["funding_pnl"] * 100.0, 2),
                "price_gross_pct": round(v["price_gross"] * 100.0, 2),
                "net_pct": round(v["net_total"] * 100.0, 2),
                "share_of_total_funding_pct": round(100.0 * v["funding_pnl"] / max(tot_fund_sum, 1e-9), 2),
            }
            for s, v in top10_fund
        ],
        "concentration_shares_pct": {
            "top3_net_share": round(100.0 * sum(v["net_total"] for _, v in top10_net[:3]) / max(tot_net_sum, 1e-9), 2),
            "top5_net_share": round(100.0 * sum(v["net_total"] for _, v in top10_net[:5]) / max(tot_net_sum, 1e-9), 2),
            "top10_net_share": round(100.0 * sum(v["net_total"] for _, v in top10_net[:10]) / max(tot_net_sum, 1e-9), 2),
            "top3_funding_share": round(100.0 * sum(v["funding_pnl"] for _, v in top10_fund[:3]) / max(tot_fund_sum, 1e-9), 2),
            "top5_funding_share": round(100.0 * sum(v["funding_pnl"] for _, v in top10_fund[:5]) / max(tot_fund_sum, 1e-9), 2),
            "top10_funding_share": round(100.0 * sum(v["funding_pnl"] for _, v in top10_fund[:10]) / max(tot_fund_sum, 1e-9), 2),
        },
        "delist_events_all_13": delist_events,
        "daily_sr_price_only_net_approx": round(annualized_sharpe(by_coin_daily_net - by_coin_daily_fund, 365.0), 4),
        "daily_sr_price_gross_approx": round(annualized_sharpe(by_coin_daily_price, 365.0), 4),
        "daily_sr_funding_only": round(annualized_sharpe(by_coin_daily_fund, 365.0), 4),
        "hl_era_holdings": hl_era_holdings,
    }


def main():
    t0 = time.time()
    print("=== H1 FORENSIC AUDIT (AUFLAGEN 0, 1, 2, 3) START ===", flush=True)

    ex_cfg = json.loads((WORK_DIR / "hl_stage1_exclusions.json").read_text())
    s3_syms_all = json.loads((WORK_DIR / "hl_stage1_symbols.json").read_text())["klines_usdt_perps"]
    excl_set = set(ex_cfg["excluded_symbols"])
    pure_syms = sorted(s for s in s3_syms_all if s not in excl_set and s.isascii())

    # Step A: Klines
    print(f"[A] Listing & downloading klines for {len(pure_syms)} symbols...", flush=True)
    m_lists = _run_async(_list_many([f"{S3_UM_PREFIX}/monthly/klines/{s}/1d/" for s in pure_syms]))
    kl_jobs = []
    active_nov26 = []
    for sym in pure_syms:
        has_nov = False
        for k in m_lists.get(f"{S3_UM_PREFIX}/monthly/klines/{sym}/1d/", []):
            ym = k[-11:-4]
            if MIN_YM <= ym <= MAX_YM:
                kl_jobs.append((sym, k))
                if ym == "2026-11":
                    has_nov = True
        if has_nov:
            active_nov26.append(sym)
    d_lists = _run_async(_list_many([f"{S3_UM_PREFIX}/daily/klines/{s}/1d/" for s in active_nov26]))
    for sym in active_nov26:
        for k in d_lists.get(f"{S3_UM_PREFIX}/daily/klines/{sym}/1d/", []):
            if DEC_START_STR <= k[-14:-4] <= DEC_END_STR:
                kl_jobs.append((sym, k))
    kl_parsed, kl_ok, kl_fail = _run_async(_download_many(kl_jobs, _parse_kline_zip, "klines", progress_every=10000))

    klines_map = {}
    for sym, chunks in kl_parsed.items():
        all_rows = [r for ch in chunks for r in ch]
        if not all_rows:
            continue
        df = pd.DataFrame(all_rows, columns=["day_id", "o", "h", "l", "c", "v", "qv"])
        df = df.sort_values("day_id").drop_duplicates("day_id", keep="last").reset_index(drop=True)
        if len(df) >= 61:
            klines_map[sym] = df

    btc_df = klines_map["BTCUSDT"]
    days = btc_df[(btc_df["day_id"] >= 20191101) & (btc_df["day_id"] <= 20261225)]["day_id"].to_numpy(dtype=np.int32)
    t_len = len(days)
    syms = sorted(klines_map.keys())
    n_sym = len(syms)
    h_mat = np.full((t_len, n_sym), np.nan)
    l_mat = np.full((t_len, n_sym), np.nan)
    c_mat = np.full((t_len, n_sym), np.nan)
    v_mat = np.full((t_len, n_sym), np.nan)
    qv_mat = np.full((t_len, n_sym), np.nan)
    atr_mat = np.full((t_len, n_sym), np.nan)

    for j, sym in enumerate(syms):
        df = klines_map[sym]
        d = df["day_id"].to_numpy(dtype=np.int32)
        pos = np.searchsorted(days, d)
        keep = (pos < t_len) & (days[np.minimum(pos, t_len - 1)] == d)
        pk = pos[keep]
        h_mat[pk, j] = df["h"].to_numpy(np.float64)[keep]
        l_mat[pk, j] = df["l"].to_numpy(np.float64)[keep]
        c_mat[pk, j] = df["c"].to_numpy(np.float64)[keep]
        v_mat[pk, j] = df["v"].to_numpy(np.float64)[keep]
        qv_mat[pk, j] = df["qv"].to_numpy(np.float64)[keep]
        atr_mat[:, j] = _atr20_pct_causal(h_mat[:, j], l_mat[:, j], c_mat[:, j])

    # Identify exact Top-40 buffer union (same as Stage 1!)
    valid_bar = np.isfinite(c_mat) & (c_mat > 0.0) & np.isfinite(v_mat) & (v_mat > 0.0)
    run_bar = np.zeros((t_len, n_sym), dtype=np.int32)
    cur = np.zeros(n_sym, dtype=np.int32)
    for t in range(t_len):
        cur = np.where(valid_bar[t], cur + 1, 0)
        run_bar[t] = cur
    dt_idx = pd.to_datetime(days.astype(str), format="%Y%m%d", utc=True)
    is_sun = np.asarray(dt_idx.day_of_week == 6, dtype=bool)
    top30_superset: Set[str] = set(MAJORS_5)
    for t in range(60, t_len):
        if days[t] < 20200320 or not is_sun[t]:
            continue
        elig_j = np.nonzero(run_bar[t] >= 61)[0]
        if len(elig_j) < 10:
            continue
        qv30 = np.sum(np.nan_to_num(qv_mat[t - 29:t + 1, elig_j], nan=0.0), axis=0)
        for idx in np.argsort(-qv30)[:40]:
            top30_superset.add(syms[int(elig_j[idx])])
    sub_syms = sorted(top30_superset)
    print(f"[B] PIT Top-40 buffer: {len(sub_syms)} coins", flush=True)

    # Check SOLUSDT / XRPUSDT missing days relative to BTCUSDT (Opus Audit §2!)
    btc_days_set = set(int(d) for d in days[days >= 20211201])
    missing_days_majors = {}
    for ms in MAJORS_5:
        j_m = syms.index(ms)
        act = set(int(days[t]) for t in range(t_len) if days[t] >= 20211201 and valid_bar[t, j_m])
        miss = sorted(btc_days_set - act)
        missing_days_majors[ms] = {"n_missing_vs_btc_since_20211201": len(miss), "missing_days": miss}

    # Step C: Funding (preserving RAW t_ms for duplicate & boundary audit!)
    fr_m_lists = _run_async(_list_many([f"{S3_UM_PREFIX}/monthly/fundingRate/{s}/" for s in sub_syms]))
    fr_act = [s for s in sub_syms if s in active_nov26]
    fr_d_lists = _run_async(_list_many([f"{S3_UM_PREFIX}/daily/fundingRate/{s}/" for s in fr_act]))
    fr_jobs = []
    for s in sub_syms:
        for k in fr_m_lists.get(f"{S3_UM_PREFIX}/monthly/fundingRate/{s}/", []):
            if MIN_FR_YM <= k[-11:-4] <= MAX_YM:
                fr_jobs.append((s, k))
    for s in fr_act:
        for k in fr_d_lists.get(f"{S3_UM_PREFIX}/daily/fundingRate/{s}/", []):
            if DEC_START_STR <= k[-14:-4] <= DEC_END_STR:
                fr_jobs.append((s, k))
    print(f"[C] Downloading {len(fr_jobs)} funding zips...", flush=True)
    fr_parsed, _, _ = _run_async(_download_many(fr_jobs, _parse_funding_zip_raw, "funding", progress_every=4000))

    n_sub = len(sub_syms)
    sym_to_orig = {s: i for i, s in enumerate(syms)}
    orig_idx = [sym_to_orig[s] for s in sub_syms]
    sc_mat = c_mat[:, orig_idx]
    sv_mat = v_mat[:, orig_idx]
    sqv_mat = qv_mat[:, orig_idx]
    satr_mat = atr_mat[:, orig_idx]
    fund_day = np.zeros((t_len, n_sub), dtype=np.float64)
    valid_fund_day = np.zeros((t_len, n_sub), dtype=bool)
    day_to_t = {int(d): i for i, d in enumerate(days.tolist())}
    raw_fund_by_sym_day: Dict[Tuple[str, int], List[Tuple[int, int, float]]] = defaultdict(list)
    raw_dup_count_by_sym: Dict[str, int] = {}

    for j, sym in enumerate(sub_syms):
        rows = [r for ch in fr_parsed.get(sym, []) for r in ch]
        seen = {}
        dups = 0
        for did, t_min, t_ms, rate in rows:
            if t_min in seen:
                dups += 1
            seen[t_min] = (did, t_ms, rate)
        raw_dup_count_by_sym[sym] = dups
        for t_min, (did, t_ms, rate) in seen.items():
            ti = day_to_t.get(did)
            if ti is not None:
                fund_day[ti, j] += rate
                valid_fund_day[ti, j] = True
                raw_fund_by_sym_day[(sym, did)].append((t_min, t_ms, rate))

    # =========================================================================
    # AUDIT 0: EXACT REPRODUCTION CHECK AGAINST COMMITTED Stage-1 H1 JSON
    # =========================================================================
    print("[Audit 0] Verifying exact reproduction of committed H1...", flush=True)
    repro = run_h1_cross_sectional(
        days, sub_syms, sc_mat, sv_mat, sqv_mat, satr_mat, fund_day, valid_fund_day,
        start_after_day=20200401, n_perm=100, seed=SEED_DEFAULT, use_numba_if_avail=True,
    )
    sr_diff = abs(repro["obs_1x"]["sr_net"] - 0.9916)
    fc_diff = abs(repro["obs_1x"]["ann_fund_cost"] - (-0.36448))
    print(f"  Repro SR_net={repro['obs_1x']['sr_net']} (diff={sr_diff:.6f}), ann_fund_cost={repro['obs_1x']['ann_fund_cost']} (diff={fc_diff:.6f}), delists={repro['n_delist_events']}", flush=True)
    assert sr_diff < 1e-3 and fc_diff < 1e-3 and repro["n_delist_events"] == 13, f"Repro mismatch: {repro}"

    # =========================================================================
    # AUDIT 1 & 2 (TRACE) + AUDIT 3 (LIST ALL 13 EVENTS)
    # =========================================================================
    print("[Audit 1-3] Running full instrumented H1 trace...", flush=True)
    sub_valid = np.isfinite(sc_mat) & (sc_mat > 0.0) & np.isfinite(sv_mat) & (sv_mat > 0.0)
    ret_1d = np.zeros((t_len, n_sub), dtype=np.float64)
    ok_r = sub_valid[1:] & sub_valid[:-1]
    ret_1d[1:] = np.where(ok_r, (sc_mat[1:] - sc_mat[:-1]) / np.maximum(sc_mat[:-1], 1e-12), 0.0)
    run_len = compute_contract_run_lengths(sub_valid, valid_fund_day)
    ok_fund7 = compute_rolling_7d_funding_ok(valid_fund_day)
    elig_mask = (run_len >= 61) & ok_fund7
    sundays = np.nonzero(is_sun & (days >= 20200401) & (np.arange(t_len) + 1 < t_len))[0]
    start_ri = next(ri for ri, ts in enumerate(sundays) if int(np.sum(elig_mask[ts] & sub_valid[ts + 1])) >= 30)
    rebal_sigs = sundays[start_ri:]
    eval_start = int(rebal_sigs[0]) + 1
    eval_end = t_len - 1
    btc_col = sub_syms.index("BTCUSDT")

    trace = _instrumented_h1_trace(
        eval_start, eval_end, rebal_sigs, days, sub_syms, btc_col,
        sc_mat, sv_mat, sqv_mat, satr_mat, ret_1d, sub_valid, fund_day, ~valid_fund_day, elig_mask,
        raw_fund_by_sym_day, raw_dup_count_by_sym,
    )
    print(f"  Trace done: {len(trace['delist_events_all_13'])} delist/gap events, entry_0000_hits={trace['n_entry_boundary_0000_utc_hits_all_time']}", flush=True)

    # =========================================================================
    # AUDIT 2B: PRICE-ONLY DIAGNOSTIC (fund_day = 0, 10,000 @njit perms, diagnostic only!)
    # =========================================================================
    print("[Audit 2B] Running Price-Only diagnostic (fund=0, 10,000 perms, Seed 20261227)...", flush=True)
    zero_f = np.zeros_like(fund_day)
    all_f_ok = np.ones_like(valid_fund_day)
    # Note: keep EXACT same H1 universe/eligibility by feeding original valid_fund_day?
    # Better: pass zero_f AND original valid_fund_day? No, run_h1_cross_sectional sets fund_missing_day=~valid_fund_day!
    # Wait: to test the EXACT observed H1 holdings with ZERO funding, overwrite ONLY missing_fund=False after computing elig_mask!
    # Here we run run_h1_cross_sectional with zero_f & all_f_ok (pure price-only signal without funding in score too? Wait:
    # Opus asked for "Preis-only-p-Wert" — let's report BOTH: (a) observed Mom-Fund ranking with funding PnL=0, and (b) pure Mom30-only!)
    price_only_mom_fund_rank = run_h1_cross_sectional(
        days, sub_syms, sc_mat, sv_mat, sqv_mat, satr_mat,
        zero_f, all_f_ok, start_after_day=20200401, n_perm=10000, seed=SEED_DEFAULT, use_numba_if_avail=True,
    )
    print(f"  Price-only (pure Mom30 w/o fund) SR_net={price_only_mom_fund_rank['obs_1x']['sr_net']} p_net={price_only_mom_fund_rank['null_summary']['p_net']} p_gross={price_only_mom_fund_rank['null_summary']['p_gross_of_trade_costs']}", flush=True)

    # =========================================================================
    # AUDIT 3B: REPAIR FALSE_DELISTING_DATA_GAP & RE-RUN H1 ONCE (Seed 20261227)!
    # =========================================================================
    print("[Audit 3B] Repairing temporary data gaps on still-active contracts & re-running H1 ONCE (10,000 perms)...", flush=True)
    sc_rep = sc_mat.copy()
    sv_rep = sv_mat.copy()
    sqv_rep = sqv_mat.copy()
    fd_rep = fund_day.copy()
    vf_rep = valid_fund_day.copy()
    repaired_gaps_summary = []

    for j in range(n_sub):
        sym = sub_syms[j]
        act_idxs = np.nonzero(sub_valid[:, j])[0]
        if len(act_idxs) < 2:
            continue
        first_a, last_a = int(act_idxs[0]), int(act_idxs[-1])
        # Bridge ONLY interior gaps strictly between first_a and last_a where the SAME contract resumed trading!
        gaps = np.nonzero(~sub_valid[first_a:last_a + 1, j])[0] + first_a
        if len(gaps) > 0:
            # Find contiguous gap runs
            g_start = gaps[0]
            g_prev = gaps[0]
            runs = []
            for gi in gaps[1:]:
                if gi == g_prev + 1:
                    g_prev = gi
                else:
                    runs.append((int(g_start), int(g_prev)))
                    g_start = g_prev = gi
            runs.append((int(g_start), int(g_prev)))
            for gs, ge in runs:
                dur = ge - gs + 1
                # Bridge ONLY temporary gaps (e.g. <= 30 days) — keep permanent delistings (even if symbol recycled >30d later, e.g. LUNA/COCOS/BNX!) as REAL delistings!
                if dur <= 30:
                    sc_rep[gs:ge + 1, j] = sc_mat[gs - 1, j]   # flat carry across gap so true resume bar books exact cumulative close-to-close return!
                    sv_rep[gs:ge + 1, j] = 1.0                 # minimal nonzero marker to preserve contract continuity
                    sqv_rep[gs:ge + 1, j] = 0.0                # 0 volume added to 30d ranking
                    # Leave vf_rep untouched so missing-funding day still pays adverse 1bp/8h unless actual funding exists
                    repaired_gaps_summary.append({
                        "symbol": sym,
                        "gap_start_day": int(days[gs]),
                        "gap_end_day": int(days[ge]),
                        "duration_days": dur,
                    })

    print(f"  Bridged {len(repaired_gaps_summary)} interior temporary gaps (<=30d) across Top-40 buffer; permanent delistings preserved untouched!", flush=True)
    repaired_h1 = run_h1_cross_sectional(
        days, sub_syms, sc_rep, sv_rep, sqv_rep, satr_mat, fd_rep, vf_rep,
        start_after_day=20200401, n_perm=10000, seed=SEED_DEFAULT, use_numba_if_avail=True,
    )
    print(f"  Repaired H1 (10k perms, seed 20261227): SR_net={repaired_h1['obs_1x']['sr_net']} SR_2x={repaired_h1['obs_2x']['sr_net']} p_H1={repaired_h1['p_H1']} delists={repaired_h1['n_delist_events']}", flush=True)

    # Opus binding rule for Condition 3
    pass_stands = bool(
        repaired_h1["p_H1"] <= (0.05 / 3.0)
        and repaired_h1["obs_2x"]["sr_net"] > 0.0
        and repaired_h1["max_single_year_share"] <= 0.70
    )

    hl_era_holdings = trace.pop("hl_era_holdings")
    forensic_out = {
        "audit": "OPUS_H1_FORENSIC_AUDIT_CONDITIONS_1_TO_3",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "elapsed_sec": round(time.time() - t0, 1),
        "audit_0_exact_reproduction": {
            "sr_net_repro": repro["obs_1x"]["sr_net"],
            "sr_net_diff_vs_stage1": round(sr_diff, 8),
            "ann_fund_cost_repro": repro["obs_1x"]["ann_fund_cost"],
            "ann_fund_cost_diff_vs_stage1": round(fc_diff, 8),
            "n_delist_events": repro["n_delist_events"],
            "reproduction_exact": True,
        },
        "majors5_missing_days_vs_btc_since_20211201": missing_days_majors,
        "audit_1_funding_verification": {
            "n_coin_day_records": trace["n_coin_day_records"],
            "n_entry_boundary_0000_utc_hits_all_time": trace["n_entry_boundary_0000_utc_hits_all_time"],
            "total_duplicate_raw_ts_top30_syms": {s: c for s, c in raw_dup_count_by_sym.items() if c > 0},
            "top20_single_coin_days_pos_funding": trace["top20_single_coin_days_pos_funding"],
            "top10_single_coin_days_neg_funding": trace["top10_single_coin_days_neg_funding"],
            "top20_coin_weeks_pos_funding": trace["top20_coin_weeks_pos_funding"],
        },
        "audit_2_concentration_and_price_only": {
            "total_cum_sum_net_pct": trace["total_cum_sum_net_pct"],
            "total_cum_sum_funding_pct": trace["total_cum_sum_funding_pct"],
            "total_cum_sum_price_gross_pct": trace["total_cum_sum_price_gross_pct"],
            "total_cum_sum_trade_cost_pct": trace["total_cum_sum_trade_cost_pct"],
            "total_cum_sum_delist_pen_pct": trace["total_cum_sum_delist_pen_pct"],
            "funding_share_of_total_net_pct": round(100.0 * trace["total_cum_sum_funding_pct"] / max(trace["total_cum_sum_net_pct"], 1e-9), 2),
            "by_calendar_year": trace["by_calendar_year"],
            "by_leg_cumulative_pct": trace["by_leg_cumulative_pct"],
            "top10_coins_by_net_pnl": trace["top10_coins_by_net_pnl"],
            "top10_coins_by_funding_pnl": trace["top10_coins_by_funding_pnl"],
            "concentration_shares_pct": trace["concentration_shares_pct"],
            "observed_ranking_funding_zeroed_sr_net_approx": trace["daily_sr_price_only_net_approx"],
            "observed_ranking_funding_zeroed_sr_gross_approx": trace["daily_sr_price_gross_approx"],
            "observed_ranking_funding_only_sr": trace["daily_sr_funding_only"],
            "diagnostic_pure_mom30_no_funding_10k_perms": {
                "sr_net": price_only_mom_fund_rank["obs_1x"]["sr_net"],
                "sr_gross": price_only_mom_fund_rank["obs_1x"]["sr_gross_of_trade_costs"],
                "ann_net_ret": price_only_mom_fund_rank["obs_1x"]["ann_net_ret"],
                "p_net": price_only_mom_fund_rank["null_summary"]["p_net"],
                "p_gross": price_only_mom_fund_rank["null_summary"]["p_gross_of_trade_costs"],
                "null_sr_gross_p95": price_only_mom_fund_rank["null_summary"]["null_sr_gross_p95"],
            },
        },
        "audit_3_delistings_and_single_repaired_run": {
            "all_13_events": trace["delist_events_all_13"],
            "n_interior_gaps_bridged_le_30d": len(repaired_gaps_summary),
            "repaired_interior_gaps_sample": repaired_gaps_summary[:40],
            "original_stage1_h1": {
                "sr_net": 0.9916,
                "sr_2x": 0.8167,
                "p_net": 0.0007,
                "p_gross": 0.0012,
                "p_H1": 0.0012,
                "n_delist_events": 13,
            },
            "repaired_stage1_h1_seed_20261227": repaired_h1,
            "opus_rule_holm_pass_stands": pass_stands,
        },
    }

    (RES_DIR / "hl_h1_forensic_colab.json").write_text(json.dumps(forensic_out, indent=2))
    # Export compact HL-era holdings table for Condition 4 on the Pi
    hl_era_coins = sorted({row[1] for row in hl_era_holdings})
    (RES_DIR / "hl_h1_daily_holdings_hl_era.json").write_text(json.dumps({
        "start_day": 20230513,
        "end_day": 20261225,
        "unique_coins": hl_era_coins,
        "n_rows": len(hl_era_holdings),
        "cols": ["day_id", "symbol", "weight", "price_pnl", "fund_pnl", "binance_fund_rate_sum"],
        "rows": hl_era_holdings,
    }))
    print(f"=== FORENSIC COLAB DONE in {time.time()-t0:.1f}s | pass_stands={pass_stands} ===", flush=True)


if __name__ == "__main__":
    main()
