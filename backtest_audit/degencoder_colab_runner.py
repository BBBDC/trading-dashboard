#!/usr/bin/env python3
"""
backtest_audit/degencoder_colab_runner.py
=========================================
Orchestrates the full Google Colab run for the fine-grained 14-indicator degencoder study:
1. Runs degencoder_data_packager.py locally (unless --skip-pack) to create payload.tar.
2. Provisions a Colab CPU VM via /home/admin/.local/bin/colab (retries HTTP 503).
3. Uploads payload.tar and executes remote_runner.py (Numba + Causality/Parity gate + BH-FDR).
4. Downloads summary.json, full_results.json.gz, full_results.csv.gz, dashboard_payload.json.gz.
5. ALWAYS stops the Colab VM in finally:, cleans up /tmp/degencoder_study_pack/, and verifies
   `colab sessions` / `colab usage`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import gzip
import hashlib
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import List, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
COLAB_BIN = "/home/admin/.local/bin/colab"
PACK_DIR = Path("/tmp/degencoder_study_pack")
OUT_DIR = BASE_DIR / "knowledge_base" / "degencoder_single_study"
DASH_JSON = BASE_DIR / "dashboard" / "degencoder_single_study.json"
SESSION_NAME = "dgc-single-study"
CHUNK_BYTES = 12 * 1024 * 1024  # 12 MiB raw (~16 MiB base64 JSON)

REMOTE_RUNNER_CODE = r'''#!/usr/bin/env python3
import csv
import gzip
import hashlib
import json
import math
import os
import subprocess
import sys
import tarfile
import time
from collections import defaultdict
from pathlib import Path

t0 = time.time()
print(f"[COLAB] Starting degencoder single-indicator study | CPUs={os.cpu_count()}", flush=True)

# Ensure numba & pyarrow are available
for pkg in ("pyarrow", "numba"):
    try:
        __import__(pkg)
    except ImportError:
        print(f"[COLAB] Installing {pkg}...", flush=True)
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", pkg])

import numpy as np
import pyarrow.parquet as pq

WORK = Path("/content/dgc_work")
OUT = Path("/content/dgc_out")
WORK.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)

# Reassemble chunked upload & verify SHA-256
meta_path = Path("/content/dgc_upload_meta.json")
tar_dst = Path("/content/dgc_payload.tar")
assert meta_path.exists(), "Missing /content/dgc_upload_meta.json"
up_meta = json.loads(meta_path.read_text(encoding="utf-8"))
num_chunks = int(up_meta["num_chunks"])
print(f"[COLAB] Reassembling {num_chunks} chunks into {tar_dst}...", flush=True)
h_sha = hashlib.sha256()
total_bytes = 0
with open(tar_dst, "wb") as fout:
    for idx in range(num_chunks):
        part_p = Path(f"/content/dgc_part_{idx:03d}")
        assert part_p.exists(), f"Missing uploaded chunk: {part_p}"
        with open(part_p, "rb") as fin:
            while True:
                buf = fin.read(4 * 1024 * 1024)
                if not buf:
                    break
                fout.write(buf)
                h_sha.update(buf)
                total_bytes += len(buf)
        part_p.unlink()

actual_sha = h_sha.hexdigest()
assert total_bytes == int(up_meta["total_bytes"]), f"Size mismatch: {total_bytes} != {up_meta['total_bytes']}"
assert actual_sha == up_meta["sha256"], f"SHA-256 mismatch: {actual_sha} != {up_meta['sha256']}"
print(f"[COLAB] Reassembly verified ({total_bytes / (1024*1024):.2f} MB, sha256={actual_sha[:12]}...)", flush=True)

print("[COLAB] Extracting payload...", flush=True)
with tarfile.open(tar_dst, "r") as tf:
    tf.extractall(WORK, filter="data")
tar_dst.unlink()
meta_path.unlink()

sys.path.insert(0, str(WORK))
import degencoder_single_engine as eng

print(f"[COLAB] Engine loaded | HAS_NUMBA={eng.HAS_NUMBA} | indicators={eng.INDICATOR_COUNT}", flush=True)

manifest = json.loads((WORK / "manifest.json").read_text(encoding="utf-8"))
series_meta = {int(s["series_id"]): s for s in manifest["series"]}
timeframes = manifest["timeframes"]

# Step A: Mandatory Rule-0 Causality + Python-vs-Numba Parity self-test on real packaged series
test_pq = None
for cand_tf in ("1d", "4h", "1h"):
    p = WORK / f"tf_{cand_tf}.parquet"
    if p.exists():
        test_pq = p
        break
assert test_pq is not None, "No parquet file found for self-test!"
tbl_test = pq.read_table(test_pq)
sids_t = tbl_test.column("series_id").to_numpy()
uniq_t = np.unique(sids_t)
tested_count = 0
for sid_cand in uniq_t:
    mask = sids_t == sid_cand
    if int(np.sum(mask)) >= 360:
        t_c = tbl_test.column("t").to_numpy()[mask][:360]
        o_c = tbl_test.column("o").to_numpy()[mask][:360]
        h_c = tbl_test.column("h").to_numpy()[mask][:360]
        l_c = tbl_test.column("l").to_numpy()[mask][:360]
        c_c = tbl_test.column("c").to_numpy()[mask][:360]
        v_c = tbl_test.column("v").to_numpy()[mask][:360]
        bars_c = [{"t": int(t_c[i]), "o": float(o_c[i]), "h": float(h_c[i]), "l": float(l_c[i]), "c": float(c_c[i]), "v": float(v_c[i])} for i in range(360)]
        st_res = eng.run_causality_and_parity_self_test(bars_c)
        tested_count += 1
        print(f"[COLAB] Self-test PASS on sid={int(sid_cand)} ({series_meta[int(sid_cand)]['symbol']} {series_meta[int(sid_cand)]['tf']}): {st_res}", flush=True)
        if tested_count >= 2:
            break
assert tested_count >= 1, "Failed to find >=360 bar series for self-test!"
del tbl_test

# TV parity notes per indicator
TV_PARITY = {
    "DGC_BuySellArea": "TV ~100% verifiziert",
    "DGC_GoodBuySell": "Kalibrierter Nachbau",
    "DGC_GoodBuySell_ExNTZ": "Kalibrierter Nachbau (ex-NTZ)",
    "DGC_NoTradeZone": "TV ~100% verifiziert (Kontrolle)",
    "DGC_AlignmentEnds": "Kalibrierter Nachbau (WMA233 Cross)",
    "DGC_ChaosBandBreak": "TV-Bänder ~100% (t-1 Fix)",
    "DGC_InstPocket": "TV-Bänder ~100%",
    "DGC_OB_All": "TV 99.5% verifiziert",
    "DGC_OB_GradeA_Sweep": "TV 99.5% + Sweep≥2ATR",
    "DGC_FVG": "1-Tick-Wick-Regel",
    "DGC_VSA_Climax": "Wyckoff VSA ≥1.8×SMA20",
    "DGC_VSA_NoSupply": "Wyckoff VSA ≤0.8×SMA20",
    "COMP_RSIDiv": "Kausales 5-Bar-Fraktal",
    "COMP_GoldenPocket": "Kausales 0.618–0.65 Retracement",
}

DIR_MAP = [(0, "ALL"), (1, "LONG"), (-1, "SHORT")]

# Memory-safe streaming accumulators (prevents OOM on 20.5M bars!):
# Forward stats use exact O(1) float64 sums/counts + 0.01% int32 histogram for med_ret_5.
# Trade arrays are stored once per atomic (is_cal, cls, ind_id, d_name, sp) for the
# current TF, finalized & freed at the end of every TF; GLOBAL_ALL_TFS compacts once per TF.
HIST_MIN = -100.0
HIST_MAX = 100.0
HIST_BINS = 20001  # 0.01% resolution in [-100%, +100%]

def _new_fwd_acc():
    return np.zeros(17, dtype=np.float64)

def _new_hist():
    return np.zeros(HIST_BINS, dtype=np.int32)

def _update_fwd_acc(acc, hist, fr1, fr3, fr5, fr10, fmfe, fmae):
    n_sig = fr1.shape[0]
    if n_sig == 0:
        return
    acc[0] += float(n_sig)
    v1 = fr1[np.isfinite(fr1)]
    if v1.shape[0] > 0:
        acc[1] += float(v1.shape[0])
        acc[2] += float(np.sum(v1 > 0.0))
        acc[3] += float(np.sum(v1))
    v3 = fr3[np.isfinite(fr3)]
    if v3.shape[0] > 0:
        acc[4] += float(v3.shape[0])
        acc[5] += float(np.sum(v3 > 0.0))
        acc[6] += float(np.sum(v3))
    v5 = fr5[np.isfinite(fr5)]
    if v5.shape[0] > 0:
        acc[7] += float(v5.shape[0])
        acc[8] += float(np.sum(v5 > 0.0))
        acc[9] += float(np.sum(v5))
        bins = np.rint(v5 * 100.0).astype(np.int64) + 10000
        bins = np.clip(bins, 0, HIST_BINS - 1)
        hist += np.bincount(bins, minlength=HIST_BINS).astype(np.int32)
    v10 = fr10[np.isfinite(fr10)]
    if v10.shape[0] > 0:
        acc[10] += float(v10.shape[0])
        acc[11] += float(np.sum(v10 > 0.0))
        acc[12] += float(np.sum(v10))
    vmf = fmfe[np.isfinite(fmfe)]
    if vmf.shape[0] > 0:
        acc[13] += float(vmf.shape[0])
        acc[14] += float(np.sum(vmf))
    vma = fmae[np.isfinite(fmae)]
    if vma.shape[0] > 0:
        acc[15] += float(vma.shape[0])
        acc[16] += float(np.sum(vma))

def _finalize_fwd(acc, hist):
    n_sig = int(round(acc[0]))
    if n_sig == 0:
        return {
            "n_sig": 0, "hit_1": 0.0, "hit_3": 0.0, "hit_5": 0.0, "hit_10": 0.0,
            "avg_ret_1": 0.0, "avg_ret_3": 0.0, "avg_ret_5": 0.0, "avg_ret_10": 0.0,
            "med_ret_5": 0.0, "avg_mfe_5": 0.0, "avg_mae_5": 0.0, "asym_5": 0.0,
        }
    def _pair(cnt, hits, sm):
        return (round(hits / cnt * 100.0, 1), round(sm / cnt, 3)) if cnt > 0 else (0.0, 0.0)
    h1, a1 = _pair(acc[1], acc[2], acc[3])
    h3, a3 = _pair(acc[4], acc[5], acc[6])
    h5, a5 = _pair(acc[7], acc[8], acc[9])
    h10, a10 = _pair(acc[10], acc[11], acc[12])
    avg_mf = (acc[14] / acc[13]) if acc[13] > 0 else 0.0
    avg_ma = (acc[16] / acc[15]) if acc[15] > 0 else 0.0
    asym = min(99.0, avg_mf / avg_ma) if avg_ma > 1e-9 else (99.0 if avg_mf > 0.0 else 0.0)
    tot_h = int(np.sum(hist))
    if tot_h > 0:
        csum = np.cumsum(hist, dtype=np.int64)
        idx = int(np.searchsorted(csum, (tot_h + 1) // 2))
        med5 = (idx - 10000) / 100.0
    else:
        med5 = 0.0
    return {
        "n_sig": n_sig, "hit_1": h1, "hit_3": h3, "hit_5": h5, "hit_10": h10,
        "avg_ret_1": a1, "avg_ret_3": a3, "avg_ret_5": a5, "avg_ret_10": a10,
        "med_ret_5": round(med5, 3), "avg_mfe_5": round(avg_mf, 3), "avg_mae_5": round(avg_ma, 3), "asym_5": round(asym, 3),
    }

def _finalize_pool_entry(sc, gc, gtf, ind_id, d_name, sp, d_list, r1_list, r2_list, acc, hist):
    if d_list:
        days_cat = np.concatenate(d_list)
        r1_cat = np.concatenate(r1_list)
        r2_cat = np.concatenate(r2_list)
        sm = eng.summarize_trades(days_cat, r1_cat, r2_cat, compute_clustered=True)
    else:
        sm = eng.summarize_trades(np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64))
    fw = _finalize_fwd(acc, hist)
    if sm["trades"] == 0 and fw["n_sig"] == 0:
        return None
    return {
        "scope": sc, "cls": gc, "tf": gtf, "ind_id": ind_id,
        "indicator": eng.INDICATOR_NAMES[ind_id], "dir": d_name, "split": sp, "q_fdr": 1.0,
        **sm, **fw,
    }

import gc as _gc
import resource as _res

# Cross-TF GLOBAL_ALL_TFS accumulators (only 168 keys max!)
gat_days = defaultdict(list)
gat_r1 = defaultdict(list)
gat_r2 = defaultdict(list)
gat_facc = defaultdict(_new_fwd_acc)
gat_fhist = defaultdict(_new_hist)

pooled_records = []
indiv_records = []
total_series_processed = 0
total_bars_processed = 0

for tf in timeframes:
    pq_path = WORK / f"tf_{tf}.parquet"
    if not pq_path.exists():
        continue
    t_tf = time.time()
    tbl = pq.read_table(pq_path)
    sid_col = tbl.column("series_id").to_numpy()
    t_col = tbl.column("t").to_numpy()
    o_col = tbl.column("o").to_numpy()
    h_col = tbl.column("h").to_numpy()
    l_col = tbl.column("l").to_numpy()
    c_col = tbl.column("c").to_numpy()
    v_col = tbl.column("v").to_numpy()

    # Per-TF atomic accumulators: key = (is_cal, cls_name, ind_id, d_name, split_name)
    tf_days = defaultdict(list)
    tf_r1 = defaultdict(list)
    tf_r2 = defaultdict(list)
    tf_facc = defaultdict(_new_fwd_acc)
    tf_fhist = defaultdict(_new_hist)

    n_rows = sid_col.shape[0]
    if n_rows == 0:
        continue
    breaks = np.flatnonzero(sid_col[1:] != sid_col[:-1]) + 1
    starts = np.concatenate(([0], breaks))
    ends = np.concatenate((breaks, [n_rows]))

    tf_cnt = 0
    for s_pos, e_pos in zip(starts, ends):
        sid = int(sid_col[s_pos])
        meta = series_meta[sid]
        t_arr = np.ascontiguousarray(t_col[s_pos:e_pos], dtype=np.int64)
        o_arr = np.ascontiguousarray(o_col[s_pos:e_pos], dtype=np.float64)
        h_arr = np.ascontiguousarray(h_col[s_pos:e_pos], dtype=np.float64)
        l_arr = np.ascontiguousarray(l_col[s_pos:e_pos], dtype=np.float64)
        c_arr = np.ascontiguousarray(c_col[s_pos:e_pos], dtype=np.float64)
        v_arr = np.ascontiguousarray(v_col[s_pos:e_pos], dtype=np.float64)
        n = int(c_arr.shape[0])
        if n < eng.MIN_SERIES_LEN:
            continue

        split_type = meta["split_type"]
        is_cal = 1 if split_type == "CALENDAR_HOLDOUT" else 0
        split_idx = int(meta["split_idx"])
        cost_rt = float(meta["cost_rt"])
        cls_name = meta["asset_class"]

        is_start = 234
        is_end = (split_idx - 1) if split_type != "IS_ONLY" else (n - 1)
        has_oos = (split_type != "IS_ONLY") and (split_idx < n - 1) and ((n - split_idx) >= 5)
        oos_start = max(234, split_idx)
        oos_end = n - 1

        sigs, atr14 = eng.compute_base_and_signals(o_arr, h_arr, l_arr, c_arr, v_arr, use_numba=True)

        for ind_id in range(eng.INDICATOR_COUNT):
            sig_vec = sigs[ind_id]
            for d_val, d_name in DIR_MAP:
                if is_end > is_start:
                    d_is, r1_is, r2_is = eng.simulate_indicator_window(
                        t_arr, o_arr, h_arr, l_arr, c_arr, atr14, sig_vec, is_start, is_end, d_val, cost_rt, use_numba=True
                    )
                    f_is = eng.compute_forward_arrays(
                        o_arr, h_arr, l_arr, c_arr, sig_vec, max(233, is_start - 1), is_end, d_val, use_numba=True
                    )
                else:
                    d_is = np.empty(0, dtype=np.int64)
                    r1_is = np.empty(0, dtype=np.float64)
                    r2_is = np.empty(0, dtype=np.float64)
                    empty_f = np.empty(0, dtype=np.float64)
                    f_is = (empty_f, empty_f, empty_f, empty_f, empty_f, empty_f)

                if has_oos and oos_end > oos_start:
                    d_oos, r1_oos, r2_oos = eng.simulate_indicator_window(
                        t_arr, o_arr, h_arr, l_arr, c_arr, atr14, sig_vec, oos_start, oos_end, d_val, cost_rt, use_numba=True
                    )
                    f_oos = eng.compute_forward_arrays(
                        o_arr, h_arr, l_arr, c_arr, sig_vec, max(233, oos_start - 1), oos_end, d_val, use_numba=True
                    )
                else:
                    d_oos = np.empty(0, dtype=np.int64)
                    r1_oos = np.empty(0, dtype=np.float64)
                    r2_oos = np.empty(0, dtype=np.float64)
                    empty_f = np.empty(0, dtype=np.float64)
                    f_oos = (empty_f, empty_f, empty_f, empty_f, empty_f, empty_f)

                ak_is = (is_cal, cls_name, ind_id, d_name, "IS")
                if r1_is.shape[0] > 0:
                    tf_days[ak_is].append(d_is.astype(np.int32))
                    tf_r1[ak_is].append(r1_is)
                    tf_r2[ak_is].append(r2_is)
                if f_is[0].shape[0] > 0:
                    _update_fwd_acc(tf_facc[ak_is], tf_fhist[ak_is], *f_is)

                if has_oos:
                    ak_oos = (is_cal, cls_name, ind_id, d_name, "OOS")
                    if r1_oos.shape[0] > 0:
                        tf_days[ak_oos].append(d_oos.astype(np.int32))
                        tf_r1[ak_oos].append(r1_oos)
                        tf_r2[ak_oos].append(r2_oos)
                    if f_oos[0].shape[0] > 0:
                        _update_fwd_acc(tf_facc[ak_oos], tf_fhist[ak_oos], *f_oos)

                sm_is = eng.summarize_trades(d_is, r1_is, r2_is, compute_clustered=True)
                sm_oos = eng.summarize_trades(d_oos, r1_oos, r2_oos, compute_clustered=False)
                fw_is = eng.summarize_forward(*f_is)
                fw_oos = eng.summarize_forward(*f_oos)

                indiv_records.append({
                    "sid": sid,
                    "symbol": meta["symbol"],
                    "asset_class": cls_name,
                    "tf": tf,
                    "source": meta["source"],
                    "split_type": split_type,
                    "ind_id": ind_id,
                    "indicator": eng.INDICATOR_NAMES[ind_id],
                    "dir": d_name,
                    "is": sm_is,
                    "oos": sm_oos,
                    "fwd_is": fw_is,
                    "fwd_oos": fw_oos,
                    "q_fdr": 1.0,
                })

        tf_cnt += 1
        total_series_processed += 1
        total_bars_processed += n

    # Finalize (cls, tf) and (GLOBAL, tf) pools for BOTH scopes, compact into GLOBAL_ALL_TFS, and FREE TF arrays!
    atomic_keys = set(tf_r1.keys()) | set(tf_facc.keys())
    classes_in_tf = sorted({k[1] for k in atomic_keys})
    for sc_name, allowed_cals in (("ALL_SERIES", (0, 1)), ("CALENDAR_HOLDOUT_ONLY", (1,))):
        for ind_id in range(eng.INDICATOR_COUNT):
            for _, d_name in DIR_MAP:
                for sp in ("IS", "OOS"):
                    g_dl, g_r1, g_r2 = [], [], []
                    g_acc = _new_fwd_acc()
                    g_hist = _new_hist()
                    for cls_n in classes_in_tf:
                        c_dl, c_r1, c_r2 = [], [], []
                        c_acc = _new_fwd_acc()
                        c_hist = _new_hist()
                        for ic in allowed_cals:
                            ak = (ic, cls_n, ind_id, d_name, sp)
                            if ak in tf_r1:
                                c_dl.extend(tf_days[ak])
                                c_r1.extend(tf_r1[ak])
                                c_r2.extend(tf_r2[ak])
                            if ak in tf_facc:
                                c_acc += tf_facc[ak]
                                c_hist += tf_fhist[ak]
                        rec = _finalize_pool_entry(sc_name, cls_n, tf, ind_id, d_name, sp, c_dl, c_r1, c_r2, c_acc, c_hist)
                        if rec is not None:
                            pooled_records.append(rec)
                        if c_dl:
                            g_dl.extend(c_dl)
                            g_r1.extend(c_r1)
                            g_r2.extend(c_r2)
                        g_acc += c_acc
                        g_hist += c_hist
                    rec_g = _finalize_pool_entry(sc_name, "GLOBAL", tf, ind_id, d_name, sp, g_dl, g_r1, g_r2, g_acc, g_hist)
                    if rec_g is not None:
                        pooled_records.append(rec_g)

    # Compact atomic TF buckets into GLOBAL_ALL_TFS (1 single concat per key!)
    for ak in atomic_keys:
        ic, _, ind_id, d_name, sp = ak
        gk = (ic, ind_id, d_name, sp)
        if ak in tf_r1:
            gat_days[gk].append(np.concatenate(tf_days[ak]))
            gat_r1[gk].append(np.concatenate(tf_r1[ak]))
            gat_r2[gk].append(np.concatenate(tf_r2[ak]))
        if ak in tf_facc:
            gat_facc[gk] += tf_facc[ak]
            gat_fhist[gk] += tf_fhist[ak]

    del tbl, sid_col, t_col, o_col, h_col, l_col, c_col, v_col
    del tf_days, tf_r1, tf_r2, tf_facc, tf_fhist
    _gc.collect()
    rss_mb = _res.getrusage(_res.RUSAGE_SELF).ru_maxrss / 1024.0
    print(f"[COLAB] TF={tf:3s} done | {tf_cnt:4d} series | peak_rss={rss_mb:.0f} MB | {time.time() - t_tf:6.1f}s (total {time.time() - t0:6.1f}s)", flush=True)

print(f"[COLAB] Simulation complete: {total_series_processed} series, {total_bars_processed:,d} bars, {len(indiv_records):,d} indiv rows. Finalizing GLOBAL_ALL_TFS...", flush=True)

# Step B: Apply BH-FDR to individual IS+Val tests (per direction, trades >= 20)
indiv_fdr_passers = {"ALL": 0, "LONG": 0, "SHORT": 0}
indiv_fdr_tested = {"ALL": 0, "LONG": 0, "SHORT": 0}
for d_name in ("ALL", "LONG", "SHORT"):
    eligible = [r for r in indiv_records if r["dir"] == d_name and r["is"]["trades"] >= 20]
    indiv_fdr_tested[d_name] = len(eligible)
    tmp = [{"p_val": r["is"]["p_val"]} for r in eligible]
    eng.apply_bh_fdr(tmp, p_key="p_val", q_key="q_fdr")
    for r, t_row in zip(eligible, tmp):
        q_val = t_row["q_fdr"]
        r["q_fdr"] = q_val
        r["is"]["q_fdr"] = q_val
        if q_val < 0.05 and r["is"]["exp_r"] > 0.0:
            indiv_fdr_passers[d_name] += 1

# Step C: Finalize GLOBAL_ALL_TFS pools from compacted arrays
for sc_name, allowed_cals in (("ALL_SERIES", (0, 1)), ("CALENDAR_HOLDOUT_ONLY", (1,))):
    for ind_id in range(eng.INDICATOR_COUNT):
        for _, d_name in DIR_MAP:
            for sp in ("IS", "OOS"):
                dl, r1l, r2l = [], [], []
                acc = _new_fwd_acc()
                hist = _new_hist()
                for ic in allowed_cals:
                    gk = (ic, ind_id, d_name, sp)
                    if gk in gat_r1:
                        dl.extend(gat_days[gk])
                        r1l.extend(gat_r1[gk])
                        r2l.extend(gat_r2[gk])
                    if gk in gat_facc:
                        acc += gat_facc[gk]
                        hist += gat_fhist[gk]
                rec = _finalize_pool_entry(sc_name, "GLOBAL", "ALL_TFS", ind_id, d_name, sp, dl, r1l, r2l, acc, hist)
                if rec is not None:
                    pooled_records.append(rec)

del gat_days, gat_r1, gat_r2, gat_facc, gat_fhist
_gc.collect()

# BH-FDR across pooled IS+Val rows (trades >= 30) per (scope, dir, level)
pooled_fdr_passers = {}
for sc in ("ALL_SERIES", "CALENDAR_HOLDOUT_ONLY"):
    for d_name in ("ALL", "LONG", "SHORT"):
        for lvl_name, pred in (
            ("CLASS_TF", lambda r: r["cls"] != "GLOBAL" and r["tf"] != "ALL_TFS"),
            ("GLOBAL_TF", lambda r: r["cls"] == "GLOBAL" and r["tf"] != "ALL_TFS"),
            ("GLOBAL_ALL", lambda r: r["cls"] == "GLOBAL" and r["tf"] == "ALL_TFS"),
        ):
            elig = [r for r in pooled_records if r["scope"] == sc and r["dir"] == d_name and r["split"] == "IS" and r["trades"] >= 30 and pred(r)]
            eng.apply_bh_fdr(elig, p_key="p_val", q_key="q_fdr")
            pass_cnt = sum(1 for r in elig if r["q_fdr"] < 0.05 and r["exp_r"] > 0.0)
            pooled_fdr_passers[f"{sc}:{d_name}:{lvl_name}"] = {"tested": len(elig), "pass_pos": pass_cnt}

# Copy IS q_fdr onto matching OOS rows for reference? Keep OOS q_fdr as 1.0 (not tested) and attach is_q_fdr lookup in UI.
elapsed = round(time.time() - t0, 2)

# Build quick lookup for top pooled rankings
def _top_pooled(scope, cls_f, tf_f, d_name, split, limit=14):
    sub = [r for r in pooled_records if r["scope"] == scope and r["cls"] == cls_f and r["tf"] == tf_f and r["dir"] == d_name and r["split"] == split]
    sub.sort(key=lambda x: (x["exp_r"] if x["trades"] >= 30 else -99.0), reverse=True)
    return sub[:limit]

# Also grab top positive IS+OOS consistent individual cells (ALL dir, IS trades >= 30, OOS trades >= 10)
consistent_indiv = [
    {
        "symbol": r["symbol"],
        "asset_class": r["asset_class"],
        "tf": r["tf"],
        "split_type": r["split_type"],
        "indicator": r["indicator"],
        "dir": r["dir"],
        "is_trades": r["is"]["trades"],
        "is_wr": r["is"]["wr"],
        "is_pf": r["is"]["pf"],
        "is_exp_r": r["is"]["exp_r"],
        "is_exp_r_2x": r["is"]["exp_r_2x"],
        "is_t_cl": r["is"]["t_clustered"],
        "q_fdr": r["q_fdr"],
        "oos_trades": r["oos"]["trades"],
        "oos_wr": r["oos"]["wr"],
        "oos_pf": r["oos"]["pf"],
        "oos_exp_r": r["oos"]["exp_r"],
        "oos_exp_r_2x": r["oos"]["exp_r_2x"],
    }
    for r in indiv_records
    if r["dir"] == "ALL" and r["is"]["trades"] >= 30 and r["oos"]["trades"] >= 10 and r["is"]["exp_r"] > 0.0 and r["oos"]["exp_r"] > 0.0
]
consistent_indiv.sort(key=lambda x: (x["q_fdr"], -x["is_exp_r"]))

# Check Gate-Passers (pooled CLASS_TF / GLOBAL_TF, IS trades >= 100, PF >= 1.25, E[R] >= 0.12, 2x > 0, q_fdr < 0.05)
pooled_gates = [
    r for r in pooled_records
    if r["split"] == "IS"
    and r["tf"] != "ALL_TFS"
    and r["trades"] >= 100
    and r["pf"] >= 1.25
    and r["exp_r"] >= 0.12
    and r["exp_r_2x"] > 0.0
    and r["q_fdr"] < 0.05
]
pooled_gates.sort(key=lambda x: (x["scope"] != "CALENDAR_HOLDOUT_ONLY", -x["exp_r"]))

summary = {
    "generated_at": manifest["generated_at"],
    "completed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "elapsed_sec": elapsed,
    "compute_host": "google_colab",
    "has_numba": eng.HAS_NUMBA,
    "causality_self_test": "PASSED",
    "parity_self_test": "PASSED",
    "unique_assets": manifest["unique_assets"],
    "total_series": total_series_processed,
    "total_bars": total_bars_processed,
    "total_indiv_rows": len(indiv_records),
    "total_pooled_rows": len(pooled_records),
    "timeframes": timeframes,
    "asset_class_costs": manifest["asset_class_costs"],
    "counts_by_split": manifest["counts_by_split"],
    "counts_by_class": manifest["counts_by_class"],
    "counts_by_source": manifest["counts_by_source"],
    "indicators": [
        {"id": i, "key": nm, "label": eng.INDICATOR_LABELS[nm], "tv_parity": TV_PARITY[nm]}
        for i, nm in enumerate(eng.INDICATOR_NAMES)
    ],
    "indiv_fdr_tested": indiv_fdr_tested,
    "indiv_fdr_passers_pos": indiv_fdr_passers,
    "pooled_fdr_passers": pooled_fdr_passers,
    "pooled_gate_passers": pooled_gates[:60],
    "global_all_tfs_is_all_dir": _top_pooled("ALL_SERIES", "GLOBAL", "ALL_TFS", "ALL", "IS", 14),
    "global_all_tfs_oos_all_dir": _top_pooled("ALL_SERIES", "GLOBAL", "ALL_TFS", "ALL", "OOS", 14),
    "global_all_tfs_is_cal_all_dir": _top_pooled("CALENDAR_HOLDOUT_ONLY", "GLOBAL", "ALL_TFS", "ALL", "IS", 14),
    "global_all_tfs_oos_cal_all_dir": _top_pooled("CALENDAR_HOLDOUT_ONLY", "GLOBAL", "ALL_TFS", "ALL", "OOS", 14),
    "global_all_tfs_is_long": _top_pooled("ALL_SERIES", "GLOBAL", "ALL_TFS", "LONG", "IS", 14),
    "global_all_tfs_is_short": _top_pooled("ALL_SERIES", "GLOBAL", "ALL_TFS", "SHORT", "IS", 14),
    "top_consistent_indiv": consistent_indiv[:50],
}

(OUT / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False), encoding="utf-8")

# Write full_results.json.gz
print("[COLAB] Writing full_results.json.gz...", flush=True)
with gzip.open(OUT / "full_results.json.gz", "wt", encoding="utf-8", compresslevel=6) as fz:
    json.dump({"summary": {k: v for k, v in summary.items() if k not in ("pooled_gate_passers", "top_consistent_indiv")}, "pooled": pooled_records, "individual": indiv_records}, fz, separators=(",", ":"), allow_nan=False)

# Write full_results.csv.gz
print("[COLAB] Writing full_results.csv.gz...", flush=True)
csv_cols = [
    "sid", "symbol", "asset_class", "tf", "source", "split_type", "indicator", "dir", "q_fdr",
    "is_trades", "is_wr", "is_pf", "is_exp_r", "is_exp_r_2x", "is_total_r", "is_max_dd_r", "is_t_stat", "is_t_cl", "is_p_val",
    "oos_trades", "oos_wr", "oos_pf", "oos_exp_r", "oos_exp_r_2x", "oos_total_r", "oos_max_dd_r", "oos_t_stat", "oos_p_val",
    "is_n_sig", "is_hit_1", "is_hit_3", "is_hit_5", "is_hit_10", "is_avg_ret_1", "is_avg_ret_3", "is_avg_ret_5", "is_avg_ret_10", "is_med_ret_5", "is_avg_mfe_5", "is_avg_mae_5", "is_asym_5",
    "oos_n_sig", "oos_hit_1", "oos_hit_3", "oos_hit_5", "oos_hit_10", "oos_avg_ret_5", "oos_med_ret_5", "oos_avg_mfe_5", "oos_avg_mae_5", "oos_asym_5",
]
with gzip.open(OUT / "full_results.csv.gz", "wt", encoding="utf-8", newline="", compresslevel=6) as fc:
    wr = csv.writer(fc)
    wr.writerow(csv_cols)
    for r in indiv_records:
        ri, ro, fi, fo = r["is"], r["oos"], r["fwd_is"], r["fwd_oos"]
        wr.writerow([
            r["sid"], r["symbol"], r["asset_class"], r["tf"], r["source"], r["split_type"], r["indicator"], r["dir"], r["q_fdr"],
            ri["trades"], ri["wr"], ri["pf"], ri["exp_r"], ri["exp_r_2x"], ri["total_r"], ri["max_dd_r"], ri["t_stat"], ri["t_clustered"], ri["p_val"],
            ro["trades"], ro["wr"], ro["pf"], ro["exp_r"], ro["exp_r_2x"], ro["total_r"], ro["max_dd_r"], ro["t_stat"], ro["p_val"],
            fi["n_sig"], fi["hit_1"], fi["hit_3"], fi["hit_5"], fi["hit_10"], fi["avg_ret_1"], fi["avg_ret_3"], fi["avg_ret_5"], fi["avg_ret_10"], fi["med_ret_5"], fi["avg_mfe_5"], fi["avg_mae_5"], fi["asym_5"],
            fo["n_sig"], fo["hit_1"], fo["hit_3"], fo["hit_5"], fo["hit_10"], fo["avg_ret_5"], fo["med_ret_5"], fo["avg_mfe_5"], fo["avg_mae_5"], fo["asym_5"],
        ])

# Write compact dashboard_payload.json.gz (target < 16 MB uncompressed so R2 upload < 25 MiB)
print("[COLAB] Writing compact dashboard_payload.json.gz...", flush=True)
row_cols = [
    "sid", "ind", "dir",
    "is_tr", "is_wr", "is_pf", "is_er", "is_er2x", "is_totr", "is_dd", "is_tcl", "is_q",
    "oos_tr", "oos_wr", "oos_pf", "oos_er", "oos_er2x", "oos_totr", "oos_dd",
    "is_ns", "is_h1", "is_h3", "is_h5", "is_h10", "is_ar1", "is_ar3", "is_ar5", "is_ar10", "is_mr5", "is_mfe5", "is_mae5", "is_asy5",
    "oos_ns", "oos_h5", "oos_ar5", "oos_asy5",
]
d_map = {"ALL": 0, "LONG": 1, "SHORT": 2}
def _pack_rows(min_tr):
    out_r = []
    for r in indiv_records:
        ri, ro, fi, fo = r["is"], r["oos"], r["fwd_is"], r["fwd_oos"]
        if ri["trades"] == 0 and ro["trades"] == 0 and fi["n_sig"] == 0:
            continue
        if min_tr > 0 and ri["trades"] < min_tr and ro["trades"] < max(3, min_tr // 3):
            continue
        out_r.append([
            r["sid"], r["ind_id"], d_map[r["dir"]],
            ri["trades"], round(ri["wr"], 1), round(ri["pf"], 2), round(ri["exp_r"], 3), round(ri["exp_r_2x"], 3), round(ri["total_r"], 1), round(ri["max_dd_r"], 1), round(ri["t_clustered"], 2), round(r["q_fdr"], 4),
            ro["trades"], round(ro["wr"], 1), round(ro["pf"], 2), round(ro["exp_r"], 3), round(ro["exp_r_2x"], 3), round(ro["total_r"], 1), round(ro["max_dd_r"], 1),
            fi["n_sig"], round(fi["hit_1"], 1), round(fi["hit_3"], 1), round(fi["hit_5"], 1), round(fi["hit_10"], 1), round(fi["avg_ret_1"], 2), round(fi["avg_ret_3"], 2), round(fi["avg_ret_5"], 2), round(fi["avg_ret_10"], 2), round(fi["med_ret_5"], 2), round(fi["avg_mfe_5"], 2), round(fi["avg_mae_5"], 2), round(fi["asym_5"], 2),
            fo["n_sig"], round(fo["hit_5"], 1), round(fo["avg_ret_5"], 2), round(fo["asym_5"], 2),
        ])
    return out_r

dash_assets = [
    {
        "sid": s["series_id"], "sym": s["symbol"], "name": s["name"], "cls": s["asset_class"],
        "tf": s["tf"], "src": s["source"], "cost_bp": round(s["cost_rt"] * 10000.0, 1),
        "n": s["n_bars"], "start_ts": s["start_ts"], "end_ts": s["end_ts"],
        "split_type": s["split_type"], "split_ts": s["split_ts"],
    }
    for s in manifest["series"]
]

# Pooled compact array-of-arrays too for even smaller size
pool_cols = [
    "sc", "cls", "tf", "ind", "dir", "sp",
    "tr", "wr", "pf", "er", "er2x", "totr", "dd", "tcl", "q",
    "ns", "h1", "h3", "h5", "h10", "ar1", "ar3", "ar5", "ar10", "mr5", "mfe5", "mae5", "asy5",
]
sc_map = {"ALL_SERIES": 0, "CALENDAR_HOLDOUT_ONLY": 1}
sp_map = {"IS": 0, "OOS": 1}
pooled_compact = [
    [
        sc_map[r["scope"]], r["cls"], r["tf"], r["ind_id"], d_map[r["dir"]], sp_map[r["split"]],
        r["trades"], round(r["wr"], 1), round(r["pf"], 2), round(r["exp_r"], 3), round(r["exp_r_2x"], 3), round(r["total_r"], 1), round(r["max_dd_r"], 1), round(r["t_clustered"], 2), round(r["q_fdr"], 4),
        r["n_sig"], round(r["hit_1"], 1), round(r["hit_3"], 1), round(r["hit_5"], 1), round(r["hit_10"], 1), round(r["avg_ret_1"], 2), round(r["avg_ret_3"], 2), round(r["avg_ret_5"], 2), round(r["avg_ret_10"], 2), round(r["med_ret_5"], 2), round(r["avg_mfe_5"], 2), round(r["avg_mae_5"], 2), round(r["asym_5"], 2),
    ]
    for r in pooled_records
]

rows_packed = _pack_rows(0)
pruned_min_tr = 0
payload = {
    "meta": {
        "generated_at": summary["generated_at"],
        "completed_at": summary["completed_at"],
        "elapsed_sec": elapsed,
        "has_numba": eng.HAS_NUMBA,
        "causality_self_test": "PASSED",
        "parity_self_test": "PASSED",
        "unique_assets": summary["unique_assets"],
        "total_series": summary["total_series"],
        "total_bars": summary["total_bars"],
        "total_indiv_rows": summary["total_indiv_rows"],
        "counts_by_split": summary["counts_by_split"],
        "counts_by_class": summary["counts_by_class"],
        "counts_by_source": summary["counts_by_source"],
        "asset_class_costs": summary["asset_class_costs"],
        "indiv_fdr_tested": indiv_fdr_tested,
        "indiv_fdr_passers_pos": indiv_fdr_passers,
        "pooled_fdr_passers": pooled_fdr_passers,
        "timeframes": timeframes,
        "rows_pruned_min_tr": pruned_min_tr,
    },
    "indicators": summary["indicators"],
    "assets": dash_assets,
    "pool_cols": pool_cols,
    "pooled": pooled_compact,
    "row_cols": row_cols,
    "rows": rows_packed,
}
raw_json = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")
if len(raw_json) > 16 * 1024 * 1024:
    for thr in (5, 10, 15, 20):
        rows_packed = _pack_rows(thr)
        payload["rows"] = rows_packed
        payload["meta"]["rows_pruned_min_tr"] = thr
        raw_json = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")
        if len(raw_json) <= 16 * 1024 * 1024:
            break

with gzip.open(OUT / "dashboard_payload.json.gz", "wb", compresslevel=6) as fd:
    fd.write(raw_json)

# Write download manifest and split any artifact > 12 MiB for proxy-safe download
DL_CHUNK = 12 * 1024 * 1024
dl_manifest = {}
for name in ("summary.json", "full_results.json.gz", "full_results.csv.gz", "dashboard_payload.json.gz"):
    fp = OUT / name
    sz = fp.stat().st_size
    fh = hashlib.sha256()
    with open(fp, "rb") as f_in:
        while True:
            b = f_in.read(4 * 1024 * 1024)
            if not b:
                break
            fh.update(b)
    sha = fh.hexdigest()
    if sz > DL_CHUNK:
        parts = []
        with open(fp, "rb") as f_in:
            pi = 0
            while True:
                chunk = f_in.read(DL_CHUNK)
                if not chunk:
                    break
                pname = f"{name}.part_{pi:03d}"
                (OUT / pname).write_bytes(chunk)
                parts.append(pname)
                pi += 1
        dl_manifest[name] = {"size": sz, "sha256": sha, "parts": parts}
    else:
        dl_manifest[name] = {"size": sz, "sha256": sha, "parts": []}

(OUT / "download_manifest.json").write_text(json.dumps(dl_manifest, indent=2), encoding="utf-8")

for fn in sorted(OUT.iterdir()):
    print(f"[COLAB] Artifact {fn.name}: {fn.stat().st_size / (1024*1024):.2f} MB", flush=True)
print(f"[COLAB] Dashboard payload uncompressed: {len(raw_json) / (1024*1024):.2f} MB (rows={len(rows_packed):,d}, pruned_min_tr={payload['meta']['rows_pruned_min_tr']})", flush=True)
print(f"[COLAB] DONE in {elapsed:.1f}s", flush=True)
'''


def _run_colab(args: List[str], timeout: int = 1800) -> subprocess.CompletedProcess:
    cmd = [COLAB_BIN] + args
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"colab {' '.join(args)} failed (rc={proc.returncode}): {proc.stderr or proc.stdout}")
    return proc


def _decompress_gz(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(src, "rb") as fin, open(dst, "wb") as fout:
        shutil.copyfileobj(fin, fout)


def _split_payload(tar_path: Path, chunks_dir: Path) -> Tuple[List[Path], dict]:
    if chunks_dir.exists():
        shutil.rmtree(chunks_dir)
    chunks_dir.mkdir(parents=True, exist_ok=True)
    h_sha = hashlib.sha256()
    total_bytes = 0
    chunk_paths: List[Path] = []
    idx = 0
    with open(tar_path, "rb") as fin:
        while True:
            buf = fin.read(CHUNK_BYTES)
            if not buf:
                break
            cp = chunks_dir / f"dgc_part_{idx:03d}"
            cp.write_bytes(buf)
            chunk_paths.append(cp)
            h_sha.update(buf)
            total_bytes += len(buf)
            idx += 1
    meta = {"num_chunks": len(chunk_paths), "sha256": h_sha.hexdigest(), "total_bytes": total_bytes}
    return chunk_paths, meta


def _upload_with_retry(session: str, local_p: Path, remote_p: str, retries: int = 3) -> None:
    for attempt in range(retries):
        try:
            _run_colab(["upload", "-s", session, str(local_p), remote_p], timeout=300)
            return
        except RuntimeError as exc:
            if attempt + 1 >= retries:
                raise
            wait = 5 * (attempt + 1)
            print(f"[LOCAL WARN] Upload retry {attempt + 1}/{retries} for {remote_p} in {wait}s: {exc}", flush=True)
            time.sleep(wait)


def _download_with_retry(session: str, remote_p: str, local_p: Path, retries: int = 3) -> None:
    for attempt in range(retries):
        try:
            _run_colab(["download", "-s", session, remote_p, str(local_p)], timeout=300)
            return
        except RuntimeError as exc:
            if attempt + 1 >= retries:
                raise
            wait = 5 * (attempt + 1)
            print(f"[LOCAL WARN] Download retry {attempt + 1}/{retries} for {remote_p} in {wait}s: {exc}", flush=True)
            time.sleep(wait)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fin:
        while True:
            b = fin.read(4 * 1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-pack", action="store_true")
    ap.add_argument("--keep-pack", action="store_true")
    ap.add_argument("--session", type=str, default=SESSION_NAME)
    ap.add_argument("--timeout", type=int, default=2400)
    args = ap.parse_args()

    PACK_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Write remote runner into PACK_DIR so it's usable via -f (and included if re-packing)
    remote_script_path = PACK_DIR / "remote_runner.py"
    remote_script_path.write_text(REMOTE_RUNNER_CODE, encoding="utf-8")

    # 2. Package local data if not skipping
    if not args.skip_pack:
        print("[LOCAL] Running degencoder_data_packager.py...", flush=True)
        subprocess.check_call([
            str(BASE_DIR / ".venv" / "bin" / "python"),
            str(BASE_DIR / "backtest_audit" / "degencoder_data_packager.py"),
            "--out-dir", str(PACK_DIR),
        ])

    tar_path = PACK_DIR / "payload.tar"
    if not tar_path.exists():
        raise FileNotFoundError(f"Missing {tar_path}")

    # 3. Stream-split payload.tar into 12 MiB chunks + SHA-256 manifest
    chunks_dir = PACK_DIR / "chunks"
    chunk_paths, up_meta = _split_payload(tar_path, chunks_dir)
    meta_path = PACK_DIR / "dgc_upload_meta.json"
    meta_path.write_text(json.dumps(up_meta, indent=2), encoding="utf-8")
    print(
        f"[LOCAL] Split {tar_path.name} ({up_meta['total_bytes'] / (1024*1024):.2f} MB, "
        f"sha256={up_meta['sha256'][:12]}...) into {up_meta['num_chunks']} chunks of <= {CHUNK_BYTES // (1024*1024)} MiB",
        flush=True,
    )

    created = False
    try:
        for attempt in range(4):
            try:
                _run_colab(["new", "-s", args.session], timeout=180)
                created = True
                break
            except RuntimeError as exc:
                msg = str(exc)
                if ("503" in msg or "temporarily unavailable" in msg) and attempt < 3:
                    wait = 20 * (attempt + 1)
                    print(f"[LOCAL] Colab HTTP 503, retrying in {wait}s...", flush=True)
                    time.sleep(wait)
                    continue
                raise

        # Upload manifest first, then chunks in parallel (max_workers=3)
        t_up = time.time()
        _upload_with_retry(args.session, meta_path, "/content/dgc_upload_meta.json")
        done_lock = threading.Lock()
        done_cnt = 0
        total_chunks = len(chunk_paths)

        def _worker(cp: Path) -> None:
            nonlocal done_cnt
            _upload_with_retry(args.session, cp, f"/content/{cp.name}")
            with done_lock:
                done_cnt += 1
                if done_cnt % 5 == 0 or done_cnt == total_chunks:
                    print(f"[LOCAL] Uploaded {done_cnt}/{total_chunks} chunks ({time.time() - t_up:.1f}s)", flush=True)

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            futs = [pool.submit(_worker, cp) for cp in chunk_paths]
            for f in futs:
                f.result()

        print(f"[LOCAL] All {total_chunks} chunks uploaded in {time.time() - t_up:.1f}s. Executing remote_runner.py...", flush=True)

        exec_proc = _run_colab(
            ["exec", "-s", args.session, "--timeout", str(args.timeout), "-f", str(remote_script_path)],
            timeout=args.timeout + 120,
        )
        print(exec_proc.stdout, flush=True)
        if exec_proc.stderr.strip():
            print("[COLAB STDERR]", exec_proc.stderr, flush=True)

        # Download manifest + outputs (reassembling if any file > 12 MiB was chunked)
        dl_meta_p = OUT_DIR / "download_manifest.json"
        _download_with_retry(args.session, "/content/dgc_out/download_manifest.json", dl_meta_p)
        dl_manifest = json.loads(dl_meta_p.read_text(encoding="utf-8"))

        for name in ("summary.json", "full_results.json.gz", "full_results.csv.gz", "dashboard_payload.json.gz"):
            info = dl_manifest[name]
            local_p = OUT_DIR / name
            parts = info.get("parts") or []
            if parts:
                print(f"[LOCAL] Downloading {name} in {len(parts)} chunks...", flush=True)
                with open(local_p, "wb") as fout:
                    for pn in parts:
                        tmp_part = OUT_DIR / f".{pn}"
                        _download_with_retry(args.session, f"/content/dgc_out/{pn}", tmp_part)
                        fout.write(tmp_part.read_bytes())
                        tmp_part.unlink()
            else:
                print(f"[LOCAL] Downloading /content/dgc_out/{name}...", flush=True)
                _download_with_retry(args.session, f"/content/dgc_out/{name}", local_p)
            got_sha = _sha256_file(local_p)
            assert got_sha == info["sha256"], f"Download SHA mismatch for {name}: {got_sha} != {info['sha256']}"

        # Decompress into final locations
        _decompress_gz(OUT_DIR / "full_results.json.gz", OUT_DIR / "full_results.json")
        _decompress_gz(OUT_DIR / "full_results.csv.gz", OUT_DIR / "full_results.csv")
        _decompress_gz(OUT_DIR / "dashboard_payload.json.gz", DASH_JSON)

        for p in (OUT_DIR / "summary.json", OUT_DIR / "full_results.json", OUT_DIR / "full_results.csv", DASH_JSON):
            print(f"[LOCAL] Ready: {p} ({p.stat().st_size / (1024*1024):.2f} MB)", flush=True)

    finally:
        if created:
            print(f"[LOCAL] Stopping Colab session '{args.session}'...", flush=True)
            try:
                subprocess.run([COLAB_BIN, "stop", "-s", args.session], capture_output=True, text=True, timeout=90)
            except Exception as exc:
                print(f"[LOCAL WARN] Error stopping session: {exc}", file=sys.stderr)
        if chunks_dir.exists():
            shutil.rmtree(chunks_dir, ignore_errors=True)
        if not args.keep_pack and PACK_DIR.exists():
            shutil.rmtree(PACK_DIR, ignore_errors=True)
            print(f"[LOCAL] Cleaned up {PACK_DIR}", flush=True)

    # Verify zero active sessions
    sess_proc = subprocess.run([COLAB_BIN, "sessions"], capture_output=True, text=True, timeout=60)
    print("[LOCAL] Colab sessions:", sess_proc.stdout.strip(), sess_proc.stderr.strip(), flush=True)
    usage_proc = subprocess.run([COLAB_BIN, "usage"], capture_output=True, text=True, timeout=60)
    print("[LOCAL] Colab usage:", usage_proc.stdout.strip(), usage_proc.stderr.strip(), flush=True)


if __name__ == "__main__":
    main()
